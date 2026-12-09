"""Strategie-Register (Bauplan V1.1 final, D).

Eine Version = Code-Stand + Parametersatz + Datenversion. Sie entsteht aus einem gespeicherten Backtest-Lauf.
Ergebnisse, Statuswechsel und Freigaben werden nur angefuegt, nie ueberschrieben. ``approved`` und ``champion``
gibt es nur mit Freigabe des Nutzers; kein Agent kann einen Status setzen.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from trady.core.retired import retired_reason
from trady.core.db import Connection, audit, now_ms
from trady.core.models import MS_PER_YEAR
from trady.core.strategies.base import NotRepeatable, Strategy, build_from_recipe
from trady.trading.risk.limits import HUMAN_ACTORS

RESEARCH, BACKTESTING, VALIDATION, CHALLENGER = "research", "backtesting", "validation", "challenger"
APPROVED, CHAMPION, SUSPENDED, RETIRED = "approved", "champion", "suspended", "retired"
STATUSES = (RESEARCH, BACKTESTING, VALIDATION, CHALLENGER, APPROVED, CHAMPION, SUSPENDED, RETIRED)
NEEDS_USER = (APPROVED, CHAMPION)

TRANSITIONS: dict[str | None, tuple[str, ...]] = {
    None: (RESEARCH,),
    RESEARCH: (BACKTESTING, RETIRED),
    BACKTESTING: (VALIDATION, RESEARCH, RETIRED),
    VALIDATION: (CHALLENGER, BACKTESTING, RETIRED),
    CHALLENGER: (APPROVED, SUSPENDED, RETIRED),
    APPROVED: (CHAMPION, CHALLENGER, SUSPENDED, RETIRED),
    CHAMPION: (APPROVED, SUSPENDED, RETIRED),
    SUSPENDED: (CHALLENGER, APPROVED, CHAMPION, RETIRED),
    RETIRED: (),
}
RANK = {CHALLENGER: 1, APPROVED: 2, CHAMPION: 3}
DAYS_PER_YEAR = MS_PER_YEAR / 86_400_000


class RegistryError(RuntimeError):
    """Ein Eintrag oder Statuswechsel ist nach den Regeln des Registers nicht erlaubt."""


@dataclass(frozen=True)
class Version:
    id: int
    family: str
    name: str
    kind: str
    area: str
    code_version: str
    variant_key: str
    params: dict[str, Any]
    recipe: dict[str, Any]
    markets: list[str]
    timeframe: str
    exchange: str
    data_version: str
    source_run_id: int
    profile: dict[str, Any]
    exam_key: str
    version_key: str

    def build(self) -> Strategy:
        return build_from_recipe(self.recipe)

    @property
    def label(self) -> str:
        return f"{self.name} v{self.id} ({', '.join(self.markets)} {self.timeframe})"


_COLUMNS = ("id, family, name, kind, area, code_version, variant_key, params_json, recipe_json, markets_json, timeframe,"
            " exchange, data_version, source_run_id, profile_json, exam_key, version_key")


def _version(row) -> Version:
    return Version(int(row[0]), row[1], row[2], row[3], row[4], row[5], row[6], json.loads(row[7]), json.loads(row[8]),
                   json.loads(row[9]), row[10], row[11], row[12], int(row[13]), json.loads(row[14]), row[15], row[16])


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def exam_key_of(strategy: Strategy, timeframe: str) -> str:
    """Schluessel der Abschlusspruefung: Name, Stand der Handelslogik, Parameter, Orderart, Maerkte, Zeitrahmen.

    Bewusst OHNE Datenversion und ohne Pruefsumme des Codes: ein neuer Download oder ein Umbau ohne neue Regeln
    gibt keine zweite Pruefung. Neue Regeln brauchen eine hoehere ``revision`` und sind damit eine neue Version.
    """
    inner, revisions = strategy, []
    while inner is not None:
        revisions.append(int(type(inner).revision))
        inner = getattr(inner, "inner", None)
    return _digest(strategy.name, revisions, strategy.variant_key, timeframe)


def register_version(conn: Connection, run_id: int) -> Version:
    """Meldet die Strategie eines gespeicherten Laufs als Version an (Status ``research``). Gibt es die Version
    schon, wird sie zurueckgegeben."""
    row = conn.execute(
        "SELECT strategy, variant_key, strategy_version, params_json, spec_json, markets_json, timeframe, exchange,"
        " data_checksum, segment, rerun_of FROM backtest_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise RegistryError(f"Lauf {run_id} gibt es nicht")
    if row[9] != "dev" or row[10] is not None:
        raise RegistryError("Eine Version entsteht nur aus einem Lauf auf den Entwicklungsdaten (keine Wiederholung, "
                            "keine Abschlusspruefung)")
    recipe = json.loads(row[4]).get("recipe")
    if recipe is None:
        raise RegistryError(f"Lauf {run_id}: Strategie ist nicht wiederholbar und kann nicht angemeldet werden")
    try:
        strategy = build_from_recipe(recipe)
    except (NotRepeatable, KeyError, ValueError) as exc:
        raise RegistryError(f"Lauf {run_id}: Strategie laesst sich nicht neu bauen: {exc}") from exc
    base = strategy
    while getattr(base, "inner", None) is not None:
        base = base.inner
    if type(base).benchmark:
        raise RegistryError("Die Messlatte (Kaufen und Halten) ist keine Strategie fuer das Register")
    if strategy.variant_key != row[1]:
        raise RegistryError(f"Lauf {run_id}: gespeicherte Angaben ergeben eine andere Variante")
    why = retired_reason(base.name)
    if why:
        raise RegistryError(f"Die Familie {base.name} ist stillgelegt (Retired), keine neue Version. {why}")
    exam_key = exam_key_of(strategy, row[6])
    version_key = _digest(exam_key, row[2], row[8])
    found = conn.execute(f"SELECT {_COLUMNS} FROM strategy_versions WHERE version_key = ?", (version_key,)).fetchone()
    if found is not None:
        return _version(found)
    kind = "filter" if strategy is not base else "strategy"
    cur = conn.execute(
        "INSERT INTO strategy_versions (created_ts, family, name, kind, area, code_version, variant_key, params_json,"
        " recipe_json, markets_json, timeframe, exchange, data_version, source_run_id, profile_json, exam_key, version_key)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (now_ms(), base.name, strategy.name, kind, strategy.area, row[2], row[1], row[3],
         json.dumps(recipe, sort_keys=True), row[5], row[6], row[7], row[8], run_id,
         json.dumps(type(base).profile_dict(), sort_keys=True, ensure_ascii=False), exam_key, version_key))
    version_id = int(cur.fetchone()[0])
    conn.execute("INSERT INTO strategy_status_log (ts, version_id, from_status, to_status, reason, actor)"
                 " VALUES (?, ?, NULL, ?, ?, 'system')", (now_ms(), version_id, RESEARCH, f"angemeldet aus Lauf {run_id}"))
    conn.commit()
    audit(conn, "strategy_registered", {"version": version_id, "name": strategy.name, "run": run_id})
    return get_version(conn, version_id)


def get_version(conn: Connection, version_id: int) -> Version:
    row = conn.execute(f"SELECT {_COLUMNS} FROM strategy_versions WHERE id = ?", (version_id,)).fetchone()
    if row is None:
        raise RegistryError(f"Version {version_id} gibt es nicht")
    return _version(row)


def list_versions(conn: Connection, family: str | None = None) -> list[Version]:
    if family:
        rows = conn.execute(f"SELECT {_COLUMNS} FROM strategy_versions WHERE family = ? ORDER BY id", (family,)).fetchall()
    else:
        rows = conn.execute(f"SELECT {_COLUMNS} FROM strategy_versions ORDER BY id").fetchall()
    return [_version(r) for r in rows]


# --- Status ---------------------------------------------------------------------

def status(conn: Connection, version_id: int) -> str:
    row = conn.execute("SELECT to_status FROM strategy_status_log WHERE version_id = ? ORDER BY id DESC LIMIT 1",
                       (version_id,)).fetchone()
    if row is None:
        raise RegistryError(f"Version {version_id} hat keinen Status")
    return row[0]


def history(conn: Connection, version_id: int) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT ts, from_status, to_status, reason, actor, approved_by FROM strategy_status_log"
                        " WHERE version_id = ? ORDER BY id", (version_id,)).fetchall()
    return [{"ts": int(r[0]), "from": r[1], "to": r[2], "reason": r[3], "actor": r[4], "approved_by": r[5]} for r in rows]


def _is_user(actor: str) -> bool:
    """Der Nutzer handelt wie bei den Risikogrenzen in der Rolle ``admin``."""
    return actor in HUMAN_ACTORS


def latest_gate_run(conn: Connection, version_id: int) -> tuple[int, bool] | None:
    row = conn.execute("SELECT id, passed FROM gate_runs WHERE version_id = ? ORDER BY id DESC LIMIT 1",
                       (version_id,)).fetchone()
    return None if row is None else (int(row[0]), bool(row[1]))


def approval_requirements(conn: Connection, version_id: int) -> tuple[list[str], list[str]]:
    """(Hindernisse, Auflagen) fuer ``approved`` aus dem letzten Freigabe-Pruefprogramm.

    Hindernis: Pruefprogramm fehlt oder nicht bestanden, Deflated Sharpe Ratio unter der Schwelle fuer Approved
    (Bauplan F4). Auflagen: was das Pruefprogramm nur unter Bedingungen als erfuellt gewertet hat (z. B. 12 Wochen
    Paper statt Abschlusspruefung). Auflagen muss der Nutzer ausdruecklich als erfuellt bestaetigen.
    """
    gate = latest_gate_run(conn, version_id)
    if gate is None or not gate[1]:
        return ["das letzte Freigabe-Pruefprogramm ist nicht bestanden oder nicht gelaufen"], []
    rows = conn.execute("SELECT criterion, condition, values_json FROM gate_results WHERE gate_run_id = ? ORDER BY criterion",
                        (gate[0],)).fetchall()
    blockers, conditions = [], []
    for criterion, condition, values in rows:
        if int(criterion) == 4 and json.loads(values).get("approved_level") is not True:
            blockers.append("die Deflated Sharpe Ratio erreicht die Schwelle fuer Approved nicht")
        if condition:
            conditions.append(f"Punkt {criterion}: {condition}")
    return blockers, conditions


def set_status(conn: Connection, version_id: int, to: str, reason: str, *, actor: str = "system",
               approved_by: str | None = None, conditions_confirmed: bool = False) -> None:
    """Setzt einen neuen Status. Jeder Wechsel steht mit Grund im Register.

    * Wer wechseln darf: das System (fester Code) oder der Nutzer (Rolle ``admin``). Sonst niemand.
    * ``challenger`` aus ``validation`` nur, wenn das letzte Freigabe-Pruefprogramm dieser Version bestanden ist.
    * ``approved`` und ``champion`` nur durch den Nutzer und mit dessen Freigabe.
    * ``approved`` aus ``challenger`` nur, wenn das letzte Pruefprogramm bestanden ist, die Deflated Sharpe Ratio die
      strengere Schwelle erreicht und der Nutzer offene Auflagen ausdruecklich bestaetigt (``conditions_confirmed``).
    * Aus ``suspended`` zurueck hoechstens in den Status vor der Sperre.
    * ``retired`` ist endgueltig.
    """
    if to not in STATUSES:
        raise RegistryError(f"Unbekannter Status {to!r}")
    if not reason.strip():
        raise RegistryError("Ein Statuswechsel braucht einen Grund")
    if actor != "system" and not _is_user(actor):
        raise RegistryError(f"{actor!r} darf keinen Status setzen. Das tun nur das System und der Nutzer.")
    current = status(conn, version_id)
    if to not in TRANSITIONS[current]:
        raise RegistryError(f"Wechsel von {current} nach {to} ist nicht vorgesehen")
    if to in NEEDS_USER:
        if not _is_user(actor) or not approved_by or not approved_by.strip():
            raise RegistryError(f"Status {to} gibt es nur mit Freigabe des Nutzers (actor admin, approved_by mit Namen)")
    else:
        approved_by = None
    if current == VALIDATION and to == CHALLENGER:
        gate = latest_gate_run(conn, version_id)
        if gate is None or not gate[1]:
            raise RegistryError("Challenger wird eine Version nur, wenn ALLE zehn Freigabekriterien erfuellt sind "
                                "(letztes Pruefprogramm nicht bestanden oder nicht gelaufen)")
    if to == APPROVED and current == CHALLENGER:
        blockers, conditions = approval_requirements(conn, version_id)
        if blockers:
            raise RegistryError("Approved ist nicht moeglich: " + "; ".join(blockers))
        if conditions and not conditions_confirmed:
            raise RegistryError("Approved braucht die ausdrueckliche Bestaetigung des Nutzers, dass diese Auflagen "
                                "erfuellt sind: " + " | ".join(conditions))
        if conditions:
            reason = f"{reason.strip()} [Auflagen als erfuellt bestaetigt: {' | '.join(conditions)}]"
    if current == SUSPENDED:
        before = conn.execute("SELECT from_status FROM strategy_status_log WHERE version_id = ? AND to_status = ?"
                              " ORDER BY id DESC LIMIT 1", (version_id, SUSPENDED)).fetchone()[0]
        if to != RETIRED and RANK[to] > RANK[before]:
            raise RegistryError(f"Nach einer Sperre geht es hoechstens zurueck nach {before}")
    conn.execute("INSERT INTO strategy_status_log (ts, version_id, from_status, to_status, reason, actor, approved_by)"
                 " VALUES (?, ?, ?, ?, ?, ?, ?)", (now_ms(), version_id, current, to, reason.strip(), actor, approved_by))
    conn.commit()
    audit(conn, "strategy_status", {"version": version_id, "from": current, "to": to, "reason": reason.strip(),
                                    "approved_by": approved_by}, actor=actor)


# --- Versuche der Familie ---------------------------------------------------------

def family_trials(conn: Connection, family: str) -> tuple[int, list[float]]:
    """(Zahl der Varianten der Familie im Versuchszaehler, deren Sharpe Ratios je Tag).

    Zur Familie gehoeren die Strategie und alle ihre Zusaetze (``name+filter``). Jede Variante zaehlt einmal,
    mit ihrem zuletzt gespeicherten Ergebnis.
    """
    rows = conn.execute(
        "SELECT variant_key, metrics_json FROM experiments WHERE strategy = ? OR left(strategy, length(?) + 1) = ? || '+'"
        " ORDER BY id", (family, family, family)).fetchall()
    last: dict[str, float | None] = {}
    for key, metrics in rows:
        value = json.loads(metrics).get("sharpe") if metrics else None
        if value is not None or key not in last:
            last[key] = value
    sharpes = [float(v) / math.sqrt(DAYS_PER_YEAR) for v in last.values() if v is not None and math.isfinite(float(v))]
    return len(last), sharpes


# --- Abschlusspruefung ---------------------------------------------------------------

def exam_of(conn: Connection, exam_key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT id, version_id, run_id, set_id, divisor, alpha, lower_bound, net_return, passed, detail_json"
                       " FROM exam_results WHERE exam_key = ?", (exam_key,)).fetchone()
    if row is None:
        return None
    return {"id": int(row[0]), "version_id": int(row[1]), "run_id": row[2], "set_id": int(row[3]), "divisor": int(row[4]),
            "alpha": float(row[5]), "lower_bound": None if row[6] is None else float(row[6]),
            "net_return": None if row[7] is None else float(row[7]), "passed": bool(row[8]),
            "detail": json.loads(row[9])}


def _num(value: float | None) -> Decimal | None:
    """Statistik-Werte fuer NUMERIC-Spalten (die Datenbank kennt keine Gleitkomma-Spalten)."""
    return None if value is None else Decimal(repr(float(value)))


def record_exam(conn: Connection, version: Version, *, run_id: int | None, set_id: int, divisor: int, alpha: float,
                lower_bound: float | None, net_return: float | None, passed: bool, detail: dict[str, Any]) -> None:
    """Haelt das Ergebnis der Abschlusspruefung fest. Durchgefallen heisst ``retired``: keine Nachbesserung auf
    demselben Datensatz."""
    conn.execute(
        "INSERT INTO exam_results (ts, version_id, exam_key, run_id, set_id, divisor, alpha, lower_bound, net_return,"
        " passed, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (now_ms(), version.id, version.exam_key, run_id, set_id, divisor, _num(alpha), _num(lower_bound), _num(net_return), passed,
         json.dumps(detail, sort_keys=True)))
    conn.commit()
    audit(conn, "strategy_exam", {"version": version.id, "passed": passed, "divisor": divisor, "run": run_id})
    if not passed:
        # alle Versionen mit demselben Pruefungsschluessel (z. B. neue Datenversion) sind damit erledigt
        for row in conn.execute("SELECT id FROM strategy_versions WHERE exam_key = ? ORDER BY id", (version.exam_key,)).fetchall():
            if status(conn, int(row[0])) != RETIRED:
                _retire(conn, int(row[0]), "Abschlusspruefung nicht bestanden")


def apply_retired_families(conn: Connection) -> list[int]:
    """Setzt jede Version einer stillgelegten Familie (``core/retired.py``) auf Retired, mit dem Grund von dort.
    Gibt die Nummern der geaenderten Versionen zurueck."""
    changed = []
    for row in conn.execute("SELECT id, family FROM strategy_versions ORDER BY id").fetchall():
        why = retired_reason(row[1])
        if why and status(conn, int(row[0])) != RETIRED:
            _retire(conn, int(row[0]), why)
            changed.append(int(row[0]))
    return changed


def retired_reason_of(conn: Connection, version_id: int) -> str:
    row = conn.execute("SELECT family FROM strategy_versions WHERE id = ?", (version_id,)).fetchone()
    if row is None:
        raise RegistryError(f"Version {version_id} gibt es nicht")
    return retired_reason(row[0]) or ""


def _retire(conn: Connection, version_id: int, reason: str) -> None:
    current = status(conn, version_id)
    conn.execute("INSERT INTO strategy_status_log (ts, version_id, from_status, to_status, reason, actor)"
                 " VALUES (?, ?, ?, ?, ?, 'system')", (now_ms(), version_id, current, RETIRED, reason))
    conn.commit()
    audit(conn, "strategy_status", {"version": version_id, "from": current, "to": RETIRED, "reason": reason})
