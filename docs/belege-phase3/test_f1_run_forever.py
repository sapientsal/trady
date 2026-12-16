"""Beleg F / Befund 1 mit dem echten LiveRunner.run_forever: Durchlauf 30 s nach Kerzenschluss, Stop in der Einstiegskerze.
Zeigt: (1) die Schleife laeuft weiter und meldet bei JEDEM Durchlauf denselben Fehler, (2) /stop stellt glatt, die
Rueckmeldung bleibt aber aus, (3) nach einem Neustart scheitert schon start()."""
from decimal import Decimal as D

import psycopg
import pytest

import tests.test_runner as R
import tests.test_trading as T
from tests.conftest import T0
from trady.core import db
from trady.core.models import Candle, Signal
from trady.intelligence.store import CandleStore
from trady.trading.runner import LiveRunner

M = "BTC/EUR"
H = R.HOUR


class Source:
    def __init__(self):
        self.candles = [Candle(T0 + i * H, D(100), D(101), D(99), D(100), 10) for i in range(80)]
        self.candles[53] = Candle(T0 + 53 * H, D(100), D(101), D(80), D(95), 10)      # Tief unter dem Stop

    def fetch_candles(self, market, timeframe, since, limit):
        return [c for c in self.candles if c.ts >= since][:limit]


class Stop(Exception):
    pass


def runner_for(conn, world):
    engine, notifier = R.engine_for(conn, world, strategies=[(T.Scripted([M], {52: [Signal(M, 1.0, "rein")]}), D(1000))])
    return engine, LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier,
                              clock=world.clock, sleep=lambda s: None)


def test_run_forever_keeps_failing_every_tick_and_restart_fails_at_start():
    conn = db.connect()
    world = R.World(T0 + 50 * H + 30_000)
    world.source = Source()
    engine, runner = runner_for(conn, world)
    calls = {"n": 0}

    def sleep(seconds):                       # bis zum Fehler stuendlich, danach wie im Betrieb alle 15 s
        failing = any("Fehler im Durchlauf" in t for t in world.sent)
        world.now += 15_000 if failing else H
        calls["n"] += failing
        if calls["n"] == 20:                  # nach 5 Minuten im Fehlerzustand: /stop aus dem eigenen Chat
            world.updates.append({"update_id": 1, "message": {"text": "/stop", "chat": {"id": 7}}})
        if calls["n"] >= 40:
            raise Stop

    runner._sleep = sleep
    with pytest.raises(Stop):
        runner.run_forever()
    errors = [t for t in world.sent if "Fehler im Durchlauf" in t]
    print(f"\n[F01] 10 Minuten im Fehlerzustand: {len(errors)} Meldungen 'Fehler im Durchlauf' (eine je Durchlauf)")
    print("[F01] Beispiel:", errors[0][:150])
    print("[F01] Meldungen nach /stop:", [t[:80] for t in world.sent if "Notabschaltung" in t or "Glattstellung" in t])
    print("[F01] Kennzeichen:", engine.osm.flags.level(), "| Boerse BTC:", engine.venue.balances().get("BTC", 0),
          "| Position im Buch:", [(p["market"], str(p["qty"])) for p in engine._positions()],
          "| letzte verarbeitete Kerze:", (engine._last_processed("1h") - T0) // H)
    assert len(errors) >= 39
    assert not any("Notabschaltung ausgefuehrt" in t for t in world.sent)        # die Rueckmeldung auf /stop fehlt
    conn.close()
    conn = db.connect()                                                          # Neustart (Docker)
    engine, runner = runner_for(conn, world)
    with pytest.raises(psycopg.errors.CheckViolation):
        runner.start()
    print("[F01] Neustart: runner.start() bricht ab (CheckViolation) -> Prozess endet, Docker startet neu, wieder Abbruch")
