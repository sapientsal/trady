"""Weitere Belege zu Teil A (Notabschaltung, Stops, Ausfuehrungen). Gruen = Fund besteht. Aufruf wie test_a_orderweg.py."""
from dataclasses import replace
from decimal import Decimal as D

import pytest

import tests.test_trading as T
from tests.conftest import DAY, T0, make_candles
from trady.core.models import Candle, OrderType, Side, Signal
from trady.trading.exchange.base import MarketInfo
from trady.trading.exchange.simulated import SimulatedExchange
from trady.trading.killswitch import KillSwitch
from trady.trading.osm import OrderSpec, OrderStateManager

from test_a_orderweg import M, orders, start, step, stops_at_venue

E = "ETH/EUR"


# --- P3-F07: laufende Glattstellung wird durch den Abgleich auf Pause herabgestuft --------------------------------

def test_reconcile_downgrades_an_incomplete_flatten_to_pause():
    cs = make_candles([100] * 6)
    conn, engine = start({0: [Signal(M, 1.0)]})
    for c in cs[:3]:
        step(engine, c)
    engine.venue.fail_next("place", "reject")                 # der Verkauf der Glattstellung scheitert
    status = engine.flatten("Telegram-Befehl /stop", actor="admin (telegram)")
    assert status == "incomplete" and engine.osm.flags.level() == "flatten" and len(stops_at_venue(engine)) == 1
    engine.venue.deposit("XRP", D("1"))                       # irgendeine Abweichung im Abgleich (hier: fremder Bestand)
    diffs = engine.reconcile()
    level = engine.osm.flags.level()
    # so entscheidet der Runner in jedem Durchlauf, ob er weiter glattstellt (runner.py:185)
    would_retry = level == "flatten" and bool(engine._positions())
    print(f"\n[F07] Glattstellung {status}; Abgleich: {diffs}; Kennzeichen danach: {level}; "
          f"Runner versucht weiter glattzustellen: {would_retry}; Positionen: {len(engine._positions())}")
    assert level == "pause" and not would_retry and engine._positions()


# --- P3-F08: Stornierung gelingt nie -> Glattstellung haengt in Schritt 3, ohne Meldung --------------------------

def test_flatten_never_reaches_the_sale_when_one_open_order_cannot_be_cancelled():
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
    engine.venue.fail_next("cancel", "reject", times=10_000)  # die Boerse lehnt jede Stornierung ab

    class GiveUp(Exception):
        pass

    rounds = {"n": 0}

    def sleep(seconds):
        rounds["n"] += 1
        if rounds["n"] >= 600:                                # 600 Runden je 1 s = 10 Minuten
            raise GiveUp

    alerts = []
    ks = KillSwitch(engine.osm, quote="EUR", actor="admin (cli)", alert=alerts.append, sleep=sleep, price=engine.venue.price)
    with pytest.raises(GiveUp):
        ks.flatten("Notfall")
    sold = conn.execute("SELECT COUNT(*) FROM osm_orders WHERE purpose = 'flatten'").fetchone()[0]
    steps = [tuple(r) for r in conn.execute("SELECT step, ok, COUNT(*) FROM flatten_steps GROUP BY 1, 2 ORDER BY 1")]
    print(f"\n[F08] nach {rounds['n']} Runden (10 Minuten): Verkaufsorders der Glattstellung {sold}, BTC an der Boerse "
          f"{engine.venue.balances().get('BTC')}, Meldungen {alerts}, Schritte (Schritt, ok, Anzahl) {steps}")
    assert sold == 0 and alerts == []


# --- P3-F09: Stop wird von der Boerse abgelehnt: keine Meldung, Position bleibt ohne Stop -----------------------

