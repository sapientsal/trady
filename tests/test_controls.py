"""Kontrolltests der Engine (Bauplan V1.1 final, F Punkt 1) und der Nachweis, dass sie Fehler wirklich finden."""

from decimal import Decimal as D

import pytest

import trady.research.engine as engine
from trady.apps import cli
from trady.core.costs import CostModel
from trady.research import controls
from trady.research.controls import (RandomEntries, control_buy_and_hold, control_lookahead, control_random_entries,
                                     martingale, run_engine_controls)
from trady.research.engine import run_backtest

COSTS = CostModel("0.0015", "0.0025", "0.0005", "0.0003")
USDC = CostModel("0.0005", "0.0005", "0.0005", "0.0003")


@pytest.mark.parametrize("costs", [COSTS, USDC, CostModel.free()])
def test_all_controls_pass_on_the_real_engine(costs):
    report = run_engine_controls(costs, runs=60)
    assert report.ok, report.render()
    assert [c.name for c in report.checks] == ["Zukunftstest", "Kaufen und Halten exakt", "Zufallseinstiege",
                                              "Handrechnung je Orderart"]
    assert "ALLE BESTANDEN" in report.render() and report.seeds["random"] == 1


def test_controls_are_reproducible():
    a, b = control_random_entries(COSTS, runs=30), control_random_entries(COSTS, runs=30)
    assert a.detail == b.detail and a.detail != control_random_entries(COSTS, runs=30, seed=2).detail


def test_empty_report_is_not_ok():
    assert not controls.ControlReport().ok


# --- Die Kontrollen muessen eine kaputte Engine erkennen ---------------------

def test_buy_and_hold_control_catches_an_engine_that_forgets_the_spread(monkeypatch):
    monkeypatch.setattr(engine, "market_fill_price", lambda ref, buy, costs: ref)
    check = control_buy_and_hold(COSTS)
    assert not check.ok
    assert control_buy_and_hold(CostModel.free()).ok          # ohne Kosten ist dieselbe Engine richtig


def test_buy_and_hold_control_catches_a_wrong_fee(monkeypatch):
    original = run_backtest

    def half_fee(strategy, dataset, costs, **kw):
        return original(strategy, dataset, CostModel(costs.maker_fee, costs.taker_fee / 2, costs.slippage, costs.half_spread), **kw)

    monkeypatch.setattr(controls, "run_backtest", half_fee)
    assert not control_buy_and_hold(COSTS).ok


def test_random_control_catches_costs_that_are_not_charged_on_sales(monkeypatch):
    original = engine.market_fill_price
    monkeypatch.setattr(engine, "market_fill_price", lambda ref, buy, costs: original(ref, buy, costs) if buy else ref)
    check = control_random_entries(COSTS, runs=30)
    assert not check.ok and "Buchungsabweichung" in check.detail


def test_random_control_catches_an_engine_that_invents_money(monkeypatch):
    """Kauf ein Prozent unter dem Markt, mit und ohne Kosten: die Buchhaltung stimmt, aber Zufall verdient ploetzlich Geld."""
    original = engine.market_fill_price
    monkeypatch.setattr(engine, "market_fill_price",
                        lambda ref, buy, costs: original(ref, buy, costs) * (D("0.99") if buy else 1))
    check = control_random_entries(COSTS, runs=60)
    assert not check.ok


def test_lookahead_control_catches_a_blind_detector(monkeypatch):
    monkeypatch.setattr(controls, "check_no_lookahead", lambda *a, **k: 3)
    check = control_lookahead()
    assert not check.ok and "NICHT erkannt" in check.detail


def test_lookahead_control_names_a_registered_strategy_that_peeks(monkeypatch):
    from trady.research.lookahead import LookaheadDetected, check_no_lookahead

    def picky(factory, dataset, **kw):
        strategy = factory(dataset) if factory.__code__.co_argcount else factory()
        if strategy.name == "breakout":
            raise LookaheadDetected("Signale vor 123 haengen von spaeteren Daten ab")
        return check_no_lookahead(factory, dataset, **kw)

    monkeypatch.setattr(controls, "check_no_lookahead", picky)
    check = control_lookahead()
    assert not check.ok and "breakout" in check.detail


# --- Bausteine -----------------------------------------------------------------

def test_martingale_has_no_drift_and_no_gaps():
    growth = []
    for seed in range(300):
        candles = martingale(200, seed).candles[controls.MARKET]
        assert all(b.open == a.close for a, b in zip(candles, candles[1:]))
        assert all(c.low <= min(c.open, c.close) and c.high >= max(c.open, c.close) for c in candles)
        growth.append(float(candles[-1].close / candles[0].open))
    mean = sum(growth) / len(growth)
    assert abs(mean - 1) < 0.05                                  # erwarteter Kurs am Ende = Kurs am Anfang
    assert martingale(50, 3).candles == martingale(50, 3).candles


def test_random_entries_trade_often_and_never_see_prices():
    data = martingale(400, 5)
    res = run_backtest(RandomEntries([controls.MARKET], seed=5), data, COSTS, liquidate_at_end=True)
    assert len(res.trades) >= 10 and not res.open_positions
    # dieselben Zufallsentscheidungen auf voellig anderen Kursen: die Strategie haengt nicht am Kurs
    other = run_backtest(RandomEntries([controls.MARKET], seed=5), martingale(400, 99), COSTS, liquidate_at_end=True)
    assert [(ts, s.target_weight) for ts, s in res.signals] == [(ts, s.target_weight) for ts, s in other.signals]
    assert "kontrolle_zufall" not in __import__("trady.core.strategies.base", fromlist=["x"]).all_strategies()


def test_cli_engine_check(capsys, monkeypatch):
    assert cli.main(["engine-check", "--runs", "20"]) == 0
    assert "ALLE BESTANDEN" in capsys.readouterr().out
    monkeypatch.setattr(engine, "market_fill_price", lambda ref, buy, costs: ref)
    assert cli.main(["engine-check", "--runs", "20"]) == 1
    assert "NICHT BESTANDEN" in capsys.readouterr().out
