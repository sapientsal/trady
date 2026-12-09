import json
import sqlite3

import pytest

from tests.conftest import DAY, T0, T1, make_candles
from trady.core import db
from trady.core.costs import CostModel
from trady.research.engine import run_backtest
from trady.core.config import load_config
from trady.intelligence.dataset import Dataset
from trady.intelligence.sources import SyntheticSource
from trady.trading.exchange.base import (ExecOrder, ExecutionError, MarketInfo, OrderInvalid, new_client_order_id,
                                  validate_order)
from trady.trading.exchange.paper import PaperExecutor
from trady.core.models import Candle, OrderType, Side, Signal
from trady.trading.risk.limits import RiskLimitError, seed_limits, set_limit
from trady.trading.risk.manager import RiskManager
from trady.core.strategies.base import Strategy
from trady.core.strategies.breakout import Breakout
from trady.core.strategies.momentum_rotation import MomentumRotation
from trady.core.strategies.sma_trend import SmaTrend
from trady.trading.engine import TradingEngine
from trady.trading.journal import journal_entries, journal_stats
from trady.trading.replay import SimClock, replay

M = "BTC/EUR"
MARKETS = ["BTC/EUR", "ETH/EUR", "XRP/EUR"]
COSTS = CostModel(0.0015, 0.0025, 0.0005, 0.0003)


class Scripted(Strategy):
    name = "scripted"
    default_params = {}

    def __init__(self, markets, script, name="scripted", area="swing"):
        super().__init__(markets)
        self.script, self.i, self.name, self.area = script, 0, name, area
        self.current = {}

    @property
    def warmup(self):
        return 0

    def on_bar(self, ts, bars):
        for sig in self.script.get(self.i, []):
            self.current[sig.market] = sig
        self.i += 1
        return list(self.current.values())


def setup(costs=COSTS, capital=1000.0, loose=True, stop_pct=None, **engine_kw):
    conn = db.connect()
    seed_limits(conn, load_config())
    if loose:   # Grenzen so weit, dass sie den Vergleich mit dem Backtest nicht stoeren
        for pot in ("swing", "daytrading"):
            set_limit(conn, pot, "max_position_pct", 1.0, actor="test")
            set_limit(conn, pot, "daily_loss_pct", 1.0, actor="test")
        set_limit(conn, "daytrading", "max_trades_per_day", 10_000, actor="test")
        set_limit(conn, "global", "total_loss_pct", 1.0, actor="test")
        set_limit(conn, "global", "max_price_jump", 10.0, actor="test")
        set_limit(conn, "global", "vol_target_atr", 10.0, actor="test")
    clock = SimClock()
    alerts = []
    risk = RiskManager(conn, clock=clock, on_alert=lambda m: alerts.append(("risk", m)))
    executor = PaperExecutor(conn, costs)
    executor.deposit("EUR", capital)
    engine = TradingEngine(conn, executor, risk, notify=lambda k, t: alerts.append((k, t)), clock=clock,
                           stop_pct=stop_pct, **engine_kw)
    engine.alerts, engine.clock = alerts, clock
    return conn, engine


def equity_curve(conn, strategy):
    return [(r[0], r[1]) for r in conn.execute(
        "SELECT ts, equity FROM equity_snapshots WHERE strategy = ? ORDER BY ts", (strategy,))]


def synthetic(markets=MARKETS, days=500, seed=11):
    src = SyntheticSource(start=T0, end=T0 + days * DAY, seed=seed)
    return {m: src.fetch_candles(m, "1d", T0, 10_000) for m in markets}


# --- Gleiche Annahmen wie im Backtest ---------------------------------------

