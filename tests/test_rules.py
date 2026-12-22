import json
from datetime import date, datetime, timedelta, timezone

import pytest

from tradeagent import cli, db, rules
from tradeagent.config import load_config
from tradeagent.report import decision_scores, write_report
from tradeagent.rules import Snapshot, make_plan, market_open, snapshot


@pytest.fixture
def cfg():
    return load_config()


def snap(price=100.0, change=0.0, trend=90.0, pullback=4.0):
    return Snapshot(price, change, trend, pullback)


def plan(cfg, snaps, positions=None, cash=100.0, since=None, sessions=("2026-12-21", "2026-12-22")):
    return make_plan({"SPY": snap(700), **snaps}, list(sessions), positions or {}, cash, since or {}, cfg)


CORE = {"SPY": {"shares": 45 / 700, "cost": 45.0, "opened": "2026-12-01"}}


def test_snapshot_math(cfg):
    s = cfg.strategy
    x = snapshot([100.0] * 199, [104.0] * 199, 98.0, 99.0, s)
    assert x.trend_avg == pytest.approx((199 * 100 + 98) / 200)
    assert x.pullback_pct == pytest.approx((1 - 98 / 104) * 100)
    assert x.change_pct == pytest.approx(-2.0)
    assert snapshot([100.0] * 150, [100.0] * 150, 98.0, 99.0, s) is None  # not enough history
    # the high from 10 sessions back has aged out: 9 past sessions plus today make 10
    assert snapshot([100.0] * 199, [500.0] + [100.0] * 9, 99.0, 99.0, s).pullback_pct == pytest.approx(1.0)


def test_first_day_buys_core_and_one_entry_within_every_cap(cfg):
    p = plan(cfg, {"AAPL": snap(), "MSFT": snap(pullback=6.0)})
    assert p["core_buys"] == [25.0, 20.0]
    assert p["entries_allowed"] == 1 and p["entry_dollars"] == 15.0
    assert [c["symbol"] for c in p["shortlist"]] == ["MSFT", "AAPL"]  # deepest first
    assert len(p["core_buys"]) + p["entries_allowed"] <= cfg.max_orders_per_day


@pytest.mark.parametrize("bad", [
    snap(trend=101.0), snap(pullback=2.9), snap(change=-4.0), snap(price=4.0, trend=3.0)])
def test_entry_filters(cfg, bad):
    assert plan(cfg, {"AAPL": bad}, CORE, 55.0)["shortlist"] == []


def test_cooldown_and_held_names_are_not_shortlisted(cfg):
    held = {**CORE, "AAPL": {"shares": 0.15, "cost": 15.0, "opened": "2026-12-21"}}
    p = plan(cfg, {"AAPL": snap(), "MSFT": snap(), "JPM": snap()}, held, 40.0, {"MSFT": 5, "JPM": 6})
    assert [c["symbol"] for c in p["shortlist"]] == ["JPM"]


@pytest.mark.parametrize("price,why", [(108.0, "take profit"), (94.0, "stop loss"), (101.0, None)])
def test_exits(cfg, price, why):
    held = {**CORE, "AAPL": {"shares": 0.15, "cost": 15.0, "opened": "2026-12-21"}}
    exits = plan(cfg, {"AAPL": snap(price)}, held, 40.0)["exits"]
    assert [e["why"].startswith(why) for e in exits] == ([True] if why else [])


def test_time_limit_counts_sessions_and_core_is_never_sold(cfg):
    held = {**CORE, "AAPL": {"shares": 0.15, "cost": 15.0, "opened": "2026-12-01"}}
    days = [f"2026-12-{d:02d}" for d in range(1, 12)]
    assert plan(cfg, {"AAPL": snap()}, held, 40.0, sessions=days[:10])["exits"] == []  # 9 sessions
    out = plan(cfg, {"AAPL": snap()}, held, 40.0, sessions=days)["exits"]
    assert [e["symbol"] for e in out] == ["AAPL"] and "time limit" in out[0]["why"]


def test_full_book_gets_no_shortlist(cfg):
    held = {**CORE, **{s: {"shares": 0.15, "cost": 15.0, "opened": "2026-12-21"} for s in ("AAPL", "MSFT", "JPM")}}
    p = plan(cfg, {s: snap() for s in ("AAPL", "MSFT", "JPM", "HD")}, held, 10.0)
    assert p["shortlist"] == [] and p["entries_allowed"] == 0


def test_market_open():
    now = datetime(2026, 12, 22, 20, 5, tzinfo=timezone.utc)
    assert market_open({"SPY": [{"at": "2026-12-22T19:55:00Z"}]}, "SPY", now)
    assert not market_open({"SPY": [{"at": "2026-12-24T17:55:00Z"}]}, "SPY", datetime(2026, 12, 24, 20, 5, tzinfo=timezone.utc))
    assert not market_open({}, "SPY", now)


# ---- the daily commands, end to end ----

