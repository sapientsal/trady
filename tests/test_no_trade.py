"""Bitvavo-Regel im laufenden Betrieb: keine Kerze = kein Handel (Bauplan V1.1 final, J).

Der Handelsprozess muss dieselben Kerzen sehen wie der Backtest, der Pausen flach auffuellt.
"""

import json
from decimal import Decimal as D

import pytest

from tests.test_runner import COSTS, HOUR, MARKETS, build
from trady.core.models import Candle
from trady.core.strategies.sma_trend import SmaTrend
from trady.intelligence.dataset import Dataset
from trady.intelligence.quality import fill_small_gaps
from trady.intelligence.store import CandleStore
from trady.research.compare import compare_paper_to_backtest
from trady.research.engine import run_backtest


def drop(world, market, hours):
    """Fuer diese Stunden (relativ zum Start) gab es in ``market`` keinen Handel: die Boerse liefert keine Kerze."""
    gone = {world.now + h * HOUR for h in hours}
    original = world.fetch_candles
    world.fetch_candles = lambda m, tf, since, limit: [c for c in original(m, tf, since, limit)
                                                       if not (m == market and c.ts in gone)]
    return gone


def audits(conn, event):
    return [json.loads(r[0]) for r in conn.execute("SELECT payload_json FROM audit_log WHERE event = ? ORDER BY id", (event,))]


class Recorder(SmaTrend):
    seen: list

    def on_bar(self, ts, bars):
        self.seen.append((ts, {m: (b.open, b.high, b.low, b.close, b.volume) for m, b in bars.items()}))
        return super().on_bar(ts, bars)


def test_short_pause_becomes_flat_candles_and_is_no_alarm():
    conn, world, engine, runner = build()
    strategy = engine.slots["sma_trend"].strategy
    strategy.__class__ = Recorder
    strategy.seen = []
    runner.start()
    start = world.now
    gone = drop(world, "ETH/EUR", [2, 3])
    for _ in range(8):
        world.now += HOUR
        runner.tick()
    last_real = float(world.source.fetch_candles("ETH/EUR", "1h", start + HOUR, 1)[0].close)
    flat = {ts: bars["ETH/EUR"] for ts, bars in strategy.seen if ts in gone}
    assert set(flat) == gone and all(v == (last_real, last_real, last_real, last_real, 0.0) for v in flat.values())
    assert all(set(bars) == set(MARKETS) for ts, bars in strategy.seen if ts > start)       # jede Kerze fuer jeden Markt
    assert [a["market"] for a in audits(conn, "no_trade_candle")] == ["ETH/EUR", "ETH/EUR"]
    assert audits(conn, "data_gap") == [] and not any("Datenluecke" in t for t in world.sent)
    # In der Kerzentabelle steht nur, was die Boerse geliefert hat
    stored = {r[0] for r in conn.execute("SELECT ts FROM candles WHERE market = 'ETH/EUR' AND ts > ?", (start,))}
    assert not stored & gone and len(stored) >= 5


def test_newest_candle_gets_a_grace_period_before_it_counts_as_no_trade():
    conn, world, engine, runner = build()
    runner.start()
    start = world.now
    late = start                                    # die Kerze dieser Stunde kommt fuer ETH erst 30 Sekunden spaeter
    original = world.fetch_candles
    world.fetch_candles = lambda m, tf, since, limit: [c for c in original(m, tf, since, limit)
                                                       if not (m == "ETH/EUR" and c.ts == late and world.now < late + HOUR + 30_000)]
    world.now += HOUR
    assert runner.tick() == 0                       # eben geschlossen, ETH fehlt noch: abwarten statt raten
    assert audits(conn, "no_trade_candle") == [] and engine._last_processed("1h") < late
    world.now += 30_000
    assert runner.tick() == 1                       # jetzt ist sie da und wird als echte Kerze verarbeitet
    assert audits(conn, "no_trade_candle") == [] and engine._last_processed("1h") == late

    # Bleibt sie laenger als die Frist aus, gilt sie als "kein Handel"
    world.now = late + HOUR
    drop(world, "ETH/EUR", [0])                     # die naechste Kerze (late + 1 h) bleibt fuer ETH ganz aus
    world.now = late + 2 * HOUR + 59_000
    assert runner.tick() == 0                       # 59 s nach Kerzenschluss: noch in der Frist
    world.now = late + 2 * HOUR + 61_000
    assert runner.tick() == 1
    assert [a["market"] for a in audits(conn, "no_trade_candle")] == ["ETH/EUR"]


def test_pause_longer_than_allowed_is_a_data_gap_not_no_trade():
    conn, world, engine, runner = build()
    runner.max_no_trade_hours = 3
    runner.start()
    drop(world, "ETH/EUR", range(1, 7))             # 6 Stunden
    for _ in range(10):
        world.now += HOUR
        runner.tick()
    assert len(audits(conn, "no_trade_candle")) == 3 and len(audits(conn, "data_gap")) == 3
    assert sum("Datenluecke: keine Kerze fuer ETH/EUR" in t for t in world.sent) == 1