@pytest.mark.parametrize("factory", [
    lambda: SmaTrend(MARKETS, fast=10, slow=30),
    lambda: Breakout(MARKETS, entry_lookback=15, exit_lookback=7),
    lambda: MomentumRotation(MARKETS, lookback=20, hold_bars=5),
    lambda: SmaTrend(MARKETS, fast=10, slow=30, order_type="limit"),
])
def test_paper_trading_matches_backtest_on_same_data(factory):
    candles = synthetic()
    backtest = run_backtest(factory(), Dataset("s", "1d", candles, "dev"), COSTS, initial_capital=1000.0)
    conn, engine = setup()
    strategy = factory()
    engine.add_strategy(strategy, timeframe="1d", capital=1000.0)
    replay(engine, "1d", candles, clock=engine.clock)
    paper = equity_curve(conn, strategy.name)
    assert len(paper) == len(backtest.equity) and len(backtest.fills) > 10
    for (t1, v1), (t2, v2) in zip(backtest.equity, paper):
        assert t1 == t2 and v2 == pytest.approx(v1, rel=1e-5)   # bis auf die Mengen-Genauigkeit der Boerse (8 Stellen)
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == len(backtest.fills)
    assert conn.execute("SELECT COUNT(*) FROM journal").fetchone()[0] == len(backtest.trades)
    missed = conn.execute("SELECT COUNT(*) FROM orders WHERE status = 'missed' AND side = 'buy'").fetchone()[0]
    assert missed == backtest.missed_limits
    assert engine.reconcile() == []


def test_paper_matches_backtest_with_exchange_stop():
    candles = synthetic(seed=5)
    factory = lambda: Breakout(MARKETS, entry_lookback=15, exit_lookback=7)
    backtest = run_backtest(factory(), Dataset("s", "1d", candles, "dev"), COSTS, protective_stop=0.08)
    conn, engine = setup(stop_pct={"swing": 0.08})
    engine.add_strategy(factory(), timeframe="1d", capital=1000.0)
    replay(engine, "1d", candles, clock=engine.clock)
    assert backtest.stops > 0
    assert conn.execute("SELECT COUNT(*) FROM orders WHERE order_type = 'stop'").fetchone()[0] == backtest.stops
    assert equity_curve(conn, "breakout")[-1][1] == pytest.approx(backtest.final_equity, rel=1e-5)


def test_warmup_then_live_matches_backtest_with_eval_start():
    candles = synthetic()
    start = T0 + 200 * DAY
    backtest = run_backtest(SmaTrend(MARKETS, fast=10, slow=30), Dataset("s", "1d", candles, "dev"), COSTS,
                            eval_start=start)
    conn, engine = setup()
    engine.add_strategy(SmaTrend(MARKETS, fast=10, slow=30), timeframe="1d", capital=1000.0)
    replay(engine, "1d", candles, start=start, clock=engine.clock)
    assert equity_curve(conn, "sma_trend")[-1][1] == pytest.approx(backtest.final_equity, rel=1e-5)


# --- Buchfuehrung, Tagebuch, Drift ------------------------------------------

def test_trade_journal_and_drift_are_recorded():
    conn, engine = setup()
    script = {0: [Signal(M, 1.0, "Einstieg wegen Test")], 2: [Signal(M, 0.0, "Ausstieg wegen Test")]}
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=1000.0)
    candles = {M: make_candles([100, 100, 110, 110, 110], opens=[100, 102, 100, 111, 110])}
    replay(engine, "1d", candles, clock=engine.clock)

    buy, sell = conn.execute("SELECT * FROM trades ORDER BY id").fetchall()
    assert buy["expected_price"] == 100 and buy["price"] == pytest.approx(102 * 1.0008)    # erwartet vs tatsaechlich
    assert sell["expected_price"] == 110 and sell["price"] == pytest.approx(111 * 0.9992)
    (entry,) = journal_entries(conn)
    assert entry["strategy"] == "scripted" and entry["signal_reason"] == "Einstieg wegen Test"
    assert entry["exit_reason"] == "Ausstieg wegen Test" and entry["market_phase"] == "unbekannt"
    assert entry["pnl"] == pytest.approx(engine.sleeve_equity("scripted") - 1000)
    assert entry["pnl_pct"] > 0 and json.loads(entry["agent_opinion_json"]) == {}
    assert journal_stats(conn)["scripted"] == pytest.approx({"trades": 1, "win_rate": 1.0, "pnl": entry["pnl"],
                                                             "avg_pct": entry["pnl_pct"]})
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE journal SET pnl = 0")
    signals = conn.execute("SELECT strategy, target_weight, mode FROM signals ORDER BY id").fetchall()
    assert [tuple(s) for s in signals] == [("scripted", 1.0, "paper"), ("scripted", 0.0, "paper")]
    assert [k for k, _ in engine.alerts].count("trade") == 2


