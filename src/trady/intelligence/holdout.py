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

import calendar
import json
from contextlib import contextmanager
from typing import Iterator

from dataclasses import dataclass
from datetime import datetime, timezone

from trady.core.db import Connection, audit, now_ms
from trady.core.models import from_ms, iso, to_ms

MAX_EXAMS = 5
EXAM_LOCK_NAMESPACE = 724_000_901       # Postgres-Sperre je Pruefungsschluessel (offene Punkte 43 und 44)


@contextmanager
def exam_lock(conn: Connection, key: str) -> Iterator[None]:
    """Sperre je Pruefungsschluessel ueber Prozesse hinweg (Postgres-Sitzungssperre).

    Waehrend sie gehalten wird, darf kein anderer Prozess die Pruefung starten, einen verbrauchten Versuch als
    "nicht bestanden" nachtragen oder eine offene Freigabe zurueckgeben. Im selben Prozess laesst sie sich
    verschachteln. Endet der Prozess, gibt Postgres sie frei. Belegt: ``HoldoutError``.
    """
    got = conn.execute("SELECT pg_try_advisory_lock(?, hashtext(?))", (EXAM_LOCK_NAMESPACE, key)).fetchone()[0]
    if not got:
        raise HoldoutError(f"Fuer {key} laeuft bereits eine Abschlusspruefung in einem anderen Prozess.")
    try:
        yield
    finally:
        # Ist die Verbindung weg, hat Postgres die Sperre mit der Sitzung schon freigegeben.
        if not conn.lost and not conn.execute("SELECT pg_advisory_unlock(?, hashtext(?))",
                                              (EXAM_LOCK_NAMESPACE, key)).fetchone()[0]:
            raise RuntimeError(f"Sperre der Abschlusspruefung {key} war nicht gehalten. Unerwarteter Zustand.")


def exam_running_elsewhere(conn: Connection, key: str) -> bool:
    """Haelt ein anderer Prozess gerade die Sperre fuer diesen Pruefungsschluessel?"""
    try:
        with exam_lock(conn, key):
            return False
    except HoldoutError:
        return True


class HoldoutError(RuntimeError):
    """Unerlaubter Zugriff auf den unberuehrten Datensatz."""


def months_before(ts: int, months: int) -> int:
    dt = from_ms(ts)
    total = dt.year * 12 + (dt.month - 1) - months
    year, month = divmod(total, 12)
    day = min(dt.day, calendar.monthrange(year, month + 1)[1])  # 31. Maerz minus 1 Monat = letzter Februartag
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
    exchange: str = ""
    markets: frozenset[str] = frozenset()
    strategy: str = ""
    dataset_ids: frozenset[int] = frozenset()

    def covers(self, exchange: str, market: str) -> bool:
        """Kerzen aus dem Speicher gibt es nur mit der Freigabe einer Pruefung, und nur fuer Boerse und Maerkte ihres
        Anlasses. Die Freigabe einer Wiederholung oeffnet den Kerzenspeicher nicht."""
        return self.purpose == "exam" and exchange == self.exchange and market in self.markets

    def covers_dataset(self, dataset_id: int, exchange: str, market: str) -> bool:
        """Abgelegte Datensaetze: eine Wiederholung bekommt genau die Datensaetze ihres Laufs."""
        if self.purpose == "rerun":
            return dataset_id in self.dataset_ids
        return self.covers(exchange, market)


def _released(conn: Connection, grant: HoldoutGrant) -> bool:
    return _is_released(conn, grant.set_id, grant.strategy, grant.access_id)


def _is_released(conn: Connection, set_id: int, strategy: str, access_id: int) -> bool:
    prefix = f"[{strategy}] Freigabe {access_id}:"
    return conn.execute("SELECT 1 FROM holdout_access_log WHERE set_id = ? AND purpose = 'exam_released'"
                        " AND left(detail, length(?)) = ?", (set_id, prefix, prefix)).fetchone() is not None


def _used(conn: Connection, strategy: str, set_id: int) -> bool:
    return conn.execute("SELECT 1 FROM holdout_usage WHERE strategy = ? AND set_id = ?", (strategy, set_id)).fetchone() is not None


