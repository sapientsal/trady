"""Belegtest der Nachpruefung zu Phase 2 (siehe REVIEW-PHASE2-NACHPRUEFUNG.md).

Je neuem Fund der Stufe hoch oder mittel ein Test, der mit dem geprueften Stand FEHLSCHLAEGT.
Der Docstring nennt Eingabe, erwartetes und tatsaechliches Ergebnis.
"""

from trady.core.strategies.base import get_strategy
from trady.intelligence.agents.llm import MockLLM
from trady.research import critic, registry
from trady.research.runner import evaluate_strategy

from tests.test_review_phase2 import (COSTS, CTX, DAY, MARKETS, NO_OBJECTION, by_number, clean_git,  # noqa: F401
                                      gate, setup_version)


# --- P2-N10 (zu P2-F03) ----------------------------------------------------------------

def test_p2_n10_open_llm_objection_also_counts_for_a_version_with_the_same_exam_key(conn, clean_git):
    """Eingabe: Pruefprogramm fuer Version 1, der Critic (Sprachmodell) nennt einen Einwand der Schwere hoch. Niemand
    schliesst ihn. Dann kommt ein Tag Daten dazu (hier: die Entwicklungsdaten enden einen Tag frueher), dieselbe
    Strategie mit denselben Parametern wird neu gerechnet und angemeldet: Version 2 mit DEMSELBEN Pruefungsschluessel
    (nur die Datenversion ist anders). Das Pruefprogramm laeuft fuer Version 2; diesmal nennt das Modell keinen Einwand.
    Erwartet: Punkt 10 von Version 2 nennt den offenen Einwand weiter. Ein Einwand blockiert, bis der Nutzer ihn mit
    Grund schliesst (DECISIONS 220); neue Daten oder kosmetische Aenderungen sind dieselbe Strategie (DECISIONS 217).
    Tatsaechlich: gewertet werden nur Berichte mit derselben Versionsnummer. Der Einwand ist fuer Version 2 ohne Zutun
    des Nutzers verschwunden; wer neu anmeldet, wuerfelt den Critic neu (der Kern von P2-F03, ein Befehl mehr)."""
    guard, store, data, v = setup_version(conn)
    objection = {"objections": [{"text": "Gewinn haengt an einer Regelmaessigkeit der Daten.", "severity": "hoch"}], "summary": "x"}
    first = by_number(gate(conn, v, data, guard, llm=MockLLM(lambda s, u: objection)))[10]
    assert not first.passed and "Regelmaessigkeit der Daten" in first.detail

    cls = get_strategy("test_review_p2_cycle")
    other_data = data.slice(None, data.end - DAY)
    twin = registry.register_version(conn, evaluate_strategy(conn, lambda: cls(MARKETS), other_data, COSTS, ctx=CTX).run_id)
    assert twin.id != v.id and twin.exam_key == v.exam_key          # andere Datenversion, dieselbe Strategie

    second = by_number(gate(conn, twin, other_data, guard, llm=NO_OBJECTION))[10]
    assert critic.open_objections(conn, first.values["reports"][1]), "der Einwand ist in der Datenbank weiter offen"
    assert "Regelmaessigkeit der Daten" in second.detail, second.detail