def test_two_strategies_keep_separate_capital():
    conn, engine = setup(capital=2000.0)
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}, name="a"), timeframe="1d", capital=1500.0)
    engine.add_strategy(Scripted([M], {}, name="b"), timeframe="1d", capital=500.0)
    replay(engine, "1d", {M: make_candles([100, 100, 200])}, clock=engine.clock)
    assert engine.sleeve_equity("b") == 500.0
    assert engine.sleeve_equity("a") == pytest.approx(1500 / (100 * 1.0008 * 1.0025) * 200)
    assert engine.total_equity() == pytest.approx(engine.sleeve_equity("a") + 500)
    assert engine.initial_capital() == 2000.0
    with pytest.raises(ValueError):
        engine.add_strategy(Scripted([M], {}, name="a"), timeframe="1d", capital=1.0)


# --- Robustheit -------------------------------------------------------------

def test_same_candle_is_never_processed_twice_and_orders_are_unique():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=1000.0)
    candles = make_candles([100, 100, 100])
    engine.on_close("1d", candles[0].ts, {M: candles[0]})
    engine.on_close("1d", candles[0].ts, {M: candles[0]})       # doppelt geliefert
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1

    a = new_client_order_id(1, "paper", "s", M, 123, Side.BUY)
    assert a == new_client_order_id(1, "paper", "s", M, 123, Side.BUY)
    assert len({a, new_client_order_id(1, "paper", "s", M, 124, Side.BUY),
                new_client_order_id(1, "paper", "s", M, 123, Side.SELL),
                new_client_order_id(2, "paper", "s", M, 123, Side.BUY),
                new_client_order_id(1, "live", "s", M, 123, Side.BUY)}) == 5
    slot = engine.slots["scripted"]
    assert engine._insert_order(slot, M, Side.BUY, OrderType.MARKET, ts=candles[0].ts, qty=1, notional=1,
                                expected=100, reason="doppelt") is None
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'duplicate_order_blocked'").fetchone()[0] == 1


def test_restart_keeps_positions_cash_and_pending_orders():
    conn, engine = setup()
    script = {0: [Signal(M, 1.0)], 3: [Signal(M, 0.0)]}
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=1000.0)
    candles = make_candles([100, 100, 105, 110, 110, 110])
    for c in candles[:4]:
        engine.on_open("1d", c.ts, {M: c.open})
        engine.on_close("1d", c.ts, {M: c})
    assert conn.execute("SELECT COUNT(*) FROM orders WHERE status = 'new'").fetchone()[0] == 1   # Verkauf wartet

    # Neustart: neue Engine auf derselben Datenbank
    risk = RiskManager(conn, clock=engine.clock)
    fresh = TradingEngine(conn, PaperExecutor(conn, COSTS), risk, clock=engine.clock)
    fresh.add_strategy(Scripted([M], {}), timeframe="1d", capital=999_999.0)     # Kapital wird NICHT neu vergeben
    assert fresh.warm_up("1d", {M: candles[:4]}) == 4
    assert fresh.reconcile() == []
    assert fresh._sleeve("scripted")["allocated"] == 1000.0 and fresh._position("scripted", M)["qty"] > 0
    fresh.on_close("1d", candles[3].ts, {M: candles[3]})       # schon verarbeitet: nichts passiert
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 2
    for c in candles[4:]:
        fresh.on_open("1d", c.ts, {M: c.open})
        fresh.on_close("1d", c.ts, {M: c})
    assert fresh._position("scripted", M) is None and len(journal_entries(conn)) == 1


