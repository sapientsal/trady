"""Order State Manager nach Bauplan V1.1 final, H. Zuerst geschrieben, dann der Code (Vorgabe Phase 3).

Ausfalltests gegen die simulierte Boerse: Abbruch, Timeout, Ablehnung, Teilausfuehrung, Neustart mitten im Trade,
doppelte Nachricht, Anfragesperre. Dazu: eigene Order-ID vor dem Senden gespeichert, nie blind neu senden,
"unbekannt" blockiert den Markt, Position = ausgefuehrte Menge, eine Warteschlange, Stopp-Kennzeichen vor jedem
Senden, Abgleich mit der Boerse als Wahrheit.
"""

import uuid
from decimal import Decimal as D

import pytest

from trady.core import db
from trady.core.models import Side
from trady.trading import osm as osm_mod
from trady.trading.exchange.base import MarketInfo
from trady.trading.exchange.simulated import SimulatedExchange
from trady.trading.osm import OrderSpec, OrderStateManager, QueueBusy, StopFlags

M, E = "BTC/EUR", "ETH/EUR"


class Clock:
    def __init__(self):
        self.now = 1_796_601_600_000

    def __call__(self):
        return self.now


@pytest.fixture
def venue():
    clock = Clock()
    x = SimulatedExchange(balances={"EUR": 10_000}, slippage="0", clock=clock,
                          market_info={M: MarketInfo(M, min_notional="5"), E: MarketInfo(E, min_notional="5")})
    x.set_price(M, 100)
    x.set_price(E, 50)
    x.clock = clock
    return x


def make(conn, venue, **kw):
    return OrderStateManager(conn, venue, mode="dev", operator_id=7, clock=venue.clock, **{"max_orders_per_minute": 10, **kw})


def buy(strategy="sma_trend", market=M, qty="1", key="d1", purpose="entry", **kw):
    return OrderSpec(strategy, market, Side.BUY, "market", purpose, key, qty=D(qty), **kw)


def sell(strategy="sma_trend", market=M, qty="1", key="x1", purpose="exit", **kw):
    return OrderSpec(strategy, market, Side.SELL, "market", purpose, key, qty=D(qty), **kw)


def state(conn, oid):
    return conn.execute("SELECT state FROM osm_orders WHERE id = ?", (oid,)).fetchone()[0]


def events(conn, oid):
    return [r[0] for r in conn.execute("SELECT to_state FROM osm_events WHERE order_id = ? ORDER BY id", (oid,))]


# --- Grundablauf --------------------------------------------------------------------

def test_order_is_stored_with_its_own_id_before_it_is_sent(conn, venue):
    o = make(conn, venue)
    oid = o.submit(buy())
    row = conn.execute("SELECT client_order_id, state FROM osm_orders WHERE id = ?", (oid,)).fetchone()
    uuid.UUID(row[0])                                                   # Bitvavo: UUID
    assert row[1] == "created" and venue.calls == []                     # gespeichert, noch nicht gesendet
    o.process()
    assert state(conn, oid) == "filled" and events(conn, oid) == ["created", "sent", "filled"]
    assert venue.get_order(M, row[0]).status == "filled"
    assert o.position("sma_trend", M) == D("1")


def test_same_occasion_gives_the_same_order_only_once(conn, venue):
    o = make(conn, venue)
    assert o.submit(buy(key="d1")) == o.submit(buy(key="d1"))
    o.process()
    assert len([c for c in venue.calls if c[0] == "place"]) == 1


def test_limit_order_lifecycle_acknowledged_partial_filled(conn, venue):
    o = make(conn, venue)
    oid = o.submit(OrderSpec("sma_trend", M, Side.BUY, "limit", "entry", "l1", qty=D("2"), limit_price=D("90")))
    o.process()
    assert state(conn, oid) == "acknowledged"
    venue.partial_next("0.5")
    venue.set_price(M, 89)
    o.refresh()
    assert state(conn, oid) == "partially_filled" and o.position("sma_trend", M) == D("1")
    venue.set_price(M, 88)
    o.refresh()
    assert state(conn, oid) == "filled" and o.position("sma_trend", M) == D("2")


