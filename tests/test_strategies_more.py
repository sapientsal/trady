from datetime import datetime, timezone

import pytest

from tests.conftest import DAY, T0, make_candles
from trady.core.costs import CostModel
from trady.research.engine import run_backtest
from trady.research.lookahead import check_no_lookahead
from trady.intelligence.dataset import Dataset
from trady.intelligence.sources import SyntheticSource
from trady.core.models import Candle, to_ms
from trady.core.strategies.base import TargetTracker, all_strategies
from trady.core.strategies.indicators import Atr, RollingStd, Rsi
from trady.core.strategies.intraday import (IntradayMomentum, OpeningRangeBreakout, VolatilitySqueeze, VwapReversion)
from trady.core.strategies.mean_reversion import RsiMeanReversion
from trady.core.strategies.momentum_rotation import MomentumRotation
from trady.core.strategies.sma_trend import SmaTrend
from trady.core.strategies.vol_filter import VolatilityFilter

M = "BTC/EUR"
M15 = 900_000
# Ein Wintertag: New York 9:30 = 14:30 UTC
DAY0 = to_ms(datetime(2024, 1, 10, tzinfo=timezone.utc))


def changes(strategy, candles, market=M):
    """Zielwechsel als (Index der Kerze, Gewicht, Grund)."""
    out, tracker = [], TargetTracker()
    for i, c in enumerate(candles):
        for s in tracker.changed(strategy.handle_bar(c.ts, {market: c})):
            out.append((i, s.target_weight, s.reason))
    return out


def bars15(rows, start=DAY0):
    """rows: (open, high, low, close, volume) je 15-Minuten-Kerze."""
    return [Candle(start + i * M15, *row) for i, row in enumerate(rows)]


def flat(n, price=100.0, volume=10.0):
    return [(price, price * 1.001, price * 0.999, price, volume)] * n


# --- Indikatoren ------------------------------------------------------------

def test_rsi_extremes_and_midpoint():
    rsi = Rsi(3)
    assert [rsi.update(v) for v in [1, 2, 3]] == [None, None, None]
    assert rsi.update(4) == 100.0
    down = Rsi(3)
    for v in [10, 9, 8, 7]:
        last = down.update(v)
    assert last == 0.0
    mixed = Rsi(2)
    for v in [10, 11, 10]:
        last = mixed.update(v)
    assert last == pytest.approx(50.0)


def test_rolling_std_and_atr():
    s = RollingStd(4)
    for v in [2, 4, 4, 6]:
        s.update(v)
    assert s.mean == 4 and s.std == pytest.approx(2 ** 0.5)
    atr = Atr(2)
    assert atr.update(11, 9, 10) is None
    assert atr.update(13, 10, 12) == pytest.approx((2 + 3) / 2)   # True Range 2 und 3
    assert atr.relative == pytest.approx(2.5 / 12)


# --- Swing ------------------------------------------------------------------

def test_rsi_reversion_buys_dip_and_exits_on_recovery():
    closes = [100, 101, 100, 101, 100, 90, 80, 85, 95, 105, 110]
    got = changes(RsiMeanReversion([M], period=3, entry=30, exit=55, max_bars=10), make_candles(closes))
    assert [(i, w) for i, w, _ in got] == [(5, 1.0), (8, 0.0)]
    assert "unter 30" in got[0][2] and "erholt" in got[1][2]


def test_rsi_reversion_time_exit_in_a_crash():
    closes = [100, 101, 100, 101, 100] + [90 * 0.97 ** i for i in range(12)]
    got = changes(RsiMeanReversion([M], period=3, entry=30, exit=55, max_bars=4), make_candles(closes))
    assert got[0][:2] == (5, 1.0)
    assert got[1][1] == 0.0 and "Zeit-Ausstieg" in got[1][2] and got[1][0] == 9


def test_momentum_rotation_picks_leader_or_cash():
    a, b = "BTC/EUR", "ETH/EUR"
    strat, tracker = MomentumRotation([a, b], lookback=3, hold_bars=2), TargetTracker()
    rising, falling = [100, 101, 102, 103, 104, 105, 90, 80, 70, 60, 50, 40], [100] * 6 + [99, 98, 97, 96, 95, 94]
    log = []
    for i, (ca, cb) in enumerate(zip(make_candles(rising), make_candles(falling))):
        for s in tracker.changed(strat.handle_bar(ca.ts, {a: ca, b: cb})):
            log.append((i, s.market, s.target_weight))
    assert log[0] == (4, a, 1.0)                       # nach der Aufwaermphase: BTC ist staerker
    assert (log[-1][1], log[-1][2]) == (a, 0.0)        # beide im Minus: Cash
    assert all(w in (0.0, 1.0) for _, _, w in log)
    assert not any(m == b and w > 0 for _, m, w in log)


