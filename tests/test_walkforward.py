import pytest

from tests.conftest import DAY, T0, T1
from trady.core.costs import CostModel
from trady.research.experiments import sharpe_hurdle
from trady.research.lookahead import scramble_future
from trady.research.runner import MIX, final_exam
from trady.research.walkforward import MAX_GRID, expand_grid, walk_forward
from trady.intelligence.dataset import HoldoutError, HoldoutGuard, load_dataset
from trady.intelligence.download import download_history
from trady.core.strategies.breakout import Breakout
from trady.core.strategies.sma_trend import SmaTrend
from trady.core.strategies.vol_filter import VolatilityFilter

MARKETS = ["BTC/EUR", "ETH/EUR"]
COSTS = CostModel(0.0015, 0.0025, 0.0005, 0.0003)
GRID = [{"fast": 5, "slow": 20}, {"fast": 10, "slow": 40}, {"fast": 20, "slow": 60}]


@pytest.fixture
def dev(store, conn, synthetic):
    for m in MARKETS:
        download_history(synthetic, store, m, "1d", T0, T1)
    return load_dataset(store, "synthetic", MARKETS, "1d", HoldoutGuard(conn))


def test_folds_are_ordered_and_test_always_follows_train(conn, dev):
    wf = walk_forward(conn, SmaTrend, MARKETS, dev, COSTS, grid=GRID, train_bars=150, test_bars=60)
    assert len(wf.folds) >= 4
    for f in wf.folds:
        assert f.train_start < f.train_end == f.test_start < f.test_end
        assert f.train_end - f.train_start == 150 * DAY and f.test_end - f.test_start == 60 * DAY
    for a, b in zip(wf.folds, wf.folds[1:]):
        assert a.test_end == b.test_start          # ungesehene Abschnitte schliessen lueckenlos an
    # Aufwaermphase (60 Kerzen) liegt vor dem ersten Trainingsabschnitt
    assert wf.folds[0].train_start == dev.start + 60 * DAY


def test_out_of_sample_curve_is_chained(conn, dev):
    wf = walk_forward(conn, SmaTrend, MARKETS, dev, COSTS, grid=GRID, train_bars=150, test_bars=60)
    assert len(wf.result.equity) == 60 * len(wf.folds)
    times = [t for t, _ in wf.result.equity]
    assert times == sorted(times) and len(set(times)) == len(times)
    growth = 1.0
    for f in wf.folds:
        growth *= 1 + f.test.total_return
    assert wf.metrics.total_return == pytest.approx(growth - 1)
    assert wf.stressed.total_return <= wf.metrics.total_return
    assert wf.spread_stress is not None and "doppelter Spread" in wf.render()
    # Messlatte ueber genau denselben ungesehenen Zeitraum
    assert set(wf.benchmarks) == {"BTC", "ETH", MIX}
    assert wf.benchmarks[MIX].years == pytest.approx(wf.metrics.years)


def test_parameter_choice_never_uses_the_test_segment(dev):
    wf = walk_forward(None, SmaTrend, MARKETS, dev, COSTS, grid=GRID, train_bars=150, test_bars=60)
    first = wf.folds[0]
    for direction in (1, -1):
        fake = scramble_future(dev, first.test_start, direction=direction)
        other = walk_forward(None, SmaTrend, MARKETS, fake, COSTS, grid=GRID, train_bars=150, test_bars=60)
        assert other.folds[0].params == first.params
        assert other.folds[0].train_sharpe == first.train_sharpe


def test_every_tried_parameter_set_counts_as_an_attempt(conn, dev):
    wf = walk_forward(conn, SmaTrend, MARKETS, dev, COSTS, grid=GRID, train_bars=150, test_bars=60)
    kinds = [r[0] for r in conn.execute("SELECT kind FROM experiments ORDER BY id")]
    assert kinds == ["walkforward-train"] * 3 + ["walkforward"]
    assert wf.n_variants == 4 and wf.grid_size == 3
    again = walk_forward(conn, SmaTrend, MARKETS, dev, COSTS, grid=GRID, train_bars=150, test_bars=60)
    assert again.n_variants == 4                       # dieselben Varianten zaehlen nicht doppelt
    more = walk_forward(conn, Breakout, MARKETS, dev, COSTS, train_bars=150, test_bars=60)
    # mehr Versuche = hoehere Huerde (bei gleicher Laenge des Zeitraums)
    assert more.n_variants == 6
    assert more.sharpe_hurdle == sharpe_hurdle(6, more.metrics.years) > sharpe_hurdle(4, more.metrics.years)


def test_grid_limits_and_invalid_combinations(dev):
    assert len(expand_grid({"fast": [5, 10], "slow": [20, 40]})) == 4
    with pytest.raises(ValueError):
        expand_grid({"a": list(range(5)), "b": list(range(5))})
    with pytest.raises(ValueError):
        walk_forward(None, SmaTrend, MARKETS, dev, COSTS, grid=[{"fast": i + 1, "slow": 99} for i in range(MAX_GRID + 1)],
                     train_bars=150, test_bars=60)
    # fast >= slow ist unsinnig und wird uebersprungen
    wf = walk_forward(None, SmaTrend, MARKETS, dev, COSTS, grid=expand_grid({"fast": [5, 30], "slow": [20, 40]}),
                      train_bars=150, test_bars=60)
    assert wf.grid_size == 3
    with pytest.raises(ValueError):
        walk_forward(None, SmaTrend, MARKETS, dev, COSTS, train_bars=5000, test_bars=60)


def test_walk_forward_with_wrapper_and_report(conn, dev):
    wf = walk_forward(conn, Breakout, MARKETS, dev, COSTS, train_bars=150, test_bars=60,
                      wrap=lambda s: VolatilityFilter(s))
    assert wf.strategy == "breakout+volfilter"
    text = wf.render()
    for needle in ("NUR UNGESEHENE DATEN", "Je Abschnitt", "Abschnitte im Plus", "Gesamturteil"):
        assert needle in text
    assert wf.passed is (wf.beats_buy_and_hold and not wf.flags and wf.metrics.sharpe >= wf.sharpe_hurdle)


def test_final_exam_runs_once_on_untouched_data(conn, store, dev):
    guard = HoldoutGuard(conn)
    h_start, h_end = guard.boundary()
    ev = final_exam(conn, store, guard, "synthetic", SmaTrend, MARKETS, {"fast": 10, "slow": 40}, "1d", COSTS)
    assert ev.segment == "holdout"
    assert ev.result.start == h_start and ev.result.end == h_end      # gemessen wird nur der unberuehrte Abschnitt
    assert conn.execute("SELECT kind FROM experiments").fetchone()[0] == "holdout"
    with pytest.raises(HoldoutError):
        final_exam(conn, store, guard, "synthetic", SmaTrend, MARKETS, {"fast": 5, "slow": 20}, "1d", COSTS)
    # eine andere Strategie hat ihren eigenen einmaligen Versuch
    final_exam(conn, store, guard, "synthetic", Breakout, MARKETS, {}, "1d", COSTS)
    assert conn.execute("SELECT COUNT(*) FROM holdout_usage").fetchone()[0] == 2