def test_single_candle_missing_everywhere_is_filled_once_later_candles_prove_the_source_works():
    conn, world, engine, runner = build()
    runner.start()
    start = world.now
    for market in MARKETS:
        drop(world, market, [1])
    world.now += HOUR
    runner.tick()
    world.now += HOUR
    assert runner.tick() == 0                       # fuer diese Stunde kam nichts: noch kein Beleg, nichts erfinden
    assert audits(conn, "no_trade_candle") == []
    world.now += HOUR
    assert runner.tick() == 2                       # die spaetere Kerze ist da: die fehlende gilt als "kein Handel"
    assert sorted(a["market"] for a in audits(conn, "no_trade_candle")) == sorted(MARKETS)
    assert engine._last_processed("1h") == start + 2 * HOUR


def test_paper_on_a_thin_market_matches_the_backtest_on_filled_candles():
    conn, world, engine, runner = build()
    runner.start()
    start = world.now
    thin = [h for h in range(5, 190) if h % 7 in (0, 1) or h % 31 == 5]          # viele kurze Pausen
    gone = drop(world, "ETH/EUR", thin)
    # Ohne Handel gibt es auch keinen neuen Kurs: der Ticker zeigt den letzten gehandelten Preis
    live_prices = world.fetch_prices

    def prices(markets):
        out = live_prices(markets)
        step_start = (world.now // HOUR) * HOUR
        if step_start in gone:
            ts = step_start - HOUR
            while ts in gone:
                ts -= HOUR
            out["ETH/EUR"] = world.source.fetch_candles("ETH/EUR", "1h", ts, 1)[0].close
        return out

    world.fetch_prices = prices
    for k in range(1, 201):
        world.now = start + k * HOUR
        runner.tick()
        world.now += 61_000                         # eine Minute spaeter: die Frist fuer verspaetete Kerzen ist um
        runner.tick()
    world.now = start + 200 * HOUR
    assert len(audits(conn, "no_trade_candle")) == len(gone) and audits(conn, "data_gap") == []
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] > 3

    # Backtest auf denselben Daten, wie Research sie laedt: Pausen flach aufgefuellt
    from tests.test_runner import T0
    data = {}
    for m in MARKETS:
        raw = [c for c in world.source.fetch_candles(m, "1h", T0, 10_000) if c.ts <= world.now and not (m == "ETH/EUR" and c.ts in gone)]
        data[m], _ = fill_small_gaps(raw, "1h", 8)
    strategy = SmaTrend(MARKETS, fast=5, slow=20)
    backtest = run_backtest(strategy, Dataset("s", "1h", data, "dev"), COSTS, eval_start=start,
                            protective_stop=strategy.stop_distance())
    # Groesse nach Risiko (Phase 3): verglichen werden die abgeschlossenen Trades
    paper = conn.execute("SELECT * FROM journal ORDER BY exit_ts, market").fetchall()
    closed = sorted(backtest.trades, key=lambda t: (t.exit_ts, t.market))
    # der Bot fuehrt zur Eroeffnung aus, nach einer verspaeteten Kerze eine Minute spaeter: verglichen wird die Stunde
    hour = lambda ts: ts // HOUR * HOUR
    assert [(e["market"], hour(e["entry_ts"]), hour(e["exit_ts"])) for e in paper] == \
           [(t.market, t.entry_ts, t.exit_ts) for t in closed]
    for e, t in zip(paper, closed):
        assert e["pnl_pct"] == pytest.approx(t.pnl_pct, abs=D("1e-4"))
    devs = compare_paper_to_backtest(engine, CandleStore(conn, full_access="trading"), "synthetic",
                                     {"sma_trend": lambda: SmaTrend(MARKETS, fast=5, slow=20)}, COSTS)
    assert len(devs) == 1 and not devs[0].flagged and abs(devs[0].gap) < 1e-4


def test_warmup_after_restart_uses_filled_candles_too():
    conn, world, engine, runner = build()
    store = CandleStore(conn, full_access="trading")
    # Historie mit einer Pause von 2 Stunden kurz vor dem Start
    hole = {world.now - 10 * HOUR, world.now - 9 * HOUR}
    original = world.fetch_candles
    world.fetch_candles = lambda m, tf, since, limit: [c for c in original(m, tf, since, limit)
                                                       if not (m == "BTC/EUR" and c.ts in hole)]
    strategy = engine.slots["sma_trend"].strategy
    strategy.__class__ = Recorder
    strategy.seen = []
    runner.start()
    seen = {ts: bars for ts, bars in strategy.seen}
    assert hole <= set(seen) and all(seen[ts]["BTC/EUR"][4] == 0.0 for ts in hole)
    assert not {r[0] for r in conn.execute("SELECT ts FROM candles WHERE market = 'BTC/EUR'")} & hole
    assert store.load("synthetic", "BTC/EUR", "1h")
