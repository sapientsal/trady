"""Phase 2: Steckbrief mit Gegenseite, Stop-Abstand je Strategie, Stop im Backtest, Luecke im Walk-Forward."""

from decimal import Decimal as D

import pytest

from trady.core.costs import CostModel
from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy, all_strategies, get_strategy, register
from trady.core.strategies.vol_filter import VolatilityFilter
from trady.intelligence.dataset import Dataset
from trady.intelligence.sources import SyntheticSource
from trady.research import runs
from trady.research.engine import run_backtest
from trady.research.runner import evaluate_strategy
from trady.research.runs import RunContext, rerun
from trady.research.walkforward import walk_forward

DAY = 86_400_000
T0 = 1_600_000_000_000 // DAY * DAY
COSTS = CostModel("0.0015", "0.0025", "0.0005", "0.0003")
CTX = RunContext("bitvavo", {"swing": "EUR", "daytrading": "USDC"}, {"max_open_risk": "0.015"})


def data(days=900, seed=5, markets=("BTC/EUR",)):
    src = SyntheticSource(start=T0, end=T0 + days * DAY, seed=seed, max_limit=5000)
    return Dataset("synthetic", "1d", {m: src.fetch_candles(m, "1d", T0, 5000) for m in markets}, "dev")


def test_every_strategy_names_its_counterparty_and_has_a_stop_except_the_benchmark():
    for name, cls in all_strategies().items():
        if name.startswith("test_"):
            continue
        strategy = cls(["BTC/EUR"])
        if cls.benchmark:
            assert name == "buy_and_hold" and strategy.stop_distance() is None
            continue
        assert len(cls.counterparty) > 40, name
        stop = strategy.stop_distance()
        assert stop is not None and D("0.001") < stop < D("0.5"), name
        text = cls.profile()
        assert "Gegenseite:" in text and "Stop:" in text and "unter dem Einstand" in text
        assert cls.profile_dict()["counterparty"] == cls.counterparty


def test_registration_needs_counterparty_and_stop():
    class Base(Strategy):
        idea, why = "x", "y"

        @property
        def warmup(self):
            return 0

        def on_bar(self, ts, bars):
            return []

    with pytest.raises(ValueError, match="Gegenseite"):
        register(type("NoCounter", (Base,), {"name": "tmp_no_counter", "stop_loss": 0.1}))
    with pytest.raises(ValueError, match="Stop-Abstand"):
        register(type("NoStop", (Base,), {"name": "tmp_no_stop", "counterparty": "jemand"}))
    for bad in (0, 1, -0.1, 1.5):
        cls = type("Bad", (Base,), {"name": "tmp_bad", "counterparty": "jemand", "stop_loss": bad})
        with pytest.raises(ValueError, match="zwischen 0 und 1"):
            cls(["BTC/EUR"]).stop_distance()


def test_stop_parameter_wins_and_filter_uses_the_stop_of_its_strategy():
    cls = get_strategy("vwap_reversion")
    assert cls(["BTC/EUR"]).stop_distance() == D("0.015")
    assert cls(["BTC/EUR"], stop=0.02).stop_distance() == D("0.02")
    assert VolatilityFilter(get_strategy("breakout")(["BTC/EUR"])).stop_distance() == D("0.1")


def test_evaluation_applies_the_stop_from_the_profile_and_the_benchmark_has_none():
    d = data()
    make = lambda: get_strategy("sma_trend")(["BTC/EUR"], fast=10, slow=40)       # noqa: E731
    ev = evaluate_strategy(None, make, d, COSTS)
    start = d.start + 40 * DAY
    with_stop = run_backtest(make(), d, COSTS, eval_start=start, protective_stop="0.15")
    without = run_backtest(make(), d, COSTS, eval_start=start)
    assert ev.result.final_equity == with_stop.final_equity
    tight = evaluate_strategy(None, make, d, COSTS, protective_stop="0.05")         # enger Stop, Kostenregel noch erfuellt
    assert tight.result.stops > 0 and tight.result.final_equity != ev.result.final_equity
    assert evaluate_strategy(None, make, d, COSTS, protective_stop=None).result.final_equity == without.final_equity
    bh = evaluate_strategy(None, lambda: get_strategy("buy_and_hold")(["BTC/EUR"]), d, COSTS)
    assert bh.result.stops == 0


def test_stop_is_stored_and_rerun_reproduces_it(conn, monkeypatch):
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, False))
    d = data()
    make = lambda: get_strategy("sma_trend")(["BTC/EUR"], fast=10, slow=40)       # noqa: E731
    ev = evaluate_strategy(conn, make, d, COSTS, ctx=CTX, protective_stop="0.05")
    assert ev.result.stops > 0
    import json
    spec = json.loads(conn.execute("SELECT spec_json FROM backtest_runs WHERE id = ?", (ev.run_id,)).fetchone()[0])
    assert spec["engine"]["protective_stop"] == "0.05"
    assert rerun(conn, ev.run_id, ctx=CTX).matches
    wf = walk_forward(conn, get_strategy("sma_trend"), ["BTC/EUR"], d, COSTS, grid=[{"fast": 10, "slow": 40}],
                      train_bars=200, test_bars=100, ctx=CTX, gap_bars=7)
    assert rerun(conn, wf.run_id, ctx=CTX).matches


def test_walkforward_gap_separates_training_and_test():
    d = data()
    cls = get_strategy("sma_trend")
    plain = walk_forward(None, cls, ["BTC/EUR"], d, COSTS, grid=[{"fast": 10, "slow": 40}], train_bars=200, test_bars=100)
    gapped = walk_forward(None, cls, ["BTC/EUR"], d, COSTS, grid=[{"fast": 10, "slow": 40}], train_bars=200, test_bars=100,
                          gap_bars=20)
    for f in plain.folds:
        assert f.test_start == f.train_end
    for f in gapped.folds:
        assert f.test_start - f.train_end == 20 * DAY
        assert f.test_end - f.test_start == 100 * DAY
    assert gapped.folds[0].test_start == plain.folds[0].test_start + 20 * DAY
    with pytest.raises(ValueError):
        walk_forward(None, cls, ["BTC/EUR"], d, COSTS, train_bars=200, test_bars=100, gap_bars=-1)
    with pytest.raises(ValueError, match="Zu wenig Daten"):
        walk_forward(None, cls, ["BTC/EUR"], d, COSTS, grid=[{"fast": 10, "slow": 40}], train_bars=500, test_bars=300, gap_bars=100)


def test_reports_show_double_spread_and_trade_groups():
    d = data()
    ev = evaluate_strategy(None, lambda: get_strategy("sma_trend")(["BTC/EUR"], fast=10, slow=40), d, COSTS, min_trades=30)
    text = ev.render()
    assert "doppelter Spread" in text and "Unabhaengige Trade-Gruppen:" in text and "noetig: 30" in text
    assert ev.stressed.total_return <= ev.spread_stress.total_return <= ev.metrics.total_return
