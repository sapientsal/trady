"""Handelsprozess auf dem Order-Weg nach Bauplan V1.1 final, A:
Strategie -> Portfolio Manager -> Risk Manager -> Order State Manager -> (Paper-)Boerse.

Ersetzt die Tests des alten Order-Wegs. Was der alte Weg pruefte, gilt weiter: gleiche Ausfuehrungsregeln wie der
Backtest, Buchfuehrung aus Ausfuehrungen, Tagebuch, keine doppelte Kerze und Order, Neustart, Abgleich, Fehler der
Boerse, Mindestgroessen, Grenzen des Risk Managers, Notabschaltung, Agenten ohne Einfluss.
"""

import json
from decimal import Decimal as D

import pytest

from tests.conftest import DAY, T0, make_candles
from trady.core import db
from trady.core.config import load_config
from trady.core.costs import CostModel
from trady.core.models import Side, Signal
from trady.core.strategies.base import Strategy
from trady.core.strategies.breakout import Breakout
from trady.core.strategies.sma_trend import SmaTrend
from trady.intelligence.dataset import Dataset
from trady.intelligence.sources import SyntheticSource
from trady.research.engine import Sizing, run_backtest
from trady.trading.engine import TradingEngine
from trady.trading.exchange.base import MarketInfo
from trady.trading.exchange.paper_venue import PaperVenue
from trady.trading.journal import journal_entries
from trady.trading.osm import OrderStateManager, StopFlags
from trady.trading.portfolio import PortfolioConfig, PortfolioManager
from trady.trading.replay import SimClock, replay
from trady.trading.risk import config as risk_config
from trady.trading.risk.limits import RiskLimitError
from trady.trading.risk.rules import PositionCaps, RiskState

M, E = "BTC/EUR", "ETH/EUR"
MARKETS = ["BTC/EUR", "ETH/EUR", "XRP/EUR"]
COSTS = CostModel(D("0.0015"), D("0.0025"), D("0.0005"), D("0.0003"))


class Scripted(Strategy):
    name = "scripted"
    default_params = {}
    stop_loss = 0.1

    def __init__(self, markets, script, name="scripted", area="swing", stop=None):
        super().__init__(markets)
        self.script, self.i, self.name, self.area = script, 0, name, area
        if stop is not None:
            self.params = {**self.params, "stop": stop}
        self.current = {}

    @property
    def warmup(self):
        return 0

    def on_bar(self, ts, bars):
        for sig in self.script.get(self.i, []):
            self.current[sig.market] = sig
        self.i += 1
        return list(self.current.values())


def build(conn, *, capital="1000", ranking=("scripted", "a", "b", "loser", "swing", "sma_trend", "breakout"),
          info=None, account_id=1, limit_ttl_bars=1, caps=(D("1"), D("1")), **risk_changes):
    cfg = load_config()
    risk_config.seed(conn, cfg, account_id)
    for name, value in risk_changes.items():
        risk_config.change(conn, name, value, actor="admin", reason="Test", account_id=account_id)
    rcfg = risk_config.current(conn, account_id)
    clock = SimClock()
    alerts = []
    venue = PaperVenue(conn, COSTS, mode="paper", account_id=account_id, market_info=info,
                       clock=lambda: int(clock() * 1000))
    if venue.balances() == {}:
        venue.deposit("EUR", D(capital))
    osm = OrderStateManager(conn, venue, mode="paper", operator_id=1, account_id=account_id, max_orders_per_minute=10,
                            clock=lambda: int(clock() * 1000), alert=lambda t: alerts.append(("osm", t)))
    pcfg = PortfolioConfig(ranking, caps[0], caps[1], D("100"), {"swing": D("1"), "daytrading": D("1")})
    pm = PortfolioManager(conn, rcfg, pcfg, mode="paper", account_id=account_id,
                          min_notional=lambda m: venue.market_info(m).min_notional,
                          qty_decimals=lambda m: venue.market_info(m).qty_decimals)
    engine = TradingEngine(conn, osm, pm, RiskState(conn, rcfg, account_id), costs=COSTS, quote="EUR",
                           account_id=account_id, limit_ttl_bars=limit_ttl_bars,
                           notify=lambda k, t: alerts.append((k, t)), clock=clock, sleep=lambda s: None,
                           max_price_jump=str(cfg.require("risk.max_price_jump")))
    engine.alerts, engine.clock = alerts, clock
    return engine


