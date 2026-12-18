"""Korrekturen aus der unabhaengigen Pruefung von Phase 3 (REVIEW-PHASE3.md). Je Fund mindestens ein Test, der
vor der Korrektur fehlschlug."""

import json
import uuid
from decimal import Decimal as D

import pytest

import tests.test_trading as T
from tests.conftest import HOUR, T0
from trady.core import db
from trady.core.costs import stop_fill_price
from trady.core.models import Candle, Side, Signal
from trady.trading import engine as engine_module
from trady.trading.exchange.paper_venue import PaperVenue
from trady.trading.ledger import LedgerError

M, E = "BTC/EUR", "ETH/EUR"
K1, S1, S2 = (str(uuid.UUID(int=n)) for n in (1, 2, 3))


def drive(engine, timeframe_ms, bars, offset_ms):
    """Wie ``replay``, aber der Durchlauf liegt ``offset_ms`` nach Eroeffnung und Schluss der Kerze, wie im Betrieb.
    ``bars``: Liste von {Markt: Kerze}."""
    for by_market in bars:
        ts = next(iter(by_market.values())).ts
        engine.clock.t = (ts + offset_ms) / 1000
        engine.on_open("1h", ts, {m: c.open for m, c in by_market.items()})
        engine.clock.t = (ts + timeframe_ms + offset_ms) / 1000
        engine.on_close("1h", ts, by_market, now=ts + timeframe_ms + offset_ms)


def stop_in_entry_candle():
    # Kerze 0: Signal. Kerze 1: Kauf zur Eroeffnung (100), Tief 80: der Stop (10 % unter Einstand) greift in derselben Kerze
    return [{M: Candle(T0, D(100), D(101), D(99), D(100), 10)},
            {M: Candle(T0 + HOUR, D(100), D(101), D(80), D(95), 10)},
            {M: Candle(T0 + 2 * HOUR, D(95), D(96), D(94), D(95), 10)}]


