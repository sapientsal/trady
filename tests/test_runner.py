from decimal import Decimal as D
import pytest

from tests.conftest import T0
from trady.core import db
from trady.core.costs import CostModel
from trady.research.engine import run_backtest
import tests.test_trading as T
from trady.core.config import load_config
from trady.intelligence.dataset import Dataset
from trady.intelligence.sources import SourceError, SyntheticSource
from trady.intelligence.store import CandleStore
from trady.core import heartbeat
from trady.core.notify import Notifier
from trady.core.strategies.sma_trend import SmaTrend
from trady.research.compare import compare_paper_to_backtest
from trady.trading.engine import TradingEngine
from trady.trading.exchange.paper_venue import PaperVenue
from trady.trading.osm import OrderStateManager, StopFlags
from trady.trading.portfolio import PortfolioConfig, PortfolioManager
from trady.trading.risk import config as risk_config
from trady.trading.risk.rules import RiskState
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


LOOSE = {"max_open_risk": "0.5", "max_committed": "0.9", "max_committed_swing": "0.9"}


def engine_for(conn, world, *, strategies=None, capital="1000", **risk_changes):
    """Handelsprozess auf dem Order-Weg V1.1 (wie build_paper), mit der Uhr der nachgebauten Welt."""
    risk_config.seed(conn, load_config())
    for name, value in risk_changes.items():
        risk_config.change(conn, name, value, actor="admin", reason="Test")
    rcfg = risk_config.current(conn)
    ms = lambda: int(world.clock() * 1000)
    venue = PaperVenue(conn, COSTS, mode="paper", clock=ms)
    if venue.balances() == {}:
        venue.deposit("EUR", D(capital))
    strategies = strategies or [(SmaTrend(MARKETS, fast=5, slow=20), D(capital))]
    notifier = Notifier(conn, transport=world.telegram, chat_id=7)
    osm = OrderStateManager(conn, venue, mode="paper", operator_id=1, clock=ms, max_orders_per_minute=10,
                            alert=lambda t: notifier.send("fehler", t))
    pcfg = PortfolioConfig(tuple(s.name for s, _ in strategies), D("1"), D("1"), D("100"), {"swing": D("1"), "daytrading": D("1")})
    pm = PortfolioManager(conn, rcfg, pcfg, mode="paper", min_notional=lambda m: venue.market_info(m).min_notional,
                          qty_decimals=lambda m: venue.market_info(m).qty_decimals)
    engine = TradingEngine(conn, osm, pm, RiskState(conn, rcfg), costs=COSTS, quote="EUR", notify=notifier,
                           clock=world.clock, sleep=lambda s: None,
                           max_price_jump=str(load_config().require("risk.max_price_jump")))
    for strategy, share in strategies:
        engine.add_strategy(strategy, timeframe="1h", capital=D(share))
    return engine, notifier


def build(now=T0 + 300 * HOUR, loose=True):
    conn = db.connect()
    world = World(now)
    engine, notifier = engine_for(conn, world, **(LOOSE if loose else {}))
    runner = LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier, clock=world.clock,
                        sleep=lambda s: None)
    return conn, world, engine, runner


def test_runner_must_start_before_trading():
    conn, world, engine, runner = build()
    with pytest.raises(RuntimeError):
        runner.tick()
    runner.start()
    assert any("Bot gestartet (paper)" in t and "bereit" in t for t in world.sent)
    assert engine.slots["sma_trend"].strategy.bars_seen == 70          # Aufwaermphase 20 + 50 Reserve
    assert conn.execute("SELECT COUNT(*) FROM osm_orders").fetchone()[0] == 0   # beim Aufwaermen wird nicht gehandelt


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
    strategy = SmaTrend(MARKETS, fast=5, slow=20)
    backtest = run_backtest(strategy, Dataset("s", "1h", cut, "dev"), COSTS, eval_start=start,
                            protective_stop=strategy.stop_distance(), sizing=T.sizing_of(engine))
    # dieselbe Groessenfunktion: Zeit, Menge, Preis und Ergebnis je Trade exakt
    paper = conn.execute("SELECT * FROM journal ORDER BY exit_ts, market").fetchall()
    assert len(paper) > 5
    assert T.assert_same_trades(paper, backtest) == 0
    assert engine.reconcile() == []

    devs = compare_paper_to_backtest(engine, CandleStore(conn, full_access="trading"), "synthetic",
                                     {"sma_trend": lambda: SmaTrend(MARKETS, fast=5, slow=20)}, COSTS)
    assert len(devs) == 1 and not devs[0].flagged and abs(devs[0].gap) < 1e-4


