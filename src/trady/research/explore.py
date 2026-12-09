"""Einfache Research-Funktion (Bauplan V1.1 final, K).

Sie schreibt keinen Code. Sie kombiniert nur vorhandene Bausteine, die einen Steckbrief haben:

* eine angemeldete Strategie (mit Gegenseite und Stop),
* Parameterwerte aus einer festen Liste in der Konfiguration,
* optional den Zusatz Volatilitaetsfilter.

Regeln (Bauplan K):

* hoechstens 20 Varianten pro Kalendermonat (UTC). Die Grenze ist im Code fest und laesst sich per Konfiguration
  nur senken. Jede Variante wird VOR dem Rechnen unveraenderbar protokolliert; ein Abbruch gibt sie nicht zurueck.
* jede Variante zaehlt im Versuchszaehler (der Walk-Forward traegt sie dort ein),
* gerechnet wird nur auf den Entwicklungsdaten. Dieses Modul kennt keinen Weg zum unberuehrten Datensatz,
* das Ergebnis ist eine Version im Register mit Status Research. Alles Weitere (Pruefprogramm, Freigaben)
  laeuft ueber das Register und den Menschen.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import product
from typing import Any, Callable

from trady.core.costs import CostModel
from trady.core.db import Connection, audit, now_ms
from trady.core.models import from_ms, to_ms
from trady.core.strategies.base import Strategy, get_strategy
from trady.core.strategies.vol_filter import VolatilityFilter
from trady.intelligence.dataset import Dataset
from trady.research import registry
from trady.core.retired import retired_reason
from trady.research.engine import Fx
from trady.research.runs import RunContext
from trady.research.walkforward import TooLittleData, walk_forward

HARD_MAX_PER_MONTH = 20            # Bauplan K: hoechstens 20 Varianten pro Monat
EVENT = "research_variant"
ADDONS: dict[str, Callable[[Strategy], Strategy] | None] = {"": None, "volfilter": VolatilityFilter}
_BUDGET_LOCK = 724_000_900         # Sperre je Transaktion: zwei Prozesse koennen die Grenze nicht gemeinsam ueberziehen


class ExploreError(RuntimeError):
    pass


@dataclass(frozen=True)
class Candidate:
    strategy: str
    params: tuple[tuple[str, Any], ...]
    addon: str = ""

    def build(self, markets: list[str]) -> Strategy:
        base = get_strategy(self.strategy)(list(markets), **dict(self.params))
        wrap = ADDONS[self.addon]
        return wrap(base) if wrap else base

    def label(self) -> str:
        params = ", ".join(f"{k}={v}" for k, v in self.params) or "Standardwerte"
        return f"{self.strategy}{'+' + self.addon if self.addon else ''} ({params})"


@dataclass
class Outcome:
    candidate: Candidate
    status: str                     # gerechnet | uebersprungen | abgelehnt | fehler
    detail: str = ""
    variant_key: str = ""
    run_id: int | None = None
    version_id: int | None = None
    oos_return: float | None = None
    stressed_return: float | None = None
    sharpe: float | None = None
    trades: int | None = None
    promising: bool = False
    values: dict[str, Any] = field(default_factory=dict)

    def render(self) -> str:
        if self.status != "gerechnet":
            return f"{self.candidate.label()}: {self.status}{' (' + self.detail + ')' if self.detail else ''}"
        mark = "ANSEHEN" if self.promising else "unauffaellig"
        return (f"{self.candidate.label()}: ungesehen {self.oos_return:.1%}, doppelte Kosten {self.stressed_return:.1%}, "
                f"Sharpe {self.sharpe:.2f}, {self.trades} Trades -> Version {self.version_id} (Lauf {self.run_id}), {mark}")


def candidates(blocks: dict[str, dict[str, list[Any]]], addons: list[str] | None = None) -> list[Candidate]:
    """Alle Kombinationen aus der Konfiguration, in fester Reihenfolge und reihum ueber die Strategien.

    ``blocks``: je Strategie die Parameter mit ihren erlaubten Werten. Unbekannte Strategien, Messlatten, unbekannte
    Parameter und unbekannte Zusaetze sind ein Fehler: es gibt nur vorhandene Bausteine.
    """
    addons = [""] + [a for a in (addons or []) if a]
    for a in addons:
        if a not in ADDONS:
            raise ExploreError(f"Unbekannter Zusatz {a!r}. Vorhanden: {sorted(k for k in ADDONS if k)}")
    per_strategy: list[list[Candidate]] = []
    for name in sorted(blocks):
        try:
            cls = get_strategy(name)
        except KeyError as exc:
            raise ExploreError(str(exc)) from exc
        if cls.benchmark:
            raise ExploreError(f"{name} ist die Messlatte und kein Baustein")
        if retired_reason(name):
            raise ExploreError(f"{name} ist stillgelegt (Retired) und kein Baustein mehr: {retired_reason(name)}")
        if not cls.counterparty or cls.stop_loss is None and "stop" not in cls.default_params:
            raise ExploreError(f"{name} hat keinen vollstaendigen Steckbrief (Gegenseite und Stop)")
        options = blocks[name]
        unknown = sorted(set(options) - set(cls.default_params))
        if unknown:
            raise ExploreError(f"{name}: unbekannte Parameter {unknown}. Vorhanden: {sorted(cls.default_params)}")
        keys = sorted(options)
        for key in keys:
            if not isinstance(options[key], list) or not options[key]:
                raise ExploreError(f"{name}.{key}: eine nicht leere Liste von Werten ist noetig")
        combos = [tuple(zip(keys, combo)) for combo in product(*(options[k] for k in keys))]
        per_strategy.append([Candidate(name, combo, addon) for addon in addons for combo in combos])
    out: list[Candidate] = []
    for i in range(max((len(x) for x in per_strategy), default=0)):
        out.extend(row[i] for row in per_strategy if i < len(row))
    return out


def month_bounds(ts: int) -> tuple[int, int, str]:
    """(Beginn, Ende exklusiv, Name) des Kalendermonats in UTC."""
    dt = from_ms(ts)
    start = datetime(dt.year, dt.month, 1, tzinfo=timezone.utc)
    days = calendar.monthrange(dt.year, dt.month)[1]
    return to_ms(start), to_ms(start) + days * 86_400_000, f"{dt.year:04d}-{dt.month:02d}"


def used_this_month(conn: Connection, now: int | None = None) -> int:
    start, end, _ = month_bounds(now if now is not None else now_ms())
    row = conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = ? AND ts >= ? AND ts < ?", (EVENT, start, end))
    return int(row.fetchone()[0])


def _already_tried(conn: Connection, variant_key: str) -> bool:
    return conn.execute("SELECT 1 FROM experiments WHERE variant_key = ? LIMIT 1", (variant_key,)).fetchone() is not None


def _reserve(conn: Connection, candidate: Candidate, variant_key: str, limit: int, now: int) -> bool:
    """Zaehlt und bucht in einem Schritt. False: die Monatsgrenze ist erreicht, nichts gebucht."""
    conn.execute("SELECT pg_advisory_xact_lock(?)", (_BUDGET_LOCK,))
    if used_this_month(conn, now) >= limit:
        conn.commit()
        return False
    audit(conn, EVENT, {"month": month_bounds(now)[2], "strategy": candidate.strategy, "addon": candidate.addon,
                        "params": dict(candidate.params), "variant_key": variant_key}, actor="research", ts=now)
    return True


def explore(
    conn: Connection,
    dataset: Dataset,
    costs: CostModel,
    blocks: dict[str, dict[str, list[Any]]],
    *,
    train_bars: int,
    test_bars: int,
    addons: list[str] | None = None,
    area: str | None = None,
    max_new: int = 1,
    max_per_month: int = HARD_MAX_PER_MONTH,
    fx: Fx | None = None,
    initial_capital: float = 1000.0,
    min_trades: int = 30,
    ctx: RunContext | None = None,
    now: int | None = None,
) -> list[Outcome]:
    """Rechnet bis zu ``max_new`` neue Varianten per Walk-Forward auf den Entwicklungsdaten und meldet sie an.

    ``dataset`` muss der Entwicklungsabschnitt sein. ``area``: nur Strategien dieses Bereichs (swing, daytrading).
    """
    if dataset.segment != "dev":
        raise ExploreError("Die Research-Funktion rechnet nur auf den Entwicklungsdaten")
    limit = min(int(max_per_month), HARD_MAX_PER_MONTH)
    if limit < 0 or max_new < 0:
        raise ExploreError("Grenzen duerfen nicht negativ sein")
    markets = sorted(dataset.candles)
    outcomes: list[Outcome] = []
    done = 0
    for cand in candidates(blocks, addons):
        if done >= max_new:
            break
        if area is not None and get_strategy(cand.strategy).area != area:
            continue
        try:
            probe = cand.build(markets)
        except ValueError as exc:
            # ungueltige Kombination (z. B. fast >= slow): es wurde nichts getestet, also zaehlt sie nicht
            outcomes.append(Outcome(cand, "uebersprungen", f"ungueltige Kombination: {exc}"))
            continue
        key = probe.variant_key
        if _already_tried(conn, key):
            continue
        stamp = now if now is not None else now_ms()
        if not _reserve(conn, cand, key, limit, stamp):
            outcomes.append(Outcome(cand, "abgelehnt", f"Monatsgrenze von {limit} Varianten erreicht", variant_key=key))
            break
        done += 1
        try:
            wf = walk_forward(conn, get_strategy(cand.strategy), markets, dataset, costs, grid=[dict(cand.params)],
                              train_bars=train_bars, test_bars=test_bars, initial_capital=initial_capital, fx=fx,
                              min_trades=min_trades, wrap=ADDONS[cand.addon], ctx=ctx)
        except TooLittleData as exc:
            audit(conn, "research_variant_failed", {"variant_key": key, "error": str(exc)}, actor="research")
            outcomes.append(Outcome(cand, "fehler", str(exc), variant_key=key))
            continue
        if wf.run_id is None:
            raise ExploreError("Walk-Forward hat keinen Lauf gespeichert; ohne Lauf keine Version")
        version = registry.register_version(conn, wf.run_id)
        stressed = wf.stressed.total_return
        outcomes.append(Outcome(
            cand, "gerechnet", variant_key=key, run_id=wf.run_id, version_id=version.id,
            oos_return=wf.metrics.total_return, stressed_return=stressed, sharpe=wf.metrics.sharpe,
            trades=wf.metrics.n_trades,
            # nur ein Hinweis fuer den Menschen, keine Freigabe: positiv auch bei doppelten Kosten, ohne Alarm
            promising=wf.metrics.total_return > 0 and stressed > 0 and not wf.flags and wf.beats_mix,
            values={"flags": list(wf.flags), "folds": len(wf.folds), "data_level": wf.data_level}))
        audit(conn, "research_variant_done", {"variant_key": key, "run_id": wf.run_id, "version_id": version.id,
                                              "oos_return": wf.metrics.total_return, "stressed_return": stressed},
              actor="research")
    return outcomes