def engine_with(script, markets=(M,), **kw):
    conn, engine = T.setup(**kw)
    engine.add_strategy(T.Scripted(list(markets), script), timeframe="1h", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    return conn, engine


def journal(conn):
    return [tuple(r) for r in conn.execute("SELECT market, entry_ts, exit_ts, qty, entry_price, exit_price, pnl, pnl_pct,"
                                           " exit_reason FROM journal ORDER BY id").fetchall()]


# --- P3-F01: Stop in der Einstiegskerze, Durchlauf einige Sekunden nach Kerzenschluss ---------------------

@pytest.mark.parametrize("offset_ms", [1_000, 30_000, 59 * 60_000])
def test_p3_f01_stop_in_the_entry_candle_is_booked_when_the_tick_is_late(offset_ms, new_database):
    """Vorher: die Stop-Ausfuehrung trug den Kerzenbeginn und lag vor dem Kauf, das Transaktionsbuch lehnte ab,
    jeder weitere Durchlauf und jeder Neustart brach ab."""
    conn, engine = engine_with({0: [Signal(M, 1.0, "rein")]})
    drive(engine, HOUR, stop_in_entry_candle(), offset_ms)
    (trade,) = journal(conn)
    entry_ts, exit_ts = trade[1], trade[2]
    assert entry_ts == T0 + HOUR + offset_ms                      # Kauf zur Zeit des Durchlaufs
    assert entry_ts <= exit_ts < T0 + 2 * HOUR                    # Stop nie vor dem Kauf, aber in derselben Kerze
    assert trade[8] == "Stop-Loss an der Boerse"
    assert engine._positions() == [] and engine.venue.balances().get("BTC", D(0)) == 0
    assert engine.reconcile() == [] and engine.osm.flags.level() == "none"
    lot = conn.execute("SELECT acquired_ts, disposed_ts, holding_days FROM transaction_lots").fetchone()
    assert lot["acquired_ts"] <= lot["disposed_ts"] and lot["holding_days"] == 0

    # und ein Neustart auf dieser Datenbank laeuft durch
    again = T.build(db.connect())
    again.add_strategy(T.Scripted([M], {}), timeframe="1h", capital=D(1000))
    again.osm.start(quotes={"EUR"})
    assert again.reconcile() == []

    # Menge, Preise und Ergebnis sind dieselben wie bei einem Durchlauf genau zum Kerzenschluss (= Backtest)
    new_database()
    conn0, engine0 = engine_with({0: [Signal(M, 1.0, "rein")]})
    drive(engine0, HOUR, stop_in_entry_candle(), 0)
    (exact,) = journal(conn0)
    assert trade[3:8] == exact[3:8] and exact[1:3] == (T0 + HOUR, T0 + HOUR)


def test_p3_f01_paper_venue_never_fills_before_the_order_existed(conn):
    now = {"t": T0 + 30_000}
    v = PaperVenue(conn, T.COSTS, mode="paper", clock=lambda: now["t"])
    v.deposit("EUR", 1000)
    v.set_price(M, 100)
    buy = v.place(M, Side.BUY, "market", client_order_id=K1, operator_id=1, amount=D(1))
    stop = v.place(M, Side.SELL, "stopLoss", client_order_id=S1, operator_id=1, amount=D(1), trigger_price=D(90))
    bar = Candle(T0, D(100), D(101), D(80), D(95), 10)
    (fill,) = v.apply_bar(M, bar)
    assert fill.ts == T0 + 30_000 >= buy.fills[0].ts                 # die spaetere von Kerzenbeginn und Orderzeit
    assert fill.price == stop_fill_price(D(90), bar, T.COSTS)        # Preis wie im Backtest
    # eine Order aus einer frueheren Kerze wird weiter zum Kerzenbeginn ausgefuehrt
    v.deposit("BTC", 1)
    old = v.place(M, Side.SELL, "stopLoss", client_order_id=S2, operator_id=1, amount=D(1), trigger_price=D(90))
    (later,) = v.apply_bar(M, Candle(T0 + HOUR, D(95), D(96), D(85), D(88), 10))
    assert later.ts == T0 + HOUR and later.client_order_id == old.client_order_id and stop.client_order_id == S1


def test_p3_f01_saved_state_without_order_time_fills_at_candle_start(conn):
    """Zustand von vor der Korrektur: der Zeitpunkt der Order fehlt. Dann gilt der Kerzenbeginn, ausdruecklich."""
    now = {"t": T0 + 30_000}
    v = PaperVenue(conn, T.COSTS, mode="paper", clock=lambda: now["t"])
    v.deposit("BTC", 1)
    v.set_price(M, 100)
    v.place(M, Side.SELL, "stopLoss", client_order_id=S1, operator_id=1, amount=D(1), trigger_price=D(90))
    state = json.loads(conn.execute("SELECT state_json FROM sim_venue_state").fetchone()[0])
    assert state["orders"][0]["placed_ts"] == T0 + 30_000            # neu: steht im gespeicherten Zustand
    del state["orders"][0]["placed_ts"]
    conn.execute("UPDATE sim_venue_state SET state_json = ?", (json.dumps(state),))
    conn.commit()
    again = PaperVenue(conn, T.COSTS, mode="paper", clock=lambda: now["t"])
    (fill,) = again.apply_bar(M, Candle(T0, D(100), D(101), D(80), D(95), 10))
    assert fill.ts == T0


def test_p3_f01_an_unbookable_fill_pauses_and_reports_instead_of_stalling_the_bot(monkeypatch):
    """Die Ursache dahinter: EINE nicht buchbare Ausfuehrung legte den Bot ohne Kennzeichen lahm. Jetzt: Pause, eine
    Meldung, die uebrigen Positionen werden weiter gebucht, Abgleich und Notabschaltung laufen, und sobald die
    Buchung wieder geht, wird sie nachgeholt."""
    conn, engine = engine_with({0: [Signal(M, 0.5, "rein"), Signal(E, 0.5, "rein")]}, markets=(M, E))
    real = engine_module.book_fill

    def broken(conn_, **kw):
        if kw["market"] == M:
            raise LedgerError("Gebuehr in BNB statt EUR")
        return real(conn_, **kw)

    monkeypatch.setattr(engine_module, "book_fill", broken)

    def bars(i, price=100):
        return {m: Candle(T0 + i * HOUR, D(price), D(price + 1), D(price - 1), D(price), 10) for m in (M, E)}

    drive(engine, HOUR, [bars(0), bars(1), bars(2)], 30_000)          # bricht nicht ab
    assert [p["market"] for p in engine._positions()] == [E]          # ETH ist gebucht, BTC wartet
    assert engine.osm.flags.level() == "pause"
    told = [t for k, t in engine.alerts if "nicht buchbar" in t]
    assert len(told) == 1 and "BTC/EUR" in told[0] and "Gebuehr in BNB" in told[0]      # genau eine Meldung
    assert T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'booking_failed'") == 1
    engine.reconcile()                                                # bricht nicht mehr ab
    assert engine.osm.flags.level() == "pause"

    monkeypatch.setattr(engine_module, "book_fill", real)             # Ursache behoben: Buchung wird nachgeholt
    drive(engine, HOUR, [bars(3)], 30_000)
    assert sorted(p["market"] for p in engine._positions()) == [M, E]
    assert len([t for k, t in engine.alerts if "nicht buchbar" in t]) == 1
    assert engine.flatten("Test", actor="admin") == "confirmed" and engine._positions() == []


# --- P3-F11: Neustart waermt ab demselben Punkt auf wie der erste Start -------------------------------------

RSI_START = T0 + 300 * HOUR
RSI_HOURS = 1500


def _rsi_candles():
    import tests.test_runner as R
    full = R.SyntheticSource(start=T0, end=R.END, seed=4, max_limit=100_000)
    return {m: full.fetch_candles(m, "1h", T0, 100_000) for m in R.MARKETS}


def _hours_where_a_fresh_warmup_decides_differently():
    """Stunden, an denen ein RSI mit nur 65 Kerzen Vorlauf (altes Aufwaermen) ein anderes Ziel hat als der durchgehende."""
    import tests.test_runner as R
    from trady.core.strategies.mean_reversion import RsiMeanReversion

    candles = _rsi_candles()
    lead = candles[R.MARKETS[0]]
    first = min(i for i, c in enumerate(lead) if c.ts >= RSI_START - 65 * HOUR)
    n = min(len(c) for c in candles.values())

    def targets(strategy, i):
        return {x.market: x.target_weight for x in strategy.handle_bar(lead[i].ts, {m: candles[m][i] for m in R.MARKETS})}

    through, full = RsiMeanReversion(R.MARKETS), {}
    for i in range(first, n):
        full[i] = targets(through, i)
    out = []
    for r in range(first + 85, n - 30):
        fresh = RsiMeanReversion(R.MARKETS)
        for i in range(r - 65, r + 1):
            sig = targets(fresh, i)
        if sig != full[r] and RSI_START <= lead[r].ts < RSI_START + (RSI_HOURS - 50) * HOUR:
            out.append((lead[r].ts - RSI_START) // HOUR)
    return out


def _run_rsi(new_database, restarts):
    import tests.test_runner as R
    from trady.core.strategies.mean_reversion import RsiMeanReversion
    from trady.intelligence.dataset import Dataset
    from trady.intelligence.store import CandleStore
    from trady.research.engine import run_backtest
    from trady.trading.runner import LiveRunner

    def boot(conn, world):
        engine, notifier = R.engine_for(conn, world, strategies=[(RsiMeanReversion(R.MARKETS), D(1000))], **R.LOOSE)
        runner = LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier, clock=world.clock,
                            sleep=lambda s: None)
        runner.start()
        return runner

    new_database()
    conn = db.connect()
    world = R.World(RSI_START)
    runner = boot(conn, world)
    for i in range(RSI_HOURS):
        world.now += HOUR
        runner.tick()
        if i in restarts:
            conn.close()                       # Absturz: neuer Prozess, neue Verbindung, Aufwaermen, Abgleich
            conn = db.connect()
            runner = boot(conn, world)
            assert runner.engine.reconcile() == []
    paper = conn.execute("SELECT * FROM journal ORDER BY exit_ts, market").fetchall()
    cut = {m: [c for c in cs if c.ts <= world.now] for m, cs in _rsi_candles().items()}
    strategy = RsiMeanReversion(R.MARKETS)
    backtest = run_backtest(strategy, Dataset("s", "1h", cut, "dev"), R.COSTS, eval_start=RSI_START,
                            protective_stop=strategy.stop_distance(), sizing=T.sizing_of(runner.engine))
    return paper, backtest


def test_p3_f11_restarts_do_not_change_the_trades_of_rsi_reversion(new_database):
    """Vorher: nach einem Neustart waermte der Runner nur mit Vorlauf + 50 Kerzen auf. RSI (geglaettet) und der
    Zaehler der Haltedauer haengen vom Startpunkt ab, ``rsi_reversion`` entschied danach anders: ein Trade fehlte.
    Jetzt: dieselben Trades wie ohne Neustart und wie im Backtest, exakt, auch nach mehreren Neustarts genau an den
    Stellen, an denen das alte Aufwaermen abwich."""
    hours = _hours_where_a_fresh_warmup_decides_differently()
    assert len(hours) >= 3                                   # die Daten enthalten den Fall wirklich
    restarts = {hours[0] - 1, hours[len(hours) // 2] - 1, hours[-1] - 1}
    plain, backtest = _run_rsi(new_database, set())
    assert len(plain) >= 20
    T.assert_same_trades(plain, backtest)
    crashed, backtest_again = _run_rsi(new_database, restarts)
    T.assert_same_trades(crashed, backtest_again)
    assert [tuple(r)[2:] for r in crashed] == [tuple(r)[2:] for r in plain]         # alles ausser id und Konto


def test_p3_f11_the_warm_up_anchor_is_kept_until_the_strategy_changes(conn):
    engine = T.build(conn)
    engine.add_strategy(T.Scripted([M], {}), timeframe="1h", capital=D(1000))
    assert engine.warm_anchor("scripted", T0) == T0
    assert engine.warm_anchor("scripted", T0 + 500 * HOUR) == T0             # Neustart: derselbe Punkt
    assert T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'warm_anchor_set'") == 1

    again = T.build(db.connect())                                            # andere Parameter: andere Rechnung
    again.add_strategy(T.Scripted([M], {}, stop=D("0.2")), timeframe="1h", capital=D(1000))
    assert again.warm_anchor("scripted", T0 + 500 * HOUR) == T0 + 500 * HOUR
    assert T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'warm_anchor_set'") == 2


# --- Luecken der Tests, die die Pruefung Teil 2 per Mutation fand (M4, M8, M9) ----------------------------------

def test_p3_f01_nothing_is_booked_ahead_of_an_unbookable_fill_of_the_same_position(monkeypatch):
    """M4: Der Kauf ist nicht buchbar, danach verkauft der Stop. Der Verkauf darf nicht vor dem Kauf gebucht werden
    (sonst stuende ein Verkauf ohne Bestand im Buch); beide werden nachgeholt, in der richtigen Reihenfolge."""
    conn, engine = engine_with({0: [Signal(M, 1.0, "rein")]})
    real = engine_module.book_fill
    monkeypatch.setattr(engine_module, "book_fill",
                        lambda conn_, **kw: (_ for _ in ()).throw(LedgerError("kein Euro-Kurs")) if kw["side"] == "buy"
                        else real(conn_, **kw))
    bars = [{M: Candle(T0, D(100), D(101), D(99), D(100), 10)},
            {M: Candle(T0 + HOUR, D(100), D(101), D(99), D(100), 10)}]
    drive(engine, HOUR, bars, 30_000)                                   # Kauf ausgefuehrt, aber nicht buchbar
    # der Stop liegt noch nicht (keine Position im Buch): ein Verkauf an der Boerse von Hand, wie eine fremde Fuellung
    assert T.count(conn, "SELECT COUNT(*) FROM trades") == 0
    fills = conn.execute("SELECT f.fill_id, o.side FROM osm_fills f JOIN osm_orders o ON o.id = f.order_id ORDER BY f.id").fetchall()
    assert [f["side"] for f in fills] == ["buy"]
    # eine zweite Ausfuehrung derselben Position kommt dazu (hier: derselbe Kauf-Datensatz als Verkauf nachgebildet)
    conn.execute("INSERT INTO osm_orders (account_id, mode, client_order_id, strategy, market, side, order_type, purpose, qty,"
                 " state, filled, created_ts, updated_ts) SELECT account_id, mode, ?, strategy, market, 'sell', 'market', 'exit',"
                 " qty, 'filled', qty, created_ts + 1, updated_ts + 1 FROM osm_orders WHERE side = 'buy'", (S1,))
    conn.execute("INSERT INTO osm_fills (account_id, order_id, fill_id, ts, qty, price, fee, fee_currency)"
                 " SELECT account_id, (SELECT id FROM osm_orders WHERE client_order_id = ?), 'spaeter', ts + 60000, qty,"
                 " price, fee, fee_currency FROM osm_fills", (S1,))
    conn.commit()
    engine._sync()
    assert T.count(conn, "SELECT COUNT(*) FROM trades") == 0            # der Verkauf wird NICHT vorgezogen
    monkeypatch.setattr(engine_module, "book_fill", real)
    engine._sync()
    assert [r["side"] for r in conn.execute("SELECT side FROM trades ORDER BY id")] == ["buy", "sell"]


def test_p3_f11_each_strategy_warms_up_from_its_own_anchor(conn):
    """M9: zwei Strategien im selben Zeitrahmen mit verschiedenen Startpunkten. Jede sieht beim Aufwaermen nur die
    Kerzen ab ihrem eigenen Punkt, nicht ab dem fruehesten."""
    engine = T.build(conn, ranking=("a", "b"))
    early, late = T.Scripted([M], {}, name="a"), T.Scripted([M], {}, name="b")
    engine.add_strategy(early, timeframe="1h", capital=D(500))
    engine.add_strategy(late, timeframe="1h", capital=D(500))
    history = {M: [Candle(T0 + i * HOUR, D(100), D(101), D(99), D(100), 10) for i in range(10)]}
    engine.warm_up("1h", history, {"a": T0, "b": T0 + 6 * HOUR})
    assert (early.i, late.i) == (10, 4)


def test_p3_f11_a_restart_does_not_fetch_old_candles_again(new_database):
    """M8: Beim Neustart wird nur geholt, was seit der juengsten gespeicherten Kerze fehlt (hoechstens das Fenster des
    ersten Starts). Die alten Kerzen kommen aus dem eigenen Speicher: genau die, die die Strategie schon gesehen hat,
    und die Zahl der Abrufe an der Boerse waechst nicht mit der Betriebsdauer."""
    import tests.test_runner as R
    from trady.intelligence.store import CandleStore
    from trady.trading.runner import LiveRunner

    new_database()
    conn, world, engine, runner = R.build()
    start = world.now
    runner.start()
    for _ in range(400):
        world.now += HOUR
        runner.tick()
    old = world.now - 100 * HOUR                 # aelter als das Fenster, das ein Neustart noch holt
    conn.execute("UPDATE candles SET volume = volume + 1 WHERE timeframe = '1h' AND ts < ?", (old,))
    conn.commit()                                # Markierung: wuerde neu geholt, verschwaende sie wieder
    total = "SELECT COUNT(*), SUM(volume) FROM candles WHERE timeframe = '1h' AND ts < ?"
    before = tuple(conn.execute(total, (old,)).fetchone())
    assert before[0] > 500 and start < old
    asked = []
    fetch = world.fetch_candles
    world.fetch_candles = lambda market, timeframe, since, limit: asked.append(since) or fetch(market, timeframe, since, limit)
    conn.close()
    conn = db.connect()
    engine, notifier = R.engine_for(conn, world, **R.LOOSE)
    again = LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier, clock=world.clock,
                       sleep=lambda s: None)
    again.start()
    assert asked and min(asked) >= world.now - 71 * HOUR             # nur das juengste Fenster (Vorlauf 20 + 50)
    assert len(asked) == len(R.MARKETS)                              # ein Abruf je Markt, nach 400 Stunden Betrieb
    assert tuple(conn.execute(total, (old,)).fetchone()) == before     # alte Kerzen unveraendert aus dem Speicher
    assert engine.slots["sma_trend"].strategy.bars_seen == 70 + 400    # aufgewaermt ab dem Startpunkt des ersten Starts


# --- Hilfen fuer die Funde am Order-Weg (Tageskerzen, einstellbare Fehler der Boerse) ---------------------------

from tests.conftest import DAY, make_candles      # noqa: E402


def day(engine, c, *, open_=True, close=True):
    if open_:
        engine.clock.t = c.ts / 1000
        engine.on_open("1d", c.ts, {M: c.open})
    if close:
        engine.clock.t = (c.ts + DAY) / 1000
        engine.on_close("1d", c.ts, {M: c})


def daily(script, **kw):
    conn, engine = T.setup(**kw)
    engine.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    return conn, engine


def orders(conn):
    return [(r["purpose"], r["state"]) for r in conn.execute("SELECT purpose, state FROM osm_orders ORDER BY id")]


def stops_at_venue(engine, market=M):
    return [o for o in engine.venue.open_orders(market) if o.order_type == "stopLoss"]


# --- P3-F02: "unbekannt" wird im laufenden Betrieb geklaert -----------------------------------------------------

def test_p3_f02_a_sale_that_timed_out_is_resolved_and_the_position_gets_its_stop_back():
    """Vorher: Verkauf in Zeitueberschreitung (nie angekommen), der Stop war vorher storniert. Nachgefragt wurde nur
    beim Neustart: die Position blieb tagelang ohne Stop, der Abgleich meldete nichts."""
    cs = make_candles([100] * 8)
    conn, engine = daily({0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]})
    for c in cs[:3]:
        day(engine, c)
    engine.venue.fail_next("place", "timeout_lost")
    day(engine, cs[3], close=False)                       # Eroeffnung: Stop storniert, Verkauf -> Zeitueberschreitung
    assert orders(conn)[-1] == ("exit", "unknown") and stops_at_venue(engine) == []
    engine.clock.t += 120                                 # zwei Minuten spaeter: der regelmaessige Abgleich
    assert engine.reconcile() == []
    assert ("exit", "rejected") in orders(conn)           # nachgefragt: nie angekommen
    assert len(stops_at_venue(engine)) == 1               # die Position ist sofort wieder geschuetzt
    day(engine, cs[3], open_=False)                       # Kerzenschluss: Verkauf wird wiederholt
    day(engine, cs[4])
    assert engine._positions() == [] and engine.venue.balances().get("BTC", D(0)) == 0
    assert engine.reconcile() == [] and engine.osm.flags.level() == "none"


def test_p3_f02_a_buy_whose_answer_was_lost_is_booked_and_protected_without_a_restart():
    """Vorher: Kauf ausgefuehrt, Antwort verloren. Sechs Tage lang Coins an der Boerse, keine Position im Buch, kein
    Stop; der Abgleich pausierte nur."""
    cs = make_candles([100] * 4)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    engine.venue.fail_next("place", "timeout_done")
    day(engine, cs[1], close=False)
    assert orders(conn) == [("entry", "unknown")] and engine._positions() == []
    engine.clock.t += 30                                  # schon der naechste Durchlauf fragt nach
    assert engine.reconcile() == []
    assert len(engine._positions()) == 1 and len(stops_at_venue(engine)) == 1
    assert engine.osm.flags.level() == "none"


# --- P3-F03: jede Ablehnung wird gemeldet; ein abgelehnter Stop laesst keine Position ungeschuetzt --------------

def test_p3_f03_a_rejected_stop_alarms_pauses_and_closes_the_position():
    """Vorher: die Boerse lehnte den Stop ab (hier: Wert unter dem Mindestwert), niemand erfuhr es, bei jeder Kerze
    entstand eine neue abgelehnte Stop-Order, die Position blieb dauerhaft ohne Stop."""
    from trady.trading.exchange.base import MarketInfo

    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]}, info={M: MarketInfo(M, min_notional="45")})
    for c in cs[:5]:
        day(engine, c)
    stop_orders = [s for p, s in orders(conn) if p == "stop"]
    assert stop_orders == ["rejected"]                                   # ein Versuch, keine Flut neuer Stop-Orders
    told = [t for k, t in engine.alerts if "Stop" in t and "abgelehnt" in t]
    assert len(told) >= 1 and "BTC/EUR" in told[0] and "Mindestwert" in told[0]
    assert T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'stop_rejected'") == 1
    assert engine.osm.flags.level() == "pause"                           # keine neuen Einstiege
    assert engine._positions() == [] and engine.venue.balances().get("BTC", D(0)) == 0   # nie ohne Stop: verkauft
    assert ("flatten", "filled") in orders(conn)
    assert engine.reconcile() == []


