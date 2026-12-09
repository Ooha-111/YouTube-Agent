---
name: intraday-trade
description: >-
  Intraday trading agent - backtest an intraday strategy (opening-range breakout,
  VWAP reversion, EMA cross) on real bar data with costs, slippage and position
  sizing, judge it on held-out days, and give paper-trade signals with stop,
  target and size. Use for "intraday strategy", "day trading", "backtest this",
  "is this strategy profitable", "what's the signal now", "trading agent", or a
  pasted OHLCV CSV.
---

# intraday-trade

```bash
python3 backtest.py bars.csv --strategy orb            # orb | vwap | ema
python3 backtest.py bars.csv --strategy vwap --sweep   # tune on 70% of days, judge on the other 30%
python3 backtest.py bars.csv --strategy orb --signal   # paper signal on the latest bar
python3 backtest.py --demo --strategy ema              # random-walk data: shows what "no edge" looks like
```

`bars.csv` holds intraday OHLCV bars: `datetime,open,high,low,close,volume`. The user exports it
from their broker or charting platform (Zerodha Kite, Upstox, TradingView, etc.). Defaults are NSE
cash intraday: session 09:15-15:30 IST, no new entries after 14:45, square-off at 15:15, about 0.03%
cost per side plus ₹20 per order. Override with `--open-time`, `--squareoff`, `--cost-pct` and
`--fee` for other markets.

## What to say first, every time

No strategy or agent guarantees intraday profit. SEBI's study of F&O traders found that roughly 9 in
10 individual traders lost money, and costs alone wipe out most small edges. This skill exists to
find out whether an edge is real before money is at risk. Never promise or predict returns. If the
user asks for "guaranteed profit", say plainly that it does not exist, then offer the backtest.

## The workflow

1. **Get data.** Ask for at least 6 months of 5-minute bars for one liquid instrument (NIFTY 50
   stocks, index futures). With less data than that, the verdict is noise.
2. **Backtest.** Run each strategy with default settings. The tool fills at the NEXT bar's open,
   assumes the stop hit first when stop and target fall in the same bar, and charges costs on every
   fill. Do not remove any of those rules to make a result look better.
3. **Read only the out-of-sample block.** The in-sample block is where settings were chosen, so it
   flatters. The verdict comes from the held-out days:
   - `NO EDGE`: tell the user not to trade it. Show how much `costs` took compared with `gross_pnl`.
     That comparison usually explains the loss.
   - `NOT ENOUGH TRADES`: get more data. Never lower the bar.
   - `CANDIDATE`: this is not permission to trade. Go to step 4.
4. **Sweep with care.** `--sweep` tries a small grid of settings. Every extra try inflates the best
   in-sample number. If the user wants to keep tweaking until something passes, say that this is
   curve-fitting.
5. **Paper-trade.** For a CANDIDATE, run `--signal` on live bars each session for 4 or more weeks.
   Log each signal and what actually happened, then compare that with the backtest's win rate and
   average R. Real money comes only after paper results agree with the backtest, and it starts at
   the smallest size.

## Risk rules the engine enforces (defaults)

- `--risk 1`: risk 1% of capital per trade. Position size = (risk amount) / (stop distance).
- `--daily-loss 2`: stop trading for the day after losing 2%.
- `--max-trades 3` per day, `--leverage 5` cap, and everything is flat by square-off.

Do not suggest raising risk above 2% per trade or removing the daily loss limit.

## The gate

This skill never places orders, connects to a broker, or handles API keys. It backtests and writes
paper signals. A human decides and places every trade. If the user asks for fully automatic live
execution, explain that it needs their broker's order API, their own credentials and their own
compliance checks (SEBI's rules on retail algo trading through brokers). That is a separate project
they would own; this skill does not take it on.
End every run with the out-of-sample verdict in one line and the question: **paper-trade it, or
test something else?**
