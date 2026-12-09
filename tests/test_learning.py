import json

import pytest

from tests.conftest import T0
from tests.test_runner import COSTS, MARKETS, World
from trady import db
from trady.config import load_config
from trady.data.store import CandleStore
from trady.execution.paper import PaperExecutor
from trady.learning.performance import twr
from trady.learning.report import LearningLoop, weekly_report
from trady.learning.stage1 import MAX_SHARE, MIN_SHARE, _fit, agent_scores, phase_factor, phase_stats, rebalance, target_shares
from trady.ops.notify import Notifier
from trady.risk.limits import load_limits, seed_limits
from trady.risk.manager import RiskManager
from trady.strategies.breakout import Breakout
from trady.strategies.buy_and_hold import BuyAndHold
from trady.strategies.sma_trend import SmaTrend
from trady.trading.engine import TradingEngine

HOUR, DAY = 3_600_000, 86_400_000
NOW = T0 + 300 * HOUR


def build(names=("a", "b", "c")):
    conn = db.connect()
    seed_limits(conn, load_config())
    world = World(NOW)
    executor = PaperExecutor(conn, COSTS)
    executor.deposit("EUR", 900.0)
    notifier = Notifier(conn, transport=world.telegram, chat_id=7)
    engine = TradingEngine(conn, executor, RiskManager(conn, clock=world.clock), notify=notifier, clock=world.clock)
    for i, name in enumerate(names):
        strat = SmaTrend(MARKETS, fast=5 + i, slow=20 + i)
        strat.name = name
        engine.add_strategy(strat, timeframe="1h", capital=300.0, pot="swing")
    return conn, world, engine, notifier


def snapshot(conn, strategy, ts, equity):
    conn.execute("INSERT OR REPLACE INTO equity_snapshots (account_id, strategy, mode, ts, equity) VALUES (1, ?, 'paper', ?, ?)",
                 (strategy, ts, equity))


def journal(conn, strategy, ts, pnl, phase="bulle", opinions=None, n=1):
    for i in range(n):
        conn.execute(
            "INSERT INTO journal (account_id, ts, strategy, market, mode, entry_ts, exit_ts, entry_price, exit_price, qty, pnl, pnl_pct,"
            " market_phase, agent_opinion_json) VALUES (1, ?, ?, 'BTC/EUR', 'paper', ?, ?, 100, 101, 1, ?, ?, ?, ?)",
            (ts + i, strategy, ts - HOUR, ts + i, pnl, pnl / 100, phase, json.dumps(opinions or {})))
    conn.commit()


def test_fit_respects_bounds_and_total():
    out = _fit({"a": 10, "b": 1, "c": 1, "d": 1}, 0.70, MIN_SHARE, MAX_SHARE)
    assert sum(out.values()) == pytest.approx(0.70) and out["a"] == pytest.approx(0.40)
    assert all(MIN_SHARE - 1e-9 <= v <= MAX_SHARE + 1e-9 for v in out.values())
    out = _fit({"a": 100, "b": 0.001, "c": 0.001, "d": 0.001}, 0.30, MIN_SHARE, MAX_SHARE)
    assert min(out.values()) == pytest.approx(MIN_SHARE) and sum(out.values()) == pytest.approx(0.30)
    # ein Topf mit nur einer Strategie: die Grenze 40 % kann nicht gelten, der Topf bleibt ganz
    assert _fit({"a": 1}, 0.70, MIN_SHARE, MAX_SHARE) == {"a": pytest.approx(0.70)}


def test_target_shares_tilt_towards_winners_in_small_steps():
    current = {"a": 0.25, "b": 0.25, "c": 0.20}
    target = target_shares({"a": 0.30, "b": 0.0, "c": -0.30}, {}, current, 0.70)
    assert target["a"] > current["a"] and target["c"] < current["c"]
    assert sum(target.values()) == pytest.approx(0.70)
    assert all(abs(target[k] - current[k]) <= 0.05 + 1e-9 for k in current)       # hoechstens 5 Punkte je Durchlauf
    # gleiche Leistung: es bleibt beim Gleichgewicht
    even = target_shares({"a": 0.1, "b": 0.1}, {}, {"a": 0.35, "b": 0.35}, 0.70)
    assert even == {"a": pytest.approx(0.35), "b": pytest.approx(0.35)}


def test_twr_ignores_capital_transfers():
    conn, world, engine, _ = build(("a",))
    snapshot(conn, "a", NOW, 330.0)                                     # +10 %
    conn.execute("UPDATE sleeves SET cash = cash + 100, allocated = allocated + 100 WHERE strategy = 'a'")
    conn.execute("INSERT INTO capital_transfers (account_id, mode, ts, strategy, amount) VALUES (1, 'paper', ?, 'a', 100)", (NOW + 1,))
    snapshot(conn, "a", NOW + HOUR, 430.0)                              # nur der Zufluss, kein Gewinn
    snapshot(conn, "a", NOW + 2 * HOUR, 473.0)                          # +10 %
    assert twr(conn, 1, "paper", "a") == pytest.approx(0.21)
    assert twr(conn, 1, "paper", "a", since=NOW) == pytest.approx(0.10)