def test_p3_f03_a_rejected_entry_is_reported_and_logged():
    cs = make_candles([100] * 3)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    engine.venue.fail_next("place", "reject")
    day(engine, cs[1])
    assert orders(conn) == [("entry", "rejected")]
    told = [t for k, t in engine.alerts if "lehnt" in t and "ab" in t]
    assert len(told) == 1 and "BTC/EUR" in told[0] and "entry" in told[0]
    assert T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'osm_order_rejected'") == 1


# --- P3-F05: ein genehmigter, nicht gesendeter Einstieg wird nie Tage spaeter nachgeholt -----------------------

def test_p3_f05_a_waiting_entry_expires_instead_of_going_out_days_later():
    """Vorher: Einstieg bei 100 genehmigt, Boerse fuenf Tage nicht erreichbar, danach ging die alte Order ohne neue
    Pruefung zu 116 raus."""
    cs = make_candles([100, 100, 104, 108, 112, 116, 120, 120, 120])
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    engine.venue.down = True
    for c in cs[1:6]:
        day(engine, c)
    engine.venue.down = False
    for c in cs[6:8]:
        day(engine, c)
    assert orders(conn) == [("entry", "cancelled")] and engine._positions() == []
    assert T.count(conn, "SELECT COUNT(*) FROM trades") == 0
    refused = conn.execute("SELECT reason FROM portfolio_decisions WHERE action = 'entry' AND NOT approved").fetchall()
    assert len(refused) == 1 and "verfallen" in refused[0][0]         # steht wie jede Entscheidung im Journal
    assert engine.osm.flags.level() == "none"


