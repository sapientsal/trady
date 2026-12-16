"""Beleg F / Befund 2 auf Ebene des Runners: derselbe Lauf mit rsi_reversion (1h), einmal ohne und einmal mit
einem Neustart (neue Verbindung, neue Engine, Aufwaermen, Abgleich) wie in tests/test_runner.py."""
from decimal import Decimal as D

import tests.test_runner as R
import tests.test_trading as T
from tests.conftest import T0
from trady.core import db
from trady.core.strategies.mean_reversion import RsiMeanReversion
from trady.intelligence.dataset import Dataset
from trady.intelligence.store import CandleStore
from trady.research.engine import run_backtest
from trady.trading.runner import LiveRunner

START = T0 + 300 * R.HOUR
HOURS = 1500


def strategies():
    return [(RsiMeanReversion(R.MARKETS), D(1000))]


def find_restart_hours():
    """Stunden, an denen ein frisch aufgewaermter RSI (65 Kerzen) ein anderes Ziel hat als der durchgehende."""
    world = R.World(START + HOURS * R.HOUR)
    full = R.SyntheticSource(start=T0, end=R.END, seed=4, max_limit=100_000)
    candles = {m: full.fetch_candles(m, "1h", T0, 100_000) for m in R.MARKETS}
    first = min(i for i, c in enumerate(candles[R.MARKETS[0]]) if c.ts >= START - 65 * R.HOUR)
    full, s = {}, RsiMeanReversion(R.MARKETS)
    n = min(len(c) for c in candles.values())
    for i in range(first, n):
        full[i] = {x.market: x.target_weight for x in s.handle_bar(candles[R.MARKETS[0]][i].ts, {m: candles[m][i] for m in R.MARKETS})}
    out = []
    for r in range(first + 65 + 20, n - 30):
        s = RsiMeanReversion(R.MARKETS)
        for i in range(r - 65, r + 1):
            sig = {x.market: x.target_weight for x in s.handle_bar(candles[R.MARKETS[0]][i].ts, {m: candles[m][i] for m in R.MARKETS})}
        if sig != full[r]:
            out.append((candles[R.MARKETS[0]][r].ts - START) // R.HOUR)
    return out


def go(new_database, restart_at):
    new_database()
    conn = db.connect()
    world = R.World(START)
    engine, notifier = R.engine_for(conn, world, strategies=strategies(), **R.LOOSE)
    runner = LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier, clock=world.clock,
                        sleep=lambda s: None)
    runner.start()
    for i in range(HOURS):
        world.now += R.HOUR
        runner.tick()
        if i == restart_at:
            conn.close()
            conn = db.connect()
            engine, notifier = R.engine_for(conn, world, strategies=strategies(), **R.LOOSE)
            runner = LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier,
                                clock=world.clock, sleep=lambda s: None)
            runner.start()
            assert engine.reconcile() == []
    journal = [(r["market"], (r["entry_ts"] - START) // R.HOUR, (r["exit_ts"] - START) // R.HOUR,
                round(float(r["pnl_pct"]) * 100, 2)) for r in conn.execute("SELECT * FROM journal ORDER BY entry_ts, market")]
    full = R.SyntheticSource(start=T0, end=R.END, seed=4, max_limit=100_000)       # alle Kerzen (World liefert je Abruf 1000)
    cut = {m: [c for c in full.fetch_candles(m, "1h", T0, 100_000) if c.ts <= world.now] for m in R.MARKETS}
    s = RsiMeanReversion(R.MARKETS)
    bt = run_backtest(s, Dataset("s", "1h", cut, "dev"), R.COSTS, eval_start=START, protective_stop=s.stop_distance(),
                      sizing=T.sizing_of(runner.engine))
    backtest = [(t.market, (t.entry_ts - START) // R.HOUR, (t.exit_ts - START) // R.HOUR,
                 round(float(t.pnl_pct) * 100, 2)) for t in sorted(bt.trades, key=lambda t: (t.entry_ts, t.market))]
    refused = [tuple(r) for r in conn.execute("SELECT (ts - %s) / 3600000, market, reason FROM portfolio_decisions WHERE NOT approved ORDER BY id" % START)]
    return journal, backtest, refused, bt.refusals


def test_restart_changes_trades_of_rsi_reversion(new_database):
    hours = find_restart_hours()
    print("\nStunden mit anderem Ziel nach frischem Aufwaermen:", len(hours), "von", HOURS, "| erste:", hours[:10])
    assert hours
    plain, backtest, refused, bt_refused = go(new_database, 10**9)
    print("ohne Neustart: Trades", len(plain), "| Backtest", len(backtest), "| gleich:", plain == backtest)
    print("  nur Paper:", [t for t in plain if t not in backtest])
    print("  nur Backtest:", [t for t in backtest if t not in plain])
    print("  Ablehnungen Paper:", refused[:6], len(refused))
    print("  Ablehnungen Backtest:", [((a - START) // R.HOUR, b, c) for a, b, c in bt_refused][:6], len(bt_refused))
    restart_at = hours[0] - 1          # Neustart direkt nach der Kerze davor
    crashed, _, _, _ = go(new_database, restart_at)
    only_plain = [t for t in plain if t not in crashed]
    only_crashed = [t for t in crashed if t not in plain]
    print(f"mit Neustart in Stunde {restart_at}: Trades {len(crashed)}")
    print("  nur ohne Neustart (= Backtest):", only_plain)
    print("  nur mit Neustart:", only_crashed)
    assert plain == backtest          # ohne Neustart: Paper = Backtest (Zeit auf die Stunde, Ergebnis auf 0,01 %)
    assert crashed != plain
