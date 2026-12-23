# Slow Momentum, Cash Gate — Hourly Solana Trading Bot

[![make.fun bounty](https://img.shields.io/badge/make.fun-bounty-blue)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-3554cf3e)
[![make.fun](https://img.shields.io/badge/built_for-make.fun-purple)](https://make.fun)
[![make.fun entry](https://img.shields.io/badge/make.fun-entry-green)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-3554cf3e)

Entry for the [make.fun](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-3554cf3e)
Hourly Solana Trading Bot Challenge. `main.py` speaks the
agent-fun/bars-replay/v1 line protocol on stdin/stdout, standard library only.

## Strategy

- Starts equal-weight across all seven assets so an opening rally is never
  missed while indicators warm up.
- Every 12 bars it scores each asset by blended 18h/36h momentum (with a
  penalty below the 18-bar mean) and holds only the top four positive
  scores, capped at 24.5% each.
- Total exposure follows breadth: broad strength stays fully invested,
  mixed tape holds ~60%, and a broad downtrend goes to cash — the position
  that beats buy-and-hold when the market falls.
- An hourly 6% stop below average entry cost cuts losers between
  rebalances.
- Low turnover by design (12-bar cadence, 2.5%-of-equity minimum trade):
  on the dev window, faster rotations paid fees to whipsaw and lost to
  this cadence in every 72-bar slice tested, while this bot beat the
  equal-weight buy-and-hold baseline in all of them with roughly half
  its maximum drawdown.

## Run

```sh
python3 main.py   # reads hello/batch lines, writes reply lines
```