# --- Ausfalltests -------------------------------------------------------------------

def test_timeout_after_execution_becomes_unknown_then_resolved_by_asking_never_resent(conn, venue):
    o = make(conn, venue)
    venue.fail_next("place", "timeout_done")
    oid = o.submit(buy())
    o.process()
    assert state(conn, oid) == "unknown"
    o.process()                                                          # nicht blind neu senden
    assert len([c for c in venue.calls if c[0] == "place"]) == 1
    o.resolve_unknown()
    assert state(conn, oid) == "filled" and o.position("sma_trend", M) == D("1")
    assert len([c for c in venue.calls if c[0] == "place"]) == 1


def test_timeout_before_arrival_stays_unknown_until_the_grace_period_then_rejected(conn, venue):
    o = make(conn, venue, grace_ms=60_000)
    venue.fail_next("place", "timeout_lost")
    oid = o.submit(buy())
    o.process()
    o.resolve_unknown()
    assert state(conn, oid) == "unknown"                                # Boerse kennt sie (noch) nicht: abwarten
    venue.clock.now += 61_000
    o.resolve_unknown()
    assert state(conn, oid) == "rejected" and o.position("sma_trend", M) == 0
    assert len([c for c in venue.calls if c[0] == "place"]) == 1


def test_unknown_blocks_the_market_until_resolved(conn, venue):
    o = make(conn, venue)
    venue.fail_next("place", "timeout_done")
    first = o.submit(buy(key="a"))
    o.process()
    second, other = o.submit(buy(key="b")), o.submit(buy(market=E, key="c"))
    o.process()
    assert state(conn, second) == "created" and state(conn, other) == "filled"    # nur der betroffene Markt wartet
    assert o.blocked_markets() == {M}
    o.resolve_unknown()
    o.process()
    assert state(conn, first) == "filled" and state(conn, second) == "filled" and o.blocked_markets() == set()


def test_rejection_is_final(conn, venue):
    o = make(conn, venue)
    oid = o.submit(buy(qty="1000"))                                     # zu wenig Guthaben
    o.process()
    assert state(conn, oid) == "rejected" and "Zu wenig" in conn.execute(
        "SELECT error FROM osm_orders WHERE id = ?", (oid,)).fetchone()[0]


@pytest.mark.parametrize("fault", ["unavailable", "rate_limited"])
def test_not_arrived_requests_wait_in_the_queue_and_are_sent_later(conn, venue, fault):
    o = make(conn, venue)
    venue.fail_next("place", fault)
    oid = o.submit(buy())
    o.process()
    assert state(conn, oid) == "created"                                 # sicher nicht angekommen: wartet
    o.process()
    assert state(conn, oid) == "filled"


def test_rate_limit_keeps_a_reserve_for_cancels_and_stops(conn, venue):
    o = make(conn, venue, weight_reserve=200)
    venue.weight_limit = 205
    oids = [o.submit(buy(qty="0.1", key=f"k{i}")) for i in range(10)]
    o.process()
    sent = [i for i in oids if state(conn, i) == "filled"]
    assert len(sent) == 5                                                # Rest bleibt fuer Stornieren und Stops
    stop = o.submit(OrderSpec("sma_trend", M, Side.SELL, "stopLoss", "stop", "s1", qty=D("0.1"), trigger_price=D("80")))
    o.process()
    assert state(conn, stop) == "acknowledged"


def test_partial_fill_of_a_market_order_counts_only_the_filled_quantity(conn, venue):
    o = make(conn, venue)
    venue.partial_next("0.25")
    oid = o.submit(buy(qty="4"))
    o.process()
    assert state(conn, oid) == "cancelled" and o.position("sma_trend", M) == D("1")


