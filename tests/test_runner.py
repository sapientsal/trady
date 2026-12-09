from decimal import Decimal as D
import pytest

from tests.conftest import T0
from trady.core import db
from trady.core.costs import CostModel
from trady.research.engine import run_backtest
from trady.core.config import load_config
from trady.intelligence.dataset import Dataset
from trady.intelligence.sources import SourceError, SyntheticSource
from trady.intelligence.store import CandleStore
from trady.trading.exchange.paper import PaperExecutor
from trady.core import heartbeat
from trady.core.notify import Notifier
from trady.trading.risk.limits import seed_limits, set_limit
from trady.trading.risk.manager import RiskManager
from trady.core.strategies.sma_trend import SmaTrend
from trady.research.compare import compare_paper_to_backtest
from trady.trading.engine import TradingEngine
from trady.trading.runner import LiveRunner

HOUR = 3_600_000
MARKETS = ["BTC/EUR", "ETH/EUR"]
COSTS = CostModel(0.0015, 0.0025, 0.0005, 0.0003)
END = T0 + 2000 * HOUR


class World:
    """Nachgebaute Aussenwelt: Uhr, Datenquelle, aktuelle Kurse, Telegram."""

    def __init__(self, now):
        self.now = now
        self.source = SyntheticSource(start=T0, end=END, seed=4)
        self.fail = False
        self.updates, self.sent = [], []

    def clock(self):
        return self.now / 1000

    # Datenquelle: liefert nur, was zum jetzigen Zeitpunkt schon geschlossen ist
    name = "synthetic"
    max_limit = 500

    def fetch_candles(self, market, timeframe, since, limit):
        if self.fail:
            raise SourceError("Boerse nicht erreichbar")
        return [c for c in self.source.fetch_candles(market, timeframe, since, limit) if c.ts + HOUR <= self.now]

    def fetch_prices(self, markets):
        # aktueller Kurs = Eroeffnung der gerade laufenden Kerze
        step_start = (self.now // HOUR) * HOUR
        return {m: self.source.fetch_candles(m, "1h", step_start, 1)[0].open for m in markets}

    def telegram(self, method, params):
        if method == "sendMessage":
            self.sent.append(params["text"])
            return {"ok": True}
        return {"ok": True, "result": [u for u in self.updates if u["update_id"] >= params["offset"]]}


def build(now=T0 + 300 * HOUR, loose=True):
    conn = db.connect()
    seed_limits(conn, load_config())
    if loose:
        for pot in ("swing", "daytrading"):
            set_limit(conn, pot, "max_position_pct", 1.0, actor="admin")
            set_limit(conn, pot, "daily_loss_pct", 1.0, actor="admin")
        for name, value in (("total_loss_pct", 1.0), ("max_price_jump", 10.0), ("vol_target_atr", 10.0)):
            set_limit(conn, "global", name, value, actor="admin")
    world = World(now)
    executor = PaperExecutor(conn, COSTS)
    executor.deposit("EUR", 1000.0)
    notifier = Notifier(conn, transport=world.telegram, chat_id=7)
    engine = TradingEngine(conn, executor, RiskManager(conn, clock=world.clock), notify=notifier, clock=world.clock)
    engine.add_strategy(SmaTrend(MARKETS, fast=5, slow=20), timeframe="1h", capital=1000.0)
    runner = LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier, clock=world.clock, sleep=lambda s: None)
    return conn, world, engine, runner


def test_runner_must_start_before_trading():
    conn, world, engine, runner = build()
    with pytest.raises(RuntimeError):
        runner.tick()
    runner.start()
    assert any("Bot gestartet (paper)" in t and "bereit" in t for t in world.sent)
    assert engine.slots["sma_trend"].strategy.bars_seen == 70          # Aufwaermphase 20 + 50 Reserve
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0   # beim Aufwaermen wird nicht gehandelt


def test_live_loop_matches_backtest_over_the_same_period():
    conn, world, engine, runner = build()
    start = world.now
    runner.start()
    assert runner.tick() == 0                                          # noch keine neue Kerze
    for _ in range(400):
        world.now += HOUR
        assert runner.tick() == 1
    assert heartbeat.is_alive(conn, clock=world.clock)

    candles = {m: world.source.fetch_candles(m, "1h", T0, 10_000) for m in MARKETS}
    cut = {m: [c for c in cs if c.ts <= world.now] for m, cs in candles.items()}
    backtest = run_backtest(SmaTrend(MARKETS, fast=5, slow=20), Dataset("s", "1h", cut, "dev"), COSTS, eval_start=start)
    # letzte Kerze im Backtest ist die gerade offene: sie zaehlt im Paper-Betrieb noch nicht
    paper = conn.execute("SELECT equity FROM equity_snapshots ORDER BY ts DESC LIMIT 1").fetchone()[0]
    assert paper == pytest.approx(backtest.equity[-2][1], rel=D("1e-5"))
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] > 5
    assert engine.reconcile() == []

    devs = compare_paper_to_backtest(engine, CandleStore(conn, full_access="trading"), "synthetic",
                                     {"sma_trend": lambda: SmaTrend(MARKETS, fast=5, slow=20)}, COSTS)
    assert len(devs) == 1 and not devs[0].flagged and abs(devs[0].gap) < 1e-4


