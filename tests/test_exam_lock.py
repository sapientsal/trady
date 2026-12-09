"""Offene Punkte 43 und 44 (Nachpruefung Phase 2, L2 und L3), vor der ersten echten Abschlusspruefung.

43: Laeuft eine Abschlusspruefung, darf ein zweiter Prozess (z. B. ``validate``) den verbrauchten Versuch nicht als
    "nicht bestanden" nachtragen. Sperre je Pruefungsschluessel.
44: Bricht ein Lauf zwischen Freigabe und Verbrauch ab, bleibt die Freigabe offen. Wer die Sperre haelt, gibt sie
    mit Grund zurueck; die Version kann ihre Pruefung danach ablegen.
"""

import pytest

from trady.core import db
from trady.intelligence.holdout import HoldoutError, HoldoutGuard, exam_lock
from trady.research import gates, registry
from trady.research.gates import exam_name, run_exam, settle_lost_exam

from tests.test_gates import CFG, COSTS, CTX, NO_OBJECTION, clean_git, gate, setup  # noqa: F401


def test_lock_is_exclusive_between_processes_and_reentrant_within_one(conn):
    other = db.connect()
    try:
        with exam_lock(conn, "s [k]"):
            with exam_lock(conn, "s [k]"):                       # derselbe Prozess darf verschachteln
                pass
            with pytest.raises(HoldoutError, match="laeuft bereits"):
                with exam_lock(other, "s [k]"):
                    pass
            with exam_lock(other, "anderer [k]"):                # anderer Schluessel: unabhaengig
                pass
        with exam_lock(other, "s [k]"):                          # nach dem Ende frei
            pass
    finally:
        other.close()


def test_running_exam_is_not_settled_as_lost_by_a_second_process(conn, clean_git):
    guard, research, data, v = setup(conn)
    gate(conn, v, data, guard, llm=NO_OBJECTION)
    key = exam_name(v)
    other = db.connect()
    try:
        with exam_lock(conn, key):                               # Pruefung laeuft in diesem Prozess ...
            guard.claim(key, v.variant_key)                      # ... und hat den Versuch gerade verbraucht
            v2 = registry.get_version(other, v.id)
            assert settle_lost_exam(other, v2, HoldoutGuard(other)) is False
            assert registry.exam_of(other, v.exam_key) is None and registry.status(other, v.id) != "retired"
            crit = gates._exam_criterion(other, v2, HoldoutGuard(other), CFG)
            assert not crit.passed and "laeuft gerade" in crit.detail
            with pytest.raises(HoldoutError, match="laeuft bereits"):
                run_exam(other, research, HoldoutGuard(other), v2, COSTS, ctx=CTX, cfg=CFG)
        # Pruefung tot (Sperre frei), Versuch verbraucht, kein Ergebnis: jetzt wird nachgetragen
        assert settle_lost_exam(other, registry.get_version(other, v.id), HoldoutGuard(other)) is True
    finally:
        other.close()


def test_open_grant_after_an_abort_is_returned_and_the_exam_can_run(conn, clean_git):
    guard, research, data, v = setup(conn)
    gate(conn, v, data, guard, llm=NO_OBJECTION)
    key = exam_name(v)
    guard.grant("exam", "abgebrochener Lauf", strategy=key, exchange=v.exchange, markets=list(v.markets))
    with pytest.raises(HoldoutError, match="bereits eine Freigabe"):     # ohne Aufraeumen: keine zweite Freigabe
        guard.grant("exam", "zweiter Versuch", strategy=key, exchange=v.exchange, markets=list(v.markets))
    ev, outcome = run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    assert registry.exam_of(conn, v.exam_key) is not None and guard.exams_so_far() == 1
    released = conn.execute("SELECT detail FROM holdout_access_log WHERE purpose = 'exam_released'").fetchall()
    assert len(released) == 1 and "Abbruch zwischen Freigabe und Verbrauch" in released[0][0]


def test_exam_holds_the_lock_while_it_runs(conn, clean_git, monkeypatch):
    guard, research, data, v = setup(conn)
    gate(conn, v, data, guard, llm=NO_OBJECTION)
    seen = []
    real = gates.final_exam

    def exam(*a, **kw):
        other = db.connect()
        try:
            with pytest.raises(HoldoutError, match="laeuft bereits"):
                with exam_lock(other, exam_name(v)):
                    pass
            seen.append(True)
        finally:
            other.close()
        return real(*a, **kw)
    monkeypatch.setattr(gates, "final_exam", exam)
    run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    assert seen == [True]
    with exam_lock(conn, exam_name(v)):                         # danach wieder frei
        pass