def setup(**kw):
    conn = db.connect()
    return conn, build(conn, **kw)


def run(engine, candles, start=None):
    if engine.conn.execute("SELECT COUNT(*) FROM osm_orders").fetchone()[0] == 0:
        # was keiner Strategie zugeteilt ist, liegt als Reserve auf dem Konto (wie in build_paper)
        engine.set_reserve("EUR", engine.venue.balances()["EUR"] - engine.initial_capital() + engine.reserve("EUR"))
    return replay(engine, "1d" if not isinstance(candles, tuple) else candles[0],
                  candles if not isinstance(candles, tuple) else candles[1], clock=engine.clock, start=start)


def synthetic(markets=MARKETS, days=500, seed=11):
    src = SyntheticSource(start=T0, end=T0 + days * DAY, seed=seed)
    return {m: src.fetch_candles(m, "1d", T0, 10_000) for m in markets}


def count(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


# --- Gleiche Ausfuehrungsregeln wie im Backtest ------------------------------------------

def sizing_of(engine):
    """Dieselben Grenzen, mit denen der Order-Weg rechnet, fuer den Backtest."""
    pm = engine.portfolio
    return Sizing(pm.risk_cfg, PositionCaps(pm.cfg.max_per_coin, pm.cfg.max_per_strategy), engine.venue.market_info,
                  max_price_jump=engine.max_price_jump)


def assert_same_trades(paper, backtest, *, late_ms=0):
    """Menge, Preis und Ergebnis je Trade exakt gleich (Decimal, keine Toleranz). Die Zeit ebenso; nur nach einer
    verspaeteten Kerze darf der Bot spaeter ausfuehren, hoechstens ``late_ms`` (eigene Toleranz, eigener Test).
    Gibt die Zahl der verspaeteten Zeitpunkte zurueck."""
    closed = sorted(backtest.trades, key=lambda t: (t.exit_ts, t.market))
    assert len(paper) == len(closed)
    late = 0
    for e, t in zip(paper, closed):
        assert (e["market"], e["qty"], e["entry_price"], e["exit_price"], e["pnl"], e["pnl_pct"]) == \
               (t.market, t.qty, t.entry_price, t.exit_price, t.pnl, t.pnl_pct)
        for paper_ts, backtest_ts in ((e["entry_ts"], t.entry_ts), (e["exit_ts"], t.exit_ts)):
            if paper_ts != backtest_ts:
                assert 0 < paper_ts - backtest_ts <= late_ms, (e["market"], paper_ts, backtest_ts)
                late += 1
    return late


@pytest.mark.parametrize("factory", [
    lambda: SmaTrend(MARKETS, fast=10, slow=30),
    lambda: Breakout(MARKETS, entry_lookback=15, exit_lookback=7),
])
def test_paper_trades_match_the_backtest_exactly(factory):
    """Backtest und Order-Weg rechnen die Groesse mit derselben Funktion (Risiko, Grenzen, Hoechstanteile,
    Abrundung). Bei puenktlichen Kerzen stimmen Zeit, Menge, Preis und Ergebnis jedes Trades exakt."""
    candles = synthetic()
    strategy = factory()
    # Grenzen aus der Konfiguration, Hoechstanteile 20 % wie im Betrieb; Nachkommastellen der Boerse 4
    info = {m: MarketInfo(m, qty_decimals=4) for m in MARKETS}
    conn, engine = setup(info=info, caps=(D("0.20"), D("0.20")))
    engine.add_strategy(strategy, timeframe="1d", capital=D(1000))
    run(engine, candles)
    backtest = run_backtest(factory(), Dataset("s", "1d", candles, "dev"), COSTS, initial_capital=1000,
                            protective_stop=strategy.stop_distance(), sizing=sizing_of(engine))
    paper = conn.execute("SELECT * FROM journal ORDER BY exit_ts, market").fetchall()
    assert len(paper) > 5
    assert_same_trades(paper, backtest)
    # die Grenzen haben im Order-Weg und im Backtest gleich oft eingegriffen
    refused = count(conn, "SELECT COUNT(*) FROM portfolio_decisions WHERE action = 'entry' AND NOT approved")
    assert refused == len(backtest.refusals)
    limited = count(conn, "SELECT COUNT(*) FROM portfolio_decisions WHERE action = 'entry' AND approved"
                          " AND detail_json NOT LIKE '%\"limited_by\": \"\"%'")
    assert refused + limited > 0, "der Test soll Eingriffe der Grenzen abdecken"
    assert all(q == q.quantize(D("0.0001")) for q in (t.qty for t in backtest.trades))
    assert engine.reconcile() == []


def test_exchange_stop_fills_like_the_backtest():
    candles = synthetic(seed=5)
    factory = lambda: Breakout(MARKETS, entry_lookback=15, exit_lookback=7)
    conn, engine = setup(max_open_risk="0.5", max_committed="0.9", max_committed_swing="0.9")
    engine.add_strategy(factory(), timeframe="1d", capital=D(1000))
    run(engine, candles)
    backtest = run_backtest(factory(), Dataset("s", "1d", candles, "dev"), COSTS,
                            protective_stop=factory().stop_distance(), sizing=sizing_of(engine))
    assert backtest.stops > 0
    assert_same_trades(conn.execute("SELECT * FROM journal ORDER BY exit_ts, market").fetchall(), backtest)
    stops = conn.execute("SELECT COUNT(*) FROM journal WHERE exit_reason = 'Stop-Loss an der Boerse'").fetchone()[0]
    assert stops == backtest.stops
    assert engine.reconcile() == []


# --- Groesse nach Risiko, Buchfuehrung, Tagebuch ---------------------------------------------

def test_position_size_is_risk_over_stop_distance_and_stop_lies_at_the_exchange():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0, "Einstieg")]}), timeframe="1d", capital=D(700))
    run(engine, {M: make_candles([100, 100, 100])})
    pos = engine._position("scripted", M)
    # 0,5 % von 1000 = 5 EUR Risiko; je Stueck 10 % Stop + Kosten von Kauf und Verkauf
    per_unit = D(100) * D("0.1") + D(100) * 2 * (COSTS.taker_fee + COSTS.half_spread + COSTS.slippage)
    assert pos["qty"] == (D(5) / per_unit).quantize(D("1e-8"), rounding="ROUND_DOWN")
    assert pos["stop_price"] == pos["cost"] / pos["qty_bought"] * D("0.9")
    stops = [o for o in engine.venue.open_orders(M) if o.order_type == "stopLoss"]
    assert len(stops) == 1 and stops[0].amount == pos["qty"] and stops[0].trigger_price == pos["stop_price"]
    decision = conn.execute("SELECT approved, reason FROM portfolio_decisions WHERE action = 'entry'").fetchone()
    assert decision["approved"] and "Risiko 5.00 EUR" in decision["reason"]