def test_duplicate_messages_count_once(conn, venue):
    venue.duplicate_fills = True
    o = make(conn, venue)
    oid = o.submit(buy(qty="2"))
    o.process()
    o.refresh()
    o.resolve_unknown()
    assert o.position("sma_trend", M) == D("2")
    assert conn.execute("SELECT COUNT(*) FROM osm_fills WHERE order_id = ?", (oid,)).fetchone()[0] == 1


def test_abort_after_marking_sent_is_resolved_by_asking_after_restart(conn, venue, monkeypatch):
    o = make(conn, venue)
    oid = o.submit(buy())
    real = venue.place

    def crash(*a, **kw):
        real(*a, **kw)                                                   # Boerse fuehrt aus ...
        raise KeyboardInterrupt                                           # ... der Prozess stirbt vor der Antwort
    monkeypatch.setattr(venue, "place", crash)
    with pytest.raises(KeyboardInterrupt):
        o.process()
    assert state(conn, oid) == "sent"
    monkeypatch.setattr(venue, "place", real)
    restarted = make(db.connect(), venue)                                # Neustart mitten im Trade
    restarted.start()                                                    # Abgleich nach jedem Neustart
    assert state(conn, oid) == "filled" and restarted.position("sma_trend", M) == D("1")
    assert len([c for c in venue.calls if c[0] == "place"]) == 1


def test_restart_with_an_open_limit_order_keeps_tracking_it(conn, venue):
    o = make(conn, venue)
    oid = o.submit(OrderSpec("sma_trend", M, Side.BUY, "limit", "entry", "l1", qty=D("1"), limit_price=D("95")))
    o.process()
    venue.set_price(M, 94)                                               # fuellt, waehrend der Bot weg ist
    again = make(db.connect(), venue)
    again.start()
    assert state(conn, oid) == "filled" and again.position("sma_trend", M) == D("1")


# --- Warteschlange und Stopp-Kennzeichen ------------------------------------------------

def test_only_one_queue_sends(conn, venue):
    other = db.connect()
    try:
        a, b = make(conn, venue), make(other, venue)
        b.submit(buy())
        with a.queue():
            with pytest.raises(QueueBusy):
                b.process()
        b.process()
    finally:
        other.close()


def test_stop_flag_is_checked_before_every_send_protective_stops_still_pass(conn, venue):
    o = make(conn, venue)
    o.submit(buy(key="vorher"))
    o.process()
    flags = StopFlags(conn)
    flags.set("pause", actor="admin", reason="Test")
    entry = o.submit(buy(key="neu"))
    stop = o.submit(OrderSpec("sma_trend", M, Side.SELL, "stopLoss", "stop", "s1", qty=D("1"), trigger_price=D("80")))
    o.process()
    # Pause: kein neuer Einstieg, der wartende wird verworfen (P3-F05). Stops laufen weiter; Ausstiege ebenfalls
    # (Klarstellung vom 17.12.2026, geprueft in tests/test_pauses.py).
    assert state(conn, entry) == "cancelled"
    assert state(conn, stop) == "acknowledged"                                      # Stops bleiben und schuetzen
    flags.set("none", actor="admin", reason="weiter")
    o.process()
    assert state(conn, entry) == "cancelled"                # nach der Freigabe nicht nachgeholt


def test_unreadable_stop_flag_means_do_not_send(conn, venue, monkeypatch):
    o = make(conn, venue)
    o.submit(buy())
    monkeypatch.setattr(osm_mod.StopFlags, "level", lambda self: (_ for _ in ()).throw(db.Error("Lesefehler")))
    o.process()
    assert venue.calls == []


def test_flatten_orders_pass_the_stop_flag(conn, venue):
    o = make(conn, venue)
    o.submit(buy())
    o.process()
    StopFlags(conn).set("flatten", actor="admin", reason="Not")
    oid = o.submit(sell(purpose="flatten", key="f"))
    o.process()
    assert state(conn, oid) == "filled" and o.position("sma_trend", M) == 0


# --- Abgleich ---------------------------------------------------------------------------

def test_reconcile_matches_positions_and_open_orders(conn, venue):
    o = make(conn, venue)
    o.submit(buy())
    o.process()
    assert o.reconcile() == []