def test_p3_f05_a_short_delay_still_sends_the_entry():
    """Die Grenze ist dieselbe wie fuer veraltete Daten (zwei Kerzenlaengen): ein kurzer Aussetzer verwirft nichts."""
    cs = make_candles([100] * 5)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    engine.venue.fail_next("place", "unavailable", times=2)
    day(engine, cs[1], close=False)                                   # Senden scheitert: wartet
    assert orders(conn) == [("entry", "created")]
    engine.clock.t += 3600                                            # eine Stunde spaeter klappt es
    engine.on_open("1d", cs[1].ts, {M: cs[1].open})
    assert orders(conn)[0] == ("entry", "filled")


@pytest.mark.parametrize("halt", ["abgleich", "fehlerbremse", "glattstellung"])
def test_p3_f05_any_stop_flag_discards_waiting_entries(halt):
    """Vorher: nur ``KillSwitch.pause`` stornierte wartende Einstiege. Nach Pause durch den Abgleich oder nach /stop
    kaufte der Bot nach ``resume`` ohne neues Signal (entgegen der Klarstellung zu N7 vom 10.12.2026)."""
    cs = make_candles([100, 100, 104, 108, 112, 116, 120, 120])
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    engine.venue.fail_next("place", "unavailable", times=2)
    day(engine, cs[1], close=False)                                   # Senden scheitert: Order wartet in 'created'
    assert orders(conn) == [("entry", "created")]
    if halt == "glattstellung":
        engine.flatten("Telegram-Befehl /stop", actor="admin (telegram)")
    else:
        engine.osm.flags.set("pause", actor="osm" if halt == "fehlerbremse" else "reconcile", reason="Test")
    engine.clock.t += 60
    engine.on_open("1d", cs[1].ts, {M: cs[1].open})                   # der naechste Durchlauf
    assert orders(conn) == [("entry", "cancelled")]
    engine.resume("admin")
    for c in cs[2:6]:
        day(engine, c, open_=c is not cs[2])
    assert T.count(conn, "SELECT COUNT(*) FROM trades") == 0 and engine._positions() == []


# --- P3-F06: der Stop loest aus, bevor der entschiedene Verkauf gesendet ist -----------------------------------

def test_p3_f06_an_exit_for_a_position_the_stop_already_closed_is_dropped_without_pausing():
    """Vorher: Die Position war durch den Stop schon verkauft, die Verkaufsorder blieb fuer immer liegen, der Handel
    wurde fuer alle Strategien pausiert und ein Programmfehler gemeldet, obwohl nichts falsch lief."""
    cs = make_candles([100, 100, 100, 95, 80, 80, 80])
    conn, engine = daily({0: [Signal(M, 1.0)], 3: [Signal(M, 0.0)]})
    for c in cs[:4]:
        day(engine, c)                                    # Kerzenschluss 3: Ausstieg entschieden, wartet auf die Eroeffnung
    assert ("exit", "created") in orders(conn)
    # die Boerse loest den Stop aus, bevor der Verkauf gesendet ist
    engine.venue.apply_bar(M, Candle(cs[4].ts, D(85), D(85), D(84), D(84), 1))
    day(engine, cs[4])
    day(engine, cs[5])
    assert engine._positions() == [] and engine.venue.balances().get("BTC", D(0)) == 0
    assert orders(conn) == [("entry", "filled"), ("stop", "filled"), ("exit", "cancelled")]
    assert engine.osm.flags.level() == "none"                           # keine Pause: nichts lief falsch
    assert not [t for k, t in engine.alerts if "nicht gesendet" in t or "Programmfehler" in t]
    assert not engine.has_pending_market_orders("1d")                   # keine tote Order
    assert T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'osm_exit_obsolete'") == 1
    assert engine.reconcile() == []


def test_p3_f06_a_real_oversell_still_pauses(conn):
    """Die Bremse aus b) bleibt: ein Verkauf ueber dem Bestand einer offenen Position ist ein Programmfehler."""
    from trady.trading.exchange.simulated import SimulatedExchange
    from trady.trading.osm import OrderSpec, OrderStateManager

    venue = SimulatedExchange(balances={"EUR": 10_000}, slippage="0")
    venue.set_price(M, 100)
    alerts = []
    o = OrderStateManager(conn, venue, mode="dev", operator_id=7, max_orders_per_minute=10, alert=alerts.append)
    o.submit(OrderSpec("s", M, Side.BUY, "market", "entry", "k1", qty=D("1")))
    o.process()
    oid = o.submit(OrderSpec("s", M, Side.SELL, "market", "exit", "x1", qty=D("2")))
    o.process()
    assert conn.execute("SELECT state FROM osm_orders WHERE id = ?", (oid,)).fetchone()[0] == "created"
    assert o.flags.level() == "pause" and any("uebersteigen den Bestand" in a for a in alerts)


# --- P3-F07: die Fehlerbremse zaehlt nur Orders, die die Boerse erreicht haben ---------------------------------