def test_momentum_rotation_only_redecides_every_hold_bars():
    a, b = "BTC/EUR", "ETH/EUR"
    strat, tracker = MomentumRotation([a, b], lookback=2, hold_bars=5), TargetTracker()
    ca = make_candles([100, 110, 120, 130, 90, 80, 70, 60, 50, 40])
    cb = make_candles([100, 101, 102, 103, 140, 150, 160, 170, 180, 190])
    log = []
    for i, (x, y) in enumerate(zip(ca, cb)):
        for s in tracker.changed(strat.handle_bar(x.ts, {a: x, b: y})):
            log.append((i, s.market, s.target_weight))
    # Entscheidung bei Kerze 2 (wirksam ab 3), naechste erst 5 Kerzen spaeter
    assert log[0] == (3, a, 1.0)
    switch = [i for i, m, w in log if m == b and w == 1.0]
    assert switch == [7]


def test_volatility_filter_halves_and_exits():
    calm = [(100, 101, 99, 100, 1)] * 6
    wild = [(100, 104, 96, 100, 1)] * 3         # ATR 8 %
    crazy = [(100, 108, 92, 100, 1)] * 3        # ATR 16 %
    candles = [Candle(T0 + i * DAY, *r) for i, r in enumerate(calm + wild + crazy)]

    class AlwaysLong(SmaTrend):
        def on_bar(self, ts, bars):
            return [self.signal(M, 1.0, "immer drin", bars[M].close)]

    inner = AlwaysLong([M], fast=1, slow=2)
    filt = VolatilityFilter(inner, atr_period=2, reduce_atr=0.06, max_atr=0.10)
    got = changes(filt, candles)
    assert [w for _, w, _ in got] == [1.0, 0.5, 0.0]
    assert "halbe Groesse" in got[1][2] and "raus" in got[2][2]
    assert filt.name == "sma_trend+volfilter" and filt.variant_key != inner.variant_key
    with pytest.raises(ValueError):
        VolatilityFilter(inner, reduce_atr=0.2, max_atr=0.1)


# --- Day Trading ------------------------------------------------------------

def test_vwap_reversion_entry_exit_and_stop_blocks_reentry():
    rows = flat(12) + [(100, 100, 98, 98.5, 10)] + [(98.5, 100.2, 98.5, 100.1, 10)]
    got = changes(VwapReversion([M], entry_dev=0.01, stop=0.015, min_bars=12), bars15(rows))
    assert [(i, w) for i, w, _ in got] == [(12, 1.0), (13, 0.0)]
    assert "unter Tages-VWAP" in got[0][2] and "Rueckkehr" in got[1][2]

    rows = flat(12) + [(100, 100, 98, 98.5, 10), (98.5, 98.5, 96, 96.5, 10), (96.5, 96.5, 94, 94.0, 10)] + flat(5, 94.0)
    got = changes(VwapReversion([M], entry_dev=0.01, stop=0.015, min_bars=12), bars15(rows))
    assert [(i, w) for i, w, _ in got] == [(12, 1.0), (13, 0.0)] and got[1][2] == "Stop"   # kein zweiter Kauf heute


def test_vwap_resets_each_day_and_needs_min_bars():
    # 23:00 bis 23:45 des Vortags teuer, dann neuer Tag deutlich tiefer: kein Kauf, weil der VWAP neu beginnt
    rows = flat(4, 200.0) + flat(20, 100.0)
    got = changes(VwapReversion([M], min_bars=12), bars15(rows, start=DAY0 - 4 * M15))
    assert got == []


def test_intraday_positions_are_closed_before_end_of_day():
    # Einstieg am Abend, danach kein Ausstiegsgrund: um 23:00 UTC wird trotzdem geschlossen
    start = DAY0 + 18 * 3_600_000
    rows = flat(12) + [(100, 100, 98, 98.5, 10)] + flat(10, 98.5)
    candles = bars15(rows, start=start)
    got = changes(VwapReversion([M], min_bars=12, stop=0.5), candles)
    assert got[0][:2] == (12, 1.0)
    assert got[1][1] == 0.0 and "Tagesende" in got[1][2]
    assert VwapReversion.minute_of_day(candles[got[1][0]].ts) == 23 * 60

    res = run_backtest(VwapReversion([M], min_bars=12, stop=0.5), Dataset("t", "15m", {M: candles}, "dev"),
                       CostModel.free())
    assert not res.open_positions
    sell = res.fills[-1]
    assert VwapReversion.minute_of_day(sell.ts) == 23 * 60 + 15   # verkauft vor Mitternacht