def test_reconcile_mismatch_stops_and_alerts(conn, venue):
    alerts = []
    o = make(conn, venue, alert=alerts.append)
    o.submit(buy())
    o.process()
    venue.deposit("BTC", "0.5")                                          # Bestand an der Boerse weicht ab
    diffs = o.reconcile()
    assert diffs and "BTC" in diffs[0]
    assert StopFlags(conn).level() == "pause" and alerts
    oid = o.submit(buy(key="danach"))
    o.process()
    assert state(conn, oid) == "cancelled"               # nach Abweichung wird nicht gesendet, der Einstieg verworfen (P3-F05)


def test_reconcile_finds_unknown_open_orders_at_the_exchange(conn, venue):
    o = make(conn, venue)
    o.submit(buy())
    o.process()
    venue.place(M, Side.BUY, "limit", client_order_id=str(uuid.uuid4()), operator_id=9, amount=D("1"), price=D("10"))
    diffs = o.reconcile()
    assert any("offene Order" in d for d in diffs)


def test_cancel_reads_the_state_afterwards(conn, venue):
    o = make(conn, venue)
    oid = o.submit(OrderSpec("sma_trend", M, Side.BUY, "limit", "entry", "l1", qty=D("1"), limit_price=D("90")))
    o.process()
    o.cancel(oid)
    assert state(conn, oid) == "cancelled"
    venue.fail_next("cancel", "timeout_done")
    oid2 = o.submit(OrderSpec("sma_trend", E, Side.BUY, "limit", "entry", "l2", qty=D("1"), limit_price=D("40")))
    o.process()
    o.cancel(oid2)                                                       # Antwort verloren: nachgefragt
    assert state(conn, oid2) == "cancelled"


def test_states_and_transitions_are_protocolled_immutably(conn, venue):
    o = make(conn, venue)
    oid = o.submit(buy())
    o.process()
    with pytest.raises(db.Error):
        conn.execute("UPDATE osm_events SET to_state = 'created' WHERE order_id = ?", (oid,))


def test_only_the_order_state_manager_sends_orders():
    """Bauplan A: einziger Weg zur Boerse ist der Order State Manager."""
    from pathlib import Path
    src = Path(osm_mod.__file__).parents[1]
    bad = []
    for f in sorted(src.rglob("*.py")):
        rel = f.relative_to(src).as_posix()
        if rel in ("trading/osm.py",) or rel.startswith("trading/exchange/"):
            continue
        text = f.read_text()
        if "venue.place(" in text or ".place(" in text and "client_order_id=" in text:
            bad.append(rel)
    assert bad == []


# --- Fehlerbremsen (Vorgabe vom 10.12.2026, BAUPLAN-AENDERUNGEN) ------------------------

def test_more_than_ten_orders_a_minute_pauses_and_alarms_but_never_blocks_stops(conn, venue):
    alarms = []
    o = make(conn, venue, alert=alarms.append)
    for i in range(10):                                                 # 10 Kaeufe in derselben Minute: erlaubt
        o.submit(buy(qty="0.1", key=f"d{i}"))
    assert o.process() == 10 and StopFlags(conn).level() == "none"
    eleventh = o.submit(buy(qty="0.1", key="d10"))
    stop = o.submit(OrderSpec("sma_trend", M, Side.SELL, "stopLoss", "stop", "s1", qty=D("0.5"), trigger_price=D(90)))
    o.process()
    assert state(conn, eleventh) == "created"                           # blockiert
    assert state(conn, stop) == "acknowledged"                          # Stop geht trotzdem raus
    assert StopFlags(conn).level() == "pause"
    assert sum("Fehlerbremse" in a for a in alarms) == 1                # einmal gemeldet, nicht je Order
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'osm_order_brake'").fetchone()[0] == 1
    venue.clock.now += 61_000                                           # eine Minute spaeter, Pause bleibt bis zur Freigabe
    o.process()
    assert state(conn, eleventh) == "cancelled"                         # Pause: der wartende Einstieg wird verworfen (P3-F05)
    StopFlags(conn).set("none", actor="admin", reason="geprueft")
    o.process()
    assert state(conn, eleventh) == "cancelled"                         # und nach der Freigabe nicht nachgeholt


