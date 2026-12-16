"""Beleg C: Die Zeitgleichheit im Vergleichstest haengt daran, dass der Test genau zum Kerzenschluss laeuft.
Derselbe Testaufbau wie test_paper_trades_match_the_backtest_exactly (Breakout), nur 30 s nach Kerzenschluss."""
from decimal import Decimal as D

import pytest

import tests.test_trading as T
from tests.conftest import DAY
from trady.core.strategies.breakout import Breakout
from trady.intelligence.dataset import Dataset
from trady.research.engine import run_backtest
from trady.trading.exchange.base import MarketInfo


def drive(engine, candles, offset_ms):
    by_ts = {}
    for m, cs in candles.items():
        for c in cs:
            by_ts.setdefault(c.ts, {})[m] = c
    engine.set_reserve("EUR", engine.venue.balances()["EUR"] - engine.initial_capital() + engine.reserve("EUR"))
    for ts in sorted(by_ts):
        bars = by_ts[ts]
        engine.clock.t = (ts + offset_ms) / 1000
        engine.on_open("1d", ts, {m: c.open for m, c in bars.items()})
        engine.clock.t = (ts + DAY + offset_ms) / 1000
        engine.on_close("1d", ts, bars, now=ts + DAY + offset_ms)


@pytest.mark.parametrize("offset_ms", [0, 30_000])
def test_exact_times_only_hold_when_the_tick_is_exactly_at_the_candle_close(offset_ms):
    factory = lambda: Breakout(T.MARKETS, entry_lookback=15, exit_lookback=7)
    candles = T.synthetic()
    info = {m: MarketInfo(m, qty_decimals=4) for m in T.MARKETS}
    conn, engine = T.setup(info=info, caps=(D("0.20"), D("0.20")))
    engine.add_strategy(factory(), timeframe="1d", capital=D(1000))
    drive(engine, candles, offset_ms)
    bt = run_backtest(factory(), Dataset("s", "1d", candles, "dev"), T.COSTS, initial_capital=1000,
                      protective_stop=factory().stop_distance(), sizing=T.sizing_of(engine))
    paper = conn.execute("SELECT * FROM journal ORDER BY exit_ts, market").fetchall()
    closed = sorted(bt.trades, key=lambda t: (t.exit_ts, t.market))
    same_money = sum((e["market"], e["qty"], e["entry_price"], e["exit_price"], e["pnl"]) ==
                     (t.market, t.qty, t.entry_price, t.exit_price, t.pnl) for e, t in zip(paper, closed))
    same_time = sum((e["entry_ts"], e["exit_ts"]) == (t.entry_ts, t.exit_ts) for e, t in zip(paper, closed))
    stop_before_entry = sum(e["exit_ts"] < e["entry_ts"] for e in paper)
    print(f"\n[C] Abstand {offset_ms // 1000} s: Trades Paper {len(paper)} / Backtest {len(closed)}; Menge, Preis, Ergebnis "
          f"gleich: {same_money}; Zeiten gleich: {same_time}; Stop-Ausstieg mit Zeit < Folgekerze (auf Kerzenbeginn gebucht): "
          f"{sum(e['exit_reason'] == 'Stop-Loss an der Boerse' for e in paper)}; Ausstieg vor Einstieg: {stop_before_entry}")
    if offset_ms == 0:
        assert T.assert_same_trades(paper, bt) == 0
    else:
        assert same_money == len(paper) == len(closed) and same_time == 0
        with pytest.raises(AssertionError):
            T.assert_same_trades(paper, bt)