def test_reconcile_mismatch_halts_until_a_human_resumes():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]}), timeframe="1d", capital=1000.0)
    candles = make_candles([100, 100, 100, 100, 100])
    replay(engine, "1d", {M: candles[:2]}, clock=engine.clock)
    assert engine.reconcile() == []
    # Die Boerse hat ploetzlich weniger BTC als der Bot glaubt (z. B. Teilausfuehrung)
    conn.execute("UPDATE paper_balances SET amount = amount * 0.5 WHERE asset = 'BTC'")
    diffs = engine.reconcile()
    assert len(diffs) == 1 and diffs[0].startswith("BTC") and engine.halted
    assert any(k == "fehler" and "weicht ab" in t for k, t in engine.alerts)
    orders_before = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    replay(engine, "1d", {M: candles[2:]}, clock=engine.clock)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == orders_before     # angehalten: keine Orders
    with pytest.raises(RiskLimitError):
        engine.resume("bot")
    engine.resume("admin")
    assert not engine.halted


def test_exchange_error_is_logged_and_reported_not_swallowed():
    conn, engine = setup()

    def broken(order, ref_price, ts):
        raise ExecutionError("Boerse antwortet nicht")

    engine.executor.fill_market = broken
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)], 1: [Signal(M, 0.5)]}), timeframe="1d", capital=1000.0)
    replay(engine, "1d", {M: make_candles([100, 100, 100])}, clock=engine.clock)
    rows = conn.execute("SELECT status, error FROM orders ORDER BY id").fetchall()
    assert rows[0]["status"] == "rejected" and "Boerse antwortet nicht" in rows[0]["error"]
    assert any(k == "fehler" for k, _ in engine.alerts)
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'order_rejected'").fetchone()[0] >= 1
    # nach dem Verbindungsfehler blockiert der Risk Manager weitere Orders
    assert rows[1]["status"] == "rejected" and "Verbindungsfehler" in rows[1]["error"]
    assert engine.reconcile() == [] and engine.connection_ok       # erfolgreicher Abgleich gibt wieder frei


def test_orders_below_exchange_minimum_are_rejected():
    info = MarketInfo(M, min_qty=0.001, min_notional=5.0, qty_decimals=4, price_decimals=1, quote_decimals=2)
    buy = ExecOrder("x", M, Side.BUY, OrderType.MARKET, notional=10.999)
    assert validate_order(buy, info, 100).notional == 10.99
    with pytest.raises(OrderInvalid):
        validate_order(ExecOrder("x", M, Side.BUY, OrderType.MARKET, notional=4.99), info, 100)
    sell = validate_order(ExecOrder("x", M, Side.SELL, OrderType.MARKET, qty=0.123456), info, 100)
    assert sell.qty == 0.1234                                        # abgerundet, nie aufgerundet
    with pytest.raises(OrderInvalid):
        validate_order(ExecOrder("x", M, Side.SELL, OrderType.MARKET, qty=0.0005), info, 100)
    with pytest.raises(OrderInvalid):
        validate_order(ExecOrder("x", M, Side.SELL, OrderType.MARKET, qty=0.01), info, 100)   # Wert 1 < 5
    limit = validate_order(ExecOrder("x", M, Side.BUY, OrderType.LIMIT, qty=1.0, limit_price=99.96), info, 100)
    assert limit.limit_price == 100.0

    conn, engine = setup(capital=3.0)
    engine.executor._info[M] = info
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=3.0)
    replay(engine, "1d", {M: make_candles([100, 100, 100])}, clock=engine.clock)
    row = conn.execute("SELECT status, error FROM orders").fetchone()
    assert row["status"] == "rejected" and "Mindestwert" in row["error"]
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0


# --- Risk Manager im Ablauf -------------------------------------------------

