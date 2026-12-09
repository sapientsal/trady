"""Statistik fuer die Freigabekriterien (Bauplan V1.1 final, F)."""

import math
import random
from decimal import Decimal as D

import pytest

from trady.core.costs import CostModel
from trady.core.models import Candle, OrderType
from trady.research.engine import BacktestResult, RoundTrip
from trady.research import stats as S

DAY = S.DAY_MS
HOUR = 3_600_000


def trade(market, entry, exit_, pnl=1, pct="0.01", qty=1, price=100):
    return RoundTrip(market, entry, exit_, D(qty), D(price), D(price), D(pnl), D(pct), "", "")


# --- Trade-Gruppen ------------------------------------------------------------

def test_same_utc_day_is_one_group_even_on_different_coins():
    trades = [trade("BTC/EUR", 10 * DAY + HOUR, 10 * DAY + 2 * HOUR), trade("ETH/EUR", 10 * DAY + 5 * HOUR, 10 * DAY + 6 * HOUR),
              trade("XRP/EUR", 11 * DAY + HOUR, 11 * DAY + 2 * HOUR)]
    groups = S.trade_groups(trades)
    assert [len(g.trades) for g in groups] == [2, 1]
    assert groups[0].pnl == 2


def test_overlap_joins_groups_across_days_and_chains():
    trades = [trade("BTC/EUR", 1 * DAY, 3 * DAY + HOUR), trade("ETH/EUR", 3 * DAY, 5 * DAY + HOUR),
              trade("XRP/EUR", 5 * DAY, 6 * DAY), trade("BTC/EUR", 8 * DAY, 9 * DAY)]
    groups = S.trade_groups(trades)
    assert [len(g.trades) for g in groups] == [3, 1]
    assert (groups[0].start, groups[0].end) == (1 * DAY, 6 * DAY)


