import math

import pytest

from tests.conftest import DAY, T0, T1, make_candles
from trady.core.costs import CostModel
from trady.research.engine import BacktestResult, run_backtest
from trady.research.experiments import count_variants, record_experiment, sharpe_hurdle
from trady.research.metrics import compute_metrics, curve_r2
from trady.core.regimes import BEAR, BULL, CHAOS, SIDEWAYS, UNKNOWN, RegimeClassifier, label_candles
from trady.research.runner import MIX, evaluate_strategy
from trady.research.suspicion import suspicion_flags
from trady.intelligence.dataset import Dataset, HoldoutGuard, load_dataset
from trady.intelligence.download import download_history
from trady.core.models import OrderType
from trady.core.strategies.base import Strategy, TargetTracker, all_strategies, get_strategy, register
from trady.core.strategies.breakout import Breakout
from trady.core.strategies.buy_and_hold import BuyAndHold
from trady.core.strategies.indicators import RollingExtreme, RollingMean
from trady.core.strategies.sma_trend import SmaTrend

M = "BTC/EUR"
FREE = CostModel.free()


def feed(strategy, closes, market=M):
    """Fuettert Kerze fuer Kerze und liefert nur Zielwechsel, wie Engine und Live-Betrieb."""
    out, tracker = [], TargetTracker()
    for c in make_candles(closes):
        for s in tracker.changed(strategy.handle_bar(c.ts, {market: c})):
            out.append(((c.ts - T0) // DAY, s))
    return out


# --- Plugins ----------------------------------------------------------------

def test_registry_and_profiles():
    names = set(all_strategies())
    assert {"sma_trend", "breakout", "buy_and_hold"} <= names
    assert get_strategy("sma_trend") is SmaTrend
    for cls in all_strategies().values():
        text = cls.profile()
        assert "Idee:" in text and "Warum:" in text and cls.idea and cls.why
        assert len(cls.default_params) <= 4          # wenige Stellschrauben
    with pytest.raises(KeyError):
        get_strategy("gibt_es_nicht")


def test_register_requires_profile():
    class NoProfile(Strategy):
        name = "ohne_steckbrief"
        warmup = 0

        def on_bar(self, ts, bars):
            return []

    with pytest.raises(ValueError):
        register(NoProfile)


def test_unknown_params_rejected_and_variant_key_distinguishes():
    with pytest.raises(ValueError):
        SmaTrend([M], schnell=3)
    with pytest.raises(ValueError):
        SmaTrend([M], fast=10, slow=5)
    a, b = SmaTrend([M]), SmaTrend([M], fast=20)
    assert a.variant_key != b.variant_key
    assert a.variant_key == SmaTrend([M], fast=50, slow=200).variant_key
    assert SmaTrend([M], order_type="limit").variant_key != a.variant_key


def test_indicators():
    mean = RollingMean(3)
    assert [mean.update(v) for v in [1, 2, 3, 4]] == [None, None, 2.0, 3.0]
    ext = RollingExtreme(2)
    ext.update(5, 1)
    assert not ext.ready and ext.high is None
    ext.update(7, 3)
    ext.update(6, 2)
    assert (ext.high, ext.low) == (7, 2)


def test_sma_trend_enters_on_cross_up_and_exits_on_cross_down():
    closes = [10] * 5 + [11, 12, 13, 14, 15] + [9, 6, 4, 3, 2]
    signals = feed(SmaTrend([M], fast=2, slow=4), closes)
    assert [(i, s.target_weight) for i, s in signals] == [(5, 1.0), (10, 0.0)]
    assert "ueber" in signals[0][1].reason and "unter" in signals[1][1].reason


def test_sma_trend_respects_warmup():
    # steigt von Anfang an: ohne Aufwaermphase gaebe es sofort ein Signal
    signals = feed(SmaTrend([M], fast=2, slow=4), [1, 2, 3, 4, 5, 6, 7])
    assert all(i >= 4 for i, _ in signals)


def test_sma_trend_splits_capital_across_markets_and_supports_limit():
    strat = SmaTrend(["BTC/EUR", "ETH/EUR"], fast=2, slow=4, order_type="limit")
    out, tracker = [], TargetTracker()
    for c in make_candles([10] * 5 + [11, 12, 13]):
        out += tracker.changed(strat.handle_bar(c.ts, {"BTC/EUR": c, "ETH/EUR": c}))
    assert {s.market for s in out} == {"BTC/EUR", "ETH/EUR"} and len(out) == 2
    assert all(s.target_weight == 0.5 and s.order_type is OrderType.LIMIT and s.limit_price for s in out)


def test_breakout_uses_previous_channel_only():
    # Hoch der Kerzen liegt 1 % ueber dem Schluss (make_candles). Kanal der letzten 3 Kerzen ~ 101.
    closes = [100, 100, 100, 100, 101.5, 103, 104, 100, 95]
    signals = feed(Breakout([M], entry_lookback=3, exit_lookback=2), closes)
    assert [(i, s.target_weight) for i, s in signals] == [(4, 1.0), (7, 0.0)]
    # Eine Kerze, die nur ihr EIGENES Hoch erreicht, ist kein Ausbruch
    flat = feed(Breakout([M], entry_lookback=3, exit_lookback=2), [100] * 10)
    assert flat == []


def test_buy_and_hold_buys_each_market_once():
    strat, tracker = BuyAndHold(["BTC/EUR", "ETH/EUR"]), TargetTracker()
    c = make_candles([1, 2, 3])
    first = tracker.changed(strat.handle_bar(c[0].ts, {"BTC/EUR": c[0]}))
    second = tracker.changed(strat.handle_bar(c[1].ts, {"BTC/EUR": c[1], "ETH/EUR": c[1]}))
    third = tracker.changed(strat.handle_bar(c[2].ts, {"BTC/EUR": c[2], "ETH/EUR": c[2]}))
    assert [s.market for s in first] == ["BTC/EUR"] and [s.market for s in second] == ["ETH/EUR"] and third == []


def test_strategy_starting_mid_trend_takes_the_position():
    """Faengt die Messung mitten im Aufwaertstrend an, ist die Strategie sofort investiert."""
    data = Dataset("t", "1d", {M: make_candles([10 + i for i in range(30)])}, "dev")
    res = run_backtest(SmaTrend([M], fast=2, slow=4), data, FREE, eval_start=T0 + 15 * DAY)
    assert res.fills and res.fills[0].ts == T0 + 16 * DAY
    bench = run_backtest(BuyAndHold([M]), data, FREE, eval_start=T0 + 15 * DAY)
    assert bench.fills[0].ts == T0 + 16 * DAY and bench.final_equity > 1000


# --- Kennzahlen -------------------------------------------------------------

def result_from(values, timeframe="1d"):
    res = BacktestResult("x", {}, "x", [M], timeframe, values[0], T0, T0 + (len(values) - 1) * DAY)
    res.equity = [(T0 + (i + 1) * DAY, v) for i, v in enumerate(values[1:])]
    res.invested = [True] * len(res.equity)
    return res


def test_metrics_return_drawdown_and_annualisation():
    m = compute_metrics(result_from([1000, 1100, 1210, 605, 1210]))
    assert m.total_return == pytest.approx(0.21)
    assert m.max_drawdown == pytest.approx(0.5)
    assert m.years == pytest.approx(4 / 365.25)
    assert m.win_rate is None and m.n_trades == 0

    year = compute_metrics(result_from([1000 * 1.001 ** i for i in range(366)]))
    assert year.annual_return == pytest.approx(1.001 ** 365.25 - 1, rel=1e-3)
    assert year.max_drawdown == 0 and year.sharpe == 0.0   # keine Streuung: Sharpe nicht definiert


def test_sharpe_matches_hand_calculation():
    values = [100, 102, 101, 104, 103, 106]
    rets = [b / a - 1 for a, b in zip(values, values[1:])]
    mean = sum(rets) / len(rets)
    std = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))
    assert compute_metrics(result_from(values)).sharpe == pytest.approx(mean / std * math.sqrt(365.25))


