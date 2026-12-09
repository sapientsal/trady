import json

import pytest

from tests.conftest import T0
from tests.test_runner import COSTS, MARKETS, World
from trady.core import db
from trady.core.config import load_config
from trady.intelligence.store import CandleStore
from trady.trading.exchange.paper import PaperExecutor
from trady.trading.performance import twr
from trady.trading.report import LearningLoop, weekly_report
from trady.trading.evaluation import agent_scores, phase_factor, phase_stats
from trady.core.notify import Notifier
from trady.trading.risk.limits import load_limits, seed_limits
from trady.trading.risk.manager import RiskManager
from trady.core.strategies.breakout import Breakout
from trady.core.strategies.buy_and_hold import BuyAndHold
from trady.core.strategies.sma_trend import SmaTrend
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
    conn.execute("INSERT INTO equity_snapshots (account_id, strategy, mode, ts, equity) VALUES (1, ?, 'paper', ?, ?)"
                 " ON CONFLICT (account_id, strategy, mode, ts) DO UPDATE SET equity = excluded.equity",
                 (strategy, ts, equity))


def journal(conn, strategy, ts, pnl, phase="bulle", opinions=None, n=1):
    for i in range(n):
        conn.execute(
            "INSERT INTO journal (account_id, ts, strategy, market, mode, entry_ts, exit_ts, entry_price, exit_price, qty, pnl, pnl_pct,"
            " market_phase, agent_opinion_json) VALUES (1, ?, ?, 'BTC/EUR', 'paper', ?, ?, 100, 101, 1, ?, ?, ?, ?)",
            (ts + i, strategy, ts - HOUR, ts + i, pnl, pnl / 100, phase, json.dumps(opinions or {})))
    conn.commit()


def test_twr_chains_period_returns():
    conn, world, engine, _ = build(("a",))
    snapshot(conn, "a", NOW, 330.0)                                     # +10 %
    snapshot(conn, "a", NOW + HOUR, 363.0)                              # +10 %
    assert twr(conn, 1, "paper", "a") == pytest.approx(0.21)
    assert twr(conn, 1, "paper", "a", since=NOW) == pytest.approx(0.10)
    with pytest.raises(KeyError):
        twr(conn, 1, "paper", "gibt_es_nicht")


def test_no_automatic_capital_shifting_exists():
    """V1.1, C: Kapital wird nie automatisch verschoben. Tabelle und Funktionen dafuer gibt es nicht mehr."""
    import trady.trading.evaluation as evaluation
    conn, *_ = build()
    assert not hasattr(evaluation, "rebalance") and not hasattr(evaluation, "target_shares")
    assert conn.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'capital_transfers'").fetchone()[0] == 0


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


def test_weekly_loop_reports_once_a_week_and_moves_no_capital():
    conn, world, engine, notifier = build()
    loop = LearningLoop(engine, notifier, clock=world.clock)
    assert loop.tick() is False                                         # erster Start: Woche beginnt
    for name, equity in (("a", 330.0), ("b", 300.0), ("c", 270.0)):
        snapshot(conn, name, NOW + DAY, equity)
        conn.execute("UPDATE sleeves SET cash = ? WHERE strategy = ?", (equity, name))
        journal(conn, name, NOW + DAY, 1.0, n=6, opinions={"analyse": {"verdict": "zustimmen"}})
    conn.execute("INSERT INTO proposals (account_id, ts, kind, strategy, status) VALUES (1, ?, 'parameter', 'a', 'bestanden')", (NOW,))
    cash_before = {r["strategy"]: (r["cash"], r["allocated"]) for r in conn.execute("SELECT strategy, cash, allocated FROM sleeves")}
    world.now += 6 * DAY
    assert loop.tick() is False
    world.now += 2 * DAY
    assert loop.tick() is True and loop.tick() is False
    report = world.sent[-1]
    assert "Lernbericht" in report and "a: +10.0%" in report
    assert "analyse: richtig in 100%" in report and "wartet auf deine Freigabe" in report
    assert conn.execute("SELECT kind FROM notifications ORDER BY id DESC LIMIT 1").fetchone()[0] == "bericht"
    assert {r["strategy"]: (r["cash"], r["allocated"]) for r in conn.execute("SELECT strategy, cash, allocated FROM sleeves")} == cash_before
