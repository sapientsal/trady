"""Beleg C (e4bb46d): Dauer und Boersenabrufe eines Neustarts wachsen mit der Laufzeit (Aufwaermen ab dem ersten Start)."""
import time
from decimal import Decimal as D

import tests.test_runner as R
import tests.test_review_phase3 as P
from tests.conftest import HOUR
from trady.core import db
from trady.core.strategies.mean_reversion import RsiMeanReversion
from trady.intelligence.store import CandleStore
from trady.trading.runner import LiveRunner


def test_c2_restart_cost_grows_with_runtime(new_database):
    new_database()
    conn = db.connect()
    world = R.World(P.RSI_START)
    calls = {"n": 0, "candles": 0}
    orig = world.fetch_candles

    def counted(market, timeframe, since, limit):
        out = orig(market, timeframe, since, limit)
        calls["n"] += 1
        calls["candles"] += len(out)
        return out

    world.fetch_candles = counted

    def boot(c):
        engine, notifier = R.engine_for(c, world, strategies=[(RsiMeanReversion(R.MARKETS), D(1000))], **R.LOOSE)
        runner = LiveRunner(engine, world, world, CandleStore(c, full_access="trading"), notifier, clock=world.clock, sleep=lambda s: None)
        calls.update(n=0, candles=0)
        t = time.monotonic()
        runner.start()
        return runner, time.monotonic() - t

    runner, took = boot(conn)
    print(f"\nerster Start: {took:.2f} s, Abrufe {calls['n']}, Kerzen {calls['candles']}")
    for hours in (500, 1000, 1500):
        while (world.now - P.RSI_START) // HOUR < hours:
            world.now += HOUR
            runner.tick()
        conn.close()
        conn = db.connect()
        runner, took = boot(conn)
        n = conn.execute("SELECT COUNT(*) FROM candles").fetchone()[0]
        print(f"Neustart nach {hours} h Betrieb: {took:.2f} s, Abrufe an der Boerse {calls['n']}, geholte Kerzen {calls['candles']}, gespeichert {n}")
    conn.close()
