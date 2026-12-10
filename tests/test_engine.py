from decimal import Decimal as D
import pytest

from tests.conftest import DAY, T0, make_candles
from trady.core.costs import ConstantFx, CostModel, FxSeries
from trady.research.engine import run_backtest
from trady.research.lookahead import LookaheadDetected, check_no_lookahead
from trady.core.config import load_config
from trady.intelligence.dataset import Dataset
from trady.core.models import Candle, OrderType, Side, Signal
from trady.core.strategies.base import Strategy
from trady.core.strategies.buy_and_hold import BuyAndHold

M = "BTC/EUR"
FREE = CostModel.free()


class Scripted(Strategy):
    """Gibt vorgegebene Signale an vorgegebenen Kerzen aus (Index der Kerze -> Signale)."""

    name = "scripted"
    default_params = {"warm": 0}

    def __init__(self, markets, script, **params):
        super().__init__(markets, **params)
        self.script = script
        self.seen = []

    @property
    def warmup(self):
        return self.params["warm"]

    def on_bar(self, ts, bars):
        self.seen.append((ts, dict(bars)))
        return list(self.script.get(len(self.seen) - 1, []))


def ds(closes, market=M, **kw):
    return Dataset("test", "1d", {market: make_candles(closes, **kw)}, "dev")


def test_strategy_only_ever_sees_the_closed_bar():
    data = ds([100, 110, 120])
    strat = Scripted([M], {})
    run_backtest(strat, data, FREE)
    assert [ts for ts, _ in strat.seen] == [T0, T0 + DAY, T0 + 2 * DAY]
    for i, (_, bars) in enumerate(strat.seen):
        assert bars == {M: data.candles[M][i].bar()}


def test_signal_at_close_fills_at_next_open_never_same_close():
    # Kerze 1 schliesst bei 110, Kerze 2 eroeffnet bei 130
    data = ds([100, 110, 125, 125], opens=[100, 100, 130, 125])
    res = run_backtest(Scripted([M], {1: [Signal(M, 1.0, "rein")]}), data, FREE)
    (fill,) = res.fills
    assert fill.ts == T0 + 2 * DAY and fill.signal_ts == T0 + DAY
    assert fill.price == 130 and fill.expected_price == 110
    assert fill.ts > fill.signal_ts


def test_signal_on_last_bar_is_never_filled():
    res = run_backtest(Scripted([M], {2: [Signal(M, 1.0)]}), ds([100, 110, 120]), FREE)
    assert not res.fills and res.final_equity == 1000


def test_costs_are_charged_exactly():
    costs = CostModel(maker_fee=0.0015, taker_fee=0.0025, slippage=0.001, half_spread=0.001)
    data = ds([100, 100, 110, 110, 110], opens=[100, 100, 100, 110, 110])
    script = {0: [Signal(M, 1.0, "rein")], 2: [Signal(M, 0.0, "raus")]}
    res = run_backtest(Scripted([M], script), data, costs, initial_capital=1000)
    buy, sell = res.fills
    # Handrechnung in Decimal: jede Zahl stimmt exakt, nicht nur ungefaehr
    assert buy.price == D("100.2") and sell.price == D("109.78")
    qty = 1000 / (D("100.2") * D("1.0025"))
    assert buy.qty == qty
    expected = qty * D("109.78") * (1 - D("0.0025"))
    assert abs(res.final_equity - expected) < D("1e-20")
    assert abs(res.fees - (qty * D("100.2") * D("0.0025") + qty * D("109.78") * D("0.0025"))) < D("1e-20")
    # ohne Kosten waeren es 1100
    assert res.final_equity < 1100
    (trade,) = res.trades
    assert abs(trade.pnl - (expected - 1000)) < D("1e-20") and trade.entry_reason == "rein" and trade.exit_reason == "raus"


