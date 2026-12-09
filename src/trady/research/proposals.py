"""Lernkreislauf Stufe 2: der Bot darf vorschlagen, aber nur ueber den Test.

Ablauf eines Vorschlags::

    offen  ->  im_test  ->  bestanden  ->  uebernommen (nur durch einen Menschen)
       \\          \\
        +-----------+->  verworfen

- Parameter nachjustieren: Walk-Forward auf den Entwicklungsdaten. Die neue
  Version laeuft danach mehrere Wochen auf neuen, ungesehenen Kerzen gegen die
  alte. Nur wenn sie dort besser ist, hat sie bestanden.
- Der Research-Agent ist nach Bauplan V1.1 nicht Teil von V1 (Phase 7).

Echtes Geld, Risikogrenzen und das Scharfschalten von Agenten bleiben Stufe 3.
"""

from __future__ import annotations

from trady.core.money import jsonable

import json
from trady.core.db import Connection
from typing import Any, Callable

from trady.core.costs import CostModel
from trady.research.engine import run_backtest
from trady.research.walkforward import MIX, walk_forward
from trady.intelligence.dataset import Dataset
from trady.intelligence.holdout import log_access
from trady.intelligence.store import CandleStore
from trady.core.db import DEFAULT_ACCOUNT_ID, audit
from trady.core.models import timeframe_ms
from trady.trading.risk.limits import RiskLimitError, require_human
from trady.core.strategies.base import Strategy, all_strategies, get_strategy
from trady.core.strategies.buy_and_hold import BuyAndHold
from trady.core.strategies.regime_gate import RegimeGate
from trady.core.strategies.vol_filter import VolatilityFilter
from trady.trading.setup import active_params

DAY = 86_400_000
FILTERS = ("volfilter", "phasenfilter")
TIMEFRAMES = ("15m", "1h", "4h", "1d")
OPEN, TESTING, PASSED, REJECTED, ADOPTED = "offen", "im_test", "bestanden", "verworfen", "uebernommen"


# -- Bausteine -----------------------------------------------------------------

def validate_spec(spec: dict[str, Any], *, bounded: bool = True) -> dict[str, Any]:
    """Prueft eine Idee gegen die erlaubten Bausteine. Alles andere wird abgelehnt.

    ``bounded``: Werte muessen in der Naehe der Standardwerte liegen (fuer Ideen des Research-Agenten).
    Werte aus der Konfiguration des Admins sind davon ausgenommen.
    """
    base = spec.get("base")
    names = {c.name for c in all_strategies().values()} - {"buy_and_hold"}
    if base not in names:
        raise ValueError(f"Unbekannte Strategie {base!r}")
    cls = get_strategy(base)
    params = {}
    for key, value in (spec.get("params") or {}).items():
        default = cls.default_params.get(key)
        if isinstance(default, bool) or not isinstance(default, (int, float)):
            raise ValueError(f"{base}: Parameter {key!r} ist nicht einstellbar")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{base}: {key} muss eine Zahl sein")
        if bounded and default and not (default / 4 <= value <= default * 4):
            raise ValueError(f"{base}: {key}={value} liegt ausserhalb des erlaubten Bereichs um {default}")
        params[key] = int(round(value)) if isinstance(default, int) else float(value)
    filters = sorted(set(spec.get("filters") or []))
    if set(filters) - set(FILTERS):
        raise ValueError(f"Unbekannter Filter in {filters}")
    timeframe = spec.get("timeframe", "1d")
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"Unbekannter Zeitrahmen {timeframe!r}")
    cls([], **params)       # wirft, falls die Kombination unzulaessig ist
    return {"base": base, "params": params, "filters": filters, "timeframe": timeframe, "idea": str(spec.get("idea", ""))[:300]}


def wrapper(spec: dict[str, Any]) -> Callable[[Strategy], Strategy]:
    def wrap(strategy: Strategy) -> Strategy:
        if "volfilter" in spec.get("filters", []):
            strategy = VolatilityFilter(strategy)
        if "phasenfilter" in spec.get("filters", []):
            strategy = RegimeGate(strategy, timeframe=spec.get("timeframe", "1d"))
        return strategy
    return wrap


