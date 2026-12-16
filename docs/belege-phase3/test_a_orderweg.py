"""Belege zu Teil A (Order-Weg). Jeder Test zeigt das HEUTIGE Verhalten (er ist gruen, wenn der Fund besteht) und
druckt die Zahlen. Aufruf im Checkout:
    .venv/bin/python -m pytest -p tests.conftest -p no:cacheprovider -s -q <diese Datei>
Boerse: PaperVenue (erbt die einstellbaren Fehler der simulierten Boerse: fail_next, partial_next, down)."""
from dataclasses import replace
from decimal import Decimal as D

import tests.test_trading as T
from tests.conftest import DAY, T0, make_candles
from trady.core.models import Candle, OrderType, Signal
from trady.trading.exchange.simulated import SimulatedExchange

M = "BTC/EUR"


def step(engine, c, *, open_=True, close=True):
    if open_:
        engine.clock.t = c.ts / 1000
        engine.on_open("1d", c.ts, {M: c.open})
    if close:
        engine.clock.t = (c.ts + DAY) / 1000
        engine.on_close("1d", c.ts, {M: c})


def start(script, **kw):
    conn, engine = T.setup(**kw)
    engine.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    return conn, engine


def orders(conn):
    return [(r["purpose"], r["state"]) for r in conn.execute("SELECT purpose, state FROM osm_orders ORDER BY id")]


def stops_at_venue(engine):
    return [o for o in engine.venue.open_orders(M) if o.order_type == "stopLoss"]


# --- P3-F02: "unbekannt" wird im laufenden Betrieb nie geklaert -------------------------------------------------

def test_exit_with_timeout_leaves_the_position_without_stop_until_a_restart():
    """Verkauf (Signal) -> Stop wird unmittelbar vorher storniert -> Verkauf laeuft in eine Zeitueberschreitung und ist
    NICHT angekommen. Danach: Order 'unknown', Markt blockiert, Position an der Boerse OHNE Stop. Kein Durchlauf und
    kein regelmaessiger Abgleich fragt nach (resolve_unknown wird nur in osm.start und in der Notabschaltung gerufen)."""
    cs = make_candles([100] * 12)
    conn, engine = start({0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]})
    for c in cs[:3]:
        step(engine, c)
    assert len(stops_at_venue(engine)) == 1
    engine.venue.fail_next("place", "timeout_lost")
    step(engine, cs[3])                                   # Eroeffnung: Stop storniert, Verkauf -> Zeitueberschreitung
    seen = []
    for c in cs[4:11]:                                    # sieben weitere Tage, jeder mit Abgleich wie im Runner
        step(engine, c)
        engine.clock.t += 120
        seen.append((len(engine._positions()), len(stops_at_venue(engine)), engine.reconcile(), engine.osm.flags.level()))
    print("\n[F02] Orders:", orders(conn))
    print("[F02] je Tag (Positionen, Stops an der Boerse, Abgleich, Kennzeichen):", seen)
    print("[F02] Boerse haelt:", engine.venue.balances().get("BTC"), "| Meldungen:",
          [t[:70] for k, t in engine.alerts if "unbekannt" in t or "Verkauf" in t])
    assert orders(conn)[-1] == ("exit", "unknown")
    assert all(s == (1, 0, [], "none") for s in seen)     # 7 Tage: Position offen, kein Stop, Abgleich "ohne Abweichung"
    # erst der Neustart-Weg klaert: nach der Wartezeit "nie angekommen", danach wieder Stop und neuer Verkauf
    engine.osm.start(quotes={"EUR"})
    step(engine, cs[11])
    print("[F02] nach osm.start (nur bei Neustart):", orders(conn)[-3:], "Stops:", len(stops_at_venue(engine)))


def test_entry_with_lost_answer_is_a_position_without_stop_until_a_restart():
    """Kauf ausgefuehrt, Antwort verloren (timeout_done). Der Bot kennt die Ausfuehrung nicht: keine Position im Buch,
    kein Stop. Der Abgleich meldet die Abweichung und pausiert, fragt aber nicht mit der eigenen ID nach."""
    cs = make_candles([100] * 8)
    conn, engine = start({0: [Signal(M, 1.0)]})
    step(engine, cs[0])
    engine.venue.fail_next("place", "timeout_done")
    seen = []
    for c in cs[1:7]:
        step(engine, c)
        engine.clock.t += 120
        seen.append((len(engine._positions()), len(stops_at_venue(engine)), bool(engine.reconcile()), engine.osm.flags.level()))
    print("\n[F02b] Orders:", orders(conn), "| Boerse haelt BTC:", engine.venue.balances().get("BTC"))
    print("[F02b] je Tag (Positionen im Buch, Stops, Abgleich weicht ab, Kennzeichen):", seen)
    assert engine.venue.balances().get("BTC", 0) > 0 and all(s[:2] == (0, 0) for s in seen)
    assert seen[-1][3] == "pause"


