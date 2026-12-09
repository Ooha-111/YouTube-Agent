#!/usr/bin/env python3
"""backtest.py - honest intraday strategy backtester and paper-signal agent.

    python3 backtest.py bars.csv --strategy orb
    python3 backtest.py bars.csv --strategy vwap --risk 0.5 --trades trades.csv
    python3 backtest.py bars.csv --strategy ema --sweep          # grid search, judged out-of-sample
    python3 backtest.py bars.csv --strategy orb --signal         # what would it do on the latest bar?
    python3 backtest.py --demo --strategy orb                    # synthetic random-walk data

bars.csv: one row per intraday bar (1m/3m/5m/15m) with columns
datetime, open, high, low, close, volume (names case-insensitive; 'date'/'timestamp' accepted).

Defaults are NSE cash intraday (09:15-15:30 IST, square-off 15:15). The rules that make this
honest rather than flattering:
  * a signal on bar t fills at bar t+1's OPEN, never at the bar that produced it (no lookahead)
  * slippage plus per-side percentage costs plus a flat fee per order are charged on every fill
  * if the stop and target are both inside one bar, the STOP is assumed to have hit first
  * every position is closed by the square-off time; nothing is held overnight
  * the last --oos fraction of DAYS is held out; the verdict is based only on those days
This tool never sends orders to a broker.
"""
import argparse, itertools, math, sys
import numpy as np
import pandas as pd

# ---------------------------------------------------------------- data
def load(path):
    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    tcol = next((c for c in ("datetime", "timestamp", "date", "time") if c in df.columns), None)
    if tcol is None: sys.exit("no datetime column found")
    df["dt"] = pd.to_datetime(df[tcol])
    need = ["open", "high", "low", "close"]
    if any(c not in df.columns for c in need): sys.exit(f"need columns {need}")
    if "volume" not in df.columns: df["volume"] = 1.0
    df = df.sort_values("dt").drop_duplicates("dt").reset_index(drop=True)
    return df[["dt", "open", "high", "low", "close", "volume"]]

def demo(days=250, seed=7):
    """Random-walk bars. A strategy that 'works' on this is fitting noise."""
    rng = np.random.default_rng(seed); rows = []; px = 1000.0
    for d in pd.bdate_range("2025-01-01", periods=days):
        px *= math.exp(rng.normal(0, 0.006))
        for t in pd.date_range(d + pd.Timedelta("09:15:00"), d + pd.Timedelta("15:25:00"), freq="5min"):
            o = px; c = o * math.exp(rng.normal(0, 0.0015))
            h = max(o, c) * (1 + abs(rng.normal(0, 0.0007))); l = min(o, c) * (1 - abs(rng.normal(0, 0.0007)))
            rows.append((t, o, h, l, c, rng.integers(1e4, 1e5))); px = c
    return pd.DataFrame(rows, columns=["dt", "open", "high", "low", "close", "volume"])

def hm(s): h, m = s.split(":"); return int(h) * 60 + int(m)

def prepare(df, a):
    df = df.copy()
    df["day"] = df["dt"].dt.date
    df["mins"] = df["dt"].dt.hour * 60 + df["dt"].dt.minute
    df = df[(df.mins >= hm(a.open_time)) & (df.mins < hm(a.close_time))].reset_index(drop=True)
    tp = (df.high + df.low + df.close) / 3
    g = df.groupby("day")
    df["vwap"] = (tp * df.volume).groupby(df.day).cumsum() / df.volume.groupby(df.day).cumsum()
    dev = (df.close - df.vwap)
    df["vwap_sd"] = dev.groupby(df.day).transform(lambda s: s.expanding().std())
    tr = pd.concat([df.high - df.low, (df.high - df.close.shift()).abs(), (df.low - df.close.shift()).abs()], axis=1).max(axis=1)
    df["atr"] = tr.rolling(14, min_periods=5).mean()
    df["bar_n"] = g.cumcount()
    return df