def test_stressed_costs_double_everything():
    c = CostModel(0.001, 0.002, 0.003, 0.004, 0.0002).stressed()
    assert (c.maker_fee, c.taker_fee, c.slippage, c.half_spread, c.limit_through) == (D("0.002"), D("0.004"), D("0.006"), D("0.008"), D("0.0002"))
    with pytest.raises(ValueError):
        CostModel(-0.1, 0, 0, 0)


def test_cost_model_from_config():
    cfg = load_config()
    usdc, eur = CostModel.from_config(cfg, "USDC"), CostModel.from_config(cfg, "EUR")
    assert usdc.taker_fee == D("0.0005") and eur.taker_fee == D("0.0025") and eur.maker_fee == D("0.0015")
    with pytest.raises(KeyError):
        CostModel.from_config(cfg, "DOGE")


def test_buy_and_hold_without_costs_equals_price_change():
    data = ds([100, 100, 150, 200], opens=[100, 100, 100, 150])
    res = run_backtest(BuyAndHold([M]), data, FREE)
    assert res.final_equity == 2000                  # exakt: Kauf zur Eroeffnung 100, Schluss 200
    assert res.open_positions and not res.trades


def test_never_goes_short_or_uses_leverage():
    data = ds([100, 90, 80, 70])
    script = {0: [Signal(M, 0.0)], 1: [Signal(M, 1.0)], 2: [Signal(M, 1.0)]}
    res = run_backtest(Scripted([M], script), data, FREE)
    assert all(f.side is Side.BUY for f in res.fills) and len(res.fills) == 1
    assert sum(f.qty * f.price for f in res.fills) <= 1000 + 1e-9


LIMIT = dict(order_type=OrderType.LIMIT)


def test_limit_order_touch_is_not_a_fill():
    costs = CostModel(0.0015, 0.0025, 0.001, 0.001, limit_through=0.001)
    # Tief der naechsten Kerze beruehrt 100 genau: keine Ausfuehrung
    candles = [Candle(T0, 105, 106, 104, 105, 1), Candle(T0 + DAY, 105, 106, 100.0, 104, 1),
               Candle(T0 + 2 * DAY, 104, 105, 103, 104, 1)]
    data = Dataset("test", "1d", {M: candles}, "dev")
    script = {0: [Signal(M, 1.0, limit_price=100.0, **LIMIT)]}
    res = run_backtest(Scripted([M], script), data, costs)
    assert not res.fills and res.missed_limits == 1 and res.final_equity == 1000


def test_limit_order_fills_at_limit_with_maker_fee_when_traded_through():
    costs = CostModel(0.0015, 0.0025, 0.001, 0.001, limit_through=0.001)
    candles = [Candle(T0, 105, 106, 104, 105, 1), Candle(T0 + DAY, 105, 106, 99.0, 104, 1)]
    data = Dataset("test", "1d", {M: candles}, "dev")
    script = {0: [Signal(M, 1.0, limit_price=100.0, **LIMIT)]}
    res = run_backtest(Scripted([M], script), data, costs)
    (fill,) = res.fills
    assert fill.price == 100 and fill.order_type is OrderType.LIMIT
    assert fill.fee == fill.qty * 100 * D("0.0015")
    assert res.missed_limits == 0

    worst = run_backtest(Scripted([M], script), data, costs, order_mode="market_only")
    (wfill,) = worst.fills
    assert wfill.order_type is OrderType.MARKET and wfill.price == 105 * D("1.002")
    assert wfill.fee == wfill.qty * wfill.price * D("0.0025")


def test_missed_limit_exit_falls_back_to_market():
    candles = make_candles([100, 100, 100, 100, 100])
    data = Dataset("test", "1d", {M: candles}, "dev")
    script = {0: [Signal(M, 1.0)], 1: [Signal(M, 0.0, limit_price=150.0, **LIMIT)]}
    res = run_backtest(Scripted([M], script), data, FREE)
    assert res.limit_fallbacks == 1 and not res.open_positions
    assert [f.order_type for f in res.fills] == [OrderType.MARKET, OrderType.MARKET]
    assert res.fills[1].ts == T0 + 3 * DAY     # Limit auf Kerze 2 verfehlt, Market auf Kerze 3

    stuck = run_backtest(Scripted([M], script), data, FREE, limit_exit_fallback=False)
    assert stuck.open_positions and stuck.missed_limits == 1