# --- P3-F03: Limit-Einstieg in Teilen: der Stop waechst nicht mit ------------------------------------------------

def test_stop_does_not_grow_when_a_limit_entry_fills_in_two_parts():
    lim = Signal(M, 1.0, order_type=OrderType.LIMIT, limit_price=D(100))
    cs = [Candle(T0, D(100), D(101), D(99.5), D(100), 10),
          Candle(T0 + DAY, D(100), D(101), D(99), D(100), 10),      # Limit 100 wird durchhandelt: erste Haelfte
          Candle(T0 + 2 * DAY, D(100), D(101), D(99), D(100), 10),  # Rest
          Candle(T0 + 3 * DAY, D(100), D(101), D(99.5), D(100), 10)]
    conn, engine = start({0: [lim]}, limit_ttl_bars=5)
    step(engine, cs[0])
    engine.venue.partial_next("0.5")
    for c in cs[1:]:
        step(engine, c)
    pos = engine._positions()[0]
    stops = stops_at_venue(engine)
    print("\n[F03] Position:", pos["qty"], "| Stop an der Boerse:", [(s.amount, s.trigger_price) for s in stops],
          "| Orders:", orders(conn))
    assert len(stops) == 1 and stops[0].amount < pos["qty"] * D("0.51")    # die halbe Position hat keinen Stop
    assert engine.reconcile() == []                                   # der Abgleich sieht das nicht


# --- P3-F04: genehmigter Einstieg bleibt liegen und geht Tage spaeter raus ---------------------------------------

def test_waiting_entry_is_sent_days_later_after_outage():
    """Einstieg zum Kerzenschluss genehmigt (Kurs 100). Die Boerse ist 5 Tage nicht erreichbar. Danach geht die alte
    Order raus, ohne neue Pruefung durch Portfolio und Risk Manager."""
    closes = [100, 100, 104, 108, 112, 116, 120, 120, 120]
    cs = make_candles(closes)
    conn, engine = start({0: [Signal(M, 1.0)]})
    step(engine, cs[0])
    engine.venue.down = True
    for c in cs[1:6]:
        step(engine, c)
    engine.venue.down = False
    for c in cs[6:8]:
        step(engine, c)
    o = conn.execute("SELECT state, qty, expected_price, stop_price, created_ts FROM osm_orders WHERE purpose = 'entry'").fetchone()
    f = conn.execute("SELECT ts, price FROM trades WHERE side = 'buy'").fetchone()
    pos = engine._positions()[0]
    days_late = (f["ts"] - (cs[0].ts + DAY)) // DAY
    risk_planned = o["qty"] * (o["expected_price"] - o["stop_price"])
    decisions = conn.execute("SELECT COUNT(*) FROM portfolio_decisions WHERE action = 'entry'").fetchone()[0]
    print(f"\n[F04a] Einstieg entschieden bei {o['expected_price']}, ausgefuehrt {days_late} Tage spaeter zu {f['price']:.2f} "
          f"(+{f['price'] / o['expected_price'] - 1:.1%}); Entscheidungen des Portfolio Managers: {decisions}; "
          f"Positionswert {pos['qty'] * f['price']:.2f} EUR")
    assert o["state"] == "filled" and days_late == 5 and decisions == 1


import pytest


@pytest.mark.parametrize("label", ["Pause durch Abgleich", "Glattstellung /stop"])
def test_waiting_entry_survives_pause_and_flatten_and_is_sent_after_release(label):
    """Derselbe liegengebliebene Einstieg (Boerse beim Senden kurz nicht erreichbar). Danach Halt:
    (a) Pause durch den Abgleich (flags.set, wie osm.reconcile und engine.reconcile), (b) Glattstellung (/stop).
    Nach `resume` geht der alte Einstieg raus: nachgeholt, entgegen der Klarstellung vom 10.12.2026."""
    halt = {"Pause durch Abgleich": lambda e: e.osm.flags.set("pause", actor="reconcile", reason="Abgleich weicht ab"),
            "Glattstellung /stop": lambda e: e.flatten("Telegram-Befehl /stop", actor="admin (telegram)")}[label]
    cs = make_candles([100, 100, 104, 108, 112, 116, 120, 120])
    conn, engine = start({0: [Signal(M, 1.0)]})
    step(engine, cs[0])
    engine.venue.fail_next("place", "unavailable", times=2)   # _execute ruft process zweimal
    step(engine, cs[1], close=False)                 # Senden scheitert: Order wartet in 'created'
    halt(engine)
    step(engine, cs[1], open_=False)
    for c in cs[2:5]:
        step(engine, c)
    before = orders(conn)
    engine.resume("admin")
    step(engine, cs[5])
    f = conn.execute("SELECT ts, price FROM trades WHERE side = 'buy'").fetchone()
    print(f"\n[F04b] {label}: vor der Freigabe {before}, danach {orders(conn)}; Kauf {(f['ts'] - cs[1].ts) // DAY} Tage "
          f"nach dem geplanten Zeitpunkt zu {f['price']:.2f} statt ~100")
    assert before[0] == ("entry", "created") and orders(conn)[0] == ("entry", "filled")


