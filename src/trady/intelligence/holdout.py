"""Unberuehrter Datensatz: Grenze, Sperre, Protokoll, Zaehler (Bauplan V1.1 final, F).

* Die letzten Monate der Historie (Standard: 6) werden weggelegt. Die Grenze wird einmal
  festgeschrieben und wandert nicht mit.
* Research und Strategie-Code kommen an diese Daten nicht heran: der Kerzenspeicher gibt sie nur
  gegen eine Freigabe (``HoldoutGrant``) heraus, und die stellt nur dieses Modul aus.
* Jeder Zugriff und jeder abgelehnte Versuch wird unveraenderbar protokolliert.
* Je Strategie genau eine Abschlusspruefung. Nach ``MAX_EXAMS`` Pruefungen ist der Datensatz
  verbraucht und geht in die Forschungsdaten ueber. Ein Nachfolger entsteht erst, wenn danach
  wieder genug neue Daten (Standard: 6 Monate) gesammelt sind. Bis dahin bleiben auch die neuen
  Daten gesperrt, denn aus ihnen wird der Nachfolger.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from trady.core.db import Connection, audit, now_ms
from trady.core.models import from_ms, iso, to_ms

MAX_EXAMS = 5


class HoldoutError(RuntimeError):
    """Unerlaubter Zugriff auf den unberuehrten Datensatz."""


def months_before(ts: int, months: int) -> int:
    dt = from_ms(ts)
    total = dt.year * 12 + (dt.month - 1) - months
    year, month = divmod(total, 12)
    day = min(dt.day, 28)  # vermeidet ungueltige Tage wie 31. Februar
    return to_ms(datetime(year, month + 1, day, tzinfo=timezone.utc))


@dataclass(frozen=True)
class HoldoutSet:
    id: int
    generation: int
    start: int
    end: int       # exklusiv
    exams: int

    @property
    def consumed(self) -> bool:
        return self.exams >= MAX_EXAMS


@dataclass(frozen=True)
class HoldoutGrant:
    """Freigabe fuer einen Zugriff. Wird nur von ``HoldoutGuard.grant`` ausgestellt (ein Test prueft das)."""

    set_id: int
    purpose: str
    access_id: int


def locked_from(conn: Connection) -> int | None:
    """Ab diesem Zeitpunkt sind Kerzen fuer Research gesperrt. ``None``: noch keine Grenze festgeschrieben."""
    row = conn.execute(
        "SELECT s.ts_from, s.ts_to, (SELECT COUNT(*) FROM holdout_usage u WHERE u.set_id = s.id)"
        " FROM holdout_sets s ORDER BY s.generation DESC LIMIT 1").fetchone()
    if row is None:
        return None
    # Verbrauchter Datensatz: er selbst ist frei, alles danach wird der Nachfolger und bleibt gesperrt.
    return int(row[1]) if row[2] >= MAX_EXAMS else int(row[0])


def log_access(conn: Connection, purpose: str, allowed: bool, detail: str, set_id: int | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO holdout_access_log (ts, purpose, allowed, detail, set_id) VALUES (?, ?, ?, ?, ?) RETURNING id",
        (now_ms(), purpose, allowed, detail, set_id))
    new_id = int(cur.fetchone()[0])
    conn.commit()
    return new_id


class HoldoutGuard:
    def __init__(self, conn: Connection, months: int = 6) -> None:
        self.conn = conn
        self.months = months

    def current(self) -> HoldoutSet | None:
        row = self.conn.execute(
            "SELECT s.id, s.generation, s.ts_from, s.ts_to, (SELECT COUNT(*) FROM holdout_usage u WHERE u.set_id = s.id)"
            " FROM holdout_sets s ORDER BY s.generation DESC LIMIT 1").fetchone()
        return None if row is None else HoldoutSet(int(row[0]), int(row[1]), int(row[2]), int(row[3]), int(row[4]))

    def boundary(self) -> tuple[int, int] | None:
        current = self.current()
        return None if current is None else (current.start, current.end)

    def pin(self, data_end: int) -> tuple[int, int]:
        """Schreibt die Grenze fest. ``data_end`` ist das (exklusive) Ende der Historie.

        Ein zweiter Aufruf aendert nichts mehr.
        """
        existing = self.boundary()
        if existing:
            return existing
        start = months_before(data_end, self.months)
        self._insert(1, start, data_end)
        return start, data_end

    def _insert(self, generation: int, start: int, end: int) -> None:
        self.conn.execute("INSERT INTO holdout_sets (generation, ts_from, ts_to, created_ts) VALUES (?, ?, ?, ?)",
                          (generation, start, end, now_ms()))
        self.conn.commit()
        audit(self.conn, "holdout_pinned", {"generation": generation, "from": iso(start), "to": iso(end), "months": self.months})

    def rotate(self, data_end: int) -> HoldoutSet | None:
        """Legt den Nachfolger an, wenn der aktuelle Datensatz verbraucht ist und danach genug neue Daten da sind.

        Der Nachfolger besteht nur aus Daten NACH dem alten Datensatz. Liefert den neuen Datensatz oder ``None``.
        """
        current = self.current()
        if current is None or not current.consumed or months_before(data_end, self.months) < current.end:
            return None
        self._insert(current.generation + 1, current.end, data_end)
        return self.current()

    # -- Zaehler --------------------------------------------------------------

    def exams_so_far(self) -> int:
        """Zahl der bisherigen Abschlusspruefungen auf dem aktuellen Datensatz."""
        current = self.current()
        return 0 if current is None else current.exams

    def significance_divisor(self) -> int:
        """Durch diese Zahl wird die Irrtumsschwelle der NAECHSTEN Pruefung geteilt: 1, 2, 3, ..."""
        return self.exams_so_far() + 1

    @staticmethod
    def base_name(strategy: str) -> str:
        """Eine Strategie mit Filter (``name+filter``) ist dieselbe Strategie: sie bekommt keinen zweiten Versuch."""
        return strategy.split("+")[0]

    def used_by(self, strategy: str) -> bool:
        return self.conn.execute("SELECT 1 FROM holdout_usage WHERE strategy = ?",
                                 (self.base_name(strategy),)).fetchone() is not None

    # -- Zugriff --------------------------------------------------------------

    def _deny(self, purpose: str, detail: str, reason: str, set_id: int | None = None) -> HoldoutError:
        log_access(self.conn, purpose, False, f"{detail}: {reason}", set_id)
        return HoldoutError(reason)

    def check_unused(self, strategy: str, purpose: str = "exam") -> None:
        if self.used_by(strategy):
            raise self._deny(purpose, strategy,
                             f"Strategie {self.base_name(strategy)!r} hat den unberuehrten Datensatz bereits verbraucht. "
                             "Wer danach die Strategie aendert, hat keinen ungesehenen Datensatz mehr.")

    def check_available(self, strategy: str, purpose: str = "exam") -> HoldoutSet:
        """Wirft, wenn fuer diese Strategie keine Abschlusspruefung (mehr) moeglich ist. Jede Ablehnung wird protokolliert."""
        current = self.current()
        if current is None:
            raise self._deny(purpose, strategy, "Grenze des unberuehrten Datensatzes ist noch nicht festgeschrieben")
        self.check_unused(strategy, purpose)
        if current.consumed:
            raise self._deny(purpose, strategy,
                             f"Der unberuehrte Datensatz (Generation {current.generation}) ist nach {MAX_EXAMS} Pruefungen "
                             "verbraucht. Ein neuer entsteht erst aus neuen Daten. Bis dahin: mindestens 12 Wochen Paper.",
                             current.id)
        return current

    def grant(self, purpose: str, detail: str, *, strategy: str | None = None, run_id: int | None = None) -> HoldoutGrant:
        """Stellt eine Freigabe aus und protokolliert den Zugriff. Nur fuer Abschlusspruefung und deren Wiederholung.

        Eine Freigabe ist an ihren Anlass gebunden: ``exam`` braucht eine Strategie, die ihre Pruefung noch nicht
        verbraucht hat, ``rerun`` einen gespeicherten Pruefungslauf. Ohne Anlass gibt es keinen Zugriff.
        """
        if purpose not in ("exam", "rerun"):
            raise self._deny(purpose, detail, f"Zweck {purpose!r} bekommt keinen Zugriff auf den unberuehrten Datensatz")
        current = self.current()
        if current is None:
            raise self._deny(purpose, detail, "Grenze des unberuehrten Datensatzes ist noch nicht festgeschrieben")
        if purpose == "exam":
            if not strategy:
                raise self._deny(purpose, detail, "Freigabe fuer eine Pruefung braucht die Strategie")
            self.check_available(strategy)
        else:
            row = None if run_id is None else self.conn.execute(
                "SELECT 1 FROM backtest_runs WHERE id = ? AND segment = 'holdout' AND rerun_of IS NULL", (run_id,)).fetchone()
            if row is None:
                raise self._deny(purpose, detail, "Freigabe fuer eine Wiederholung braucht einen gespeicherten Pruefungslauf",
                                 current.id)
        access_id = log_access(self.conn, purpose, True, detail, current.id)
        return HoldoutGrant(current.id, purpose, access_id)

    def claim(self, strategy: str, variant_key: str, note: str = "") -> tuple[int, int]:
        """Verbraucht den unberuehrten Datensatz fuer diese Strategie. Geht nur einmal."""
        current = self.check_available(strategy)
        note = note or (f"Variante {strategy}" if strategy != self.base_name(strategy) else "")
        strategy = self.base_name(strategy)
        self.conn.execute(
            "INSERT INTO holdout_usage (ts, strategy, variant_key, holdout_from, holdout_to, note, set_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (now_ms(), strategy, variant_key, current.start, current.end, note, current.id),
        )
        self.conn.commit()
        audit(self.conn, "holdout_used", {"strategy": strategy, "variant_key": variant_key,
                                          "generation": current.generation, "exam": current.exams + 1})
        return current.start, current.end
