"""Entscheidungen des Nutzers vom 09.12.2026 zu Phase 2 (docs/BAUPLAN-AENDERUNGEN.md):

* Abschlusspruefung als Konsistenzpruefung,
* verschobener Starttag als Teil von Kriterium 7.
"""

import json

import pytest

from trady.core.models import Signal
from trady.core.strategies.base import _REGISTRY, register
from trady.research import gates, registry, stats
from trady.research.experiments import count_variants
from trady.research.gates import GateConfig, run_exam
from trady.research.registry import RegistryError

from tests.test_gates import (CFG, COSTS, CTX, DAY, NO_OBJECTION, Cycle, by_number, clean_git, gate, setup)  # noqa: F401


if "test_counter" not in _REGISTRY:
    @register
    class Counter(Cycle):
        """Wie die Sieben-Tage-Runde, aber gezaehlt ab der ersten Kerze, die die Strategie sieht (wie bei einer
        festen Umschichtung alle N Tage). Das Ergebnis haengt daran, an welchem Wochentag die Daten beginnen."""

        name = "test_counter"

        def __init__(self, markets, **params):
            super().__init__(markets, **params)
            self.bars = 0

        def on_bar(self, ts, bars):
            day = self.bars % 7
            self.bars += 1
            want = day == 6 or day < self.params["hold"] - 1
            share = 1.0 / len(self.markets)
            return [Signal(m, share if want else 0.0, "Runde") for m in self.markets if m in bars]


# --- Abschlusspruefung als Konsistenzpruefung ----------------------------------------

def test_expected_quantile_compounds_over_the_horizon():
    assert stats.expected_quantile([0.01, 0.01, 0.01], 10, 2, draws=50) == pytest.approx(1.01 ** 10 - 1)
    series = [0.02, -0.01, 0.005, -0.03, 0.04, 0.0, -0.002, 0.01] * 20
    low, mid = (stats.expected_quantile(series, 120, 5, q=q, draws=2000) for q in (0.05, 0.5))
    assert low < mid
    assert stats.expected_quantile(series, 120, 5, draws=2000) == low                   # fester Seed: wiederholbar
    with pytest.raises(ValueError):
        stats.expected_quantile([0.01], 10, 2)


@pytest.mark.parametrize("net, floor, passed", [
    (0.05, -0.10, True),     # positiv und ueber der Erwartung
    (0.05, 0.08, False),     # positiv, aber unter dem 5. Perzentil der Erwartung
    (-0.01, -0.20, False),   # im Rahmen der Erwartung, aber Verlust nach Kosten
    (0.0, -0.20, False),     # null ist nicht "ueber null"
])
def test_exam_rule_needs_profit_and_consistency(conn, clean_git, monkeypatch, net, floor, passed):
    guard, research, data, v = setup(conn)
    gate(conn, v, data, guard, llm=NO_OBJECTION)
    monkeypatch.setattr(gates.stats, "expected_quantile", lambda *a, **kw: floor)
    real = gates.final_exam

    def exam(*a, **kw):
        ev = real(*a, **kw)
        ev.metrics.total_return = net
        return ev
    monkeypatch.setattr(gates, "final_exam", exam)
    ev, outcome = run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    assert outcome["passed"] is passed
    assert registry.exam_of(conn, v.exam_key)["lower_bound"] == pytest.approx(floor)
    assert (registry.status(conn, v.id) == "retired") is not passed


def test_exam_uses_the_validation_of_this_version_and_needs_it_before_consuming(conn, clean_git):
    guard, research, data, v = setup(conn)
    report = gate(conn, v, data, guard, llm=NO_OBJECTION)
    summary = json.loads(conn.execute("SELECT summary_json FROM gate_runs WHERE id = ?", (report.gate_run_id,)).fetchone()[0])
    days = [float(x) for x in summary["oos_daily_returns"]]
    assert len(days) > 100 and summary["block_days"] >= 5
    ev, outcome = run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    n = json.loads(conn.execute("SELECT detail_json FROM exam_results").fetchone()[0])["n_days"]
    expected = stats.expected_quantile(days, n, summary["block_days"], q=0.05, draws=CFG.bootstrap_draws, seed=CFG.seed)
    assert outcome["lower_bound"] == pytest.approx(expected)


def test_exam_without_stored_validation_is_refused_and_costs_nothing(conn, clean_git, monkeypatch):
    guard, research, data, v = setup(conn)
    gate(conn, v, data, guard, llm=NO_OBJECTION)
    # aelteres Pruefprogramm ohne Tagesergebnisse (vor der Aenderung gelaufen)
    monkeypatch.setattr(gates, "_validation_expectation",
                        lambda c, ver: (_ for _ in ()).throw(RegistryError("keine Tagesergebnisse der Validation")))
    with pytest.raises(RegistryError, match="Tagesergebnisse"):
        run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    assert guard.exams_so_far() == 0 and registry.exam_of(conn, v.exam_key) is None


# --- Kriterium 7: verschobener Starttag ------------------------------------------------

def test_start_shift_is_part_of_robustness_and_catches_a_counting_strategy(conn, clean_git):
    guard, research, data, v = setup(conn)
    calendar = by_number(gate(conn, v, data, guard, llm=NO_OBJECTION))[7]
    shifted = calendar.values["start_shifted"]
    assert [s["bars"] for s in shifted] == [1, 2, 3, 4, 5, 6] and all(s["return"] > 0 for s in shifted)
    assert "verschobenem Beginn: ja" in calendar.detail

    guard2, research2, data2, counting = setup(conn, name="test_counter")
    gate(conn, counting, data2, guard2, llm=NO_OBJECTION, cfg=GateConfig(bootstrap_draws=500, random_strategies=200,
                                                                         start_shifts=0))
    trials = count_variants(conn)
    c7 = by_number(gate(conn, counting, data2, guard2, llm=NO_OBJECTION))[7]
    returns = [s["return"] for s in c7.values["start_shifted"]]
    assert min(returns) <= 0 < max(returns), returns              # haengt am Wochentag des Beginns
    assert not c7.passed and "verschobenem Beginn: NEIN" in c7.detail
    # der Test zaehlt nicht als neuer Versuch: mit und ohne verschobenen Beginn gleich viele Varianten im Zaehler
    assert count_variants(conn) == trials


def test_start_shift_count_comes_from_the_configuration():
    from trady.core.config import load_config
    cfg = GateConfig.from_config(load_config())
    assert cfg.start_shifts == 6 and cfg.exam_quantile == 0.05