# --- P3-F06: Fehlerbremse zaehlt Sendeversuche, die nie ankamen ---------------------------------------------------

def test_outage_with_two_waiting_orders_trips_the_order_brake():
    """Boerse nicht erreichbar, zwei Auftraege warten. Der Runner ruft bei wartenden Auftraegen in JEDEM Durchlauf
    on_open (runner.py:230-234), on_open ruft process zweimal (engine.py:455/458), jeder Versuch schreibt ein Ereignis
    'sent'. Nach 45 Sekunden sind 10 'gesendete Orders' gezaehlt, obwohl keine einzige die Boerse erreicht hat."""
    E = "ETH/EUR"
    conn, engine = T.setup()
    engine.add_strategy(T.Scripted([M, E], {0: [Signal(M, 0.5), Signal(E, 0.5)]}), timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    c0 = {M: make_candles([100, 100])[0], E: make_candles([50, 50])[0]}
    engine.clock.t = c0[M].ts / 1000
    engine.on_open("1d", c0[M].ts, {M: D(100), E: D(50)})
    engine.clock.t = (c0[M].ts + DAY) / 1000
    engine.on_close("1d", c0[M].ts, c0)
    engine.venue.down = True
    ticks = 0
    while engine.osm.flags.level() == "none" and ticks < 20:
        engine.on_open("1d", c0[M].ts + DAY, {M: D(100), E: D(50)})       # ein Durchlauf des Runners (alle 15 s)
        engine.clock.t += 15
        ticks += 1
    reached = [r[0] for r in conn.execute("SELECT COUNT(*) FROM osm_fills")]
    print(f"\n[F06] Pause nach {ticks} Durchlaeufen ({ticks * 15} s); Ausfuehrungen: {reached[0]}; Orders: {orders(conn)}")
    print("[F06] Meldung:", [t[:120] for k, t in engine.alerts if "Fehlerbremse" in t])
    assert engine.osm.flags.level() == "pause" and reached[0] == 0


# --- P3-F05: Stop loest zwischen Entscheidung und Senden des Verkaufs aus ---------------------------------------

def test_stop_filled_between_exit_decision_and_send_pauses_everything_and_leaves_a_dead_order():
    """Echte Boerse: der Stop kann jederzeit ausloesen, auch in den Sekunden zwischen Kerzenschluss (Ausstieg
    entschieden) und Senden. Nachgestellt, indem die Boerse den Stop vor on_open ausfuehrt."""
    cs = make_candles([100, 100, 100, 95, 80, 80, 80])
    conn, engine = start({0: [Signal(M, 1.0)], 3: [Signal(M, 0.0)]})
    for c in cs[:3]:
        step(engine, c)
    step(engine, cs[3])                                   # Kerzenschluss 3: Ausstieg entschieden (created)
    assert ("exit", "created") in orders(conn)
    # die Boerse loest den Stop aus, bevor der Verkauf gesendet ist (Kurs faellt unter den Stop)
    engine.venue.apply_bar(M, Candle(cs[4].ts, D(85), D(85), D(84), D(84), 1))
    step(engine, cs[4])
    step(engine, cs[5])
    print("\n[F05] Orders:", orders(conn), "| Kennzeichen:", engine.osm.flags.level(), "| Positionen:", len(engine._positions()))
    print("[F05] Meldungen:", [t[:110] for k, t in engine.alerts if "nicht gesendet" in t])
    print("[F05] wartende Market-Order fuer immer:", engine.has_pending_market_orders("1d"))
    assert engine._positions() == [] and engine.osm.flags.level() == "pause"
    assert ("exit", "created") in orders(conn) and engine.has_pending_market_orders("1d")
