# Strategy v1: "pullback" (moderate risk, daily)

A starting hypothesis to test on paper, not a proven edge. Expect to revise it.

## Watchlist
Liquid large caps and broad ETFs, so fills and quotes are realistic:
SPY, QQQ, AAPL, MSFT, NVDA, AMZN, GOOGL, META, JPM, XLE

## Entry (buy)
Buy up to $20 of a watchlist name when ALL hold:
1. Price is above its 50-day average (uptrend).
2. Price has pulled back at least 3% from its 10-day high.
3. Today's move is not worse than -4% (avoid catching a crash on news).
4. We don't already hold it and the guardrails allow a new position.
5. We haven't sold it in the last 5 trading days (re-entry cooldown, enforced by the order command).
Pick at most one new entry per day, the one with the deepest pullback that still meets rule 1.

## Exit (sell the whole position)
- Take profit: up 4% or more from our average cost.
- Stop loss: down 3% or more from our average cost.
- Time stop: held 7 trading days without hitting either.

## Re-entry cooldown (added 2026-12-10, between sessions)
After any exit, the stock can't be bought back for 5 trading days (sold Wednesday → eligible again the
following Thursday). Reason: on Dec 9 AMZN was sold on its time stop and still met every entry rule,
so without a cooldown the agent could buy it straight back and the time stop would mean nothing.
Five days is about one trading week, the horizon over which short-term price reversals (the bounce
this pullback strategy buys) tend to play out, so the setup that failed to pay gets a fresh week before
we retry. A longer wait would cut an already slow trade count (1 closed trade in the first 10 sessions).
`reentry_cooldown_days` in config.toml; counts weekdays and ignores exchange holidays.

## What we're measuring
Win rate, average win vs average loss, and return vs SPY buy-and-hold over the same days.
Graduation bar is in config.toml under `[graduation]`.
