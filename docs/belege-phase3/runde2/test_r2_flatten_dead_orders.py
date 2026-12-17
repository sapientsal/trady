"""Runde 2: Glattstellung, waehrend der Markt durch eine unbekannte Order blockiert ist (Frage zu P3-F02:
"Verhalten waehrend Glattstellung"). Ablauf wie im Runner: _enforce_kill ruft engine.flatten in jedem Durchlauf
(alle 15 s), solange Kennzeichen flatten und Positionen offen; Abgleich alle 60 s.
Laeuft unveraendert auf HEAD (0fbea96) und auf dem Stand vor den Korrekturen (38539c8)."""
from decimal import Decimal as D

import tests.test_trading as T
from tests.conftest import DAY, make_candles
from trady.core.models import Signal

M = "BTC/EUR"


def day(engine, c, *, open_=True, close=True):
    if open_:
        engine.clock.t = c.ts / 1000
        engine.on_open("1d", c.ts, {M: c.open})
    if close:
        engine.clock.t = (c.ts + DAY) / 1000
        engine.on_close("1d", c.ts, {M: c})


def orders(conn):
    return [(r["id"], r["purpose"], r["state"], str(r["qty"])) for r in conn.execute("SELECT id, purpose, state, qty FROM osm_orders ORDER BY id")]


def test_flatten_while_the_market_is_blocked_leaves_dead_sell_orders_that_sell_the_next_position():
    # Kurse: Einstieg 1 bei 100, Ausstieg; spaeter Einstieg 2 bei 90 (etwas groessere Menge)
    cs = make_candles([100, 100, 100, 100, 100, 90, 90, 90, 90, 90])
    conn, engine = T.setup()
    engine.add_strategy(T.Scripted([M], {0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)], 5: [Signal(M, 1.0)]}),
                        timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    for c in cs[:3]:
        day(engine, c)
    engine.venue.fail_next("place", "timeout_lost")
    day(engine, cs[3], close=False)                       # Verkauf -> Zeitueberschreitung: unbekannt, Markt blockiert
    assert orders(conn)[-1][1:3] == ("exit", "unknown")
    # /stop per Telegram; der Runner wiederholt die Glattstellung in jedem Durchlauf, solange Positionen offen sind
    results = [engine.flatten("Telegram-Befehl /stop", actor="admin (telegram)")]
    for i in range(1, 9):
        engine.clock.t += 15
        if engine.osm.flags.level() == "flatten" and engine._positions():
            results.append(engine.flatten("Stopp-Kennzeichen Glattstellen"))
        if i % 4 == 0:
            engine.reconcile()
    print("\nGlattstellungen:", results)
    print("Orders danach:", orders(conn))
    print("Boerse BTC:", engine.venue.balances().get("BTC", D(0)), "| Positionen:", len(engine._positions()))
    dead = [o for o in orders(conn) if o[2] == "created"]
    print("wartende (tote) Orders:", dead)
    n_before = len(engine.alerts)
    # Der Nutzer prueft und gibt frei
    engine.resume("admin", "geprueft")
    day(engine, cs[3], open_=False)
    day(engine, cs[4])
    day(engine, cs[5])                                     # Kerzenschluss 5: neues Einstiegssignal
    day(engine, cs[6])                                     # Eroeffnung 6: Kauf
    print("nach dem neuen Einstieg, Orders:", orders(conn))
    print("Positionen im Buch:", [(p["market"], str(p["qty"])) for p in engine._positions()],
          "| Boerse BTC:", engine.venue.balances().get("BTC", D(0)),
          "| Stops an der Boerse:", len([o for o in engine.venue.open_orders(M) if o.order_type == "stopLoss"]),
          "| Kennzeichen:", engine.osm.flags.level())
    for k, t in engine.alerts[n_before:]:
        print("   ", k, "|", t[:210])
    print("Tagebuch:", [(r["exit_reason"], str(r["qty"]), str(round(r["pnl"], 4))) for r in conn.execute("SELECT * FROM journal ORDER BY id")])
    print("Ziel der Strategie fuer BTC:", engine.slots["scripted"].tracker.targets.get(M))


def test_flatten_with_one_failed_send_leaves_a_dead_stop_order():
    """Die Boerse nimmt den Verkauf der Glattstellung beim ersten Versuch nicht an (nicht erreichbar bzw. Anfragesperre
    nur fuer diese eine Anfrage)."""
    import pytest
    cs = make_candles([100, 100, 100, 100, 100, 95, 95, 95, 95, 95])
    conn, engine = T.setup()
    engine.add_strategy(T.Scripted([M], {0: [Signal(M, 1.0)], 4: [Signal(M, 0.0)], 5: [Signal(M, 1.0)]}),
                        timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    for c in cs[:3]:
        day(engine, c)
    engine.venue.fail_next("place", "rate_limited")
    results = [engine.flatten("Telegram-Befehl /stop", actor="admin (telegram)")]
    for i in range(1, 5):
        engine.clock.t += 15
        if engine.osm.flags.level() == "flatten" and engine._positions():
            results.append(engine.flatten("Stopp-Kennzeichen Glattstellen"))
    print("\nGlattstellungen:", results)
    print("Orders danach:", orders(conn))
    print("Boerse BTC:", engine.venue.balances().get("BTC", D(0)), "| Positionen:", len(engine._positions()))
    for k, t in engine.alerts:
        if k != "trade":
            print("   ", k, "|", t[:210])
    n_before = len(engine.alerts)
    engine.resume("admin", "geprueft")
    for c in cs[3:8]:
        day(engine, c)
    print("nach Freigabe und neuem Einstieg, Orders:", orders(conn))
    print("Positionen im Buch:", [(p["market"], str(p["qty"]), str(p["stop_price"])) for p in engine._positions()],
          "| Boerse BTC:", engine.venue.balances().get("BTC", D(0)),
          "| Stops an der Boerse:", [(str(o.amount), str(o.trigger_price)) for o in engine.venue.open_orders(M) if o.order_type == "stopLoss"],
          "| Kennzeichen:", engine.osm.flags.level())
    for k, t in engine.alerts[n_before:]:
        print("   ", k, "|", t[:210])
    print("Tagebuch:", [(r["exit_reason"], str(r["qty"]), str(round(r["pnl"], 4))) for r in conn.execute("SELECT * FROM journal ORDER BY id")])