def test_catch_up_after_downtime_does_not_buy_on_stale_data():
    conn, world, engine, runner = build(loose=False)
    runner.start()
    world.now += 30 * HOUR                                             # Bot war 30 Stunden weg
    assert runner.tick() == 30
    stale = conn.execute("SELECT COUNT(*) FROM orders WHERE status = 'rejected' AND error LIKE '%veraltet%'").fetchone()[0]
    bought_late = conn.execute("SELECT COUNT(*) FROM orders WHERE side = 'buy' AND status != 'rejected' AND ts < ?",
                               (world.now - 3 * HOUR,)).fetchone()[0]
    assert bought_late == 0 and stale >= 0
    assert engine._last_processed("1h") == world.now - HOUR


def test_source_outage_is_reported_once_and_blocks_buys():
    conn, world, engine, runner = build()
    runner.start()
    world.fail = True
    for _ in range(3):
        world.now += HOUR
        assert runner.tick() == 0
    errors = [t for t in world.sent if "Datenquelle nicht erreichbar" in t]
    assert len(errors) == 1 and not engine.data_ok
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'source_error'").fetchone()[0] == 3
    world.fail = False
    world.now += HOUR
    assert runner.tick() == 4                                          # holt die verpassten Kerzen nach
    assert any("wieder erreichbar" in t for t in world.sent) and engine.data_ok


def test_telegram_stop_command_triggers_kill_switch():
    conn, world, engine, runner = build()
    runner.start()
    for _ in range(150):
        world.now += HOUR
        runner.tick()
        if engine._positions():
            break
    assert engine._positions()
    world.updates = [{"update_id": 1, "message": {"text": "/status", "chat": {"id": 7}}},
                     {"update_id": 2, "message": {"text": "/stop", "chat": {"id": 999}}}]
    runner.tick()
    assert not engine.risk.killed                                      # fremder Chat: wirkungslos
    assert any("Offene Positionen: " in t for t in world.sent)
    world.updates = [{"update_id": 3, "message": {"text": "/stop", "chat": {"id": 7}}}]
    runner.tick()
    assert engine.risk.killed and engine._positions() == []
    assert any("Notabschaltung ausgefuehrt" in t for t in world.sent)
    assert "NOTABSCHALTUNG aktiv" in runner.status_text()


def test_deviation_from_backtest_is_flagged():
    conn, world, engine, runner = build()
    runner.start()
    for _ in range(200):
        world.now += HOUR
        runner.tick()
    # kuenstliche Abweichung: Paper-Kapital weicht 10 % vom Backtest ab
    conn.execute("UPDATE equity_snapshots SET equity = equity * 0.9 WHERE ts = (SELECT MAX(ts) FROM equity_snapshots)")
    alerts = []
    devs = compare_paper_to_backtest(engine, CandleStore(conn, full_access="trading"), "synthetic",
                                     {"sma_trend": lambda: SmaTrend(MARKETS, fast=5, slow=20)}, COSTS,
                                     notify=lambda k, t: alerts.append(t))
    assert devs[0].flagged and "weicht vom Backtest" in alerts[0]
    assert conn.execute("SELECT status FROM sleeves").fetchone()[0] == "active"        # Research fasst Handelstabellen nicht an
    assert db.kv_get(conn, "research:deviation:paper:sma_trend", account_id=1) == "flagged"


def test_kill_switch_set_from_outside_is_enforced_on_the_next_tick():
    conn, world, engine, runner = build()
    runner.start()
    for _ in range(400):
        world.now += HOUR
        runner.tick()
        if engine._positions():
            break
    assert engine._positions()
    # z. B. `trady kill` oder der Knopf im Dashboard: ein anderer Prozess setzt nur den Schalter
    RiskManager(conn).activate_kill_switch("Knopf", actor="admin")
    world.now += 60_000                                                # keine neue Kerze noetig
    runner.tick()
    assert engine._positions() == []
    assert any("Notabschaltung umgesetzt" in t for t in world.sent)
    assert engine.reconcile() == []