def test_rejected_stop_is_not_reported_and_the_position_stays_unprotected():
    """Mindestwert der Boerse 45 EUR. Einstieg 46,9 EUR (Risiko 5 EUR, Stop 10 %): erlaubt. Der Stop (Menge x Stop-Kurs
    = 42,3 EUR) liegt unter dem Mindestwert und wird abgelehnt, bei jedem Versuch wieder."""
    cs = make_candles([100] * 8)
    conn, engine = start({0: [Signal(M, 1.0)]}, info={M: MarketInfo(M, min_notional="45")})
    for c in cs[:6]:
        step(engine, c)
    stop_orders = [r for r in orders(conn) if r[0] == "stop"]
    told = [t for k, t in engine.alerts if "Stop" in t or "stop" in t or "abgelehnt" in t.lower()]
    err = conn.execute("SELECT error FROM osm_orders WHERE purpose = 'stop' LIMIT 1").fetchone()[0]
    print(f"\n[F09] Position {engine._positions()[0]['qty']} BTC, Stops an der Boerse {len(stops_at_venue(engine))}, "
          f"Stop-Orders im Bot {len(stop_orders)} (alle {set(s for _, s in stop_orders)}), Grund: {err}")
    print(f"[F09] Meldungen dazu: {told}; alle Meldungen: {[k for k, _ in engine.alerts]}; Kennzeichen {engine.osm.flags.level()}")
    assert engine._positions() and stops_at_venue(engine) == [] and len(stop_orders) >= 5
    assert told == [] and engine.osm.flags.level() == "none"


# --- P3-F10: noch nicht abgerechnete Ausfuehrung einer schon fertigen Order wird nie nachgeholt -----------------

def test_unsettled_fill_of_a_finished_order_is_never_booked(conn):
    """Bitvavo meldet Ausfuehrungen zuerst ohne Gebuehr (settled = false). osm._apply ueberspringt sie (osm.py:307),
    setzt die Order aber schon auf 'filled'. refresh() fragt nur offene Orders nach (osm.py:332)."""
    venue = SimulatedExchange(balances={"EUR": 10_000}, slippage="0")
    venue.set_price(M, 100)
    real_place = venue.place

    def place(*a, **kw):                                      # erste Antwort: Ausfuehrung noch nicht abgerechnet
        order = real_place(*a, **kw)
        return replace(order, fills=tuple(replace(f, fee=None) for f in order.fills))

    venue.place = place
    alerts = []
    o = OrderStateManager(conn, venue, mode="dev", operator_id=7, max_orders_per_minute=10, alert=alerts.append)
    oid = o.submit(OrderSpec("s", M, Side.BUY, "market", "entry", "k1", qty=D("1")))
    o.process()
    venue.place = real_place
    row = conn.execute("SELECT state, filled FROM osm_orders WHERE id = ?", (oid,)).fetchone()
    o.refresh()
    o.resolve_unknown()
    diffs = o.reconcile()
    print(f"\n[F10] Order {tuple(row)}; Position laut Bot {o.position('s', M)}, Boerse {venue.balances().get('BTC')}; "
          f"Abgleich: {diffs}; Kennzeichen {o.flags.level()}")
    assert row["state"] == "filled" and o.position("s", M) == 0 and venue.balances()["BTC"] == 1


def test_rejected_entry_is_not_reported_either():
    cs = make_candles([100] * 4)
    conn, engine = start({0: [Signal(M, 1.0)]})
    step(engine, cs[0])
    engine.venue.fail_next("place", "reject")
    step(engine, cs[1])
    step(engine, cs[2])
    print(f"\n[F09b] Orders {orders(conn)}; Meldungen {engine.alerts}; audit:",
          [r[0] for r in conn.execute("SELECT event FROM audit_log WHERE event LIKE '%reject%' OR event LIKE 'order%'")])
    assert orders(conn) == [("entry", "rejected")] and engine.alerts == []


# --- Teil B: abgelehnter Einstieg wird auch ueber einen Neustart nicht nachgeholt (Gegenprobe, soll so sein) -----

def test_b_refused_entry_is_not_caught_up_after_release_even_across_a_restart():
    script = {2: [Signal(M, 1.0)]}
    cs = make_candles([100] * 9)
    conn, engine = start(script)
    step(engine, cs[0])
    engine.pause("Test", actor="admin")
    for c in cs[1:4]:
        step(engine, c)
    again = T.build(conn)                                     # Neustart
    again.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    again.warm_up("1d", {M: cs[:4]})
    again.osm.start(quotes={"EUR"})
    again.resume("admin")
    for c in cs[4:]:
        step(again, c)
    print("\n[B] nach Pause, Neustart und Freigabe: Positionen", len(again._positions()), "| Orders", orders(conn))
    assert again._positions() == [] and orders(conn) == []