def test_trade_journal_drift_ledger_and_signals_are_recorded():
    conn, engine = setup()
    script = {0: [Signal(M, 1.0, "Einstieg wegen Test")], 2: [Signal(M, 0.0, "Ausstieg wegen Test")]}
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=D(700))
    run(engine, {M: make_candles([100, 100, 110, 110, 110], opens=[100, 102, 100, 111, 110])})
    buy, sell = conn.execute("SELECT * FROM trades ORDER BY id").fetchall()
    adj = COSTS.half_spread + COSTS.slippage
    assert buy["expected_price"] == 100 and buy["price"] == 102 * (1 + adj)       # erwartet vs tatsaechlich
    assert sell["expected_price"] == 110 and sell["price"] == 111 * (1 - adj)
    (entry,) = journal_entries(conn)
    assert entry["signal_reason"] == "Einstieg wegen Test" and "Ausstieg wegen Test" in entry["exit_reason"]
    assert entry["pnl"] == engine.sleeve_equity("scripted") - 700          # exakt
    assert json.loads(entry["agent_opinion_json"]) == {}
    assert entry["signal_id"] == 1
    tx = conn.execute("SELECT kind, qty, price, fee, eur_rate_source FROM transactions ORDER BY id").fetchall()
    assert [(r[0], r[1], r[2], r[3]) for r in tx] == [("buy", buy["qty"], buy["price"], buy["fee"]),
                                                     ("sell", sell["qty"], sell["price"], sell["fee"])]
    assert count(conn, "SELECT COUNT(*) FROM transaction_lots") == 1
    signals = conn.execute("SELECT strategy, target_weight, mode FROM signals ORDER BY id").fetchall()
    assert [tuple(s) for s in signals] == [("scripted", 1, "paper"), ("scripted", 0, "paper")]
    assert [k for k, _ in engine.alerts].count("trade") == 2
    assert engine.reconcile() == []