def test_new_signal_cancels_pending_order():
    data = ds([100, 100, 100, 100])
    strat = Scripted([M], {0: [Signal(M, 1.0, limit_price=50.0, **LIMIT)]})
    res = run_backtest(strat, data, FREE, limit_ttl_bars=5)
    assert res.missed_limits == 0 and not res.fills     # Order lief bis zum Ende, ohne zu verfallen
    strat = Scripted([M], {0: [Signal(M, 1.0, limit_price=50.0, **LIMIT)], 1: [Signal(M, 0.0)]})
    res = run_backtest(strat, data, FREE, limit_ttl_bars=5)
    assert res.cancelled == 1 and not res.fills


def test_usdc_cash_loses_euro_value_when_dollar_falls():
    market = "BTC/USDC"
    data = ds([100, 100, 100, 100], market=market)
    # 1 USDC faellt von 1.00 auf 0.90 Euro
    fx = FxSeries(make_candles([1.0, 0.97, 0.94, 0.90], spread=0.0), "1d")
    res = run_backtest(Scripted([market], {}), data, FREE, fx=fx, initial_capital=1000)
    assert not res.fills
    assert res.final_equity == pytest.approx(900)
    assert [round(v) for _, v in res.equity] == [1000, 970, 940, 900]


def test_fx_rate_is_only_known_after_candle_close():
    fx = FxSeries(make_candles([1.0, 2.0, 3.0], spread=0.0), "1d")
    assert fx.rate_at(T0) == 1.0                 # vor dem ersten Schluss: Eroeffnung
    assert fx.rate_at(T0 + DAY) == 1.0           # Kerze 0 ist geschlossen
    assert fx.rate_at(T0 + 2 * DAY - 1) == 1.0   # Kerze 1 noch offen
    assert fx.rate_at(T0 + 2 * DAY) == 2.0
    assert ConstantFx(0.5).rate_at(123) == 0.5


def test_warmup_suppresses_signals_and_eval_start_delays_trading():
    data = ds([100] * 10)
    script = {i: [Signal(M, 1.0 if i % 2 == 0 else 0.0)] for i in range(10)}
    res = run_backtest(Scripted([M], script, warm=4), data, FREE)
    assert min(ts for ts, _ in res.signals) == T0 + 4 * DAY

    res = run_backtest(Scripted([M], script), data, FREE, eval_start=T0 + 6 * DAY)
    assert res.start == T0 + 6 * DAY and len(res.equity) == 4
    assert min(f.ts for f in res.fills) >= T0 + 7 * DAY


def test_multi_market_rebalance_sells_before_buying():
    a, b = "BTC/EUR", "ETH/EUR"
    data = Dataset("test", "1d", {a: make_candles([100] * 5), b: make_candles([10] * 5)}, "dev")
    script = {0: [Signal(a, 1.0)], 2: [Signal(a, 0.0), Signal(b, 1.0)]}
    res = run_backtest(Scripted([a, b], script), data, FREE)
    assert [(f.market, f.side) for f in res.fills] == [(a, Side.BUY), (a, Side.SELL), (b, Side.BUY)]
    assert res.open_positions == {b: pytest.approx(100.0)}


def test_engine_rejects_bad_input():
    with pytest.raises(ValueError):
        run_backtest(Scripted(["XRP/EUR"], {}), ds([1, 2]), FREE)
    with pytest.raises(ValueError):
        run_backtest(Scripted([M], {}), ds([1, 2]), FREE, order_mode="zauber")
    with pytest.raises(ValueError):
        run_backtest(Scripted([M], {}), ds([1, 2]), FREE, eval_start=T0 + 99 * DAY)


# --- Zukunftsdaten ----------------------------------------------------------

