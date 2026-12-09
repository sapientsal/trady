"""Taeglicher Abgleich Paper gegen Backtest (Bauplan 6).

Fuer jede laufende Strategie wird der Backtest ueber genau den Zeitraum des
Paper-Betriebs gerechnet, auf den gespeicherten Kerzen und mit denselben Kosten.
Weicht das Paper-Ergebnis stark ab, wird die Strategie markiert und gemeldet.
"""

from __future__ import annotations

from trady.core.db import Connection, kv_set
from dataclasses import dataclass
from typing import Callable

from trady.core.costs import CostModel
from trady.research.engine import run_backtest
from trady.intelligence.dataset import Dataset
from trady.intelligence.dataset import allowed_gap_bars
from trady.intelligence.quality import fill_small_gaps
from trady.intelligence.store import CandleStore
from trady.core.db import audit
from trady.trading.performance import twr
from trady.core.models import timeframe_ms
from trady.core.strategies.base import Strategy
from trady.trading.engine import TradingEngine


@dataclass
class Deviation:
    strategy: str
    paper_return: float
    backtest_return: float
    risk_interventions: int
    flagged: bool

    @property
    def gap(self) -> float:
        return self.paper_return - self.backtest_return


def deviation_key(mode: str, strategy: str) -> str:
    return f"research:deviation:{mode}:{strategy}"


def compare_paper_to_backtest(
    engine: TradingEngine,
    store: CandleStore,
    exchange: str,
    factories: dict[str, Callable[[], Strategy]],
    costs: CostModel,
    *,
    tolerance: float = 0.02,
    notify: Callable[[str, str], object] | None = None,
    max_no_trade_hours: float = 8.0,
) -> list[Deviation]:
    """``tolerance``: erlaubte Abweichung der Rendite in Prozentpunkten (0.02 = 2 Punkte)."""
    conn: Connection = engine.conn
    out = []
    for name, slot in engine.slots.items():
        rows = conn.execute(
            "SELECT ts, equity FROM equity_snapshots WHERE account_id = ? AND strategy = ? AND mode = ? ORDER BY ts",
            (engine.account_id, name, engine.mode)).fetchall()
        if len(rows) < 2 or name not in factories:
            continue
        step = timeframe_ms(slot.timeframe)
        first_close, last_close = rows[0]["ts"], rows[-1]["ts"]
        allocated = engine._sleeve(name)["allocated"]
        paper = twr(conn, engine.account_id, engine.mode, name)     # bereinigt um Kapitalverschiebungen

        fresh = factories[name]()
        eval_start = first_close - step
        lo = eval_start - (fresh.warmup + 50) * step
        # Pausen ohne Handel flach auffuellen, genau wie der Handelsprozess und jeder andere Backtest
        gap = allowed_gap_bars(slot.timeframe, max_no_trade_hours)
        candles = {m: fill_small_gaps(store.load(exchange, m, slot.timeframe, lo, last_close), slot.timeframe, gap)[0]
                   for m in fresh.markets}
        if not all(candles.values()):
            continue
        result = run_backtest(fresh, Dataset(exchange, slot.timeframe, candles, "paper"), costs,
                              initial_capital=allocated, eval_start=eval_start,
                              protective_stop=engine.stop_pct.get(slot.pot))
        backtest = float(result.final_equity / allocated) - 1       # Renditen sind Kennzahlen
        interventions = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE event IN ('risk_rejected', 'risk_reduced') AND ts >= ?"
            " AND payload_json LIKE ?", (eval_start, f'%"strategy": "{name}"%')).fetchone()[0]
        flagged = abs(paper - backtest) > tolerance
        dev = Deviation(name, paper, backtest, interventions, flagged)
        out.append(dev)
        # Das Ergebnis steht in einem eigenen Eintrag des Research-Prozesses. Tabellen des Handels
        # (Strategien, Orders, Positionen, Grenzen) fasst der Abgleich nicht an.
        kv_set(conn, deviation_key(engine.mode, name), "flagged" if flagged else "ok", account_id=engine.account_id)
        if flagged:
            audit(conn, "paper_backtest_deviation", {"strategy": name, "paper": paper, "backtest": backtest,
                                                     "risk_interventions": interventions})
            if notify:
                notify("fehler", f"{name}: Paper {paper:+.1%} weicht vom Backtest {backtest:+.1%} ab "
                                 f"({interventions} Eingriffe des Risk Managers). Bitte pruefen.")
    return out