def test_exit_cancels_the_stop_just_before_the_sale():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]}), timeframe="1d", capital=D(700))
    candles = make_candles([100, 100, 100, 100])
    run(engine, {M: candles[:3]})                         # Ausstieg entschieden, Verkauf wartet auf die Eroeffnung
    assert len([o for o in engine.venue.open_orders(M) if o.order_type == "stopLoss"]) == 1
    run(engine, {M: candles[3:]})
    order = [(r["purpose"], r["state"]) for r in conn.execute("SELECT * FROM osm_orders ORDER BY id")]
    assert order == [("entry", "filled"), ("stop", "cancelled"), ("exit", "filled")]
    assert engine._positions() == [] and engine.venue.open_orders(M) == []


def test_failed_sale_puts_the_stop_back():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]}), timeframe="1d", capital=D(700))
    candles = make_candles([100, 100, 100, 100])
    run(engine, {M: candles[:3]})
    engine.venue.fail_next("place", "reject")
    run(engine, {M: candles[3:]})
    assert engine._position("scripted", M) is not None
    stops = [o for o in engine.venue.open_orders(M) if o.order_type == "stopLoss"]
    assert len(stops) == 1                                 # Position wieder geschuetzt
    assert conn.execute("SELECT state FROM osm_orders WHERE purpose = 'exit'").fetchone()[0] == "rejected"


def test_failed_sale_is_retried_until_it_fills_and_reported_once():
    """Pruefbericht Phase 0, F1: ein Verkauf geht nie verloren."""
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]}), timeframe="1d", capital=D(700))
    candles = make_candles([100] * 8)
    run(engine, {M: candles[:3]})
    engine.venue.fail_next("place", "reject")
    run(engine, {M: candles[3:5]})
    engine.venue.fail_next("place", "reject")
    run(engine, {M: candles[5:]})
    assert engine._position("scripted", M) is None
    states = [r[0] for r in conn.execute("SELECT state FROM osm_orders WHERE purpose = 'exit' ORDER BY id")]
    assert states[-1] == "filled" and states.count("rejected") >= 1
    assert count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'order_retry'") == 1
    assert sum("Verkauf gescheitert, wird wiederholt" in t for k, t in engine.alerts if k == "fehler") == 1
    assert engine.venue.open_orders(M) == [] and engine.reconcile() == []