def build_variant(spec: dict[str, Any], markets: list[str]) -> Strategy:
    return wrapper(spec)(get_strategy(spec["base"])(markets, **spec.get("params", {})))


# -- Vorschlaege ---------------------------------------------------------------

def create_proposal(conn: Connection, kind: str, spec: dict[str, Any], *, status: str, now: int, result: dict | None = None,
                    account_id: int = DEFAULT_ACCOUNT_ID) -> int:
    cur = conn.execute("INSERT INTO proposals (account_id, ts, kind, strategy, payload_json, status, result_json) VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
                       (account_id, now, kind, spec["base"], json.dumps(spec, sort_keys=True), status, json.dumps(result or {}, default=jsonable)))
    new_id = int(cur.fetchone()[0])
    conn.commit()
    audit(conn, "proposal_created", {"id": new_id, "kind": kind, "strategy": spec["base"], "status": status},
          actor="learning", account_id=account_id)
    return new_id


def _update(conn: Connection, proposal_id: int, status: str, result: dict[str, Any]) -> None:
    row = conn.execute("SELECT result_json FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
    merged = {**json.loads(row["result_json"]), **result}
    conn.execute("UPDATE proposals SET status = ?, result_json = ? WHERE id = ?", (status, json.dumps(merged, default=jsonable), proposal_id))
    conn.commit()
    audit(conn, "proposal_status", {"id": proposal_id, "status": status}, actor="learning")


def decide(conn: Connection, proposal_id: int, *, accept: bool, actor: str, now: int) -> str:
    """Uebernehmen oder verwerfen. Nur Menschen, und uebernommen wird nur, was den Test bestanden hat."""
    require_human(actor, "Vorschlaege freigeben")
    row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
    if row is None:
        raise ValueError(f"Vorschlag {proposal_id} gibt es nicht")
    if accept and row["status"] != PASSED:
        raise ValueError(f"Vorschlag {proposal_id} hat den Test nicht bestanden (Status: {row['status']})")
    if row["status"] in (ADOPTED, REJECTED):
        raise ValueError(f"Vorschlag {proposal_id} ist schon entschieden ({row['status']})")
    status = ADOPTED if accept else REJECTED
    conn.execute("UPDATE proposals SET status = ?, decided_by = ?, decided_ts = ? WHERE id = ?", (status, actor, now, proposal_id))
    conn.commit()
    audit(conn, "proposal_decided", {"id": proposal_id, "status": status}, actor=actor)
    return status


# -- Pruefkette ----------------------------------------------------------------

def _summary(wf) -> dict[str, Any]:
    return {"walkforward": {"rendite": wf.metrics.total_return, "sharpe": wf.metrics.sharpe, "drawdown": wf.metrics.max_drawdown,
                            "trades": wf.metrics.n_trades, "mischung": wf.benchmarks[MIX].total_return, "huerde": wf.sharpe_hurdle,
                            "alarme": wf.flags}}


def _wf_passes(wf) -> str | None:
    if not wf.beats_buy_and_hold:
        return "schlaegt Kaufen und Halten im Walk-Forward nicht"
    if wf.flags:
        return "Alarm im Walk-Forward: " + "; ".join(wf.flags)
    return None


def reoptimize(conn: Connection, strategy: str, markets: list[str], dataset: Dataset, costs: CostModel,
               grid: list[dict[str, Any]], *, train_bars: int, test_bars: int, now: int, min_trades: int = 30,
               suspicion: dict | None = None, ctx=None) -> int | None:
    """Monatliche Neu-Optimierung. Liefert die Nummer des Vorschlags oder None, wenn sich nichts aendert."""
    cls = get_strategy(strategy)
    wf = walk_forward(conn, cls, markets, dataset, costs, grid=grid, train_bars=train_bars, test_bars=test_bars,
                      min_trades=min_trades, suspicion=suspicion, ctx=ctx)
    new = {**cls.default_params, **wf.folds[-1].params}        # Auswahl im juengsten Trainingsfenster
    current = {**cls.default_params, **active_params(conn, strategy)}
    if new == current:
        return None
    pending = conn.execute("SELECT id FROM proposals WHERE strategy = ? AND kind = 'parameter' AND status IN (?, ?, ?)",
                           (strategy, OPEN, TESTING, PASSED)).fetchone()
    if pending:
        return None             # erst den laufenden Vorschlag zu Ende pruefen
    spec = validate_spec({"base": strategy, "params": {k: v for k, v in new.items() if v != cls.default_params.get(k)},
                          "timeframe": dataset.timeframe}, bounded=False)
    spec["vorher"] = {k: v for k, v in current.items() if v != new.get(k)}
    if conn.execute("SELECT 1 FROM proposals WHERE kind = 'parameter' AND status = ? AND payload_json = ?",
                    (REJECTED, json.dumps(spec, sort_keys=True))).fetchone():
        return None             # genau das wurde schon verworfen
    reason = _wf_passes(wf)
    return create_proposal(conn, "parameter", spec, status=REJECTED if reason else TESTING, now=now,
                           result={**_summary(wf), **({"grund": reason} if reason else {})})


def _forward(strategy: Strategy, store: CandleStore, exchange: str, timeframe: str, start: int, now: int, costs: CostModel):
    step = timeframe_ms(timeframe)
    lo = start - (strategy.warmup + 50) * step
    # Der Vorwaertstest rechnet auf Kerzen, die erst NACH dem Vorschlag entstanden sind (wie ein Schatten-Paper-Lauf).
    # Die liegen zwangslaeufig im gesperrten Bereich, darum der Zugriff wie der Handelsprozess. Der Zugriff wird
    # protokolliert. Ab Phase 2 ersetzt die Challenger-Phase des Registers diesen Test (docs/OFFENE-PUNKTE.md).
    log_access(store.conn, "forward_test", True, f"{strategy.variant_key} {exchange} {timeframe} {lo} bis {now}")
    live = CandleStore(store.conn, full_access="trading")
    candles = {m: live.load(exchange, m, timeframe, lo, now) for m in strategy.markets}
    if not all(candles.values()):
        return None
    res = run_backtest(strategy, Dataset(exchange, timeframe, candles, "paper"), costs, eval_start=start)
    peak, drawdown = res.initial_capital, 0.0            # Rendite und Drawdown sind Kennzahlen, kein Geld
    for _, eq in res.equity:
        peak = max(peak, eq)
        drawdown = max(drawdown, 1 - float(eq / peak))
    return {"rendite": float(res.final_equity / res.initial_capital) - 1, "drawdown": drawdown, "trades": len(res.trades)}


def forward_test(conn: Connection, proposal_id: int, store: CandleStore, exchange: str, markets: list[str], costs: CostModel,
                 now: int, *, min_days: int = 28, max_days: int = 84, margin: float = 0.005) -> str:
    """Vergleicht neu gegen alt auf den Kerzen seit dem Vorschlag. Diese Kerzen hat bei der Auswahl niemand gesehen.

    Bestanden: mindestens ``min_days`` gelaufen, Rendite um ``margin`` besser, Drawdown hoechstens 2 Punkte schlechter.
    Nach ``max_days`` ohne Vorsprung wird verworfen.
    """
    row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
    if row is None or row["status"] != TESTING:
        return row["status"] if row else REJECTED
    days = (now - row["ts"]) / DAY
    if days < min_days:
        return TESTING
    spec = json.loads(row["payload_json"])
    timeframe = spec.get("timeframe", "1d")
    new = _forward(build_variant(spec, markets), store, exchange, timeframe, row["ts"], now, costs)
    if row["kind"] == "parameter":
        old_params = {**active_params(conn, spec["base"])}
        old_strategy: Strategy = get_strategy(spec["base"])(markets, **old_params)
        label = "alt"
    else:
        old_strategy, label = BuyAndHold(markets), "kaufen_und_halten"
    old = _forward(old_strategy, store, exchange, timeframe, row["ts"], now, costs)
    if new is None or old is None:
        return TESTING          # Kerzen fehlen noch
    result = {"vorwaertstest": {"tage": round(days, 1), "neu": new, label: old}}
    better = new["rendite"] > old["rendite"] + margin and new["drawdown"] <= old["drawdown"] + 0.02
    if better:
        _update(conn, proposal_id, PASSED, result)
        return PASSED
    if days >= max_days:
        _update(conn, proposal_id, REJECTED, {**result, "grund": "im Vorwaertstest nicht besser"})
        return REJECTED
    _update(conn, proposal_id, TESTING, result)
    return TESTING


# -- Zeitplan ------------------------------------------------------------------

class Stage2Jobs:
    """Aufgaben des Research-Prozesses: laufende Vorwaertstests pruefen, monatlich neu optimieren. Laeuft nie im Handelsprozess."""

    def __init__(self, conn: Connection, store: CandleStore, exchange: str, markets: list[str], costs: CostModel, *,
                 dataset_for: Callable[[str], Dataset | None], timeframes: dict[str, str], grids: dict[str, list[dict[str, Any]]],
                 clock: Callable[[], float], every_days: int = 30, check_days: int = 7,
                 min_trades: dict[str, int] | None = None, suspicion: dict | None = None, ctx=None) -> None:
        self.conn, self.store, self.exchange, self.markets, self.costs = conn, store, exchange, markets, costs
        self.dataset_for, self.timeframes, self.grids = dataset_for, timeframes, grids
        self._clock, self.every, self.check = clock, every_days * DAY, check_days * DAY
        self.min_trades, self.suspicion, self.ctx = min_trades or {}, suspicion, ctx

    def _due(self, key: str, every: int, now: int) -> bool:
        from trady.core.db import kv_get, kv_set

        last = kv_get(self.conn, key)
        if last is None:
            kv_set(self.conn, key, str(now))
            return False
        if now - int(last) < every:
            return False
        kv_set(self.conn, key, str(now))
        return True

    def _safe(self, what: str, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except Exception as exc:        # ein Fehler hier darf weder den Handel noch die anderen Aufgaben stoeren
            audit(self.conn, "stage2_error", {"what": what, "error": str(exc)}, actor="learning")
            return None

    def check_tests(self, now: int) -> None:
        for row in self.conn.execute("SELECT id FROM proposals WHERE status = ?", (TESTING,)).fetchall():
            self._safe(f"vorwaertstest {row['id']}", lambda i=row["id"]: forward_test(self.conn, i, self.store, self.exchange,
                                                                                    self.markets, self.costs, now))

    def monthly(self, now: int) -> None:
        for strategy, grid in self.grids.items():
            timeframe = self.timeframes.get(strategy, "1d")
            per_day = DAY // timeframe_ms(timeframe)

            def job(strategy=strategy, grid=grid, timeframe=timeframe, per_day=per_day):
                dataset = self.dataset_for(timeframe)
                if dataset is None:
                    raise RuntimeError(f"keine Entwicklungsdaten fuer {timeframe}")
                area = get_strategy(strategy).area
                return reoptimize(self.conn, strategy, self.markets, dataset, self.costs, grid, train_bars=730 * per_day,
                                  test_bars=180 * per_day, now=now, min_trades=self.min_trades.get(area, 30), suspicion=self.suspicion,
                                  ctx=self.ctx)
            self._safe(f"neu-optimierung {strategy}", job)

    def tick(self) -> None:
        now = int(self._clock() * 1000)
        if self._due("learning:stage2:check", self.check, now):
            self.check_tests(now)
        if self._due("learning:stage2:monthly", self.every, now):
            self.monthly(now)
