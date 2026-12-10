"""Reproduzierbare Backtest-Laeufe (Bauplan V1.1 final, G).

Jeder Lauf speichert, womit er gerechnet hat: Commit (mit Kennzeichen fuer ungespeicherte
Aenderungen), Strategie-Version und Parameter, die Daten als abgelegte Datensaetze mit Pruefsumme,
Risikokonfiguration und Kostenmodell mit Pruefsumme, Python-Version, Pruefsumme des Lockfiles,
Docker-Image, Seeds, Zeitraum, Markt, Datenebene und die Pruefsumme des Ergebnisses.
``rerun`` wiederholt einen Lauf aus genau diesen Angaben und vergleicht.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import platform
import subprocess
import sys
from dataclasses import dataclass, field, fields, is_dataclass
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from trady.core.config import Config
from trady.core.costs import ConstantFx, CostModel, FxSeries
from trady.core.db import Connection, audit, now_ms
from trady.core.strategies.base import NotRepeatable, Strategy, build_from_recipe
from trady.intelligence.dataset import Dataset
from trady.intelligence.frozen import freeze, source_level, thaw
from trady.intelligence.spread import MIN_MEASURED_DAYS, measured_days
from trady.intelligence.holdout import HoldoutError, HoldoutGrant, HoldoutGuard, log_access
from trady.research.engine import ENGINE_VERSION, BacktestResult, run_backtest

ROOT = Path(__file__).resolve().parents[3]
LOCKFILE = "requirements-runtime.lock"
UNKNOWN = "unbekannt"


@dataclass(frozen=True)
class RunContext:
    """Was ein Lauf ueber seine Umgebung wissen muss, um die Datenebene und die Risikokonfiguration festzuhalten."""

    venue_exchange: str                 # die Boerse, auf der gehandelt wird
    venue_quotes: dict[str, str]        # je Bereich die Quote-Waehrung des Handelsmarktes, z. B. {"swing": "EUR"}
    risk_config: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_config(cls, cfg: Config) -> "RunContext":
        return cls(cfg.require("general.exchange"), dict(cfg.require("venue.quotes")), dict(cfg.require("risk_limits")))

    def level(self, exchange: str, markets: list[str], area: str) -> str:
        """Datenebene eines Ergebnisses. Handelsplatz nur, wenn genau der Markt gerechnet wurde, auf dem die
        Strategie spaeter handelt: richtige Boerse UND richtige Quote-Waehrung."""
        level = source_level(exchange, self.venue_exchange)
        if level != "venue":
            return level
        quote = self.venue_quotes.get(area)
        return "venue" if quote and all(m.split("/")[1] == quote for m in markets) else "research"


def canonical_json(value: Any) -> str:
    return json.dumps(_plain(value), sort_keys=True, separators=(",", ":"))


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if value is None or isinstance(value, (str, int, bool, float)):      # float: json schreibt die kuerzeste eindeutige Form
        return value
    raise TypeError(f"Nicht eindeutig darstellbar: {type(value).__name__}")


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def result_checksum(result: BacktestResult) -> str:
    """Pruefsumme ueber alles, was ein Lauf erzeugt: Kapitalkurve, Ausfuehrungen, Trades, Signale, Zaehler."""
    return digest({
        "equity": result.equity, "equity_quote": result.equity_quote, "invested": result.invested,
        "fills": result.fills, "trades": result.trades, "signals": result.signals, "fees": result.fees,
        "counts": [result.missed_limits, result.limit_fallbacks, result.cancelled, result.stops, result.rejected],
        "open": result.open_positions, "start": result.start, "end": result.end,
    })


def _git() -> tuple[str, bool]:
    """(Commit, ungespeicherte Aenderungen?). Ohne Git zaehlt nur ein beim Bau mitgegebener Commit."""
    if (ROOT / ".git").exists():
        try:
            commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
            status = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            return UNKNOWN, True
        return commit, bool(status.strip())
    commit = os.environ.get("TRADY_COMMIT", "")
    if not commit:
        return UNKNOWN, True
    return commit, commit.endswith("-dirty")


def environment() -> dict[str, Any]:
    commit, dirty = _git()
    lock = ROOT / LOCKFILE
    return {
        "git_commit": commit,
        "git_dirty": dirty,
        "python_version": platform.python_version(),
        "lockfile_checksum": hashlib.sha256(lock.read_bytes()).hexdigest() if lock.exists() else UNKNOWN,
        "docker_image": os.environ.get("TRADY_IMAGE", "") or "kein Image (direkt gestartet)",
    }


def strategy_version(strategy: Strategy) -> str:
    """Pruefsumme ueber den Code der Strategie (samt Huelle und Indikatoren) und ihre Parameter."""
    modules, obj = set(), strategy
    while obj is not None:
        modules.add(sys.modules[type(obj).__module__])
        obj = getattr(obj, "inner", None)
    modules.add(sys.modules["trady.core.strategies.base"])
    modules.add(sys.modules.get("trady.core.strategies.indicators") or __import__("trady.core.strategies.indicators", fromlist=["x"]))
    code = "".join(inspect.getsource(m) for m in sorted(modules, key=lambda m: m.__name__))
    return hashlib.sha256((code + strategy.variant_key).encode()).hexdigest()


def _fx_spec(conn: Connection, fx: Any, dataset: Dataset, level: str) -> dict[str, Any] | None:
    if fx is None:
        return {"type": "const", "rate": "1"}
    if isinstance(fx, ConstantFx):
        return {"type": "const", "rate": format(fx.rate, "f")}
    if isinstance(fx, FxSeries):
        frozen = freeze(conn, fx.exchange or dataset.exchange, fx.market or "FX", fx.timeframe, fx.candles, level=level)
        return {"type": "series", "dataset_id": frozen.id, "checksum": frozen.checksum, "fee": format(fx.fee, "f")}
    return None


def record_run(conn: Connection, *, kind: str, strategy: Strategy, dataset: Dataset, costs: CostModel, fx: Any,
               result: BacktestResult, metrics: dict[str, Any], spec: dict[str, Any], seeds: dict[str, Any],
               ctx: RunContext | None, rerun_of: int | None = None, matches: bool | None = None) -> int:
    """Schreibt einen Lauf fest. Liefert seine Kennung."""
    env = environment()
    src_level = source_level(dataset.exchange, ctx.venue_exchange) if ctx else source_level(dataset.exchange, "")
    level = ctx.level(dataset.exchange, list(strategy.markets), strategy.area) if ctx else src_level
    frozen = {m: freeze(conn, dataset.exchange, m, dataset.timeframe, cs, level=src_level, n_no_trade=dataset.filled.get(m, 0))
              for m, cs in sorted(dataset.candles.items()) if cs}
    fx_spec = _fx_spec(conn, fx, dataset, src_level)
    try:
        recipe: dict[str, Any] | None = strategy.recipe()
    except NotRepeatable:
        recipe = None
    cost_json = {f.name: format(getattr(costs, f.name), "f") for f in fields(costs)}
    risk_json = dict(ctx.risk_config) if ctx else {}
    full_spec = {
        "kind": kind, "recipe": recipe, "exchange": dataset.exchange, "timeframe": dataset.timeframe,
        "segment": dataset.segment, "datasets": {m: f.id for m, f in frozen.items()}, "fx": fx_spec, "costs": cost_json,
        "engine_version": result.engine_version, "sizing": result.sizing_spec,
        **spec,
    }
    repeatable = recipe is not None and fx_spec is not None

    reasons = []
    if rerun_of is not None:
        reasons.append("Wiederholungslauf")
    if env["git_dirty"]:
        reasons.append("ungespeicherte Aenderungen im Code" if env["git_commit"] != UNKNOWN else "Commit unbekannt")
    if env["lockfile_checksum"] == UNKNOWN:
        reasons.append("Lockfile nicht gefunden")
    if level == "synthetic":
        reasons.append("Testdaten")
    if ctx is None:
        reasons.append("ohne Laufkontext (Datenebene und Risikokonfiguration nicht belegt)")
    if level == "venue":
        unmeasured = [m for m in sorted(frozen) if measured_days(conn, dataset.exchange, m) < MIN_MEASURED_DAYS]
        if unmeasured:
            # Handelsplatz-Validierung (Bauplan E, J) braucht gemessenen Spread und gemessene Tiefe des Marktes
            reasons.append(f"Spread und Tiefe nicht gemessen ({', '.join(unmeasured)}: weniger als {MIN_MEASURED_DAYS} Tage)")
    if not repeatable:
        reasons.append("nicht wiederholbar (Strategie oder Wechselkurs nicht rekonstruierbar)")

    data_checksum = digest({"markets": {m: f.checksum for m, f in frozen.items()}, "fx": fx_spec})
    row = conn.execute(
        "INSERT INTO backtest_runs (ts, kind, rerun_of, matches, strategy, variant_key, strategy_version, params_json, spec_json,"
        " git_commit, git_dirty, python_version, lockfile_checksum, docker_image, dataset_ids_json, data_checksum,"
        " risk_config_json, risk_config_checksum, cost_model_json, cost_model_checksum, seeds_json, ts_from, ts_to, exchange,"
        " markets_json, timeframe, data_level, segment, result_checksum, metrics_json, eligible, ineligible_reason)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (now_ms(), kind, rerun_of, matches, strategy.name, strategy.variant_key, strategy_version(strategy),
         canonical_json(strategy.params), canonical_json(full_spec), env["git_commit"], env["git_dirty"], env["python_version"],
         env["lockfile_checksum"], env["docker_image"], canonical_json(sorted(f.id for f in frozen.values())), data_checksum,
         canonical_json(risk_json), digest(risk_json), canonical_json(cost_json), digest(cost_json), canonical_json(seeds),
         result.start, result.end, dataset.exchange, canonical_json(list(strategy.markets)), dataset.timeframe, level,
         dataset.segment, result_checksum(result), canonical_json(metrics), not reasons, "; ".join(reasons)),
    ).fetchone()
    conn.commit()
    return int(row[0])


# --- Wiederholen ---------------------------------------------------------------

@dataclass
class RerunReport:
    run_id: int
    new_run_id: int
    matches: bool
    original_checksum: str
    new_checksum: str
    environment_changes: list[str]
    original_metrics: dict[str, Any]
    new_metrics: dict[str, Any]

    def render(self) -> str:
        lines = [f"Lauf {self.run_id} wiederholt (neuer Eintrag {self.new_run_id}).",
                 f"Ergebnis-Pruefsumme damals: {self.original_checksum}",
                 f"Ergebnis-Pruefsumme jetzt:  {self.new_checksum}",
                 "ERGEBNIS IDENTISCH." if self.matches else "ACHTUNG: ERGEBNIS WEICHT AB."]
        for key in ("total_return", "max_drawdown", "sharpe", "n_trades"):
            if key in self.original_metrics or key in self.new_metrics:
                lines.append(f"  {key}: damals {self.original_metrics.get(key)}, jetzt {self.new_metrics.get(key)}")
        if self.environment_changes:
            lines.append("Die Umgebung ist nicht mehr dieselbe:")
            lines += [f"  {c}" for c in self.environment_changes]
        else:
            lines.append("Umgebung unveraendert (Commit, Python, Lockfile, Image).")
        return "\n".join(lines)


def _load_fx(conn: Connection, spec: dict[str, Any], timeframe: str, grant: HoldoutGrant | None):
    if spec["type"] == "const":
        return ConstantFx(spec["rate"])
    meta, candles = thaw(conn, spec["dataset_id"], grant=grant)
    # Laeufe von vor der Tauschgebuehr haben keinen Eintrag: sie liefen ohne Gebuehr und werden so wiederholt
    fee = spec["fee"] if "fee" in spec else "0"
    return FxSeries(candles, meta.timeframe, exchange=meta.exchange, market=meta.market, fee=fee)


def rerun(conn: Connection, run_id: int, *, guard: HoldoutGuard | None = None, ctx: RunContext | None = None) -> RerunReport:
    """Wiederholt einen Lauf aus den gespeicherten Angaben und vergleicht die Pruefsumme des Ergebnisses."""
    from trady.research.metrics import compute_metrics

    row = conn.execute(
        "SELECT kind, spec_json, result_checksum, metrics_json, git_commit, git_dirty, python_version, lockfile_checksum,"
        " docker_image, segment, strategy_version, seeds_json FROM backtest_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise KeyError(f"Lauf {run_id} gibt es nicht")
    kind, spec = row[0], json.loads(row[1])
    version = spec.get("engine_version", 1)          # Laeufe von vor der Versionsnummer rechnete Version 1
    if version != ENGINE_VERSION:
        raise ValueError(f"Lauf {run_id} rechnete mit Engine-Version {version}, dieser Code rechnet Version "
                         f"{ENGINE_VERSION}. Der Lauf bleibt gespeichert; wiederholen laesst er sich nur mit dem "
                         f"damaligen Code (Commit {row[4]}).")
    if spec["recipe"] is None or spec["fx"] is None:
        raise ValueError(f"Lauf {run_id} ist nicht wiederholbar (Strategie oder Wechselkurs nicht rekonstruierbar)")
    grant = None
    if row[9] == "holdout":
        if guard is None:
            raise ValueError("Ein Lauf auf dem unberuehrten Datensatz laesst sich nur mit HoldoutGuard wiederholen (Zugriff wird protokolliert)")
        # Eine Wiederholung auf dem unberuehrten Datensatz darf nur bestaetigen, nie ein neues Ergebnis zeigen:
        # geaenderter Strategie-Code waere eine zweite Pruefung einer nachgebesserten Strategie.
        if strategy_version(build_from_recipe(spec["recipe"])) != row[10]:
            log_access(conn, "rerun", False, f"Wiederholung von Lauf {run_id}: Strategie-Code geaendert")
            raise HoldoutError(f"Lauf {run_id} lief auf dem unberuehrten Datensatz, und der Strategie-Code ist seither "
                               "geaendert. Keine Wiederholung: das waere eine zweite Pruefung.")
        grant = guard.grant("rerun", f"Wiederholung von Lauf {run_id}", run_id=run_id)

    candles, filled = {}, {}
    for market, dataset_id in spec["datasets"].items():
        meta, candles[market] = thaw(conn, dataset_id, grant=grant)
        filled[market] = meta.n_no_trade
    dataset = Dataset(spec["exchange"], spec["timeframe"], candles, spec["segment"], filled=filled)
    fx = _load_fx(conn, spec["fx"], spec["timeframe"], grant)
    costs = CostModel(**spec["costs"])

    if kind == "walkforward":
        from trady.core.strategies.base import get_strategy
        from trady.core.strategies.vol_filter import VolatilityFilter
        from trady.research.walkforward import walk_forward

        recipe, wf = spec["recipe"], spec["walkforward"]
        wrap = None
        if "wrap" in recipe:
            wrap_params, recipe = recipe["params"], recipe["inner"]
            wrap = lambda s: VolatilityFilter(s, **wrap_params)   # noqa: E731
        outcome = walk_forward(None, get_strategy(recipe["name"]), recipe["markets"], dataset, costs, grid=wf["grid"],
                               train_bars=wf["train_bars"], test_bars=wf["test_bars"],
                               initial_capital=wf["initial_capital"], fx=fx, wrap=wrap,
                               # Laeufe von vor dem Stop im Steckbrief liefen ohne Stop und werden so wiederholt
                               protective_stop=wf.get("protective_stop"), gap_bars=wf.get("gap_bars", 0))
        result, strategy = outcome.result, wrap(get_strategy(recipe["name"])(recipe["markets"], **wf["grid"][0])) if wrap \
            else get_strategy(recipe["name"])(recipe["markets"], **wf["grid"][0])
        extra = {"walkforward": wf}
    else:
        strategy = build_from_recipe(spec["recipe"])
        result = run_backtest(build_from_recipe(spec["recipe"]), dataset, costs, fx=fx, **spec["engine"])
        extra = {"engine": spec["engine"]}

    new_checksum = result_checksum(result)
    matches = new_checksum == row[2]
    if grant is not None and not matches:
        # Abweichendes Ergebnis auf dem unberuehrten Datensatz: nichts ausgeben, nichts speichern ausser dem Vermerk
        audit(conn, "backtest_rerun", {"run": run_id, "new_run": None, "matches": False,
                                       "changes": ["Ergebnis weicht ab, Kennzahlen zurueckgehalten"]})
        raise HoldoutError(f"Wiederholung von Lauf {run_id} liefert ein anderes Ergebnis als die Abschlusspruefung. "
                           "Die neuen Kennzahlen werden nicht ausgegeben: das waere eine zweite Pruefung.")
    metrics = compute_metrics(result).to_dict()
    new_id = record_run(conn, kind=kind, strategy=strategy, dataset=dataset, costs=costs, fx=fx, result=result,
                        metrics=metrics, spec=extra, seeds=json.loads(row[11]), ctx=ctx, rerun_of=run_id, matches=matches)
    env, changes = environment(), []
    for key, old in (("git_commit", row[4]), ("git_dirty", row[5]), ("python_version", row[6]),
                     ("lockfile_checksum", row[7]), ("docker_image", row[8])):
        if env[key] != old:
            changes.append(f"{key}: damals {old}, jetzt {env[key]}")
    if strategy_version(strategy) != row[10]:
        changes.append("Strategie-Code: seit dem Lauf geaendert")
    audit(conn, "backtest_rerun", {"run": run_id, "new_run": new_id, "matches": matches, "changes": changes})
    return RerunReport(run_id, new_id, matches, row[2], new_checksum, changes, json.loads(row[3]), metrics)