class Cheater(Strategy):
    """Schaut verbotenerweise in die naechste Kerze."""

    name = "cheater"
    default_params = {}

    def __init__(self, markets, dataset):
        super().__init__(markets)
        self.future = {c.ts: c for c in dataset.candles[markets[0]]}

    @property
    def warmup(self):
        return 0

    def on_bar(self, ts, bars):
        nxt = self.future.get(ts + DAY)
        if nxt is None:
            return []
        return [Signal(self.markets[0], 1.0 if nxt.close > nxt.open else 0.0)]


def wavy(n=120):
    return [100 + 10 * ((i * 7) % 13) / 13 + i * 0.1 for i in range(n)]


def test_lookahead_check_catches_a_cheater():
    data = ds(wavy())
    # Die Strategie bekommt den ganzen Datensatz in die Hand und liest die naechste Kerze
    with pytest.raises(LookaheadDetected):
        check_no_lookahead(lambda d: Cheater([M], d), data)


def test_lookahead_check_passes_honest_strategies():
    from trady.core.strategies.breakout import Breakout
    from trady.core.strategies.sma_trend import SmaTrend

    data = ds(wavy(300))
    assert check_no_lookahead(lambda: SmaTrend([M], fast=5, slow=20), data, cuts=4) == 4
    assert check_no_lookahead(lambda: Breakout([M], entry_lookback=10, exit_lookback=5), data) == 3
    assert check_no_lookahead(lambda: BuyAndHold([M]), data) == 3


# --- Stop-Loss an der Boerse -------------------------------------------------

def test_protective_stop_sells_at_stop_and_blocks_nothing_else():
    costs = CostModel(0.0, 0.001, 0.0, 0.0)
    candles = [Candle(T0, 100, 100, 100, 100, 1), Candle(T0 + DAY, 100, 101, 99, 100, 1),
               Candle(T0 + 2 * DAY, 100, 100, 80, 82, 1), Candle(T0 + 3 * DAY, 82, 83, 81, 82, 1)]
    data = Dataset("test", "1d", {M: candles}, "dev")
    res = run_backtest(Scripted([M], {0: [Signal(M, 1.0)]}), data, costs, protective_stop=0.10)
    buy, stop = res.fills
    entry = buy.price * D("1.001")                 # Einstand je Stueck inklusive Gebuehr
    assert stop.order_type is OrderType.STOP and float(stop.price) == pytest.approx(float(entry) * 0.9)
    assert res.stops == 1 and not res.open_positions and res.trades[0].exit_reason == "Stop-Loss an der Boerse"
    # Groesse nach Risiko (Engine-Version 2): nur ein Teil des Kapitals ist investiert, der Rest bleibt Kasse
    assert res.final_equity == 1000 - buy.qty * buy.price - buy.fee + stop.qty * stop.price - stop.fee

    without = run_backtest(Scripted([M], {0: [Signal(M, 1.0)]}), data, costs)
    assert without.open_positions and without.final_equity < res.final_equity


def test_protective_stop_fills_at_open_when_price_gaps_below():
    candles = [Candle(T0, 100, 100, 100, 100, 1), Candle(T0 + DAY, 100, 101, 99, 100, 1),
               Candle(T0 + 2 * DAY, 70, 72, 69, 71, 1)]
    data = Dataset("test", "1d", {M: candles}, "dev")
    res = run_backtest(Scripted([M], {0: [Signal(M, 1.0)]}), data, FREE, protective_stop=0.10)
    assert res.fills[-1].price == 70                # Kurs eroeffnet unter dem Stop: schlechtere Eroeffnung zaehlt


def test_double_spread_changes_only_the_spread():
    c = CostModel(0.001, 0.002, 0.003, 0.004, 0.0002)
    d = c.double_spread()
    assert d.half_spread == c.half_spread * 2
    assert (d.maker_fee, d.taker_fee, d.slippage, d.limit_through) == (c.maker_fee, c.taker_fee, c.slippage, c.limit_through)