def test_curve_r2():
    assert curve_r2([100 * 1.01 ** i for i in range(50)]) == pytest.approx(1.0)
    assert curve_r2([100] * 50) == 0.0
    assert curve_r2([100, 150, 90, 160, 80, 170, 100]) < 0.2


def test_metrics_by_phase_and_trades():
    data = Dataset("t", "1d", {M: make_candles([100, 100, 110, 121, 121])}, "dev")
    res = run_backtest(BuyAndHold([M]), data, FREE)
    phases = {T0 + DAY: "a", T0 + 2 * DAY: "a", T0 + 3 * DAY: "b", T0 + 4 * DAY: "b"}
    m = compute_metrics(res, phases)
    # Kauf zur Eroeffnung von Kerze 1 (100). Kerzen 1+2 in Phase a: +10 %, Kerzen 3+4 in Phase b: +10 %
    assert m.by_phase["a"]["return"] == pytest.approx(0.10)
    assert m.by_phase["b"]["return"] == pytest.approx(0.10)
    assert m.by_phase[UNKNOWN]["bars"] == 1
    assert m.exposure == pytest.approx(4 / 5) and m.open_trades == 1


# --- Marktphasen ------------------------------------------------------------

def test_regime_labels():
    def last(closes, **kw):
        clf = RegimeClassifier(lookback=10, **kw)
        return [clf.update(c) for c in closes][-1]

    assert last([100 * 1.02 ** i for i in range(30)]) == BULL
    assert last([100 * 0.98 ** i for i in range(30)]) == BEAR
    assert last([100 + (i % 2) for i in range(30)]) == SIDEWAYS
    assert last([100] * 5) == UNKNOWN
    calm = [100 + (i % 2) * 0.5 for i in range(40)]
    wild = [100 * (1.25 if i % 2 else 0.8) for i in range(10)]
    assert last(calm + wild) == CHAOS