def test_brake_limit_comes_from_the_configuration_and_must_be_set(conn, venue):
    from trady.core.config import load_config

    assert load_config().require("orders.max_per_minute") == 10
    for bad in (0, -1, 2.5, True):
        with pytest.raises(ValueError):
            make(conn, venue, max_orders_per_minute=bad)
    with pytest.raises(TypeError):
        OrderStateManager(conn, venue, mode="dev", operator_id=7)          # kein stiller Standardwert


def test_brake_during_flatten_keeps_flatten_and_sends_its_orders(conn, venue):
    o = make(conn, venue, max_orders_per_minute=2)
    o.submit(buy(qty="3", key="d1"))
    o.process()
    StopFlags(conn).set("flatten", actor="admin", reason="Test")
    ids = [o.submit(OrderSpec("sma_trend", M, Side.SELL, "market", "flatten", f"f{i}", qty=D("1"))) for i in range(3)]
    o.process()
    assert [state(conn, i) for i in ids] == ["filled"] * 3                # nie blockiert
    assert StopFlags(conn).level() == "flatten"                         # die Bremse stuft nicht auf Pause herab


def test_at_most_one_active_stop_per_position(conn, venue):
    alarms = []
    o = make(conn, venue, alert=alarms.append)
    o.submit(buy(qty="2", key="d1"))
    o.process()
    first = o.submit(OrderSpec("sma_trend", M, Side.SELL, "stopLoss", "stop", "s1", qty=D("2"), trigger_price=D(90)))
    second = o.submit(OrderSpec("sma_trend", M, Side.SELL, "stopLoss", "stop", "s2", qty=D("2"), trigger_price=D(80)))
    assert second == first and any("Zweiter Stop" in a for a in alarms)
    o.process()
    assert len([x for x in venue.open_orders(M) if x.order_type == "stopLoss"]) == 1
    # eine andere Strategie im selben Markt hat ihre eigene Position und darf ihren eigenen Stop haben
    o.submit(buy(strategy="breakout", qty="1", key="d2"))
    o.process()
    other = o.submit(OrderSpec("breakout", M, Side.SELL, "stopLoss", "stop", "s1", qty=D("1"), trigger_price=D(90)))
    assert other != first
    o.cancel(first)                                                     # storniert: ein neuer Stop ist wieder erlaubt
    third = o.submit(OrderSpec("sma_trend", M, Side.SELL, "stopLoss", "stop", "s3", qty=D("2"), trigger_price=D(85)))
    assert third not in (first, other)


def test_open_sell_orders_never_exceed_the_held_quantity(conn, venue):
    alarms = []
    o = make(conn, venue, alert=alarms.append)
    o.submit(buy(qty="2", key="d1"))
    o.process()
    stop = o.submit(OrderSpec("sma_trend", M, Side.SELL, "stopLoss", "stop", "s1", qty=D("2"), trigger_price=D(90)))
    o.process()
    exit_ = o.submit(sell(qty="2", key="x1"))                           # Stop haelt schon die ganze Menge
    o.process()
    assert state(conn, exit_) == "created" and state(conn, stop) == "acknowledged"
    assert StopFlags(conn).level() == "pause" and sum("uebersteigen den Bestand" in a for a in alarms) == 1
    StopFlags(conn).set("none", actor="admin", reason="geprueft")
    o.cancel(stop)                                                      # erst der Stop weg, dann der Verkauf
    o.process()
    assert state(conn, exit_) == "filled" and o.position("sma_trend", M) == 0
    too_much = o.submit(sell(qty="1", key="x2"))                        # nichts mehr im Bestand
    o.process()
    assert state(conn, too_much) == "created"
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'osm_sell_exceeds_holding'").fetchone()[0] == 2