def test_p3_f07_an_outage_with_waiting_orders_does_not_trip_the_order_brake():
    """Vorher: jeder Sendeversuch, der nie ankam, zaehlte als gesendete Order. Zwei wartende Orders und 45 Sekunden
    Boersenausfall genuegten fuer 'Fehlerbremse: vermutlich ein Programmfehler' und eine Pause."""
    conn, engine = T.setup()
    engine.add_strategy(T.Scripted([M, E], {0: [Signal(M, 0.5), Signal(E, 0.5)]}), timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    c0 = {M: make_candles([100, 100])[0], E: make_candles([50, 50])[0]}
    engine.clock.t = c0[M].ts / 1000
    engine.on_open("1d", c0[M].ts, {M: D(100), E: D(50)})
    engine.clock.t = (c0[M].ts + DAY) / 1000
    engine.on_close("1d", c0[M].ts, c0)
    engine.venue.down = True
    for _ in range(40):                                               # zehn Minuten Ausfall, ein Durchlauf alle 15 s
        engine.on_open("1d", c0[M].ts + DAY, {M: D(100), E: D(50)})
        engine.clock.t += 15
    assert engine.osm.flags.level() == "none"
    assert not [t for k, t in engine.alerts if "Fehlerbremse" in t]
    assert T.count(conn, "SELECT COUNT(*) FROM osm_fills") == 0
    engine.venue.down = False
    engine.on_open("1d", c0[M].ts + DAY, {M: D(100), E: D(50)})       # Boerse wieder da: beide Einstiege gehen raus
    assert sorted(p["market"] for p in engine._positions()) == [M, E]


def test_p3_f07_orders_that_reached_the_exchange_still_count(conn):
    """Die Bremse selbst bleibt: zehn Orders, die die Boerse erreicht haben, in 60 Sekunden."""
    from trady.trading.exchange.simulated import SimulatedExchange
    from trady.trading.osm import OrderSpec, OrderStateManager

    venue = SimulatedExchange(balances={"EUR": 10_000}, slippage="0")
    venue.set_price(M, 100)
    alerts = []
    o = OrderStateManager(conn, venue, mode="dev", operator_id=7, max_orders_per_minute=10, alert=alerts.append)
    venue.fail_next("place", "reject", times=3)                       # auch abgelehnte haben die Boerse erreicht
    for i in range(11):
        o.submit(OrderSpec("s", M, Side.BUY, "market", "entry", f"k{i}", qty=D("0.1")))
    o.process()
    assert o.flags.level() == "pause" and sum("Fehlerbremse" in a for a in alerts) == 1
    states = [r[0] for r in conn.execute("SELECT state FROM osm_orders ORDER BY id")]
    assert states.count("rejected") == 3 and states.count("filled") == 7 and states[-1] == "created"


# --- P3-F08: ein Stopp-Kennzeichen wird nie gesenkt, ausser durch die Freigabe eines Menschen -------------------

def test_p3_f08_reconcile_does_not_downgrade_a_running_flatten_to_pause():
    """Vorher: nach einer unvollstaendigen Glattstellung setzte der Abgleich bei einer Abweichung 'pause'. Der Runner
    stellte danach nicht weiter glatt, obwohl Bauplan H 'weitere Versuche bis zur Bestaetigung' verlangt."""
    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    for c in cs[:3]:
        day(engine, c)
    engine.venue.fail_next("place", "reject")                         # der Verkauf der Glattstellung scheitert
    assert engine.flatten("Telegram-Befehl /stop", actor="admin (telegram)") == "incomplete"
    assert engine.osm.flags.level() == "flatten"
    engine.venue.deposit("XRP", D("1"))                               # eine Abweichung im Abgleich
    assert engine.reconcile() != []
    assert engine.osm.flags.level() == "flatten" and engine._positions()     # der Runner stellt weiter glatt
    assert T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'stop_flag_kept'") >= 1
    engine.resume("admin")                                            # senken kann nur die Freigabe
    assert engine.osm.flags.level() == "none"


def test_p3_f08_flags_only_rise(conn):
    from trady.trading.osm import StopFlags

    flags = StopFlags(conn)
    flags.set("pause", actor="osm", reason="a")
    flags.set("flatten", actor="risk", reason="b")                    # anheben geht
    flags.set("pause", actor="reconcile", reason="c")                 # senken nicht
    assert flags.level() == "flatten"
    flags.set("none", actor="admin", reason="geprueft")
    assert flags.level() == "none"


# --- P3-F09: die Glattstellung haengt nicht mehr endlos an einer Order, die sich nicht stornieren laesst --------

def test_p3_f09_flatten_sells_the_holdings_even_if_one_order_cannot_be_cancelled():
    """Vorher: lehnte die Boerse eine Stornierung dauerhaft ab, wiederholte Schritt 3 ohne Ende und ohne Meldung. Der
    Verkauf begann nie, ``trady kill flatten`` kehrte nicht zurueck, das Protokoll nannte jede Runde 'storniert'."""
    from trady.core.models import OrderType
    from trady.trading.killswitch import KillSwitch

    conn, engine = T.setup(limit_ttl_bars=50)
    lim = Signal(E, 0.5, order_type=OrderType.LIMIT, limit_price=D(40))
    engine.add_strategy(T.Scripted([M, E], {0: [Signal(M, 0.5), lim]}), timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    btc, eth = make_candles([100] * 4), make_candles([50] * 4)
    for i in range(3):
        engine.clock.t = btc[i].ts / 1000
        engine.on_open("1d", btc[i].ts, {M: btc[i].open, E: eth[i].open})
        engine.clock.t = (btc[i].ts + DAY) / 1000
        engine.on_close("1d", btc[i].ts, {M: btc[i], E: eth[i]})
    assert engine._positions() and [o.order_type for o in engine.venue.open_orders(E)] == ["limit"]
    # die Boerse lehnt die Stornierung der ETH-Order ab, so oft die Glattstellung es versucht (20 Runden)
    engine.venue.fail_next("cancel", "reject", times=20)

    class Endless(Exception):
        pass

    rounds = {"n": 0}

    def sleep(seconds):
        rounds["n"] += 1
        if rounds["n"] > 200:
            raise Endless

    alerts = []
    ks = KillSwitch(engine.osm, quote="EUR", actor="admin (cli)", alert=alerts.append, sleep=sleep, price=engine.venue.price)
    result = ks.flatten("Notfall")                                    # kehrt zurueck
    assert rounds["n"] <= 40
    assert result.status == "incomplete" and "nicht storniert" in result.detail
    assert engine.venue.balances().get("BTC", D(0)) == 0              # die Bestaende sind trotzdem verkauft
    stuck = [a for a in alerts if "nicht storniert" in a]
    assert stuck and E in stuck[0]
    steps = [tuple(r) for r in conn.execute("SELECT step, ok FROM flatten_steps WHERE step = 3 ORDER BY id")]
    assert steps and not any(ok for _, ok in steps)                   # nichts als 'storniert' protokolliert, was es nicht ist
    assert engine.osm.flags.level() == "flatten"


# --- P3-F10: eine noch nicht abgerechnete Ausfuehrung wird nachgeholt -------------------------------------------

def test_p3_f10_an_unsettled_fill_is_booked_once_the_exchange_has_settled_it(conn):
    """Vorher: die Boerse meldete die Ausfuehrung zuerst ohne Gebuehr (noch nicht abgerechnet). Der Bot uebersprang sie,
    nannte die Order aber schon 'filled' und fragte nie wieder nach: die Ausfuehrung fehlte fuer immer im Buch."""
    from dataclasses import replace

    from trady.trading.exchange.simulated import SimulatedExchange
    from trady.trading.osm import OrderSpec, OrderStateManager

    venue = SimulatedExchange(balances={"EUR": 10_000}, slippage="0")
    venue.set_price(M, 100)
    real_place, real_get = venue.place, venue.get_order
    unsettled = lambda order: replace(order, fills=tuple(replace(f, fee=None) for f in order.fills))
    venue.place = lambda *a, **kw: unsettled(real_place(*a, **kw))    # erste Antwort: noch nicht abgerechnet
    venue.get_order = lambda *a, **kw: unsettled(real_get(*a, **kw))  # und beim ersten Nachfragen auch noch nicht
    alerts = []
    o = OrderStateManager(conn, venue, mode="dev", operator_id=7, max_orders_per_minute=10, alert=alerts.append)
    oid = o.submit(OrderSpec("s", M, Side.BUY, "market", "entry", "k1", qty=D("1")))
    o.process()
    state = lambda: conn.execute("SELECT state FROM osm_orders WHERE id = ?", (oid,)).fetchone()[0]
    assert state() != "filled" and o.position("s", M) == 0            # nicht fertig, solange die Buchung fehlt
    o.refresh()
    assert state() != "filled" and o.position("s", M) == 0
    venue.place, venue.get_order = real_place, real_get               # jetzt abgerechnet
    o.refresh()
    assert state() == "filled" and o.position("s", M) == 1
    assert o.reconcile() == [] and o.flags.level() == "none" and alerts == []


# --- P3-F04: der Stop waechst mit der Position ------------------------------------------------------------------

def test_p3_f04_the_stop_grows_when_a_limit_entry_fills_in_parts():
    """Vorher: nach der ersten Teilausfuehrung lag ein Stop ueber die halbe Menge. Kam der Rest, blieb der Stop, wie er
    war: die halbe Position war ungeschuetzt, der Abgleich sah nichts."""
    from trady.core.models import OrderType

    lim = Signal(M, 1.0, order_type=OrderType.LIMIT, limit_price=D(100))
    cs = [Candle(T0, D(100), D(101), D("99.5"), D(100), 10),
          Candle(T0 + DAY, D(100), D(101), D(99), D(100), 10),          # Limit 100 wird durchhandelt: erste Haelfte
          Candle(T0 + 2 * DAY, D(100), D(101), D(99), D(100), 10),      # Rest
          Candle(T0 + 3 * DAY, D(100), D(101), D("99.5"), D(100), 10)]
    conn, engine = daily({0: [lim]}, limit_ttl_bars=5)
    day(engine, cs[0])
    engine.venue.partial_next("0.5")
    for c in cs[1:]:
        day(engine, c)
    pos = engine._positions()[0]
    assert T.count(conn, "SELECT COUNT(*) FROM osm_fills f JOIN osm_orders o ON o.id = f.order_id WHERE o.purpose = 'entry'") == 2
    stops = stops_at_venue(engine)
    assert len(stops) == 1 and stops[0].amount == pos["qty"]            # genau ein Stop, ueber die ganze Position
    assert stops[0].trigger_price == pos["stop_price"]
    assert engine.reconcile() == [] and engine.osm.flags.level() == "none"


# --- P3-F12: der Vergleich Paper gegen Backtest ohne die blinden Stellen ----------------------------------------

def _by_ts(candles):
    out = {}
    for m, cs in candles.items():
        for c in cs:
            out.setdefault(c.ts, {})[m] = c
    return [out[ts] for ts in sorted(out)]


def _drive_tf(engine, timeframe, step_ms, bars, offset_ms):
    engine.set_reserve("EUR", engine.venue.balances()["EUR"] - engine.initial_capital() + engine.reserve("EUR"))
    for by_market in bars:
        ts = next(iter(by_market.values())).ts
        engine.clock.t = (ts + offset_ms) / 1000
        engine.on_open(timeframe, ts, {m: c.open for m, c in by_market.items()})
        engine.clock.t = (ts + step_ms + offset_ms) / 1000
        engine.on_close(timeframe, ts, by_market, now=ts + step_ms + offset_ms)


@pytest.mark.parametrize("name", ["sma_trend", "breakout", "rsi_reversion"])
def test_p3_f12_paper_matches_the_backtest_when_the_tick_comes_30_seconds_late(name):
    """Vorher liefen alle Vergleichstests genau zum Kerzenschluss, und ``rsi_reversion`` (die meisten Trades im
    Betrieb) stand in keinem. Im Betrieb kommt der Durchlauf Sekunden spaeter: Menge, Preise und Ergebnis muessen
    exakt bleiben, die Zeit liegt hoechstens um diesen Abstand spaeter (nie frueher, nie in einer anderen Kerze)."""
    from trady.core.strategies.breakout import Breakout
    from trady.core.strategies.mean_reversion import RsiMeanReversion
    from trady.intelligence.dataset import Dataset
    from trady.intelligence.sources import SyntheticSource
    from trady.research.engine import run_backtest
    from trady.trading.exchange.base import MarketInfo

    offset = 30_000
    if name == "rsi_reversion":
        timeframe, step = "1h", HOUR
        factory = lambda: RsiMeanReversion(T.MARKETS)
        src = SyntheticSource(start=T0, end=T0 + 1500 * HOUR, seed=4, max_limit=100_000)
        candles = {m: src.fetch_candles(m, "1h", T0, 100_000) for m in T.MARKETS}
    else:
        timeframe, step = "1d", DAY
        factory = {"sma_trend": lambda: T.SmaTrend(T.MARKETS, fast=10, slow=30),
                   "breakout": lambda: Breakout(T.MARKETS, entry_lookback=15, exit_lookback=7)}[name]
        candles = T.synthetic()
    info = {m: MarketInfo(m, qty_decimals=4) for m in T.MARKETS}
    conn, engine = T.setup(info=info, caps=(D("0.20"), D("0.20")), ranking=(name,))
    engine.add_strategy(factory(), timeframe=timeframe, capital=D(1000))
    _drive_tf(engine, timeframe, step, _by_ts(candles), offset)
    backtest = run_backtest(factory(), Dataset("s", timeframe, candles, "dev"), T.COSTS, initial_capital=1000,
                            protective_stop=factory().stop_distance(), sizing=T.sizing_of(engine))
    paper = conn.execute("SELECT * FROM journal ORDER BY exit_ts, market").fetchall()
    assert len(paper) > 5
    late = T.assert_same_trades(paper, backtest, late_ms=offset)       # Geld exakt, Zeit hoechstens 30 s spaeter
    assert late > 0
    assert engine.reconcile() == [] and engine.osm.flags.level() == "none"


def test_p3_f12_gap_stop_stop_in_entry_candle_and_limit_orders_match_the_backtest():
    """Vorher kam in keinem Vergleich ein Stop mit Kursluecke, ein Stop in der Einstiegskerze oder eine Limit-Order
    vor: eine Abweichung nur auf der Paper-Seite (Stop bei Kursluecke, Limit-Regel) liess alle Vergleichstests gruen.
    Hier alle drei Faelle in einem Lauf, 30 s nach Kerzenschluss, exakt gegen den Backtest.

    Nicht abgedeckt und offen (docs/OFFENE-PUNKTE.md, "Limit-Ausstieg"): ein Limit-AUSSTIEG. Der Order-Weg verkauft
    ihn sofort als Market-Order, der Backtest wartet auf das Limit. Die Paper-Strategien handeln mit Market-Orders."""
    from trady.core.models import OrderType
    from trady.intelligence.dataset import Dataset
    from trady.research.engine import run_backtest

    def c(i, o, h, l, cl):
        return Candle(T0 + i * DAY, D(o), D(h), D(l), D(cl), 10)

    candles = {M: [
        c(0, 100, 101, 99, 100),      # Signal: Einstieg (Market)
        c(1, 100, 101, 99, 100),      # Kauf zur Eroeffnung
        c(2, 80, 82, 78, 81),         # Kursluecke unter den Stop (90): Ausfuehrung zur schlechteren Eroeffnung
        c(3, 81, 82, 80, 81),         # Signal: Einstieg
        c(4, 81, 82, 60, 70),         # Kauf zur Eroeffnung, Stop in derselben Kerze
        c(5, 70, 71, 69, 70),         # Signal: Limit-Einstieg bei 68
        c(6, 70, 71, 68, 69),         # Limit nur beruehrt: keine Ausfuehrung
        c(7, 69, 70, 66, 67),         # Limit durchhandelt: Ausfuehrung zu 68
        c(8, 67, 75, 67, 74),         # Signal: Ausstieg (Market)
        c(9, 74, 76, 73, 75),         # Verkauf zur Eroeffnung
        c(10, 75, 79, 74, 78),
    ]}
    script = {0: [Signal(M, 1.0, "rein")], 2: [Signal(M, 0.0, "raus")], 3: [Signal(M, 1.0, "wieder rein")],
              4: [Signal(M, 0.0, "raus")],
              5: [Signal(M, 1.0, "Limit rein", order_type=OrderType.LIMIT, limit_price=D(68))],
              8: [Signal(M, 0.0, "raus")]}
    conn, engine = T.setup(limit_ttl_bars=5)
    engine.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    _drive_tf(engine, "1d", DAY, _by_ts(candles), 30_000)
    backtest = run_backtest(T.Scripted([M], script), Dataset("s", "1d", candles, "dev"), T.COSTS, initial_capital=1000,
                            protective_stop=D("0.1"), sizing=T.sizing_of(engine), limit_ttl_bars=5)
    paper = conn.execute("SELECT * FROM journal ORDER BY exit_ts, market").fetchall()
    assert len(paper) == 3 and backtest.stops == 2
    T.assert_same_trades(paper, backtest, late_ms=30_000)
    by_entry = sorted(paper, key=lambda e: e["entry_ts"])
    # die drei Faelle kommen wirklich vor
    gap, same_candle, limit = by_entry
    assert gap["exit_reason"] == "Stop-Loss an der Boerse" and gap["exit_price"] < D(80)        # zur Eroeffnung 80, nicht zu 90
    assert same_candle["exit_reason"] == "Stop-Loss an der Boerse"
    assert same_candle["entry_ts"] // DAY == same_candle["exit_ts"] // DAY
    assert limit["entry_price"] > D(68) and limit["entry_ts"] // DAY == (T0 + 7 * DAY) // DAY    # 68 plus Gebuehr, in Kerze 7
    assert limit["exit_ts"] // DAY == (T0 + 9 * DAY) // DAY
    assert engine.reconcile() == []


def test_p3_f12_the_daily_comparison_also_compares_the_number_of_trades(new_database):
    """Vorher verglich der taegliche Abgleich nur das mittlere Ergebnis je Trade: ein fehlender Trade (wie nach dem
    Neustart in P3-F11) verschwand im Mittelwert, und ohne einen einzigen Paper-Trade wurde gar nicht verglichen."""
    import tests.test_runner as R
    from trady.intelligence.store import CandleStore
    from trady.research.compare import compare_paper_to_backtest

    new_database()
    conn, world, engine, runner = R.build()
    runner.start()
    for _ in range(400):
        world.now += HOUR
        runner.tick()
    factories = {"sma_trend": lambda: R.SmaTrend(R.MARKETS, fast=5, slow=20)}
    told = []
    compare = lambda: compare_paper_to_backtest(engine, CandleStore(conn, full_access="trading"), "synthetic", factories,
                                                R.COSTS, notify=lambda kind, text: told.append(text))
    (dev,) = compare()
    assert not dev.flagged and dev.paper_trades == dev.backtest_trades > 5 and told == []

    # Drei Paper-Trades fehlen, das mittlere Ergebnis je Trade bleibt dabei in der Toleranz
    conn.execute("ALTER TABLE journal DISABLE TRIGGER USER")         # nur im Test: das Tagebuch ist sonst unveraenderbar
    ids = [r[0] for r in conn.execute("SELECT id FROM journal ORDER BY ABS(pnl_pct - (SELECT AVG(pnl_pct) FROM journal)) LIMIT 3")]
    conn.execute("DELETE FROM journal WHERE id = ANY(?)", (ids,))
    conn.commit()
    (dev,) = compare()
    assert abs(dev.gap) < 0.02                                         # der Mittelwert allein haette nichts gemerkt
    assert dev.flagged and dev.backtest_trades - dev.paper_trades == 3
    assert len(told) == 1 and f"bei {dev.paper_trades} Trades" in told[0] and f"bei {dev.backtest_trades} Trades" in told[0]

    conn.execute("DELETE FROM journal")                                # gar kein Paper-Trade: wird trotzdem verglichen
    conn.commit()
    (dev,) = compare()
    assert dev.flagged and dev.paper_trades == 0


# --- P3-F13: Kurssprung-Schutz, dieselbe Funktion in Backtest und Order-Weg -------------------------------------

def _jump_candles(change):
    close = D(100) * (1 + D(change))
    return [Candle(T0, D(100), D(101), D(99), D(100), 10),
            Candle(T0 + DAY, D(100), max(D(100), close), min(D(100), close), close, 10),   # die Signalkerze
            Candle(T0 + 2 * DAY, D(100), D(101), D(99), D(100), 10),                       # Eroeffnung wieder bei 100
            Candle(T0 + 3 * DAY, D(100), D(101), D(99), D(100), 10)]


@pytest.mark.parametrize("change, allowed", [("-0.50", False), ("0.16", False), ("-0.16", False), ("0.15", True),
                                             ("-0.15", True), ("0.02", True)])
def test_p3_f13_no_entry_after_an_unusual_price_jump_in_order_path_and_backtest_alike(change, allowed):
    """Bauplan 7: 'keine Trades bei ... ungewoehnlich grossen Kurssprüngen'. Vorher ersatzlos entfallen: nach einer
    Kerze mit -50 % wurde gekauft, und springt der Kurs zurueck, lag das Risiko bei 0,94 % statt 0,5 %.
    Grenze 15 % je Kerze ([risk] max_price_jump), in beide Richtungen. Backtest und Order-Weg entscheiden gleich."""
    from trady.intelligence.dataset import Dataset
    from trady.research.engine import run_backtest

    cs = _jump_candles(change)
    script = {1: [Signal(M, 1.0, "Kauf nach der Kerze")]}
    conn, engine = T.setup(caps=(D("0.20"), D("0.20")))
    engine.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    T.run(engine, {M: cs})
    decision = conn.execute("SELECT approved, reason FROM portfolio_decisions WHERE action = 'entry'").fetchone()
    backtest = run_backtest(T.Scripted([M], script), Dataset("s", "1d", {M: cs}, "dev"), T.COSTS, initial_capital=1000,
                            protective_stop=D("0.1"), sizing=T.sizing_of(engine))
    bought = [f for f in backtest.fills if f.side is Side.BUY]
    assert bool(decision["approved"]) is allowed and bool(engine._positions()) is allowed
    assert bool(bought) is allowed                                    # der Backtest entscheidet genauso
    if not allowed:
        assert "Kurssprung" in decision["reason"] and "15%" in decision["reason"]
        assert [r[2] for r in backtest.refusals] == [decision["reason"]]      # derselbe Grund aus derselben Funktion
    else:
        assert backtest.refusals == []


def test_p3_f13_the_guard_is_one_shared_function_and_the_limit_is_required():
    from trady.core.sizing import price_jump_refusal
    from trady.research.engine import ENGINE_VERSION, Sizing

    assert price_jump_refusal(D("0.2"), D("0.15")) and price_jump_refusal(D("-0.2"), D("0.15"))
    assert price_jump_refusal(D("0.15"), D("0.15")) is None and price_jump_refusal(D(0), D("0.15")) is None
    with pytest.raises(ValueError):
        price_jump_refusal(D("0.2"), D(0))                            # eine Grenze von 0 liesse nie einen Einstieg zu
    with pytest.raises(TypeError):
        Sizing(None, None)                                            # ohne Grenze fuer den Kurssprung gibt es keine Groesse
    with pytest.raises(TypeError):
        T.TradingEngine(None, None, None, None, costs=T.COSTS, quote="EUR")     # der Order-Weg ebenso
    assert ENGINE_VERSION == 3                                        # die Rechnung des Backtests hat sich geaendert


def test_p3_f03_a_failed_protective_sale_is_retried_every_candle_and_reported():
    """Luecke der ersten Korrektur: wird nach dem abgelehnten Stop auch der Schutzverkauf abgelehnt, blieb die Position
    ohne Stop und ohne weiteren Versuch. Jetzt: je Kerze ein neuer Versuch, und eine eigene Meldung."""
    from trady.trading.exchange.base import MarketInfo

    cs = make_candles([100] * 7)
    conn, engine = daily({0: [Signal(M, 1.0)]}, info={M: MarketInfo(M, min_notional="45")})
    day(engine, cs[0])
    day(engine, cs[1], close=False)                                   # Kauf
    assert ("stop", "rejected") in orders(conn)                       # Stop unter dem Mindestwert: abgelehnt
    engine.venue.fail_next("place", "reject", times=2)                # und die ersten zwei Schutzverkaeufe ebenso
    day(engine, cs[1], open_=False)                                   # 1. Schutzverkauf abgelehnt
    day(engine, cs[2])                                                # 2. zum naechsten Kerzenschluss auch
    assert len(engine._positions()) == 1
    told = [t for k, t in engine.alerts if "Schutzverkauf" in t and "gescheitert" in t]
    assert len(told) == 1 and "ohne Stop" in told[0]                  # einmal gemeldet, nicht je Versuch
    day(engine, cs[3])                                                # naechste Kerze: neuer Versuch gelingt
    assert engine._positions() == [] and engine.venue.balances().get("BTC", D(0)) == 0
    sales = [s for p, s in orders(conn) if p == "flatten"]
    assert sales.count("rejected") == 2 and sales[-1] == "filled" and len(sales) == 3
    assert engine.osm.flags.level() == "pause"


# --- Runde 2, P3-N02: wartende Verkaufsorders der Glattstellung ueberleben die Freigabe nicht --------------------

def _flatten_like_the_runner(engine, rounds=8):
    """/stop, danach wie der Runner: Glattstellung in jedem Durchlauf (15 s), solange Kennzeichen und Position."""
    results = [engine.flatten("Telegram-Befehl /stop", actor="admin (telegram)")]
    for i in range(1, rounds + 1):
        engine.clock.t += 15
        if engine.osm.flags.level() == "flatten" and engine._positions():
            results.append(engine.flatten("Stopp-Kennzeichen Glattstellen"))
        if i % 4 == 0:
            engine.reconcile()
    return results


def test_p3_n02_waiting_flatten_orders_never_sell_the_next_position():
    """Vorher: war der Markt bei /stop durch eine Order mit unbekanntem Ergebnis blockiert, legte jeder Durchlauf der
    Glattstellung eine neue Verkaufsorder an, die liegen blieb. Nach der Freigabe verkaufte eine davon sofort den
    naechsten Kauf ('Notabschaltung'), der Rest lag ohne Stop an der Boerse, weitere warteten."""
    cs = make_candles([100, 100, 100, 100, 100, 90, 90, 90, 90, 90])
    conn, engine = daily({0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)], 5: [Signal(M, 1.0)]})
    for c in cs[:3]:
        day(engine, c)
    engine.venue.fail_next("place", "timeout_lost")
    day(engine, cs[3], close=False)                       # Verkauf -> Zeitueberschreitung: unbekannt, Markt blockiert
    assert orders(conn)[-1] == ("exit", "unknown")
    results = _flatten_like_the_runner(engine)
    assert results[-1] == "confirmed" and engine._positions() == []
    waiting = [o for o in orders(conn) if o[1] == "created"]
    assert waiting == []                                  # nichts wartet mehr, schon vor der Freigabe
    # je Markt und Strategie lag nie mehr als eine wartende Verkaufsorder der Glattstellung
    assert T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'osm_stale_order_discarded'") >= 1

    engine.resume("admin", "geprueft")
    day(engine, cs[3], open_=False)
    for c in cs[4:7]:
        day(engine, c)                                    # Kerzenschluss 5: neues Signal, Eroeffnung 6: Kauf
    (pos,) = engine._positions()
    assert engine.venue.balances()["BTC"] == pos["qty"]                 # die neue Position ist ganz da
    stops = stops_at_venue(engine)
    assert len(stops) == 1 and stops[0].amount == pos["qty"]           # und geschuetzt
    assert engine.osm.flags.level() == "none"
    assert T.count(conn, "SELECT COUNT(*) FROM trades WHERE side = 'sell'") == 1      # nur der Verkauf der Glattstellung
    assert engine.reconcile() == []