def test_regime_labels_do_not_depend_on_the_future():
    candles = make_candles([100 + 20 * math.sin(i / 9) + i * 0.3 for i in range(200)])
    full = label_candles(candles, "1d")
    part = label_candles(candles[:120], "1d")
    assert all(full[t] == label for t, label in part.items())


# --- Misstrauens-Alarm und Versuche ----------------------------------------

def test_suspicion_flags():
    good = compute_metrics(result_from([1000 * 1.003 ** i for i in range(400)]))
    flags = suspicion_flags(good, min_trades=30)
    assert len(flags) == 3 and all("ERST PRUEFEN" in f or "ZU WENIGE" in f for f in flags)
    assert any("Jahresrendite" in f for f in flags) and any("glatte" in f for f in flags)
    noisy = [1000, 1010, 990, 1015, 985, 1020, 1000, 1030, 995, 1040]
    modest = compute_metrics(result_from(noisy * 30))
    assert suspicion_flags(modest, min_trades=0) == []


def test_experiment_counter_and_hurdle(conn):
    for key in ("a|1", "a|2", "a|1", "b|1"):
        record_experiment(conn, strategy=key[0], params={}, variant_key=key, kind="backtest",
                          data_from=0, data_to=1, metrics={}, flags=[])
    assert count_variants(conn) == 3 and count_variants(conn, "a") == 2
    assert sharpe_hurdle(1, 4) == pytest.approx(1.645 / 2, rel=1e-3)
    assert sharpe_hurdle(1, 4) < sharpe_hurdle(10, 4) < sharpe_hurdle(100, 4)
    assert sharpe_hurdle(10, 1) > sharpe_hurdle(10, 4)
    assert sharpe_hurdle(5, 0) == math.inf


# --- Gesamtlauf -------------------------------------------------------------

@pytest.fixture
def dev(store, conn, synthetic):
    markets = ["BTC/EUR", "ETH/EUR", "XRP/EUR"]
    for m in markets:
        download_history(synthetic, store, m, "1d", T0, T1)
    return load_dataset(store, "synthetic", markets, "1d", HoldoutGuard(conn))


def test_evaluate_strategy_end_to_end(conn, dev):
    costs = CostModel(0.0015, 0.0025, 0.0005, 0.0003)
    ev = evaluate_strategy(conn, lambda: SmaTrend(dev.markets, fast=10, slow=40), dev, costs)
    assert set(ev.benchmarks) == {"BTC", "ETH", "XRP", MIX}
    assert ev.lookahead_cuts == 3 and ev.n_variants == 1
    # Messlatte und Strategie werden ueber denselben Zeitraum gemessen
    assert ev.result.start == dev.start + 40 * DAY
    assert ev.stressed.total_return <= ev.metrics.total_return
    assert ev.stressed.total_return <= ev.spread_stress.total_return <= ev.metrics.total_return
    assert ev.worst_case.total_return == pytest.approx(ev.metrics.total_return)  # Strategie nutzt Market-Orders
    assert ev.passed is (ev.beats_buy_and_hold and not ev.flags and ev.metrics.sharpe >= ev.sharpe_hurdle)
    text = ev.render()
    for needle in ("Kaufen+Halten Mischung", "doppelte Kosten", "doppelter Spread", "Zukunftsdaten-Pruefung", "Gesamturteil"):
        assert needle in text

    ev2 = evaluate_strategy(conn, lambda: SmaTrend(dev.markets, fast=20, slow=50), dev, costs)
    assert ev2.n_variants == 2 and ev2.sharpe_hurdle > ev.sharpe_hurdle
    row = conn.execute("SELECT COUNT(*), COUNT(DISTINCT variant_key) FROM experiments").fetchone()
    assert tuple(row) == (2, 2)


def test_costs_reduce_results(dev):
    def run(costs):
        return evaluate_strategy(None, lambda: Breakout(dev.markets, entry_lookback=10, exit_lookback=5),
                                 dev, costs, lookahead_cuts=0)

    free, paid = run(FREE), run(CostModel(0.0015, 0.0025, 0.0005, 0.0003))
    assert paid.metrics.total_return < free.metrics.total_return
    assert paid.metrics.fees > 0 and free.metrics.fees == 0
    assert paid.benchmarks[MIX].total_return < free.benchmarks[MIX].total_return