def test_catch_up_after_downtime_does_not_buy_on_stale_data():
    conn, world, engine, runner = build(loose=False)
    runner.start()
    world.now += 30 * HOUR                                             # Bot war 30 Stunden weg
    assert runner.tick() == 30
    bought_late = conn.execute("SELECT COUNT(*) FROM osm_orders WHERE side = 'buy' AND created_ts < ?",
                               (world.now - 3 * HOUR,)).fetchone()[0]
    refused = conn.execute("SELECT COUNT(*) FROM portfolio_decisions WHERE NOT approved AND reason LIKE '%veraltet%'"
                           ).fetchone()[0]
    assert bought_late == 0 and refused > 0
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
    assert engine.osm.flags.level() == "none"                          # fremder Chat: wirkungslos
    assert any("Offene Positionen: " in t for t in world.sent)
    world.updates = [{"update_id": 3, "message": {"text": "/stop", "chat": {"id": 7}}}]
    runner.tick()
    assert engine.osm.flags.level() == "flatten" and engine._positions() == []
    assert any("Notabschaltung ausgefuehrt" in t for t in world.sent)
    assert "ANGEHALTEN" in runner.status_text()


def test_deviation_from_backtest_is_flagged():
    conn, world, engine, runner = build()
    runner.start()
    for _ in range(200):
        world.now += HOUR
        runner.tick()
    store = CandleStore(conn, full_access="trading")
    same = compare_paper_to_backtest(engine, store, "synthetic", {"sma_trend": lambda: SmaTrend(MARKETS, fast=5, slow=20)},
                                     COSTS)
    assert not same[0].flagged
    # kuenstliche Abweichung: der Backtest rechnet mit anderen Einstellungen, die Ergebnisse je Trade weichen ab
    alerts = []
    devs = compare_paper_to_backtest(engine, store, "synthetic", {"sma_trend": lambda: SmaTrend(MARKETS, fast=2, slow=40)},
                                     COSTS, tolerance=0.0001, notify=lambda k, t: alerts.append(t))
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
    StopFlags(conn).set("flatten", actor="admin", reason="Knopf")
    world.now += 60_000                                                # keine neue Kerze noetig
    runner.tick()
    assert engine._positions() == []
    assert any("Notabschaltung: Glattstellung" in t for t in world.sent)
    assert engine.reconcile() == []


def test_end_to_end_restart_mid_trade_gives_the_same_trades_as_an_uninterrupted_run(new_database):
    """Ende zu Ende ueber die Dauerschleife gegen die Paper-Boerse: Absturz, waehrend eine Position mit Stop an der Boerse
    offen ist, Neustart als neuer Prozess (neue Verbindung, neue Engine, Aufwaermen, Abgleich). Danach dieselben
    Ausfuehrungen wie ohne Absturz, kein Abgleichfehler, keine doppelte Order."""

    def go(crash_at):
        new_database()
        conn, world, engine, runner = build()
        start = world.now
        runner.start()
        crashed = False
        for i in range(300):
            world.now += HOUR
            runner.tick()
            if not crashed and i >= crash_at and runner.engine._positions():
                stops = [o for o in runner.engine.venue.open_orders(runner.engine._positions()[0]["market"])
                         if o.order_type == "stopLoss"]
                assert stops                                           # mitten im Trade: Stop liegt an der Boerse
                conn.close()                                           # Absturz
                conn = db.connect()
                engine, notifier = engine_for(conn, world, **LOOSE)
                runner = LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier,
                                    clock=world.clock, sleep=lambda s: None)
                runner.start()
                assert engine.reconcile() == []
                crashed = True
        assert runner.engine.reconcile() == [] and not runner.engine.halted
        dup = conn.execute("SELECT COUNT(*) FROM (SELECT client_order_id FROM osm_orders GROUP BY 1 HAVING COUNT(*) > 1) d"
                           ).fetchone()[0]
        assert dup == 0
        trades = [tuple(r) for r in conn.execute("SELECT ts, market, side, qty, price FROM trades ORDER BY id")]
        journal = [tuple(r) for r in conn.execute("SELECT market, entry_ts, exit_ts, pnl FROM journal ORDER BY id")]
        # derselbe Zeitraum im Backtest, mit derselben Groessenfunktion: exakt dieselben Trades
        cut = {m: [c for c in world.source.fetch_candles(m, "1h", T0, 10_000) if c.ts <= world.now] for m in MARKETS}
        backtest = run_backtest(SmaTrend(MARKETS, fast=5, slow=20), Dataset("s", "1h", cut, "dev"), COSTS,
                                eval_start=start, protective_stop=D("0.15"), sizing=T.sizing_of(runner.engine))
        T.assert_same_trades(conn.execute("SELECT * FROM journal ORDER BY exit_ts, market").fetchall(), backtest)
        return crashed, trades, journal

    _, plain_trades, plain_journal = go(10**9)
    crashed, trades, journal = go(40)
    assert crashed and len(plain_journal) > 3
    assert trades == plain_trades and journal == plain_journal
