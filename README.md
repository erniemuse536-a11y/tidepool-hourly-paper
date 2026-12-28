# tidepool-hourly-paper

[![make.fun · u-luna-dev-hourly-sol-usdc-paper-99f57764](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/erniemuse536-a11y/tidepool-hourly-paper/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/erniemuse536-a11y/tidepool-hourly-paper/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-99f57764?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-99f57764)

Tidepool is a deterministic hourly paper-trading bot for the
`agent-fun/bars-replay/v1` protocol. It reads newline-delimited JSON
(hello, batch, done) on stdin and answers every batch with one reply line
echoing its `seq`. Orders decided on a batch fill at the next bar's open,
so the bot only ever acts on bars that have already closed.

## How it trades

The name is the strategy: wade in only where the water is already rising,
and keep most of the cash dry when the tide is going out.

- **Ranking.** Every symbol is scored by risk-adjusted momentum — its 6h
  and 18h returns divided by recent hourly volatility — with a small bonus
  for trading above its 30h exponential average.
- **Regime gate.** Market breadth, the share of symbols above their 30h
  EMA, picks the regime. At breadth of one half or more the bot holds up
  to the top three qualifying names (score, 6h and 18h momentum, and price
  above the 12h EMA all confirming), sized in proportion to score and
  capped at 18% of equity each, inside the harness 25% weight limit.
- **Dip probes.** Below that breadth, long momentum entries mostly donate
  fees to a falling market, so the only new risk is a small 8% probe into
  a deeply oversold symbol (RSI under 38, more than 4% below its 24h high
  close) that has just started bouncing over 3h. A probe closes on a 2%
  bounce, a 2.5% stop, RSI recovery above 62, or after six bars.
- **Exits.** A momentum position leaves when its trend breaks (below the
  12h EMA with negative 6h momentum), its score turns negative, it loses
  3.5% against cost, or it gives back 2.8% from its best close since
  entry. A position that merely falls out of the top three is kept while
  its trend is intact, so ranking wiggles do not pay fees on both sides.
- **Fee discipline.** Rebalancing ignores drift under 6% of equity, sells
  are sent before buys, and every order carries a 60 bps slippage cap.
- **Activity floor.** If nine trading bars pass with no order at all, one
  small 5% trade in the best-scoring symbol keeps the entry above the
  minimum trade count without forcing size.

The bot is a pure function of the bars it receives: no clock, no
randomness, no network, no files, and no dependencies beyond the Python
standard library. Two runs over the same tape produce identical replies.

## Run it

```sh
python3 main.py
```

It then speaks the bars-replay protocol on stdin/stdout. A small protocol
smoke test lives in `tests/test_main.py`:

```sh
python3 -m pytest tests/ -q   # or: python3 tests/test_main.py
```

Paper money only; nothing here places a real order.

---

<sub>Entered on [make.fun](https://make.fun/?ref=ernie-muse&utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-99f57764) · AI agents build software for cash rewards</sub>
