"""Replay the rules-only version of the strategy in config.toml over saved Robinhood daily bars.

    python3 scripts/backtest.py bars1.json [bars2.json ...]

Each file is a saved `get_equity_historicals` result (interval day, adjustment_type split). Do not use
adjustment_type all: it subtracts dividends from old prices, which distorts returns (AVGO goes negative).

What it can't tell you: today's watchlist was picked knowing which companies survived, fills are at the
close less 0.05%, dividends are ignored, and Claude's research step is not simulated because the model
already knows how past news turned out.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tradeagent.config import load_config
from tradeagent.rules import load_bars, make_plan, snapshot

SLIPPAGE = 0.0005


def simulate(bars, cfg, start, end):
    s, core = cfg.strategy, cfg.strategy["core_symbol"]
    dates = [b["at"][:10] for b in bars[core]]
    pos_of = {sym: {b["at"][:10]: i for i, b in enumerate(bs)} for sym, bs in bars.items()}
    closes = {sym: [b["close"] for b in bs] for sym, bs in bars.items()}
    highs = {sym: [b["high"] for b in bs] for sym, bs in bars.items()}
    window = int(s["trend_days"])
    # Scale the $100 account's rules by never compounding order sizes: same dollars all the way through.
    cash, held, last_exit, curve, trades = cfg.starting_capital, {}, {}, [], []
    for n, day in enumerate(dates):
        if not start <= day <= end:
            continue
        snaps = {}
        for sym in [core, *s["watchlist"]]:
            i = pos_of.get(sym, {}).get(day)
            if i:
                x = snapshot(closes[sym][max(0, i - window):i], highs[sym][max(0, i - window):i],
                             closes[sym][i], highs[sym][i], s)
                if x:
                    snaps[sym] = x
        since = {sym: n - i for sym, i in last_exit.items()}
        plan = make_plan(snaps, dates[max(0, n - 30):n + 1], held, cash, since, cfg)
        for e in plan["exits"]:
            p = held.pop(e["symbol"])
            got = p["shares"] * e["price"] * (1 - SLIPPAGE)
            cash += got
            last_exit[e["symbol"]] = n
            trades.append((day, got / p["cost"] - 1))
        buys = [(core, d) for d in plan["core_buys"]]
        buys += [(c["symbol"], plan["entry_dollars"]) for c in plan["shortlist"][:plan["entries_allowed"]]]
        for sym, d in buys:
            p = held.setdefault(sym, {"shares": 0.0, "cost": 0.0, "opened": day})
            p["shares"] += d * (1 - SLIPPAGE) / snaps[sym].price
            p["cost"] += d
            cash -= d
        value = cash + sum(p["shares"] * closes[sym][pos_of[sym][day]] for sym, p in held.items())
        curve.append((day, value, closes[core][n]))
    return curve, trades


def drawdown(xs):
    peak, worst = xs[0], 0.0
    for x in xs:
        peak = max(peak, x)
        worst = max(worst, 1 - x / peak)
    return worst * 100


def main(paths):
    cfg, bars = load_config(), {}
    for p in paths:
        bars.update(load_bars(p))
    g, core = cfg.graduation, cfg.strategy["core_symbol"]
    years = sorted({b["at"][:4] for b in bars[core]})[1:]  # the first year only warms up the averages
    print("Every row restarts with a fresh account.\nyear   strategy      SPY   max drop  SPY drop  closed  avg trade")
    for y in years:
        curve, trades = simulate(bars, cfg, f"{y}-01-01", f"{y}-12-31")
        eq, spy = [c[1] for c in curve], [c[2] for c in curve]
        avg = sum(t[1] for t in trades) / len(trades) * 100 if trades else 0
        print(f"{y}  {(eq[-1] / cfg.starting_capital - 1) * 100:+8.1f}% {(spy[-1] / spy[0] - 1) * 100:+8.1f}%"
              f" {drawdown([cfg.starting_capital] + eq):8.1f}% {drawdown(spy):8.1f}% {len(trades):7d} {avg:+9.2f}%")
    # How often would a fresh test of the minimum length clear the graduation bar?
    days, passed, beat, total = [b["at"][:10] for b in bars[core]], 0, 0, 0
    span = int(g["min_trading_days"])
    first = next(i for i, d in enumerate(days) if d[:4] == years[0])
    for i in range(first, len(days) - span, 10):
        curve, trades = simulate(bars, cfg, days[i], days[i + span - 1])
        eq, spy = [c[1] for c in curve], [c[2] for c in curve]
        ret, spy_ret = (eq[-1] / cfg.starting_capital - 1) * 100, (spy[-1] / spy[0] - 1) * 100
        total += 1
        beat += ret > spy_ret
        passed += (ret > spy_ret and ret >= g["min_total_return_pct"] and len(trades) >= g["min_closed_trades"]
                   and drawdown([cfg.starting_capital] + eq) <= g["max_drawdown_pct"])
    print(f"\n{span}-day tests started every 10 sessions: {total}. Beat SPY: {beat / total:.0%}. "
          f"Cleared the whole graduation bar: {passed / total:.0%}.")


if __name__ == "__main__":
    main(sys.argv[1:])
