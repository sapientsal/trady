"""Beleg C: Was decken die Vergleichstests (assert_same_trades) an Faellen ab?
Zaehlt in den Backtests genau der Testdaten: Trades, Stops, Stop in der Einstiegskerze, Stop mit Kursluecke
(Eroeffnung unter dem Stop), Limit-Orders, Ablehnungen."""
from decimal import Decimal as D

import tests.test_trading as T
import tests.test_runner as R
from tests.conftest import T0
from trady.core.models import OrderType, Side
from trady.core.strategies.breakout import Breakout
from trady.core.strategies.sma_trend import SmaTrend
from trady.intelligence.dataset import Dataset
from trady.research.engine import run_backtest
from trady.trading.exchange.base import MarketInfo


def describe(name, bt, candles, tf_ms):
    by = {(m, c.ts): c for m, cs in candles.items() for c in cs}
    stops = [f for f in bt.fills if f.order_type is OrderType.STOP]
    same = [t for t in bt.trades if t.entry_ts == t.exit_ts]
    gap = [f for f in stops if by[(f.market, f.ts)].open < f.expected_price]
    limits = [f for f in bt.fills if f.order_type is OrderType.LIMIT]
    print(f"\n{name}: Trades {len(bt.trades)}, Stops {len(stops)}, Stop in der Einstiegskerze {len(same)}, "
          f"Stop mit Kursluecke {len(gap)}, Limit-Ausfuehrungen {len(limits)}, verpasste Limits {bt.missed_limits}, "
          f"Ablehnungen {len(bt.refusals)}: {sorted({r[2][:40] for r in bt.refusals})}")
    return len(same), len(gap), len(limits)


def test_what_the_exact_comparison_covers():
    out = []
    candles = T.synthetic()
    info = {m: MarketInfo(m, qty_decimals=4) for m in T.MARKETS}
    conn, engine = T.setup(info=info, caps=(D("0.20"), D("0.20")))
    for label, f in (("test_paper_trades_match (SmaTrend 10/30, 1d)", lambda: SmaTrend(T.MARKETS, fast=10, slow=30)),
                     ("test_paper_trades_match (Breakout 15/7, 1d)", lambda: Breakout(T.MARKETS, entry_lookback=15, exit_lookback=7))):
        s = f()
        bt = run_backtest(f(), Dataset("s", "1d", candles, "dev"), T.COSTS, initial_capital=1000,
                          protective_stop=s.stop_distance(), sizing=T.sizing_of(engine))
        out.append(describe(label, bt, candles, T.DAY))
    conn.close()

    candles = T.synthetic(seed=5)
    conn, engine = T.setup(max_open_risk="0.5", max_committed="0.9", max_committed_swing="0.9")
    f = lambda: Breakout(T.MARKETS, entry_lookback=15, exit_lookback=7)
    bt = run_backtest(f(), Dataset("s", "1d", candles, "dev"), T.COSTS, protective_stop=f().stop_distance(),
                      sizing=T.sizing_of(engine))
    out.append(describe("test_exchange_stop_fills_like_the_backtest (Breakout, 1d, seed 5)", bt, candles, T.DAY))
    conn.close()

    conn = R.db.connect()
    world = R.World(T0 + 700 * R.HOUR)
    engine, _ = R.engine_for(conn, world, **R.LOOSE)
    candles = {m: [c for c in world.source.fetch_candles(m, "1h", T0, 10_000) if c.ts <= world.now] for m in R.MARKETS}
    s = SmaTrend(R.MARKETS, fast=5, slow=20)
    bt = run_backtest(s, Dataset("s", "1h", candles, "dev"), R.COSTS, eval_start=T0 + 300 * R.HOUR,
                      protective_stop=s.stop_distance(), sizing=T.sizing_of(engine))
    out.append(describe("test_live_loop_matches_backtest (SmaTrend 5/20, 1h, 400 h)", bt, candles, R.HOUR))
    print("\nSumme: Stop in der Einstiegskerze", sum(o[0] for o in out), "| Stop mit Kursluecke", sum(o[1] for o in out),
          "| Limit-Ausfuehrungen", sum(o[2] for o in out))