def test_two_strategies_keep_separate_books():
    conn, engine = setup(capital="2000")
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}, name="a"), timeframe="1d", capital=D(1500))
    engine.add_strategy(Scripted([M], {}, name="b"), timeframe="1d", capital=D(500))
    run(engine, {M: make_candles([100, 100, 200])})
    assert engine.sleeve_equity("b") == 500
    pos = engine._position("a", M)
    assert engine.sleeve_equity("a") == 1500 - pos["cost"] + pos["qty"] * 200
    assert engine.total_equity() == engine.sleeve_equity("a") + 500 and engine.initial_capital() == 2000
    with pytest.raises(ValueError):
        engine.add_strategy(Scripted([M], {}, name="a"), timeframe="1d", capital=D(1))


# --- Robustheit ----------------------------------------------------------------------------

def test_same_candle_is_never_processed_twice_and_orders_are_unique():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=D(700))
    candles = make_candles([100, 100, 100])
    engine.on_close("1d", candles[0].ts, {M: candles[0]})
    engine.on_close("1d", candles[0].ts, {M: candles[0]})       # doppelt geliefert
    assert count(conn, "SELECT COUNT(*) FROM osm_orders") == 1
    assert count(conn, "SELECT COUNT(*) FROM signals") == 1
    assert count(conn, "SELECT COUNT(*) FROM portfolio_decisions") == 1


def test_restart_mid_trade_keeps_positions_cash_stops_and_waiting_orders():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)], 3: [Signal(M, 0.0)]}), timeframe="1d", capital=D(700))
    candles = make_candles([100, 100, 105, 110, 110, 110])
    run(engine, {M: candles[:4]})
    assert count(conn, "SELECT COUNT(*) FROM osm_orders WHERE state = 'created'") == 1    # Verkauf wartet
    cash = engine._sleeve("scripted")["cash"]

    other = db.connect()                                  # Neustart: neuer Prozess, neue Verbindung
    try:
        fresh = build(other)
        fresh.add_strategy(Scripted([M], {}), timeframe="1d", capital=D(999_999))   # Anteil wird NICHT neu vergeben
        assert fresh.warm_up("1d", {M: candles[:4]}) == 4
        fresh.osm.start(quotes={"EUR"})
        assert fresh.reconcile() == []
        assert fresh._sleeve("scripted")["allocated"] == 700 and fresh._sleeve("scripted")["cash"] == cash
        assert len([o for o in fresh.venue.open_orders(M) if o.order_type == "stopLoss"]) == 1
        fresh.on_close("1d", candles[3].ts, {M: candles[3]})       # schon verarbeitet: nichts passiert
        assert count(other, "SELECT COUNT(*) FROM osm_orders") == 3
        replay(fresh, "1d", {M: candles[4:]}, clock=fresh.clock)
        assert fresh._position("scripted", M) is None and len(journal_entries(other)) == 1
        assert fresh.reconcile() == []
    finally:
        other.close()


def test_crash_after_sending_is_resolved_by_asking_the_exchange_not_by_sending_again():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=D(700))
    engine.set_reserve("EUR", D(300))
    candles = make_candles([100, 100, 100])
    engine.on_close("1d", candles[0].ts, {M: candles[0]})
    engine.venue.fail_next("place", "timeout_done")           # Kauf ausgefuehrt, Antwort verloren
    engine.on_open("1d", candles[1].ts, {M: candles[1].open})
    assert conn.execute("SELECT state FROM osm_orders WHERE purpose = 'entry'").fetchone()[0] == "unknown"
    assert engine._position("scripted", M) is None
    engine.osm.resolve_unknown()
    engine.on_close("1d", candles[1].ts, {M: candles[1]})
    assert engine._position("scripted", M) is not None
    assert count(conn, "SELECT COUNT(*) FROM osm_orders WHERE purpose = 'entry'") == 1    # nie neu gesendet
    assert len([c for c in engine.venue.calls if c[0] == "place"]) == 2                   # Kauf und Stop
    assert engine.reconcile() == []