def test_opening_range_breakout_uses_new_york_open():
    assert OpeningRangeBreakout.ny_minute(DAY0 + 14 * 3_600_000 + 30 * 60_000) == 9 * 60 + 30
    summer = to_ms(datetime(2024, 7, 10, 13, 30, tzinfo=timezone.utc))
    assert OpeningRangeBreakout.ny_minute(summer) == 9 * 60 + 30     # Sommerzeit: 13:30 UTC

    pre = flat(58)                                       # 00:00 bis 14:30 UTC
    rng = [(100, 102, 99, 101, 10)] * 4                  # 14:30 bis 15:30: Spanne 99 bis 102
    after = [(101, 101.5, 100.5, 101, 10), (101, 103, 101, 102.5, 10), (102.5, 103, 102, 102.5, 10),
             (102.5, 102.5, 98, 98.5, 10), (98.5, 104, 98, 103.5, 10)]
    got = changes(OpeningRangeBreakout([M]), bars15(pre + rng + after))
    assert [(i, w) for i, w, _ in got] == [(63, 1.0), (65, 0.0)]
    assert "Stop" in got[1][2]                           # und kein zweiter Kauf am selben Tag

    # Ein Hoch VOR der Eroeffnung zaehlt nicht zur Spanne
    early = flat(50) + [(100, 110, 100, 100, 10)] + flat(7) + rng + [(101, 103, 101, 102.5, 10)]
    got = changes(OpeningRangeBreakout([M]), bars15(early))
    assert [(i, w) for i, w, _ in got] == [(62, 1.0)]


def test_intraday_momentum_needs_volume_and_direction():
    spike_up = (100, 101.2, 100, 101.0, 50)
    spike_down = (100, 100, 98.8, 99.0, 50)
    quiet_up = (100, 101.2, 100, 101.0, 10)
    strat = lambda: IntradayMomentum([M], vol_mult=3, lookback=5, stop=0.006, hold_bars=3)
    assert changes(strat(), bars15(flat(8) + [spike_down] + flat(3))) == []
    assert changes(strat(), bars15(flat(8) + [quiet_up] + flat(3))) == []
    got = changes(strat(), bars15(flat(8) + [spike_up] + flat(6, 101.0)))
    assert [(i, w) for i, w, _ in got] == [(8, 1.0), (11, 0.0)] and "Zeit-Ausstieg" in got[1][2]
    got = changes(strat(), bars15(flat(8) + [spike_up] + [(101, 101, 100, 100.2, 10)] + flat(3, 100.2)))
    assert [(i, w, r) for i, w, r in got][1] == (9, 0.0, "Stop")


def test_volatility_squeeze_breakout():
    def series(n_wide, n_tight):
        wide = [(100, 101, 99, 100 + (1 if i % 2 else -1), 10) for i in range(n_wide)]
        tight = [(100, 100.05, 99.95, 100 + (0.02 if i % 2 else -0.02), 10) for i in range(n_tight)]
        return wide + tight

    make = lambda: VolatilitySqueeze([M], window=5, squeeze_lookback=10, squeeze_ratio=0.5)
    base = series(20, 12)
    got = changes(make(), bars15(base + [(100, 101, 100, 100.8, 10)] + [(100.8, 101, 99, 99.5, 10)]))
    assert [(i, w) for i, w, _ in got] == [(32, 1.0), (33, 0.0)]
    # Ohne enge Phase davor: derselbe Sprung ist kein Signal
    got = changes(make(), bars15(series(32, 0) + [(100, 103.5, 100, 103.2, 10)]))
    assert got == []


# --- Alle Strategien: Pflichten --------------------------------------------

def test_every_registered_strategy_passes_the_lookahead_check_and_stays_long_only():
    start = DAY0
    src = SyntheticSource(start=start, end=start + 12 * DAY, seed=3)
    markets = ["BTC/EUR", "ETH/EUR", "XRP/EUR"]
    data = Dataset("synthetic", "15m", {m: src.fetch_candles(m, "15m", start, 10_000) for m in markets}, "dev")
    seen = set()
    # Auf den Testdaten gibt es keine Volumenspitzen. Damit die Pruefung nicht leer laeuft, bekommt diese
    # Strategie hier eine niedrige Schwelle: jede Strategie muss in diesem Test wirklich Signale liefern.
    easier = {"intraday_momentum": {"vol_mult": 1.05}}
    for name, cls in all_strategies().items():
        make = lambda: cls(markets, **easier.get(name, {}))
        assert check_no_lookahead(make, data, cuts=2) == 2, name
        res = run_backtest(make(), data, CostModel(0.0015, 0.0025, 0.0005, 0.0003))
        assert res.signals, f"{name}: keine Signale, die Zukunftspruefung waere leer"
        assert all(0 <= s.target_weight <= 1 for _, s in res.signals), name
        assert min(v for _, v in res.equity) > 0, name
        if cls.area == "daytrading":
            # keine Position ueber Mitternacht: um 23:30 UTC ist alles verkauft
            for ts, invested in zip((t for t, _ in res.equity), res.invested):
                if (ts % DAY) == 23 * 3_600_000 + 45 * 60_000:
                    assert not invested, name
        seen.add(name)
    assert {"vwap_reversion", "opening_range_breakout", "intraday_momentum", "volatility_squeeze",
            "rsi_reversion", "momentum_rotation", "sma_trend", "breakout"} <= seen