def test_p3_n02_resume_discards_whatever_the_flatten_left_waiting():
    """Auch ohne bestaetigte Glattstellung: die Freigabe durch den Menschen verwirft wartende Verkaufsorders der
    Notabschaltung und wartende Stops ohne Position. Ein Stop MIT Position bleibt."""
    from trady.trading.osm import OrderSpec

    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    for c in cs[:3]:
        day(engine, c)
    osm = engine.osm
    osm.flags.set("flatten", actor="admin", reason="Test")
    dead = osm.submit(OrderSpec("scripted", M, Side.SELL, "market", "flatten", "run9-scripted", qty=D("0.1")))
    ghost = osm.submit(OrderSpec("niemand", E, Side.SELL, "stopLoss", "stop", "alt", qty=D("1"), trigger_price=D(5)))
    state = lambda oid: conn.execute("SELECT state FROM osm_orders WHERE id = ?", (oid,)).fetchone()[0]
    assert (state(dead), state(ghost)) == ("created", "created")
    engine.resume("admin", "geprueft")
    assert (state(dead), state(ghost)) == ("cancelled", "cancelled")
    assert len(stops_at_venue(engine)) == 1 and len(engine._positions()) == 1      # Position und ihr Stop bleiben


# --- Runde 2, P3-N01: ein Stop, der nie ankam, ist keine Ablehnung ----------------------------------------------