def test_reconcile_mismatch_pauses_until_a_human_resumes_and_strategies_keep_seeing_candles():
    conn, engine = setup()
    seen = []
    strat = Scripted([M], {0: [Signal(M, 1.0)], 3: [Signal(M, 0.0)]})
    original = strat.on_bar
    strat.on_bar = lambda ts, bars: (seen.append(ts), original(ts, bars))[1]
    engine.add_strategy(strat, timeframe="1d", capital=D(700))
    candles = make_candles([100] * 6)
    run(engine, {M: candles[:2]})
    assert engine.reconcile() == []
    engine.venue.deposit("BTC", "0.5")                         # die Boerse hat mehr BTC, als der Bot glaubt
    diffs = engine.reconcile()
    assert len(diffs) == 1 and diffs[0].startswith("BTC") and engine.halted
    entries = count(conn, "SELECT COUNT(*) FROM osm_orders WHERE purpose = 'entry'")
    run(engine, {M: candles[2:5]})
    assert count(conn, "SELECT COUNT(*) FROM osm_orders WHERE purpose = 'entry'") == entries   # kein neuer Einstieg
    # Der Ausstieg (Signal in Kerze 3) laeuft in der Pause weiter (Klarstellung vom 17.12.2026)
    assert engine._positions() == [] and count(conn, "SELECT COUNT(*) FROM osm_orders WHERE purpose = 'exit' AND state = 'filled'") == 1
    assert len(seen) == 5                                        # Strategie sieht jede Kerze (offener Punkt 7)
    with pytest.raises(RiskLimitError):
        engine.resume("bot")
    engine.resume("admin")
    assert not engine.halted


def test_exchange_unreachable_is_reported_and_blocks_entries_not_stops():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=D(700))
    engine.add_strategy(Scripted([E], {3: [Signal(E, 1.0)]}, name="b"), timeframe="1d", capital=D(300))
    candles = {M: make_candles([100] * 5), E: make_candles([10] * 5)}
    run(engine, {m: c[:2] for m, c in candles.items()})
    engine.venue.down = True
    run(engine, {m: c[2:4] for m, c in candles.items()})
    assert any(k == "fehler" and "Boerse" in t for k, t in engine.alerts)
    assert not engine.connection_ok
    refused = conn.execute("SELECT reason FROM portfolio_decisions WHERE strategy = 'b'").fetchall()
    assert refused and "gestoert" in refused[0][0]
    engine.venue.down = False
    assert len([o for o in engine.venue.open_orders(M) if o.order_type == "stopLoss"]) == 1


def test_orders_below_exchange_minimum_are_refused_with_reason():
    info = {M: MarketInfo(M, min_qty="0.001", min_notional="50", qty_decimals=4)}
    conn, engine = setup(info=info)
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=D(700))
    run(engine, {M: make_candles([100, 100, 100])})
    row = conn.execute("SELECT approved, reason FROM portfolio_decisions").fetchone()
    assert not row["approved"] and "Mindestwert" in row["reason"]
    assert count(conn, "SELECT COUNT(*) FROM trades") == 0


# --- Grenzen im Ablauf ---------------------------------------------------------------------

def test_open_risk_limit_shrinks_the_third_entry_and_refuses_the_fourth():
    conn, engine = setup(capital="1000")
    markets = ["BTC/EUR", "ETH/EUR", "XRP/EUR", "SOL/EUR"]
    engine.add_strategy(Scripted(markets, {0: [Signal(m, 1.0) for m in markets]}), timeframe="1d", capital=D(700))
    run(engine, {m: make_candles([100, 100, 100]) for m in markets})
    rows = conn.execute("SELECT market, approved, reason FROM portfolio_decisions ORDER BY id").fetchall()
    assert [r["approved"] for r in rows] == [True, True, True, False]
    assert "offenes Gesamtrisiko" in rows[3]["reason"]


