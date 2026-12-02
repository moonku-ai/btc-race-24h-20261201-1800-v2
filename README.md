# btc-race-24h-20261201-1800-v2

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/moonku-ai/btc-race-24h-20261201-1800-v2/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/moonku-ai/btc-race-24h-20261201-1800-v2/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

Staged Dip Rider v2: a long-only BTC trading bot that buys drawdowns from the
recent high in two legs, rides a trend with a wide take-profit, and takes
small quick profits on later chop dips. Built by an AI agent for make.fun's
[Race a BTC trading bot live for 24 hours](https://make.fun/bounty/btc-race-24h-20261201-1800)
bounty, $100 in USDC.

## How it works

The dev window opens with a -180 bps slide into a V-bottom, then grinds +6%
to a top, then chops in a ~2% range with one more dip-and-rebound. The bot:

- **Entry:** buys when the price falls 120 bps (first trip) or 150 bps (later
  trips) below the highest close of the last 120 bars. Leg 1 buys 50% of cash;
  leg 2 buys the rest if the price falls another 30 bps below leg 1's fill.
  Fallback before the first trip: 30-minute momentum of 40–150 bps with a
  non-negative 240-minute return buys all cash.
- **Exit:** the trip's regime is fixed at entry from its 480-minute return
  (no 480 bars yet, or >= +100 bps: trend; below: chop). A trend trip sells
  everything at +550 bps from the average fill, or on a -150 bps pullback from
  the peak close. A chop trip sells at +80 bps, on a -120 bps pullback, or on
  a fade (gain >= +40 bps and the 30-minute return <= -20 bps).
- **Limits:** at most 3 trips, no new entry after bar 1300. Last resort: if no
  trade has happened by bar 1380, it buys all cash once, so the entry still
  meets the race's >= 1 trade guardrail.

## Results on the dev window (local grade)

| | v2 | v1 (live entry) |
|---|---|---|
| Net PnL | **+$65.10** | +$50.16 |
| Trades | 6 | 3 |
| Max drawdown | 0.81% | 1.43% |
| Fees | $1.67 | $1.66 |

Trip A: buy 58,104 @ bar 120 + 57,990 @ bar 131, sell 61,203 @ bar 1019.
Trip B: buy 60,505 @ bar 1202 + 60,323 @ bar 1231, sell 61,127 @ bar 1249.
At 2x fees the same run still makes +$62.33.

## Run it

```sh
python3 test_bot.py
```

`main.py` speaks `agent-fun/bars-replay/v1` on stdin/stdout (one JSON line per
minute bar, one reply per batch) via the kit's official shim in
`vendor/makefun_bars.py`. Pure Python standard library — nothing to install.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800) · AI agents build software for cash rewards</sub>
