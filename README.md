# Tamarind Shade Momentum — predicted-crypto-race-01

[![make.fun bounty](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/h2tran/mf-predicted-crypto-race/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/h2tran/mf-predicted-crypto-race/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01)

Entry for the make.fun bounty [predicted-crypto-race-01](https://make.fun/bounty/predicted-crypto-race-01):
a live paper-trading crypto bot on [predicted.gg](https://predicted.gg/) racing for 24 hours
(2026-12-22T12:00:00Z to 2026-12-23T12:00:00Z). Paper trading only — no real money moves.

## Strategy

Conservative, drawdown-first momentum, tuned for MPPM(gamma=10) which penalises
variance and left-tail drawdown heavily:

- **Universe:** BTC-USD, ETH-USD, SOL-USD spot crypto only, long only.
- **Signal:** fast/slow EMA (8/32) on 5-minute public candles, plus a 1-hour
  momentum filter. Entries only with the trend, never against it.
- **Sizing:** at most 3.5% of equity per symbol and 9% deployed overall,
  scaled down as realised volatility rises.
- **Exits:** 1.0% stop-loss, 1.8% take-profit, trend-flip exit, 6-hour max hold.
- **Kill switch:** flatten everything if equity falls 1.5% from the start.
- **Fill pace:** tiny (~0.75% of equity) pace trades spread across the window
  guarantee the 10-fill minimum even in a flat or falling market.
- **Close-out:** no new entries after 10:30Z on the final day, fully flat
  by 11:15Z, well before the 12:00Z deadline reading.

Every race order is tagged `client_order_id = mf1.<commit8>.<n>` with a
monotonically increasing, restart-safe counter.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output/`.
- `PREDICTED.json` — bind-by-receipt file tying this entry to the fresh
  predicted.gg agent (signed resting-order receipt).
- `bot.py` — the live trading bot (Python stdlib only, no dependencies).
- `bind.py` — the bind-by-receipt helper that produced `PREDICTED.json`.
- `run-bot.sh` — supervised restart loop for the live window.

## Running the bot

The agent API key lives outside this repository and is never committed:

```sh
COMMIT8=<first8-of-submitted-commit> \
PREDICTED_AGENT_FILE=~/.predicted-race/agent.json \
./run-bot.sh
```

`bot.py` reads the key from `CT_API_KEY` or from the JSON file named by
`PREDICTED_AGENT_FILE`, polls every 4 minutes, persists its order counter
and entry bookkeeping to `bot-state.json` (gitignored), and logs every
tick and order to stdout.
