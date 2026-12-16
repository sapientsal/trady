"""Beleg E: P2-N10 nachgestellt, dazu zwei Gegenproben, die der Belegtest im Repository nicht hat:
(a) umgekehrte Reihenfolge: der Einwand haengt an der JUENGEREN Version, geprueft wird die aeltere;
(b) schliesst der Nutzer den Einwand mit Grund, ist Punkt 10 auch fuer die Zwillings-Version frei."""
from trady.core.strategies.base import get_strategy
from trady.intelligence.agents.llm import MockLLM
from trady.research import critic, registry
from trady.research.runner import evaluate_strategy

from tests.test_review_phase2 import (COSTS, CTX, DAY, MARKETS, NO_OBJECTION, by_number, clean_git,  # noqa: F401
                                      gate, setup_version)

OBJ = {"objections": [{"text": "Gewinn haengt an einer Regelmaessigkeit der Daten.", "severity": "hoch"}], "summary": "x"}


def twin_of(conn, v, data):
    cls = get_strategy("test_review_p2_cycle")
    other = data.slice(None, data.end - DAY)
    twin = registry.register_version(conn, evaluate_strategy(conn, lambda: cls(MARKETS), other, COSTS, ctx=CTX).run_id)
    assert twin.id != v.id and twin.exam_key == v.exam_key
    return twin, other


def test_objection_on_the_younger_twin_blocks_the_older_version(conn, clean_git):
    guard, store, data, v = setup_version(conn)
    twin, other = twin_of(conn, v, data)
    late = by_number(gate(conn, twin, other, guard, llm=MockLLM(lambda s, u: OBJ)))[10]
    assert not late.passed
    first = by_number(gate(conn, v, data, guard, llm=NO_OBJECTION))[10]
    print("\nPunkt 10 der aelteren Version:", first.passed, "|", first.detail[:140])
    assert not first.passed and "Regelmaessigkeit der Daten" in first.detail


def test_closing_by_the_user_frees_the_twin_and_only_then(conn, clean_git):
    guard, store, data, v = setup_version(conn)
    first = by_number(gate(conn, v, data, guard, llm=MockLLM(lambda s, u: OBJ)))[10]
    twin, other = twin_of(conn, v, data)
    second = by_number(gate(conn, twin, other, guard, llm=NO_OBJECTION))[10]
    assert "Regelmaessigkeit der Daten" in second.detail
    llm_report = [r for r in first.values["reports"] if critic.open_objections(conn, r)
                  and conn.execute("SELECT source FROM critic_reports WHERE id = %s" % r).fetchone()[0] == "llm"][0]
    for index, _ in critic.open_objections(conn, llm_report):
        critic.close_objection(conn, llm_report, index, actor="admin", reason="geprueft: Regelmaessigkeit ist die Idee der Teststrategie")
    third = by_number(gate(conn, twin, other, guard, llm=NO_OBJECTION))[10]
    print("\nnach dem Schliessen durch den Nutzer:", "Regelmaessigkeit" in third.detail, "|", third.detail[:160])
    assert "Regelmaessigkeit der Daten" not in third.detail
