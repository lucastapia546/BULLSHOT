# Strategy v2: "core + researched pullback" (moderate risk, daily)

A hypothesis to test on paper, not a proven edge. The numbers live in config.toml under `[strategy]`,
and `tradeagent/rules.py` applies them, so nobody does trading arithmetic by hand.

## The plan
**Core.** Hold $45 of SPY for the whole test. It is never sold.

**Pullback trades.** Up to three at a time, $15 each, at most one new one per day. A stock or ETF on the
watchlist qualifies when ALL hold:
1. Price is above its 200-day average (long-term uptrend).
2. Price is at least 3% below its 10-day high.
3. It is not down 4% or more today.
4. We don't hold it and haven't sold it in the last 5 trading days.

The five deepest pullbacks form the day's shortlist.

**Exits (whole position, automatic).** Up 8%, down 6%, or held 10 sessions. Prices are checked once a day,
so a stop can fill worse than -6%.

The remaining $10 stays in cash.

## Claude's job
The rules can see that a price fell. They can't see why. For each shortlisted name Claude reads recent news,
earnings and filings, then logs a decision:
- **Buy** only when the drop looks temporary: a sector or market move, profit-taking, or news that doesn't
  change what the business earns.
- **Skip** when the company itself got worse (guidance cut, failed product, investigation, lost customer), when
  earnings land inside the next 10 sessions, when it would pile onto a bet we already hold, or when the cause
  can't be found.

Pick the best buy, or none. No trade is a fine outcome. Claude can't trade off the shortlist, change sizes,
or override an exit; the `order` command blocks all three.

## How we'll know if it works
- **Against SPY:** the graduation bar in config.toml. The test now runs at least 60 trading days, up from 20.
- **Against itself:** a second paper account follows the same rules but always buys the deepest pullback with no
  judgment. If Claude's account doesn't beat it, the research step isn't earning its place.
- **Call by call:** every buy and skip carries a confidence, scored against SPY 10 sessions later.

## Why v1 was replaced
v1 bought 3% pullbacks above the 50-day average from a 10-name list. In 18 sessions it closed 3 trades of the 15
needed and sat mostly in cash while SPY rose 2.0% (account +0.52%).

What Robinhood daily prices from 2019 to Dec 21, 2026 showed:
- **The 200-day filter beat the 50-day filter** on average in both halves of the data, across 324 rule variations
  on three watchlists. This is the most consistent finding.
- **Idle cash was a big drag.** The core holding fixes that.
- **No rule set reliably beat SPY.** Only 7% of variations on this watchlist did so in both halves.

v2 rules only, replayed by `scripts/backtest.py`, each year starting fresh:

| Year | v2 rules | SPY | v2 max drop | SPY max drop |
|---|---|---|---|---|
| 2019 | +26.6% | +28.7% | 8.3% | 6.6% |
| 2020 | +34.5% | +15.1% | 31.5% | 34.1% |
| 2021 | +21.1% | +28.8% | 9.7% | 5.4% |
| 2022 | -19.8% | -19.9% | 23.9% | 25.4% |
| 2023 | +31.4% | +24.8% | 6.8% | 10.3% |
| 2024 | +16.8% | +24.0% | 10.3% | 8.4% |
| 2025 | +18.6% | +16.6% | 19.3% | 19.0% |
| 2026 | -10.2% | +7.1% | 21.3% | 11.6% |

Over 60-day stretches the rules beat SPY 52% of the time, about a coin flip, and cleared the whole graduation
bar 35% of the time. **So one pass is weak evidence.** Treat it as a reason to look closer, not as proof.

These numbers flatter v2: today's watchlist was chosen knowing which companies did well. Dividends are ignored
for both sides. Claude's research step can't be backtested, because the model already knows how past news turned
out. Only the live paper test can judge it.