def _lose_stop_placements(engine, times):
    """Das Setzen des Stops laeuft ``times`` mal in eine Zeitueberschreitung und kommt nicht an."""
    from trady.trading.exchange.venue import VenueTimeout

    real, left = engine.venue.place, {"n": times}

    def place(market, side, order_type, **kw):
        if order_type == "stopLoss" and left["n"] > 0:
            left["n"] -= 1
            raise VenueTimeout("Zeitueberschreitung (Anfrage nicht angekommen)")
        return real(market, side, order_type, **kw)

    engine.venue.place = place


def test_p3_n01_a_stop_that_never_arrived_is_placed_again_instead_of_selling_the_position():
    """Vorher (durch das Zusammenspiel von P3-F02 und P3-F03): eine einzige Zeitueberschreitung beim Setzen des Stops
    galt nach 60 s als Ablehnung durch die Boerse. Die Position wurde zum Markt verkauft, der Handel pausiert und eine
    Ablehnung gemeldet, die es nie gab."""
    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    _lose_stop_placements(engine, 1)
    day(engine, cs[1], close=False)                       # Kauf; Stop -> Zeitueberschreitung, nie angekommen
    assert orders(conn)[-1] == ("stop", "unknown") and stops_at_venue(engine) == []
    engine.clock.t += 61                                  # nach der Wartezeit fragt der Abgleich nach
    assert engine.reconcile() == []
    (pos,) = engine._positions()
    stops = stops_at_venue(engine)
    assert len(stops) == 1 and stops[0].amount == pos["qty"]            # neuer Stop, Position bleibt
    assert engine.osm.flags.level() == "none"                           # keine Pause
    assert [s for p, s in orders(conn) if p == "stop"] == ["rejected", "acknowledged"]
    assert ("flatten", "filled") not in orders(conn) and not [p for p, _ in orders(conn) if p == "flatten"]
    assert not [t for k, t in engine.alerts if "abgelehnt" in t]        # keine Meldung ueber eine Ablehnung
    assert T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'stop_resent'") == 1


