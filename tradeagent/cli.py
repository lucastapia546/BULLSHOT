"""Command line the agent (and Lucas) use to run the paper account.

    python -m tradeagent.cli start-test        # archives the old ledger when STRATEGY moves to a new id
    python -m tradeagent.cli scan --daily daily.json --intraday intraday.json
    python -m tradeagent.cli decide --symbol AAPL --verdict buy --confidence 58 --cause "..." --reason "..."
    python -m tradeagent.cli status
    python -m tradeagent.cli mark --prices '{"AAPL": 231.2, "MSFT": 410.5}' --benchmark 598.1
    python -m tradeagent.cli order --symbol AAPL --side buy --dollars 20 --price 231.2 \
        --strategy v2-pullback --reason "Down 4% on a sector move, no company news"
    python -m tradeagent.cli note --kind takeaway --text "..."
    python -m tradeagent.cli report
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys

from . import db, rules
from .config import load_config
from .guardrails import OrderRequest, Verdict, check_order


def cmd_status(args, cfg, conn):
    state = db.account_state(conn, cfg)
    pos = db.positions(conn)
    out = {
        "mode": cfg.mode,
        "cash": state.cash,
        "equity": state.equity,
        "day_start_equity": state.day_start_equity,
        "orders_today": state.orders_today,
        "orders_left_today": max(0, cfg.max_orders_per_day - state.orders_today),
        "positions": {s: {"shares": round(p["shares"], 6), "cost": round(p["cost"], 2),
                          "opened": p["opened"], "value": round(state.position_value[s], 2)} for s, p in pos.items()},
        "limits": {"max_order_dollars": cfg.max_order_dollars, "max_open_positions": cfg.max_open_positions,
                   "daily_loss_stop_pct": cfg.daily_loss_stop_pct, "min_cash_reserve": cfg.min_cash_reserve,
                   "reentry_cooldown_days": cfg.reentry_cooldown_days},
        "cooling_down": {s: f"sold {n} trading day(s) ago, can buy again in {cfg.reentry_cooldown_days - n + 1} trading day(s)"
                         for s, n in state.days_since_exit.items() if n <= cfg.reentry_cooldown_days},
    }
    if db.get_meta(conn, "test_id"):
        from .report import metrics
        m = metrics(conn, cfg)
        out["test"] = {"id": db.get_meta(conn, "test_id"), "started": db.get_meta(conn, "started"),
                       "return_pct": m["total_return_pct"], "spy_return_pct": m["benchmark_return_pct"],
                       "rules_only_return_pct": metrics(db.connect(rules_db_path()), cfg)["total_return_pct"],
                       "graduation": {name: f"{now} of {target}{' (met)' if ok else ''}"
                                      for name, now, target, ok in m["graduation"]}}
    print(json.dumps(out, indent=2))


def cmd_mark(args, cfg, conn):
    prices = {k.upper(): float(v) for k, v in json.loads(args.prices).items()}
    state = db.record_mark(conn, cfg, prices, args.benchmark, args.day)
    print(json.dumps({"day": args.day or db.today(), "equity": state.equity, "cash": state.cash}))


def cmd_order(args, cfg, conn):
    if cfg.mode != "paper":
        print(f"mode is '{cfg.mode}'. v1 only supports paper trading; no order was recorded.", file=sys.stderr)
        return 1
    order = OrderRequest(symbol=args.symbol, side=args.side, dollars=args.dollars,
                         price=args.price, asset_type=args.asset_type)
    state = db.account_state(conn, cfg, {args.symbol.upper(): args.price})
    if args.side == "sell" and args.all:
        order = OrderRequest(order.symbol, "sell", round(state.position_value.get(order.symbol.upper(), 0.0), 2),
                             order.price, order.asset_type)
    verdict = check_order(order, state, cfg)
    if db.get_meta(conn, "test_id"):  # v2 and later: orders must also come from today's plan
        off_plan = _off_plan(conn, cfg, order)
        verdict = Verdict(allowed=bool(verdict) and not off_plan, reasons=verdict.reasons + tuple(off_plan))
    if not verdict:
        db.record_rejection(conn, symbol=order.symbol, side=order.side, dollars=order.dollars, price=order.price,
                            strategy=args.strategy, reason=args.reason, blocked_by=verdict.reasons)
        print(json.dumps({"filled": False, "blocked_by": list(verdict.reasons)}, indent=2))
        return 2
    shares = None
    if args.side == "sell" and args.all:
        shares = db.positions(conn)[order.symbol.upper()]["shares"]
    trade_id = db.record_trade(conn, mode="paper", symbol=order.symbol, side=order.side, dollars=order.dollars,
                               price=order.price, strategy=args.strategy, reason=args.reason, shares=shares)
    print(json.dumps({"filled": True, "paper_trade_id": trade_id, "symbol": order.symbol.upper(),
                      "side": order.side, "dollars": order.dollars, "price": order.price}, indent=2))
    return 0


def _off_plan(conn, cfg, order) -> list[str]:
    symbol, today = order.symbol.upper(), db.today()
    plan = db.plan_today(conn)
    bought = [r["symbol"] for r in conn.execute(
        "SELECT symbol FROM trades WHERE day=? AND side='buy' ORDER BY id", (today,))]
    decided = conn.execute("SELECT 1 FROM decisions WHERE day=? AND symbol=? AND verdict='buy'",
                           (today, symbol)).fetchone() is not None
    reasons = rules.check_against_plan(symbol, order.side, order.dollars, plan, cfg.strategy["core_symbol"],
                                       bought, decided)
    planned = plan and plan["prices"].get(symbol)
    if planned and abs(order.price - planned) > 0.005:
        reasons.append(f"price must be the scanned ${planned:.2f}, got ${order.price:.2f}")
    return reasons


def rules_db_path():
    """Ledger of the comparison account that follows the rules with no judgment from Claude."""
    return db.DB_PATH.with_name("rules.db")


def cmd_start_test(args, cfg, conn):
    """Give a new strategy id its own clean ledgers. Safe to run every day."""
    test_id = cfg.strategy["id"]
    current = db.get_meta(conn, "test_id")
    if current == test_id:
        print(f"test {test_id} already running since {db.get_meta(conn, 'started')}")
        return 0
    has_history = conn.execute("SELECT (SELECT COUNT(*) FROM marks) + (SELECT COUNT(*) FROM trades)").fetchone()[0]
    archive = db.DB_PATH.with_name("archive")
    conn.close()
    if has_history:
        for path, suffix in ((db.DB_PATH, ""), (rules_db_path(), "-rules")):
            if path.exists():
                archive.mkdir(parents=True, exist_ok=True)
                dest = archive / f"{current or 'v1'}{suffix}.db"
                if dest.exists():
                    print(f"{dest} already exists; not overwriting it", file=sys.stderr)
                    return 1
                shutil.move(path, dest)
    for path in (db.DB_PATH, rules_db_path()):
        book = db.connect(path)
        db.set_meta(book, "test_id", test_id)
        db.set_meta(book, "started", db.today())
    print(f"started test {test_id} with fresh ${cfg.starting_capital:.0f} paper accounts"
          + (f"; old ledger kept in {archive}" if has_history else ""))
    return 0


def _plan_for(book, cfg, snaps, sessions, tradable):
    state = db.account_state(book, cfg)
    if not tradable:
        return {"exits": [], "core_buys": [], "entries_allowed": 0, "entry_dollars": 0.0, "qualified": 0, "shortlist": []}
    return rules.make_plan(snaps, sessions, db.positions(book), state.cash, state.days_since_exit, cfg)


def _run_rules_book(book, cfg, plan, prices):
    """The comparison account: same exits and sizes, but always buys the deepest pullback."""
    done, core = [], cfg.strategy["core_symbol"]

    def fill(symbol, side, dollars, reason, shares=None):
        order = OrderRequest(symbol, side, dollars, prices[symbol])
        if check_order(order, db.account_state(book, cfg), cfg):
            db.record_trade(book, mode="paper", symbol=symbol, side=side, dollars=dollars, price=prices[symbol],
                            strategy=f"{cfg.strategy['id']}-rules", reason=reason, shares=shares)
            done.append(f"{side} {symbol} ${dollars:.2f}")

    for e in plan["exits"]:
        held = db.positions(book)[e["symbol"]]["shares"]
        fill(e["symbol"], "sell", round(held * prices[e["symbol"]], 2), e["why"], shares=held)
    for d in plan["core_buys"]:
        fill(core, "buy", d, "core holding")
    for c in plan["shortlist"][:plan["entries_allowed"]]:
        fill(c["symbol"], "buy", plan["entry_dollars"], f"deepest pullback: {c['pullback_pct']}% off its 10-day high")
    return done


def cmd_scan(args, cfg, conn):
    """Mark both accounts, trade the rules-only one, and print what Claude's account may do today."""
    if cfg.mode != "paper" or db.get_meta(conn, "test_id") != cfg.strategy["id"]:
        print("run `start-test` first (paper mode only)", file=sys.stderr)
        return 1
    today, core = db.today(), cfg.strategy["core_symbol"]
    daily, intraday = rules.load_bars(args.daily), rules.load_bars(args.intraday)
    snaps, sessions, skipped = rules.snapshots(daily, intraday, today, cfg.strategy)
    if core not in snaps:
        print(f"no usable {core} prices for {today}: market holiday or a bad download. Nothing recorded.", file=sys.stderr)
        return 1
    if db.plan_today(conn):
        print("already scanned today; showing the saved plan (prices are not refreshed)")
        print(json.dumps({k: v for k, v in db.plan_today(conn).items() if k != "prices"}, indent=2))
        return 0
    book = db.connect(rules_db_path())
    prices = {sym: x.price for sym, x in snaps.items()}
    tradable = rules.market_open(intraday, core)
    for b in (conn, book):
        db.record_mark(b, cfg, prices, prices[core])
    rules_plan = _plan_for(book, cfg, snaps, sessions, tradable)
    rules_done = _run_rules_book(book, cfg, rules_plan, prices)
    plan = {**_plan_for(conn, cfg, snaps, sessions, tradable), "market_open": tradable, "skipped": skipped,
            "core_price": prices[core], "rules_account_did": rules_done, "prices": prices}
    db.save_plan(conn, plan)
    print(json.dumps({k: v for k, v in plan.items() if k != "prices"}, indent=2))
    return 0