def test_daily_loss_blocks_new_entries_until_the_next_utc_day():
    conn, engine = setup(max_open_risk="0.2", risk_per_trade_swing="0.05")
    hour = 3_600_000
    a, b = "BTC/EUR", "ETH/EUR"
    loser = Scripted([a], {0: [Signal(a, 1.0)], 2: [Signal(a, 0.0)]}, name="loser", stop="0.5")
    swing = Scripted([b], {4: [Signal(b, 1.0)]}, name="swing")
    engine.add_strategy(loser, timeframe="1h", capital=D(500))
    engine.add_strategy(swing, timeframe="1h", capital=D(500))
    # Tiefer Stop: grosse Position faellt, der Tagesverlust uebersteigt 1,5 %
    run(engine, ("1h", {a: make_candles([100, 100, 40, 40, 40, 40, 40], step=hour),
                        b: make_candles([10] * 7, step=hour)}))
    refused = conn.execute("SELECT reason FROM portfolio_decisions WHERE strategy = 'swing'").fetchall()
    assert len(refused) == 1 and "Tagesverlust" in refused[0][0]
    assert engine._position("swing", b) is None


def test_drawdown_of_15_percent_flattens_and_stops_until_a_human_resets():
    conn, engine = setup(max_open_risk="0.3", risk_per_trade_swing="0.2")
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}, stop="0.95"), timeframe="1d", capital=D(700))
    run(engine, {M: make_candles([100, 100, 10, 10, 10])})
    assert engine.risk.stopped and engine.halted
    assert engine._positions() == []
    assert StopFlags(conn).level() == "flatten"
    assert journal_entries(conn)[0]["exit_reason"] == "Notabschaltung"
    assert count(conn, "SELECT COUNT(*) FROM flatten_runs WHERE status = 'confirmed'") == 1


# --- Notabschaltung und Agenten ----------------------------------------------------------------

def test_kill_switch_closes_everything_and_stops_trading():
    conn, engine = setup(capital="2000")
    script = {0: [Signal(M, 0.5), Signal(E, 0.5)], 3: [Signal("XRP/EUR", 1.0)]}
    engine.add_strategy(Scripted([M, E, "XRP/EUR"], script), timeframe="1d", capital=D(1400))
    candles = {M: make_candles([100] * 6), E: make_candles([10] * 6), "XRP/EUR": make_candles([1] * 6)}
    run(engine, {m: c[:2] for m, c in candles.items()})
    assert len(engine._positions()) == 2
    engine.kill("Knopf", actor="admin")
    assert engine._positions() == [] and engine.halted
    assert engine.venue.open_orders(M) == [] and engine.venue.open_orders(E) == []
    assert engine.reconcile() == []
    run(engine, {m: c[2:] for m, c in candles.items()})
    assert engine._positions() == []                                  # neues Kaufsignal wird nicht gehandelt
    assert count(conn, "SELECT COUNT(*) FROM trades WHERE side = 'buy'") == 2


def test_agent_hook_errors_never_affect_trading():
    conn, engine = setup()
    seen = []

    def bad_hook(signal_id, slot, sig, context):
        seen.append((signal_id, sig.market, context["phase"]))
        raise RuntimeError("Agent abgestuerzt")

    engine.signal_hooks.append(bad_hook)
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=D(700))
    run(engine, {M: make_candles([100, 100, 100])})
    assert seen == [(1, M, "unbekannt")]
    assert engine._position("scripted", M) is not None
    assert count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'signal_hook_error'") == 1


def test_start_of_the_new_order_path_is_recorded_once():
    conn, engine = setup()
    engine.clock.t = 1_800_000_000
    first = engine.mark_start()
    engine.clock.t = 1_900_000_000
    assert engine.mark_start() == first == 1_800_000_000_000
    assert count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'orderpath_v11_start'") == 1