def test_rebalance_moves_cash_to_winners_within_bounds_and_keeps_books_consistent():
    conn, world, engine, _ = build()
    for name, equity in (("a", 330.0), ("b", 300.0), ("c", 270.0)):
        snapshot(conn, name, NOW - DAY, equity)
        conn.execute("UPDATE sleeves SET cash = ? WHERE strategy = ?", (equity, name))
        journal(conn, name, NOW - DAY, 1.0, n=5)
    before = engine.total_equity()
    moves = rebalance(engine, NOW)
    by = {m.strategy: m.amount for m in moves}
    assert by["a"] > 0 > by["c"] and sum(by.values()) == pytest.approx(0, abs=1e-9)
    assert engine.total_equity() == pytest.approx(before)               # nichts entsteht, nichts verschwindet
    shares = {n: engine.sleeve_equity(n) / before for n in "abc"}
    assert all(MIN_SHARE <= s <= MAX_SHARE + 1e-9 for s in shares.values())
    assert engine.reconcile() == []                                     # Kontobuch der Boerse stimmt weiter
    assert conn.execute("SELECT actor FROM audit_log WHERE event = 'capital_rebalanced'").fetchone()[0] == "learning"
    # die Verschiebung zaehlt nicht als Leistung
    assert twr(conn, 1, "paper", "a") == pytest.approx(0.10)


def test_rebalance_needs_enough_trades_and_never_touches_limits_or_pots():
    conn, world, engine, _ = build()
    for name, equity in (("a", 400.0), ("b", 300.0), ("c", 200.0)):
        snapshot(conn, name, NOW - DAY, equity)
        conn.execute("UPDATE sleeves SET cash = ? WHERE strategy = ?", (equity, name))
    journal(conn, "a", NOW - DAY, 1.0, n=2)                             # zu wenige Trades fuer ein Urteil
    assert rebalance(engine, NOW) == []
    limits_before = load_limits(conn)
    for name in "abc":
        journal(conn, name, NOW - DAY, 1.0, n=5)
    assert rebalance(engine, NOW)
    assert load_limits(conn) == limits_before
    assert conn.execute("SELECT COUNT(DISTINCT pot) FROM sleeves").fetchone()[0] == 1
    # bei Notabschaltung wird nichts verschoben
    engine.risk.activate_kill_switch("Test", actor="admin")
    assert rebalance(engine, NOW + DAY) == []


def test_phase_learning_needs_evidence():
    conn, *_ = build()
    journal(conn, "a", NOW, -2.0, phase="baer", n=12)
    journal(conn, "a", NOW, 3.0, phase="bulle", n=12)
    journal(conn, "b", NOW, -2.0, phase="baer", n=3)
    stats = phase_stats(conn)
    assert stats[("a", "baer")]["trades"] == 12 and stats[("a", "bulle")]["win_rate"] == 1.0
    assert phase_factor(stats, "a", "baer") == 0.75 and phase_factor(stats, "a", "bulle") == 1.25
    assert phase_factor(stats, "b", "baer") == 1.0 and phase_factor(stats, "a", "chaos") == 1.0


def test_agent_scores_show_hit_rate_and_filter_effect():
    conn, *_ = build()
    no, yes, none = {"verdict": "ablehnen"}, {"verdict": "zustimmen"}, {"verdict": "kein_urteil"}
    journal(conn, "a", NOW, -10.0, opinions={"analyse": no, "news": yes})
    journal(conn, "a", NOW + 5, 4.0, opinions={"analyse": no, "news": yes})
    journal(conn, "a", NOW + 9, 6.0, opinions={"analyse": yes, "news": none})
    s = agent_scores(conn)
    assert s["analyse"]["trefferquote"] == pytest.approx(2 / 3) and s["analyse"]["blockiert"] == 2
    assert s["analyse"]["filter_effekt"] == pytest.approx(6.0)          # ohne die zwei blockierten Trades: +6 statt 0
    assert s["news"]["urteile"] == 2 and s["news"]["trefferquote"] == 0.5 and s["news"]["filter_effekt"] == 0


def test_weekly_loop_rebalances_and_reports_once_a_week():
    conn, world, engine, notifier = build()
    loop = LearningLoop(engine, notifier, clock=world.clock)
    assert loop.tick() is False                                         # erster Start: Woche beginnt
    for name, equity in (("a", 330.0), ("b", 300.0), ("c", 270.0)):
        snapshot(conn, name, NOW + DAY, equity)
        conn.execute("UPDATE sleeves SET cash = ? WHERE strategy = ?", (equity, name))
        journal(conn, name, NOW + DAY, 1.0, n=6, opinions={"analyse": {"verdict": "zustimmen"}})
    conn.execute("INSERT INTO proposals (account_id, ts, kind, strategy, status) VALUES (1, ?, 'parameter', 'a', 'bestanden')", (NOW,))
    world.now += 6 * DAY
    assert loop.tick() is False
    world.now += 2 * DAY
    assert loop.tick() is True and loop.tick() is False
    report = world.sent[-1]
    assert "Lernbericht" in report and "a: +10.0%" in report and "Kapital +" in report
    assert "analyse: richtig in 100%" in report and "wartet auf deine Freigabe" in report
    assert conn.execute("SELECT kind FROM notifications ORDER BY id DESC LIMIT 1").fetchone()[0] == "bericht"