def test_p3_n01_two_lost_stops_in_a_row_still_close_the_position():
    """Kommt auch der zweite Versuch nicht an, gilt wieder: keine Position ohne Stop. Alarm, Pause, Verkauf."""
    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    _lose_stop_placements(engine, 2)
    day(engine, cs[1], close=False)
    for _ in range(4):
        engine.clock.t += 61
        engine.reconcile()
    assert engine._positions() == [] and engine.venue.balances().get("BTC", D(0)) == 0
    assert engine.osm.flags.level() == "pause"
    told = [t for k, t in engine.alerts if "Stop" in t and "nicht angekommen" in t]
    assert len(told) == 1 and "zweimal" in told[0]


def test_p3_n01_a_real_rejection_is_still_treated_as_one():
    """Unveraendert (P3-F03): lehnt die Boerse den Stop wirklich ab, wird sofort verkauft und pausiert."""
    from trady.trading.exchange.base import MarketInfo

    cs = make_candles([100] * 4)
    conn, engine = daily({0: [Signal(M, 1.0)]}, info={M: MarketInfo(M, min_notional="45")})
    for c in cs[:3]:
        day(engine, c)
    assert engine._positions() == [] and engine.osm.flags.level() == "pause"
    assert [s for p, s in orders(conn) if p == "stop"] == ["rejected"]


# --- Runde 2: Sperre fuer Limit-Strategien, bis der Limit-Ausstieg entschieden ist ------------------------------

def test_limit_strategies_are_refused_by_the_order_path_until_the_limit_exit_is_decided(conn):
    """Offener Punkt 'Limit-Ausstieg' (docs/OFFENE-PUNKTE.md): bei einem Limit-Ausstieg verkauft der Order-Weg sofort
    als Market-Order, der Backtest wartet auf das Limit. Vorher gab es keine technische Sperre: eine Strategie mit
    ``order_type = "limit"`` liess sich in den Paper-Betrieb nehmen und haette anders gehandelt als ihre Validation."""
    from trady.core.strategies.regime_gate import RegimeGate

    engine = T.build(conn)
    with pytest.raises(ValueError, match="Limit-Orders"):
        engine.add_strategy(T.SmaTrend(T.MARKETS, order_type="limit"), timeframe="1d", capital=D(500))
    assert engine.slots == {}
    wrapped = RegimeGate(T.Breakout(T.MARKETS, order_type="limit"))            # auch hinter einem Filter
    with pytest.raises(ValueError, match="Limit-Orders"):
        engine.add_strategy(wrapped, timeframe="1d", capital=D(500))
    engine.add_strategy(T.SmaTrend(T.MARKETS), timeframe="1d", capital=D(500))  # Market-Orders: wie bisher
    assert list(engine.slots) == ["sma_trend"]
    assert T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'limit_strategy_refused'") == 2


def test_p3_n02_a_protective_sale_discarded_by_the_release_is_not_reported_as_failed():
    """Zusammenspiel von P3-N02 und P3-F03: wartet der Schutzverkauf nach einem abgelehnten Stop noch (Boerse nicht
    erreichbar) und gibt der Nutzer frei, wird er verworfen. Das ist kein gescheiterter Verkauf: keine falsche
    Meldung, und zur naechsten Kerze wird neu verkauft."""
    from trady.trading.exchange.base import MarketInfo

    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]}, info={M: MarketInfo(M, min_notional="45")})
    day(engine, cs[0])
    day(engine, cs[1], close=False)                                   # Kauf; der Stop wird abgelehnt (Mindestwert)
    engine.venue.down = True
    day(engine, cs[1], open_=False)                                   # Schutzverkauf angelegt, aber nicht sendbar
    assert ("flatten", "created") in orders(conn)
    engine.resume("admin", "geprueft")                                # Freigabe verwirft die wartende Order
    assert ("flatten", "cancelled") in orders(conn)
    engine.venue.down = False
    day(engine, cs[2])
    day(engine, cs[3])
    assert not [t for k, t in engine.alerts if "Schutzverkauf gescheitert" in t]
    assert engine._positions() == [] and engine.venue.balances().get("BTC", D(0)) == 0