def cmd_decide(args, cfg, conn):
    plan, symbol = db.plan_today(conn), args.symbol.upper()
    if not plan or symbol not in {c["symbol"] for c in plan["shortlist"]}:
        print(f"{symbol} is not on today's shortlist", file=sys.stderr)
        return 2
    if not 0 <= args.confidence <= 100:
        print("confidence is a percentage from 0 to 100", file=sys.stderr)
        return 2
    db.record_decision(conn, symbol=symbol, verdict=args.verdict, confidence=args.confidence,
                       price=plan["prices"][symbol], cause=args.cause, reason=args.reason)
    print("saved")
    return 0


def cmd_note(args, cfg, conn):
    db.add_note(conn, args.kind, args.text, args.day)
    print("saved")


def cmd_report(args, cfg, conn):
    from .report import write_report
    path = write_report(conn, cfg, args.out)
    print(f"wrote {path}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tradeagent")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("start-test", help="start the strategy id in config.toml on clean ledgers (no-op if running)")
    sc = sub.add_parser("scan", help="apply the strategy rules to saved Robinhood price files")
    sc.add_argument("--daily", required=True, help="saved get_equity_historicals result, interval day")
    sc.add_argument("--intraday", required=True, help="saved get_equity_historicals result for today, interval 5minute")
    d = sub.add_parser("decide", help="log Claude's call on one shortlisted stock")
    d.add_argument("--symbol", required=True)
    d.add_argument("--verdict", required=True, choices=["buy", "skip"])
    d.add_argument("--confidence", required=True, type=float, help="%% chance it beats SPY over the next 10 sessions")
    d.add_argument("--cause", required=True, help="why it fell, with the source")
    d.add_argument("--reason", required=True, help="why buy or skip, and what would prove it wrong")
    m = sub.add_parser("mark", help="record end-of-day prices for holdings and the SPY benchmark")
    m.add_argument("--prices", required=True, help='JSON like {"AAPL": 231.2}')
    m.add_argument("--benchmark", type=float, help="SPY price")
    m.add_argument("--day")
    o = sub.add_parser("order", help="paper-trade an order after guardrail checks")
    o.add_argument("--symbol", required=True)
    o.add_argument("--side", required=True, choices=["buy", "sell"])
    o.add_argument("--dollars", type=float, default=0.0)
    o.add_argument("--all", action="store_true", help="sell the whole position")
    o.add_argument("--price", type=float, required=True)
    o.add_argument("--asset-type", default="stock")
    o.add_argument("--strategy", required=True)
    o.add_argument("--reason", required=True)
    n = sub.add_parser("note")
    n.add_argument("--kind", default="takeaway", choices=["takeaway", "plan", "lesson"])
    n.add_argument("--text", required=True)
    n.add_argument("--day")
    r = sub.add_parser("report")
    r.add_argument("--out")
    args = p.parse_args(argv)

    cfg = load_config()
    conn = db.connect(db.DB_PATH)
    handler = {"status": cmd_status, "start-test": cmd_start_test, "scan": cmd_scan,
               "decide": cmd_decide, "mark": cmd_mark, "order": cmd_order,
               "note": cmd_note, "report": cmd_report}[args.cmd]
    return handler(args, cfg, conn) or 0


if __name__ == "__main__":
    sys.exit(main())
