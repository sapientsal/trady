"""Beleg F / Befund 1 der Generalprobe: Stop in derselben Kerze wie der Kauf, Durchlauf nicht genau zum Kerzenschluss.

Aufruf (im Checkout):  .venv/bin/python -m pytest -p tests.conftest -p no:cacheprovider -s <diese Datei>
"""
from decimal import Decimal as D

import psycopg
import pytest

import tests.test_trading as T
from tests.conftest import T0, HOUR
from trady.core import db
from trady.core.models import Candle, Signal

M = "BTC/EUR"


def candles():
    # Kerze 0: Signal Einstieg. Kerze 1: Kauf zur Eroeffnung (100), Tief 80 -> Stop (10 % unter Einstand) in derselben Kerze.
    return [Candle(T0, D(100), D(101), D(99), D(100), 10),
            Candle(T0 + HOUR, D(100), D(101), D(80), D(95), 10),
            Candle(T0 + 2 * HOUR, D(95), D(96), D(94), D(95), 10),
            Candle(T0 + 3 * HOUR, D(95), D(96), D(94), D(95), 10)]


def drive(engine, cs, offset_ms, upto):
    """Wie replay(), aber der Durchlauf liegt ``offset_ms`` nach Kerzenschluss/-eroeffnung (im Betrieb: einige Sekunden)."""
    for c in cs[:upto]:
        engine.clock.t = (c.ts + offset_ms) / 1000
        engine.on_open("1h", c.ts, {M: c.open})
        engine.clock.t = (c.ts + HOUR + offset_ms) / 1000
        engine.on_close("1h", c.ts, {M: c}, now=c.ts + HOUR + offset_ms)


def fresh(offset_ms):
    conn, engine = T.setup()
    engine.add_strategy(T.Scripted([M], {0: [Signal(M, 1.0, "rein")]}), timeframe="1h", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    return conn, engine


def test_offset_0_works_like_the_existing_tests():
    conn, engine = fresh(0)
    drive(engine, candles(), 0, 4)
    assert engine._positions() == [] and engine.reconcile() == []
    j = conn.execute("SELECT entry_ts, exit_ts, exit_reason FROM journal").fetchall()
    print("\nOFFSET 0: journal", [tuple(r) for r in j])


def test_offset_30s_aborts_and_never_recovers():
    conn, engine = fresh(30_000)
    cs = candles()
    drive(engine, cs, 30_000, 1)
    with pytest.raises(psycopg.errors.CheckViolation) as err:
        drive(engine, cs[1:], 30_000, 1)
    print("\nOFFSET 30 s: Abbruch in on_close:", str(err.value).splitlines()[0])
    fills = [tuple(r) for r in conn.execute("SELECT o.purpose, f.ts - %s AS rel_ms, f.qty, f.price FROM osm_fills f"
                                            " JOIN osm_orders o ON o.id = f.order_id ORDER BY f.id" % T0).fetchall()]
    print("Ausfuehrungen (Zweck, ms nach T0):", fills)
    print("Boerse:", engine.venue.balances())
    pos = engine._positions()
    print("Buch: Positionen", [(p["strategy"], p["market"], p["qty"], p["stop_price"]) for p in pos])
    print("offene Orders an der Boerse:", engine.venue.open_orders(M))
    print("trades gebucht:", conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0],
          "| last_close:", engine._last_processed("1h") - T0)
    assert engine.venue.balances().get("BTC", 0) == 0          # die Boerse hat verkauft
    assert len(pos) == 1                                        # Trady fuehrt die Position weiter
    assert engine.venue.open_orders(M) == []                    # ohne Stop
    # 1) jeder weitere Durchlauf bricht wieder ab (dieselbe Kerze steht wieder an)
    for n in range(3):
        with pytest.raises(psycopg.errors.CheckViolation):
            drive(engine, cs[1:], 30_000 + (n + 1) * 15_000, 1)
    # 2) der Abgleich bricht ab (kein "Abweichung, Pause", sondern Ausnahme)
    with pytest.raises(psycopg.errors.CheckViolation):
        engine.reconcile()
    # 3) Notabschaltung ueber den Handelsprozess (/stop): Kennzeichen wird gesetzt, dann Ausnahme
    with pytest.raises(psycopg.errors.CheckViolation):
        engine.flatten("Telegram-Befehl /stop", actor="admin (telegram)")
    print("Stopp-Kennzeichen nach /stop:", engine.osm.flags.level(),
          "| flatten_runs:", [tuple(r) for r in conn.execute("SELECT status FROM flatten_runs").fetchall()])
    # 4) Neustart: neue Engine auf derselben Datenbank, Start-Abgleich bricht ab
    conn2 = db.connect()
    again = T.build(conn2)
    again.add_strategy(T.Scripted([M], {0: [Signal(M, 1.0, "rein")]}), timeframe="1h", capital=D(1000))
    again.osm.start(quotes={"EUR"})
    with pytest.raises(psycopg.errors.CheckViolation):
        again.reconcile()
    print("Neustart: engine.reconcile() (Teil von LiveRunner.start) bricht ebenfalls ab -> Neustart-Schleife")