def test_risk_manager_caps_position_and_logs_it():
    conn, engine = setup(loose=False)
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=1000.0)
    replay(engine, "1d", {M: make_candles([100, 100, 100])}, clock=engine.clock)
    pos = engine._position("scripted", M)
    assert pos["cost"] == pytest.approx(200.0, rel=1e-3)             # 20 % statt 100 %
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'risk_reduced'").fetchone()[0] == 1


def test_kill_switch_closes_everything_and_stops_trading():
    conn, engine = setup(capital=2000.0)
    a, b = "BTC/EUR", "ETH/EUR"
    script = {0: [Signal(a, 0.5), Signal(b, 0.5)], 3: [Signal(a, 1.0)]}
    engine.add_strategy(Scripted([a, b], script), timeframe="1d", capital=2000.0)
    candles = {a: make_candles([100] * 6), b: make_candles([10] * 6)}
    replay(engine, "1d", {m: c[:2] for m, c in candles.items()}, clock=engine.clock)
    assert len(engine._positions()) == 2

    engine.kill("Knopf im Dashboard", actor="admin")
    assert engine._positions() == [] and engine.risk.killed
    assert conn.execute("SELECT COUNT(*) FROM orders WHERE reason = 'Notabschaltung' AND status = 'filled'").fetchone()[0] == 2
    assert engine.reconcile() == []
    replay(engine, "1d", {m: c[2:] for m, c in candles.items()}, clock=engine.clock)
    assert engine._positions() == []                                  # neues Kaufsignal wird nicht mehr gehandelt
    assert conn.execute("SELECT COUNT(*) FROM trades WHERE side = 'buy'").fetchone()[0] == 2
    assert any("NOTABSCHALTUNG" in t for _, t in engine.alerts)


def test_total_loss_limit_flattens_automatically():
    conn, engine = setup()
    set_limit(conn, "global", "total_loss_pct", 0.30, actor="test")
    script = {0: [Signal(M, 1.0)], 3: [Signal(M, 0.5)]}
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=1000.0)
    replay(engine, "1d", {M: make_candles([100, 100, 90, 60, 60, 60])}, clock=engine.clock)
    assert engine.risk.killed and "Gesamtverlust" in engine.risk.kill_reason
    assert engine._positions() == []
    assert journal_entries(conn)[0]["exit_reason"] == "Notabschaltung"


def test_daily_loss_limit_blocks_new_buys_in_that_pot_only():
    conn, engine = setup()
    set_limit(conn, "daytrading", "daily_loss_pct", 0.03, actor="test")
    a, b = "BTC/EUR", "ETH/EUR"
    loser = Scripted([a], {0: [Signal(a, 1.0)], 2: [Signal(a, 0.0)], 3: [Signal(a, 1.0)]}, name="loser", area="daytrading")
    swing = Scripted([b], {3: [Signal(b, 1.0)]}, name="swing")
    engine.add_strategy(loser, timeframe="1h", capital=500.0)
    engine.add_strategy(swing, timeframe="1h", capital=500.0)
    hour = 3_600_000
    ca = make_candles([100, 100, 95, 95, 95, 95], step=hour)
    cb = make_candles([10] * 6, step=hour)
    replay(engine, "1h", {a: ca, b: cb}, clock=engine.clock)
    rejected = conn.execute("SELECT error FROM orders WHERE status = 'rejected'").fetchall()
    assert len(rejected) == 1 and "Tagesverlust" in rejected[0]["error"]
    assert engine._position("loser", a) is None and engine._position("swing", b) is not None
    assert any(k == "stopp" for k, _ in engine.alerts)


def test_agent_hook_errors_never_affect_trading():
    conn, engine = setup()
    seen = []

    def bad_hook(signal_id, slot, sig, context):
        seen.append((signal_id, sig.market, context["phase"]))
        raise RuntimeError("Agent abgestuerzt")

    engine.signal_hooks.append(bad_hook)
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=1000.0)
    replay(engine, "1d", {M: make_candles([100, 100, 100])}, clock=engine.clock)
    assert seen == [(1, M, "unbekannt")]
    assert engine._position("scripted", M) is not None
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'signal_hook_error'").fetchone()[0] == 1
