"""Strategy v2 rules, worked out in code so no trading number depends on mental arithmetic.

Pure functions: the daily run (cli.py) and the backtest (scripts/backtest.py) share them, so what
was backtested is what trades. Settings come from [strategy] in config.toml.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

STALE_AFTER_MINUTES = 30
MIN_ORDER_DOLLARS = 5.0


@dataclass(frozen=True)
class Snapshot:
    price: float
    change_pct: float      # today vs the previous close
    trend_avg: float       # moving average including today's price
    pullback_pct: float    # how far below the recent high, as a positive number


def load_bars(path) -> dict[str, list[dict]]:
    """Read a saved `get_equity_historicals` result: {symbol: [{at, high, close}, ...]} oldest first."""
    text = Path(path).read_text()
    results = json.JSONDecoder().raw_decode(text[text.index("{"):])[0]["data"]["results"]
    out: dict[str, list[dict]] = {}
    for r in results:
        bars = [{"at": b["begins_at"], "high": float(b["high_price"]), "close": float(b["close_price"])}
                for b in r["bars"] if not b.get("interpolated")]
        out[r["symbol"]] = sorted(bars, key=lambda b: b["at"])
    return out


def snapshot(closes: list[float], highs: list[float], price: float, high_today: float, s: dict) -> Snapshot | None:
    """Indicators for one symbol. `closes`/`highs` are completed sessions, oldest first, without today."""
    n, k = int(s["trend_days"]), int(s["pullback_high_days"])
    if len(closes) < n - 1 or price <= 0 or min(closes[-(n - 1):]) <= 0:
        return None
    recent_high = max(highs[-(k - 1):] + [high_today, price])
    return Snapshot(price=price, change_pct=(price / closes[-1] - 1) * 100,
                    trend_avg=(sum(closes[-(n - 1):]) + price) / n,
                    pullback_pct=(1 - price / recent_high) * 100)


def snapshots(daily: dict, intraday: dict, today: str, s: dict) -> tuple[dict[str, Snapshot], list[str], list[str]]:
    """Returns (snapshots, session dates including today, symbols skipped for missing or bad data)."""
    core = s["core_symbol"]
    sessions = [b["at"][:10] for b in daily.get(core, []) if b["at"][:10] < today] + [today]
    snaps, skipped = {}, []
    for sym in [core, *s["watchlist"]]:
        past = [b for b in daily.get(sym, []) if b["at"][:10] < today]
        now = [b for b in intraday.get(sym, []) if b["at"][:10] == today]
        # A symbol whose last daily bar is older than SPY's would give a wrong "today's move".
        fresh = past and now and len(sessions) > 1 and past[-1]["at"][:10] == sessions[-2]
        snap = snapshot([b["close"] for b in past], [b["high"] for b in past], now[-1]["close"],
                        max(b["high"] for b in now), s) if fresh else None
        if snap:
            snaps[sym] = snap
        else:
            skipped.append(sym)
    return snaps, sessions, skipped


def market_open(intraday: dict, core: str, now: datetime | None = None) -> bool:
    """False when the newest SPY bar is old: holiday, early close, or a stale download."""
    bars = intraday.get(core, [])
    if not bars:
        return False
    last = datetime.fromisoformat(bars[-1]["at"].replace("Z", "+00:00"))
    return ((now or datetime.now(timezone.utc)) - last).total_seconds() <= STALE_AFTER_MINUTES * 60


def make_plan(snaps: dict[str, Snapshot], sessions: list[str], positions: dict[str, dict], cash: float,
              days_since_exit: dict[str, int], cfg) -> dict:
    """What the rules allow today: forced exits, core purchases, and the ranked shortlist of entries."""
    s, core = cfg.strategy, cfg.strategy["core_symbol"]
    exits = []
    for sym, p in positions.items():
        if sym == core or sym not in snaps:
            continue
        gain = round((snaps[sym].price * p["shares"] / p["cost"] - 1) * 100, 6)  # so exactly +8% counts
        held = sum(d > p["opened"] for d in sessions)
        why = (f"take profit: {gain:+.1f}% vs +{s['take_profit_pct']:g}% target" if gain >= s["take_profit_pct"] else
               f"stop loss: {gain:+.1f}% vs -{s['stop_loss_pct']:g}% stop" if gain <= -s["stop_loss_pct"] else
               f"time limit: held {held} of {s['max_hold_days']} sessions, {gain:+.1f}%" if held >= s["max_hold_days"]
               else None)
        if why:
            exits.append({"symbol": sym, "price": snaps[sym].price, "why": why})
    exits = exits[:cfg.max_orders_per_day]

    orders_left = cfg.max_orders_per_day - len(exits)
    leaving = {e["symbol"] for e in exits}
    free = cash - cfg.min_cash_reserve + sum(positions[x]["shares"] * snaps[x].price for x in leaving)
    core_buys, missing = [], s["core_dollars"] - positions.get(core, {}).get("cost", 0.0)
    while core in snaps and orders_left and missing >= MIN_ORDER_DOLLARS and free >= MIN_ORDER_DOLLARS:
        d = math.floor(min(missing, cfg.max_order_dollars, free) * 100) / 100
        core_buys.append(d)
        missing, free, orders_left = missing - d, free - d, orders_left - 1

    ranked = sorted((sym for sym, x in snaps.items()
                     if sym != core and sym not in positions
                     and sym not in cfg.blocked_symbols and x.price >= cfg.min_price
                     and x.price > x.trend_avg and x.pullback_pct >= s["pullback_pct"]
                     and x.change_pct > -s["max_drop_today_pct"]
                     and days_since_exit.get(sym, 10**6) > cfg.reentry_cooldown_days),
                    key=lambda sym: -snaps[sym].pullback_pct)
    slots = cfg.max_open_positions - len({core} | set(positions) - leaving)
    size = math.floor(min(s["active_dollars"], free) * 100) / 100
    entries_allowed = max(0, min(int(s["max_new_entries_per_day"]), slots, orders_left)) if size >= MIN_ORDER_DOLLARS else 0
    return {
        "exits": exits, "core_buys": core_buys, "entries_allowed": entries_allowed,
        "entry_dollars": size if entries_allowed else 0.0, "qualified": len(ranked),
        "shortlist": [{"symbol": sym, "price": snaps[sym].price, "pullback_pct": round(snaps[sym].pullback_pct, 1),
                       "today_pct": round(snaps[sym].change_pct, 1),
                       "above_trend_pct": round((snaps[sym].price / snaps[sym].trend_avg - 1) * 100, 1)}
                      for sym in ranked[:int(s["shortlist_size"])]] if entries_allowed else [],
    }


def check_against_plan(symbol: str, side: str, dollars: float, plan: dict | None, core: str,
                       bought_today: list[str], decided_buy: bool) -> list[str]:
    """Reasons an order falls outside today's plan. Empty list means it fits."""
    if plan is None:
        return ["run `scan` first; v2 orders must come from today's plan"]
    if side == "sell":
        return [] if any(e["symbol"] == symbol for e in plan["exits"]) else [f"no exit rule has triggered for {symbol}"]
    if symbol == core:
        left = list(plan["core_buys"])
        done = bought_today.count(core)
        return [] if done < len(left) and dollars <= left[done] + 0.005 else [f"today's plan has no such {core} purchase left"]
    out = []
    if symbol not in {c["symbol"] for c in plan["shortlist"]}:
        out.append(f"{symbol} is not on today's shortlist")
    if dollars > plan["entry_dollars"] + 0.005:
        out.append(f"${dollars:.2f} is over today's ${plan['entry_dollars']:.2f} entry size")
    if len([b for b in bought_today if b != core]) >= plan["entries_allowed"]:
        out.append("no new entries left today")
    if not decided_buy:
        out.append(f"record a `decide --verdict buy` for {symbol} first")
    return out