def write_bars(path, series, at):
    path.write_text("saved result\n" + json.dumps({"data": {"results": [
        {"symbol": sym, "bars": [{"begins_at": t, "open_price": str(c), "close_price": str(c), "high_price": str(h)}
                                 for t, (c, h) in zip(at, rows)]} for sym, rows in series.items()]}}))
    return str(path)


@pytest.fixture
def day(tmp_path, monkeypatch):
    """Two names qualify: MSFT 6% off its high, AAPL 5%. KO is flat, so it does not."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "trades.db")
    today = db.today()
    past = [f"{(date.fromisoformat(today) - timedelta(days=i)).isoformat()}T00:00:00Z" for i in range(210, 0, -1)]
    flat = lambda c, h: [(c - 10, c - 10)] * 200 + [(c, h)] * 10
    daily = write_bars(tmp_path / "d.json", {"SPY": flat(700, 700), "MSFT": flat(100, 106), "AAPL": flat(100, 105),
                                             "KO": flat(100, 100)}, past)
    now = datetime.now(timezone.utc).strftime(f"{today}T%H:%M:%SZ")
    intraday = write_bars(tmp_path / "i.json", {s: [(p, p)] for s, p in
                                                (("SPY", 700), ("MSFT", 100), ("AAPL", 100), ("KO", 100))}, [now])
    return ["scan", "--daily", daily, "--intraday", intraday]


def order(symbol, side="buy", dollars=15, price=100, **kw):
    size = ["--all"] if side == "sell" else ["--dollars", str(dollars)]
    return cli.main(["order", "--symbol", symbol, "--side", side, *size, "--price", str(price),
                     "--strategy", "v2-pullback", "--reason", "t"])


def decide(symbol, verdict="buy"):
    return cli.main(["decide", "--symbol", symbol, "--verdict", verdict, "--confidence", "55",
                     "--cause", "sector move", "--reason", "t"])


def test_a_day_of_v2(day, tmp_path, cfg):
    assert cli.main(day) == 1  # no test started
    assert cli.main(["start-test"]) == 0 and cli.main(day) == 0
    p = db.plan_today(db.connect(db.DB_PATH))
    assert [c["symbol"] for c in p["shortlist"]] == ["MSFT", "AAPL"]
    assert "KO" not in p["skipped"] and "HD" in p["skipped"]
    # the comparison account mechanically bought the deepest pullback
    assert set(db.positions(db.connect(tmp_path / "rules.db"))) == {"SPY", "MSFT"}

    assert order("AAPL") == 2                       # no decision logged yet
    assert decide("KO") == 2                        # not shortlisted
    assert decide("MSFT", "skip") == 0 and decide("AAPL") == 0
    assert order("MSFT") == 2                       # decided to skip
    assert order("AAPL", price=99) == 2             # not the scanned price
    assert order("AAPL", dollars=20) == 2           # over the entry size
    assert order("SPY", dollars=25, price=700) == 0
    assert order("SPY", dollars=25, price=700) == 2  # second core buy is $20
    assert order("SPY", dollars=20, price=700) == 0
    assert order("AAPL") == 0
    assert order("AAPL", side="sell") == 2          # no exit rule triggered
    assert cli.main(day) == 0                       # re-running changes nothing
    book = db.connect(tmp_path / "rules.db")
    assert book.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 3
    html = write_report(db.connect(db.DB_PATH), cfg, str(tmp_path / "r.html")).read_text()
    assert "Rules only, no judgment" in html and "sector move" in html


def test_start_test_archives_v1_once(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "trades.db")
    cli.main(["mark", "--prices", '{"AAPL": 200}', "--benchmark", "500", "--day", "2026-01-01"])
    assert cli.main(["start-test"]) == 0
    assert db.connect(tmp_path / "archive" / "v1.db").execute("SELECT COUNT(*) FROM marks").fetchone()[0] == 1
    assert db.connect(db.DB_PATH).execute("SELECT COUNT(*) FROM marks").fetchone()[0] == 0
    cli.main(["mark", "--prices", '{"AAPL": 200}', "--benchmark", "500"])
    assert cli.main(["start-test"]) == 0  # already running: keeps the ledger
    assert db.connect(db.DB_PATH).execute("SELECT COUNT(*) FROM marks").fetchone()[0] == 1


def test_decision_scores(tmp_path, cfg):
    conn = db.connect(tmp_path / "t.db")
    for i in range(11):
        db.record_mark(conn, cfg, {"SPY": 100 + i, "AAPL": 100 + 2 * i, "KO": 100}, 100 + i, f"2026-01-{i + 1:02d}")
    for sym, verdict, conf in (("AAPL", "buy", 80), ("KO", "skip", 40)):
        conn.execute("INSERT INTO decisions VALUES ('2026-01-01',?,?,?,100,'','')", (sym, verdict, conf))
    s = decision_scores(conn, "SPY")
    assert s["scored"] == 2 and s["buys_vs_spy_pct"] == 10.0 and s["skips_vs_spy_pct"] == -10.0
    assert s["brier"] == pytest.approx((0.04 + 0.16) / 2)