# ---------------------------------------------------------------- strategies
# Each returns, for one day's bars, arrays: signal (+1 long, -1 short, 0 none) and stop distance.
def strat_orb(d, p):
    end = hm(p["open_time"]) + p["orb_min"]
    rng = d[d.mins < end]
    sig = np.zeros(len(d)); stop = np.full(len(d), np.nan)
    if len(rng) == 0: return sig, stop
    hi, lo = rng.high.max(), rng.low.min(); width = hi - lo
    after = (d.mins >= end).values
    sig[after & (d.close.values > hi)] = 1; sig[after & (d.close.values < lo)] = -1
    stop[:] = np.where(np.isnan(d.atr.values), width, np.minimum(width, 2 * d.atr.values))
    return sig, stop

def strat_vwap(d, p):
    z = (d.close - d.vwap) / d.vwap_sd.replace(0, np.nan)
    ok = (d.bar_n >= 6).values
    sig = np.where(ok & (z > p["vwap_k"]), -1, np.where(ok & (z < -p["vwap_k"]), 1, 0)).astype(float)
    stop = (d.vwap_sd * p["vwap_k"] * 0.75).values
    return sig, stop

def strat_ema(d, p):
    f = d.close.ewm(span=p["ema_fast"], adjust=False).mean(); s = d.close.ewm(span=p["ema_slow"], adjust=False).mean()
    up = (f > s) & (f.shift() <= s.shift()) & (d.close > d.vwap)
    dn = (f < s) & (f.shift() >= s.shift()) & (d.close < d.vwap)
    ok = (d.bar_n >= p["ema_slow"] // 2).values
    sig = np.where(ok & up.values, 1, np.where(ok & dn.values, -1, 0)).astype(float)
    return sig, (1.5 * d.atr).values

STRATS = {"orb": strat_orb, "vwap": strat_vwap, "ema": strat_ema}
GRIDS = {"orb": {"orb_min": [15, 30, 45], "target_r": [1.0, 1.5, 2.0]},
         "vwap": {"vwap_k": [1.5, 2.0, 2.5], "target_r": [1.0, 1.5]},
         "ema": {"ema_fast": [5, 9], "ema_slow": [21, 34], "target_r": [1.5, 2.0, 3.0]}}

# ---------------------------------------------------------------- engine
def run(df, p):
    cap = p["capital"]; trades = []; daily = {}
    fn = STRATS[p["strategy"]]
    last_entry, sq = hm(p["last_entry"]), hm(p["squareoff"])
    for day, d in df.groupby("day", sort=True):
        d = d.reset_index(drop=True); sig, stopd = fn(d, p)
        o, h, l, c, m = d.open.values, d.high.values, d.low.values, d.close.values, d.mins.values
        day_pnl, n_tr, pos = 0.0, 0, None
        for i in range(len(d) - 1):
            j = i + 1  # fills happen on the next bar
            if pos is None:
                if (sig[i] == 0 or n_tr >= p["max_trades"] or m[j] > last_entry or
                        day_pnl <= -p["daily_loss"] / 100 * cap or not (stopd[i] > 0)): continue
                side = int(sig[i]); slip = o[j] * p["slip_bps"] / 1e4
                entry = o[j] + side * slip; sd = stopd[i]
                qty = int(min(p["risk"] / 100 * cap / sd, p["leverage"] * cap / entry))
                if qty < 1: continue
                pos = dict(day=day, side=side, entry=entry, qty=qty, stop=entry - side * sd,
                           target=entry + side * sd * p["target_r"], risk=sd * qty, t_in=d.dt[j]); n_tr += 1
                bar = j
            else:
                bar = j
            # manage the open position on bar `bar`
            if pos is not None:
                s = pos["side"]; exit_px = None; why = ""
                hit_stop = l[bar] <= pos["stop"] if s == 1 else h[bar] >= pos["stop"]
                hit_tgt = h[bar] >= pos["target"] if s == 1 else l[bar] <= pos["target"]
                if hit_stop: exit_px, why = pos["stop"], "stop"          # stop wins ties
                elif hit_tgt: exit_px, why = pos["target"], "target"
                elif m[bar] >= sq or bar == len(d) - 1: exit_px, why = c[bar], "squareoff"
                if exit_px is not None:
                    exit_px -= s * exit_px * p["slip_bps"] / 1e4
                    gross = s * (exit_px - pos["entry"]) * pos["qty"]
                    cost = (pos["entry"] + exit_px) * pos["qty"] * p["cost_pct"] / 100 + 2 * p["fee"]
                    net = gross - cost; day_pnl += net
                    trades.append(dict(day=pos["day"], entry_time=pos["t_in"], exit_time=d.dt[bar],
                                       side="long" if s == 1 else "short", qty=pos["qty"],
                                       entry=round(pos["entry"], 2), exit=round(exit_px, 2), reason=why,
                                       gross=round(gross, 2), costs=round(cost, 2), net=round(net, 2),
                                       r=round(net / pos["risk"], 2)))
                    pos = None
        daily[day] = day_pnl
        if p["compound"]: cap += day_pnl
    return pd.DataFrame(trades), pd.Series(daily, dtype=float)

def stats(tr, daily, capital):
    if len(tr) == 0: return dict(trades=0)
    w, lo = tr[tr.net > 0], tr[tr.net <= 0]
    eq = capital + daily.cumsum(); dd = (eq - eq.cummax()).min()
    ret = daily / capital
    return dict(trades=len(tr), days=len(daily), win_rate=round(100 * len(w) / len(tr), 1),
                avg_r=round(tr.r.mean(), 3),
                profit_factor=round(w.net.sum() / -lo.net.sum(), 2) if lo.net.sum() < 0 else float("inf"),
                net_pnl=round(tr.net.sum(), 2), gross_pnl=round(tr.gross.sum(), 2), costs=round(tr.costs.sum(), 2),
                return_pct=round(100 * tr.net.sum() / capital, 2), max_dd=round(dd, 2),
                max_dd_pct=round(100 * dd / capital, 2),
                sharpe=round(ret.mean() / ret.std() * math.sqrt(252), 2) if ret.std() > 0 else 0.0,
                green_days_pct=round(100 * (daily > 0).sum() / max(1, (daily != 0).sum()), 1))

def verdict(s):
    if s.get("trades", 0) < 30: return "NOT ENOUGH TRADES - out-of-sample result is noise; get more data."
    bad = []
    if s["profit_factor"] < 1.15: bad.append(f"profit factor {s['profit_factor']} < 1.15")
    if s["avg_r"] <= 0.05: bad.append(f"average R {s['avg_r']} is ~zero after costs")
    if s["sharpe"] < 1.0: bad.append(f"Sharpe {s['sharpe']} < 1.0")
    if s["max_dd_pct"] < -15: bad.append(f"drawdown {s['max_dd_pct']}% is deeper than 15%")
    if bad: return "NO EDGE - do not trade this with money: " + "; ".join(bad)
    return "CANDIDATE - passed out-of-sample. Next: paper-trade it live for 4+ weeks before any capital."

def split(df, oos):
    days = sorted(df.day.unique()); k = int(len(days) * (1 - oos))
    return df[df.day.isin(days[:k])], df[df.day.isin(days[k:])]

def show(title, s):
    print(f"\n== {title} ==")
    for k, v in s.items(): print(f"  {k:15s} {v}")

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="?"); ap.add_argument("--demo", action="store_true")
    ap.add_argument("--strategy", choices=STRATS, default="orb")
    ap.add_argument("--capital", type=float, default=100000)
    ap.add_argument("--risk", type=float, default=1.0, help="%% of capital risked per trade")
    ap.add_argument("--daily-loss", type=float, default=2.0, help="stop for the day after losing this %%")
    ap.add_argument("--max-trades", type=int, default=3, help="per day")
    ap.add_argument("--leverage", type=float, default=5.0)
    ap.add_argument("--target-r", type=float, default=1.5, help="target as a multiple of stop distance")
    ap.add_argument("--cost-pct", type=float, default=0.03, help="per-side %% (brokerage+STT+exchange+GST+stamp)")
    ap.add_argument("--fee", type=float, default=20.0, help="flat fee per order")
    ap.add_argument("--slip-bps", type=float, default=2.0, help="slippage per fill, basis points")
    ap.add_argument("--open-time", default="09:15"); ap.add_argument("--close-time", default="15:30")
    ap.add_argument("--last-entry", default="14:45"); ap.add_argument("--squareoff", default="15:15")
    ap.add_argument("--orb-min", type=int, default=15); ap.add_argument("--vwap-k", type=float, default=2.0)
    ap.add_argument("--ema-fast", type=int, default=9); ap.add_argument("--ema-slow", type=int, default=21)
    ap.add_argument("--oos", type=float, default=0.3, help="fraction of days held out")
    ap.add_argument("--compound", action="store_true")
    ap.add_argument("--sweep", action="store_true"); ap.add_argument("--signal", action="store_true")
    ap.add_argument("--trades", help="write the trade log to this CSV")
    a = ap.parse_args()
    if not a.csv and not a.demo: ap.print_help(); sys.exit(1)
    p = {k: v for k, v in vars(a).items()}
    raw = demo() if a.demo else load(a.csv)
    df = prepare(raw, a)
    if df.empty: sys.exit("no bars inside session hours - check --open-time/--close-time and timezone")

    if a.signal:
        day = df.day.max(); d = df[df.day == day].reset_index(drop=True)
        sig, sd = STRATS[a.strategy](d, p); i = len(d) - 1; px = d.close.iloc[i]
        print(f"{a.strategy} | {d.dt.iloc[i]} | close {px:.2f} | vwap {d.vwap.iloc[i]:.2f}")
        if d.mins.iloc[i] > hm(a.last_entry): print(f"SIGNAL: none - past last entry {a.last_entry}; square off open positions by {a.squareoff}."); return
        if sig[i] == 0 or not (sd[i] > 0): print("SIGNAL: none - stay flat."); return
        side = int(sig[i]); qty = int(min(a.risk / 100 * a.capital / sd[i], a.leverage * a.capital / px))
        print(f"PAPER SIGNAL: {'BUY' if side == 1 else 'SELL SHORT'} ~{qty} @ next open (~{px:.2f})"
              f" | stop {px - side * sd[i]:.2f} | target {px + side * sd[i] * a.target_r:.2f}"
              f" | risk {sd[i] * qty:.0f} ({a.risk}% of capital) | square off by {a.squareoff}")
        print("This is a paper signal. Nothing was sent to a broker.")
        return

    ins, oos = split(df, a.oos)
    print(f"{a.strategy} | {raw.dt.min()} -> {raw.dt.max()} | {df.day.nunique()} days "
          f"({ins.day.nunique()} in-sample, {oos.day.nunique()} held out)" + (" | SYNTHETIC DEMO DATA" if a.demo else ""))

    if a.sweep:
        grid = GRIDS[a.strategy]; rows = []
        for combo in itertools.product(*grid.values()):
            q = dict(p, **dict(zip(grid, combo)))
            if q.get("ema_fast", 0) >= q.get("ema_slow", 1): continue
            s = stats(*run(ins, q), a.capital); rows.append((s.get("net_pnl", -1e18), combo, s))
        rows.sort(key=lambda r: r[0], reverse=True)
        print(f"\nIn-sample sweep ({len(rows)} combos), top 5 by net P&L:")
        for net, combo, s in rows[:5]:
            print(f"  {dict(zip(grid, combo))}  net {net}  pf {s.get('profit_factor')}  trades {s.get('trades')}")
        best = dict(p, **dict(zip(grid, rows[0][1])))
        print(f"\nThe in-sample winner was picked from {len(rows)} tries, so its in-sample number is inflated.")
        p = best
    tr_i, d_i = run(ins, p); tr_o, d_o = run(oos, p)
    show("IN-SAMPLE (used to choose settings - optimistic)", stats(tr_i, d_i, a.capital))
    so = stats(tr_o, d_o, a.capital); show("OUT-OF-SAMPLE (the number that matters)", so)
    print("\nVERDICT:", verdict(so))
    if a.trades:
        pd.concat([tr_i.assign(sample="in"), tr_o.assign(sample="out")]).to_csv(a.trades, index=False)
        print(f"trade log -> {a.trades}")

if __name__ == "__main__":
    main()