def test_back_to_back_trades_on_different_days_are_separate():
    a, b = trade("BTC/EUR", 1 * DAY, 2 * DAY - HOUR), trade("BTC/EUR", 2 * DAY, 3 * DAY)
    assert len(S.trade_groups([a, b])) == 2
    # Einstieg genau zum Ausstieg des vorigen: keine Ueberlappung, aber gleicher UTC-Tag -> eine Gruppe
    c = trade("BTC/EUR", 2 * DAY - HOUR, 2 * DAY - HOUR // 2)
    assert len(S.trade_groups([a, c])) == 1
    # Einstieg genau zum Ausstieg, anderer Tag -> zwei Gruppen
    d = trade("BTC/EUR", 1 * DAY, 2 * DAY)
    assert len(S.trade_groups([d, b])) == 2


def test_groups_get_the_phase_known_at_entry():
    phases = {5 * DAY: "bull", 10 * DAY: "bear"}
    groups = S.trade_groups([trade("BTC/EUR", 4 * DAY, 4 * DAY + HOUR), trade("BTC/EUR", 7 * DAY, 7 * DAY + HOUR),
                             trade("BTC/EUR", 10 * DAY, 10 * DAY + HOUR)], phases)
    from trady.core.regimes import UNKNOWN
    assert [g.phase for g in groups] == [UNKNOWN, "bull", "bear"]


def test_group_order_does_not_depend_on_input_order():
    trades = [trade("BTC/EUR", d * DAY + h * HOUR, d * DAY + (h + 30) * HOUR) for d, h in ((1, 0), (2, 3), (9, 1), (9, 5), (20, 0))]
    ref = [(g.start, g.end, len(g.trades)) for g in S.trade_groups(trades)]
    rng = random.Random(1)
    for _ in range(20):
        rng.shuffle(trades)
        assert [(g.start, g.end, len(g.trades)) for g in S.trade_groups(trades)] == ref


# --- Tagesergebnisse ------------------------------------------------------------

def result(equity, initial=1000, timeframe="1h", trades=()):
    res = BacktestResult("t", {}, "t", ["BTC/EUR"], timeframe, D(initial), equity[0][0] - HOUR, equity[-1][0])
    res.equity = [(ts, D(str(v))) for ts, v in equity]
    res.equity_quote = list(res.equity)
    res.initial_quote = D(initial)
    res.trades = list(trades)
    return res


def test_daily_returns_use_last_value_of_each_utc_day_and_midnight_close_belongs_to_the_day_before():
    eq = [(DAY + 12 * HOUR, 1010), (2 * DAY, 1100), (2 * DAY + HOUR, 1045), (3 * DAY, 1045)]
    assert S.daily_returns(result(eq)) == pytest.approx([0.10, -0.05])
    assert S.total_return(S.daily_returns(result(eq))) == pytest.approx(0.045)


def test_max_drawdown_of_returns():
    assert S.max_drawdown([0.1, -0.5, 0.2]) == pytest.approx(0.5)
    assert S.max_drawdown([0.1, 0.1]) == 0.0


# --- Bootstrap ----------------------------------------------------------------------

def test_bootstrap_is_reproducible_and_seed_matters():
    rng = random.Random(3)
    days = [rng.gauss(0.001, 0.02) for _ in range(400)]
    a, b = S.block_bootstrap(days, 5), S.block_bootstrap(days, 5)
    assert a == b and a.draws == 5000 and a.level == 0.90
    assert S.block_bootstrap(days, 5, seed=1).lower != a.lower
    assert a.lower < a.median < a.upper


def test_bootstrap_constant_series_has_no_spread():
    days = [0.001] * 100
    b = S.block_bootstrap(days, 7)
    assert b.lower == pytest.approx(1.001 ** 100 - 1) and b.upper == pytest.approx(b.lower)


def test_bootstrap_lower_bound_separates_strong_from_worthless():
    rng = random.Random(5)
    strong = [rng.gauss(0.004, 0.01) for _ in range(500)]
    noise = [rng.gauss(0.0, 0.02) for _ in range(500)]
    assert S.block_bootstrap(strong, 5).lower > 0
    assert S.block_bootstrap(noise, 5).lower < 0


def test_bootstrap_with_block_as_long_as_series_only_rotates():
    days = [0.01, -0.02, 0.03, 0.005]
    b = S.block_bootstrap(days, 99)
    assert b.block_days == 4 and b.lower == pytest.approx(S.total_return(days)) == b.upper


def test_longer_blocks_widen_the_interval_for_trending_series():
    # lange Gewinn- und Verluststrecken: einzelne Tage unterschaetzen die Streuung
    days = ([0.01] * 20 + [-0.01] * 20) * 10
    assert S.block_bootstrap(days, 20).lower < S.block_bootstrap(days, 1).lower


def test_bootstrap_rejects_bad_input():
    with pytest.raises(ValueError):
        S.block_bootstrap([0.1], 1)
    with pytest.raises(ValueError):
        S.block_bootstrap([0.1, 0.2], 1, level=1.0)


# --- Deflated Sharpe Ratio ------------------------------------------------------------

def test_dsr_hand_calculation():
    # Abwechselnd +2 % und 0 %: Mittel 1 %, Streuung bekannt, Schiefe 0, Woelbung 1
    days = [0.02, 0.0] * 50
    d = S.deflated_sharpe(days, 10)
    t = 100
    std = math.sqrt(sum((r - 0.01) ** 2 for r in days) / (t - 1))
    sr = 0.01 / std
    from statistics import NormalDist
    z = NormalDist()
    sr0 = math.sqrt(1 / (t - 1)) * ((1 - S.EULER) * z.inv_cdf(0.9) + S.EULER * z.inv_cdf(1 - 1 / (10 * math.e)))
    expected = z.cdf((sr - sr0) * math.sqrt(t - 1) / math.sqrt(1 - 0 * sr + (1 - 1) / 4 * sr * sr))
    assert d.sharpe == pytest.approx(sr) and d.expected_max == pytest.approx(sr0)
    assert d.skew == pytest.approx(0, abs=1e-9) and d.kurtosis == pytest.approx(1)
    assert d.dsr == pytest.approx(expected)


def test_dsr_falls_with_more_trials_and_uses_at_least_ten():
    rng = random.Random(7)
    days = [rng.gauss(0.002, 0.02) for _ in range(700)]
    assert S.deflated_sharpe(days, 1).n_trials == 10
    assert S.deflated_sharpe(days, 1).dsr == S.deflated_sharpe(days, 10).dsr
    assert S.deflated_sharpe(days, 10).dsr > S.deflated_sharpe(days, 100).dsr > S.deflated_sharpe(days, 10000).dsr


def test_dsr_trial_variance_never_below_the_noise_floor_but_can_raise_the_hurdle():
    rng = random.Random(9)
    days = [rng.gauss(0.002, 0.02) for _ in range(700)]
    base = S.deflated_sharpe(days, 20)
    assert S.deflated_sharpe(days, 20, [0.05, 0.05001, 0.04999]).expected_max == pytest.approx(base.expected_max)
    assert S.deflated_sharpe(days, 20, [-0.2, 0.0, 0.3, 0.1]).dsr < base.dsr


def test_dsr_noise_is_not_significant_and_flat_is_zero():
    rng = random.Random(11)
    assert S.deflated_sharpe([rng.gauss(0, 0.02) for _ in range(700)], 50).dsr < 0.9
    assert S.deflated_sharpe([0.0] * 50, 10).dsr == 0.0


# --- Zufallsstrategien ----------------------------------------------------------------

def candles(prices, step=HOUR, start=100 * DAY):
    return [Candle(start + i * step, p, p, p, p, 1) for i, p in enumerate(prices)]


COSTS = CostModel("0.001", "0.002", "0.0005", "0.0003")


def test_trade_return_matches_hand_calculation_market_and_limit():
    cs = candles([100, 110])
    buy = D(100) * (1 + D("0.0008")) * (1 + D("0.002"))
    sell = D(110) * (1 - D("0.0008")) * (1 - D("0.002"))
    assert S.trade_return(cs, 0, 1, COSTS, OrderType.MARKET) == pytest.approx(float(sell / buy - 1), abs=1e-15)
    assert S.trade_return(cs, 0, 1, COSTS, OrderType.LIMIT) == pytest.approx(float(D(110) * D("0.999") / (D(100) * D("1.001")) - 1))


def test_random_strategies_on_flat_market_lose_exactly_the_costs():
    cs = {"BTC/EUR": candles([100] * 500)}
    trades = [trade("BTC/EUR", cs["BTC/EUR"][i].ts, cs["BTC/EUR"][i + 5].ts, pct="0.0", qty=10, price=100) for i in (10, 100, 200)]
    res = result([(c.ts + HOUR, 1000) for c in cs["BTC/EUR"]], trades=trades)
    cmp_ = S.random_comparison(res, cs, COSTS, n=200)
    per_trade = S.trade_return(cs["BTC/EUR"], 0, 5, COSTS, OrderType.MARKET)
    assert cmp_.random_mean == pytest.approx((1 + per_trade) ** 3 - 1)       # Gewicht 1: 10 x 100 von 1000
    assert cmp_.random_mean < 0 and cmp_.actual == 0.0 and cmp_.percentile == 1.0


def test_random_strategies_keep_count_holding_and_stay_inside_the_data():
    rng = random.Random(2)
    prices = [100.0]
    for _ in range(299):
        prices.append(prices[-1] * (1 + rng.gauss(0, 0.01)))
    cs = {"BTC/EUR": candles(prices)}
    c = cs["BTC/EUR"]
    # Haltedauern fuellen fast alles: 3 Trades mit 99 Kerzen, 299 moegliche Schritte
    trades = [trade("BTC/EUR", c[i].ts, c[i + 99].ts, pct="0.01", qty=1, price=100) for i in (0, 100, 200)]
    res = result([(x.ts + HOUR, 1000) for x in c], trades=trades)
    a = S.random_comparison(res, cs, COSTS, n=50)
    assert a == S.random_comparison(res, cs, COSTS, n=50)
    assert a.n_trades == 3
    too_long = trades + [trade("BTC/EUR", c[0].ts, c[10].ts)]
    with pytest.raises(ValueError):
        S.random_comparison(result([(x.ts + HOUR, 1000) for x in c], trades=too_long), cs, COSTS, n=5)


def test_a_strategy_with_foresight_beats_95_percent_and_a_blind_one_does_not():
    rng = random.Random(4)
    prices = [100.0]
    for _ in range(999):
        prices.append(prices[-1] * (1 + rng.gauss(0, 0.01)))
    c = candles(prices)
    cs = {"BTC/EUR": c}
    best = sorted(range(0, 990, 10), key=lambda i: prices[i + 5] / prices[i], reverse=True)[:20]

    def make(starts):
        out = []
        for i in sorted(starts):
            r = S.trade_return(c, i, 5, COSTS, OrderType.MARKET)
            out.append(trade("BTC/EUR", c[i].ts, c[i + 5].ts, pct=str(r), qty=5, price=100))
        return result([(x.ts + HOUR, 1000) for x in c], trades=out)

    assert S.random_comparison(make(best), cs, COSTS, n=300).percentile >= 0.95
    blind = S.random_comparison(make(range(0, 200, 10)), cs, COSTS, n=300)
    assert blind.percentile < 0.95


# --- gleiche Exposition ------------------------------------------------------------------

def test_exposure_benchmark_scales_buy_and_hold():
    bench = [0.10, -0.20, 0.05]
    half = S.exposure_benchmark([0.0, 0.0, 0.0], bench, 0.5)
    assert half.benchmark_return == pytest.approx(1.05 * 0.90 * 1.025 - 1)
    assert half.benchmark_drawdown == pytest.approx(0.10)
    assert not half.passed                       # nichts verdient: nie bestanden


def test_exposure_benchmark_pass_rules():
    bench = [0.02, -0.08, 0.05, 0.04] * 5
    more = S.exposure_benchmark([0.02, -0.05, 0.05, 0.04] * 5, bench, 1.0)
    assert more.better_return and more.passed
    # mehr Rendite, aber viel mehr Risiko: nicht bestanden
    wild = S.exposure_benchmark([0.5, -0.6, 0.9, 0.2] * 5, bench, 1.0)
    assert wild.strategy_return > wild.benchmark_return and not wild.passed
    # aehnliche Rendite, deutlich weniger Drawdown
    b_ret = S.total_return(bench)
    calm = [(1 + b_ret * 0.95) ** (1 / 20) - 1] * 20
    low = S.exposure_benchmark(calm, bench, 1.0)
    assert b_ret > 0 and not low.better_return and low.lower_risk and low.passed
    # Messlatte faellt, Strategie verliert weniger: kein Bestehen
    falling = [0.02, -0.10, 0.03, 0.04] * 5
    assert not S.exposure_benchmark([0.0, -0.01, 0.0, 0.0] * 5, falling, 1.0).passed


# --- Robustheit ---------------------------------------------------------------------------

def test_without_best_five_percent():
    trades = [trade("BTC/EUR", i * DAY, i * DAY + HOUR, pnl=p) for i, p in enumerate([50, -5, -5, -5, 3])]
    rest, dropped = S.pnl_without_best(trades)
    assert (rest, dropped) == (D(-12), 1)
    many = [trade("BTC/EUR", i * DAY, i * DAY + HOUR, pnl=1) for i in range(41)]
    assert S.pnl_without_best(many) == (D(38), 3)
    assert S.pnl_without_best([]) == (D(0), 0)


def test_shifted_params_move_each_number_by_20_percent():
    out = S.shifted_params({"fast": 50, "slow": 200, "stop": 0.015, "mode": "x", "flag": True, "n": 2})
    assert {"fast": 40, "slow": 200, "stop": 0.015, "mode": "x", "flag": True, "n": 2} in out
    assert {"fast": 60, "slow": 200, "stop": 0.015, "mode": "x", "flag": True, "n": 2} in out
    assert [p["n"] for p in out if p["n"] != 2] == [1, 3]          # kleine ganze Zahl: mindestens um 1
    stops = sorted(p["stop"] for p in out if p["stop"] != 0.015)
    assert stops == pytest.approx([0.012, 0.018])
    assert len(out) == 8


# --- Kennzahlen --------------------------------------------------------------------------

def test_trade_stats_and_sortino():
    trades = [trade("BTC/EUR", i * DAY, i * DAY + HOUR, pnl=p) for i, p in enumerate([10, 20, -5, -10])]
    st = S.trade_stats(trades)
    assert st == {"profit_factor": 2.0, "expectancy": 3.75, "avg_win": 15.0, "avg_loss": -7.5}
    assert S.trade_stats([]) == {"profit_factor": None, "expectancy": None, "avg_win": None, "avg_loss": None}
    days = [0.01, -0.02, 0.03, -0.01]
    downside = math.sqrt((0.02 ** 2 + 0.01 ** 2) / 4)
    assert S.sortino(days, 365) == pytest.approx(0.0025 / downside * math.sqrt(365))
    assert S.sortino([0.01, 0.02]) == 0.0