def use_exam_grant(conn: Connection, grant: HoldoutGrant, what: str, *, internal: bool) -> None:
    """Wird bei jedem Lesen gesperrter Daten mit der Freigabe einer Pruefung aufgerufen.

    Die Freigabe einer Pruefung oeffnet die gesperrten Daten nur fuer ``load_dataset`` (``internal``): das prueft die
    Daten, verbraucht den Versuch und gibt sie erst dann heraus. Ein direkter Lesezugriff mit der Freigabe wird
    abgelehnt und protokolliert. Eine zurueckgegebene Freigabe oeffnet gar nichts mehr.
    """
    if _released(conn, grant):
        log_access(conn, "exam", False, f"[{grant.strategy}] Freigabe {grant.access_id} ist zurueckgegeben: {what}", grant.set_id)
        raise HoldoutError("Diese Freigabe wurde zurueckgegeben und oeffnet nichts mehr.")
    if not internal:
        log_access(conn, "exam", False, f"[{grant.strategy}] Freigabe {grant.access_id}: direkter Lesezugriff ({what})", grant.set_id)
        raise HoldoutError("Die Freigabe einer Pruefung oeffnet die gesperrten Daten nur ueber load_dataset, "
                           "das den Versuch verbraucht. Direktes Lesen ist gesperrt.")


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

    def used_set(self, strategy: str) -> int | None:
        """Datensatz (Generation), auf dem die Strategie ihren Versuch verbraucht hat; None: nicht verbraucht."""
        row = self.conn.execute("SELECT set_id FROM holdout_usage WHERE strategy = ?", (self.base_name(strategy),)).fetchone()
        return None if row is None else int(row[0])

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

    def _pending(self, strategy: str, set_id: int) -> bool:
        """Gibt es fuer diese Strategie eine Freigabe, die weder verbraucht noch zurueckgegeben wurde?"""
        prefix = f"[{self.base_name(strategy)}] "
        granted, released = (self.conn.execute(
            "SELECT COUNT(*) FROM holdout_access_log WHERE set_id = ? AND purpose = ? AND allowed"
            " AND left(detail, length(?)) = ?", (set_id, purpose, prefix, prefix)).fetchone()[0]
            for purpose in ("exam", "exam_released"))
        return granted > released

    def grant(self, purpose: str, detail: str, *, strategy: str | None = None, run_id: int | None = None,
              exchange: str | None = None, markets: list[str] | None = None) -> HoldoutGrant:
        """Stellt eine Freigabe aus und protokolliert den Zugriff. Nur fuer Abschlusspruefung und deren Wiederholung.

        Eine Freigabe ist an ihren Anlass gebunden und gilt nur fuer dessen Boerse und Maerkte:

        * ``exam`` braucht eine Strategie, die ihre Pruefung noch nicht verbraucht hat. Je Strategie gibt es nur EINE
          offene Freigabe: sie endet mit ``claim`` (Pruefung verbraucht) oder ``release`` (Daten haben die Pruefung
          nicht bestanden, mit Grund im Protokoll). Die Freigabe oeffnet die Daten nur fuer ``load_dataset``;
          ein direkter Lesezugriff damit wird abgelehnt (siehe ``use_exam_grant``).
        * ``rerun`` braucht einen gespeicherten Pruefungslauf und gilt fuer genau dessen Maerkte.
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
            if self._pending(strategy, current.id):
                raise self._deny(purpose, detail, f"Fuer Strategie {self.base_name(strategy)!r} ist bereits eine Freigabe "
                                 "offen, die weder verbraucht noch zurueckgegeben wurde. Keine zweite.", current.id)
            scope, ids = frozenset(markets or ()), frozenset()
            detail = f"[{self.base_name(strategy)}] {detail}"
        else:
            row = None if run_id is None else self.conn.execute(
                "SELECT exchange, markets_json, spec_json FROM backtest_runs WHERE id = ? AND segment = 'holdout'"
                " AND rerun_of IS NULL", (run_id,)).fetchone()
            if row is None:
                raise self._deny(purpose, detail, "Freigabe fuer eine Wiederholung braucht einen gespeicherten Pruefungslauf",
                                 current.id)
            spec = json.loads(row[2])
            ids = {int(v) for v in spec["datasets"].values()}
            fx = spec.get("fx") or {}
            if fx.get("dataset_id") is not None:           # der Euro-Kurs des Laufs gehoert dazu
                ids.add(int(fx["dataset_id"]))
            exchange, scope, ids = row[0], frozenset(json.loads(row[1])), frozenset(ids)
        access_id = log_access(self.conn, purpose, True, detail, current.id)
        return HoldoutGrant(current.id, purpose, access_id, exchange or "", scope,
                            self.base_name(strategy) if purpose == "exam" else "", ids)

    def release_orphans(self, strategy: str, reason: str) -> list[int]:
        """Gibt Pruefungs-Freigaben dieser Strategie zurueck, die weder verbraucht noch zurueckgegeben sind
        (Abbruch zwischen Freigabe und Verbrauch). Nur unter ``exam_lock``: dann laeuft sicher keine andere Pruefung.
        Gibt die Nummern der zurueckgegebenen Freigaben zurueck."""
        current = self.current()
        name = self.base_name(strategy)
        if current is None or _used(self.conn, name, current.id):
            return []
        prefix = f"[{name}] "
        rows = self.conn.execute("SELECT id FROM holdout_access_log WHERE set_id = ? AND purpose = 'exam' AND allowed"
                                 " AND left(detail, length(?)) = ? ORDER BY id", (current.id, prefix, prefix)).fetchall()
        done = []
        for row in rows:
            access_id = int(row[0])
            if not _is_released(self.conn, current.id, name, access_id):
                log_access(self.conn, "exam_released", True, f"[{name}] Freigabe {access_id}: {reason}", current.id)
                done.append(access_id)
        return done

    def release(self, grant: HoldoutGrant, reason: str) -> None:
        """Gibt eine Pruefungs-Freigabe zurueck, weil die Auswertung nicht stattfinden konnte. Steht im Protokoll.

        Geht je Freigabe einmal und nur, solange der Versuch nicht verbraucht ist. Danach oeffnet sie nichts mehr.
        """
        if grant.purpose != "exam" or not grant.strategy:
            raise ValueError("Nur die Freigabe einer Abschlusspruefung laesst sich zurueckgeben")
        if _released(self.conn, grant):
            raise ValueError("Diese Freigabe ist bereits zurueckgegeben")
        if _used(self.conn, grant.strategy, grant.set_id):
            raise HoldoutError("Der Versuch ist bereits verbraucht. Zurueckgeben geht nicht mehr.")
        log_access(self.conn, "exam_released", True, f"[{grant.strategy}] Freigabe {grant.access_id}: {reason}", grant.set_id)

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
