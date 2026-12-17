"""Taeglicher Abgleich Paper gegen Backtest (Bauplan 6).

Fuer jede laufende Strategie wird der Backtest ueber genau den Zeitraum des
Paper-Betriebs gerechnet, auf den gespeicherten Kerzen, mit denselben Kosten und
demselben Stop. Verglichen wird das durchschnittliche Ergebnis je abgeschlossenem
Trade (in Prozent des Einsatzes). Beide rechnen die Groesse mit derselben Funktion
und denselben Grenzen (Engine-Version 2); im Betrieb teilen sich aber mehrere
Strategien Kapital und Grenzen, darum wird das Ergebnis je Trade verglichen. Ablehnungen durch Portfolio und Risk Manager zaehlen als
Eingriffe. Weicht das Paper-Ergebnis stark ab, wird die Strategie markiert und gemeldet.
"""

from __future__ import annotations

from trady.core.db import Connection, kv_set
from dataclasses import dataclass
from typing import Callable

from trady.core.costs import CostModel
from trady.research.engine import Sizing, run_backtest
from trady.trading.risk.rules import PositionCaps
from trady.intelligence.dataset import Dataset
from trady.intelligence.dataset import allowed_gap_bars
from trady.intelligence.quality import fill_small_gaps
from trady.intelligence.store import CandleStore
from trady.core.db import audit
from trady.core.money import dec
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
    paper_trades: int = 0             # abgeschlossene Trades im Zeitraum
    backtest_trades: int = 0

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
    """``tolerance``: erlaubte Abweichung des Ergebnisses je Trade in Prozentpunkten (0.02 = 2 Punkte)."""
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
        fresh = factories[name]()
        eval_start = first_close - step
        lo = eval_start - (fresh.warmup + 50) * step
        # Pausen ohne Handel flach auffuellen, genau wie der Handelsprozess und jeder andere Backtest
        gap = allowed_gap_bars(slot.timeframe, max_no_trade_hours)
        candles = {m: fill_small_gaps(store.load(exchange, m, slot.timeframe, lo, last_close), slot.timeframe, gap)[0]
                   for m in fresh.markets}
        if not all(candles.values()):
            continue
        pm = engine.portfolio
        sizing = Sizing(pm.risk_cfg, PositionCaps(pm.cfg.max_per_coin, pm.cfg.max_per_strategy), engine.venue.market_info,
                        max_price_jump=engine.max_price_jump)
        result = run_backtest(fresh, Dataset(exchange, slot.timeframe, candles, "paper"), costs,
                              initial_capital=allocated, eval_start=eval_start,
                              protective_stop=fresh.stop_distance(), sizing=sizing)
        trades = conn.execute("SELECT pnl_pct FROM journal WHERE account_id = ? AND strategy = ? AND mode = ?"
                              " AND entry_ts >= ?", (engine.account_id, name, engine.mode, eval_start)).fetchall()
        if not trades and not result.trades:
            continue
        # Kennzahlen, kein Geld. Hat eine Seite keinen Trade, gibt es fuer sie kein Mittel: dann entscheidet die Zahl.
        paper = float(sum(dec(r[0]) for r in trades) / len(trades)) if trades else 0.0
        backtest = float(sum(t.pnl_pct for t in result.trades) / len(result.trades)) if result.trades else 0.0
        interventions = conn.execute(
            "SELECT COUNT(*) FROM portfolio_decisions WHERE account_id = ? AND mode = ? AND strategy = ?"
            " AND NOT approved AND ts >= ?", (engine.account_id, engine.mode, name, eval_start)).fetchone()[0]
        # Auch die Zahl der Trades wird verglichen (P3-F12): ein fehlender oder zusaetzlicher Trade verschwindet sonst im
        # Mittelwert. Erlaubt ist, was Portfolio und Risk Manager abgelehnt haben, plus ein Trade am Rand des Zeitraums.
        count_gap = abs(len(trades) - len(result.trades))
        count_off = count_gap > interventions + 1
        flagged = abs(paper - backtest) > tolerance or count_off
        dev = Deviation(name, paper, backtest, interventions, flagged, len(trades), len(result.trades))
        out.append(dev)
        # Das Ergebnis steht in einem eigenen Eintrag des Research-Prozesses. Tabellen des Handels
        # (Strategien, Orders, Positionen, Grenzen) fasst der Abgleich nicht an.
        kv_set(conn, deviation_key(engine.mode, name), "flagged" if flagged else "ok", account_id=engine.account_id)
        if flagged:
            audit(conn, "paper_backtest_deviation", {"strategy": name, "paper": paper, "backtest": backtest,
                                                     "risk_interventions": interventions, "paper_trades": len(trades),
                                                     "backtest_trades": len(result.trades)})
            if notify:
                notify("fehler", f"{name}: Paper {paper:+.1%} je Trade bei {len(trades)} Trades weicht vom Backtest "
                                 f"{backtest:+.1%} bei {len(result.trades)} Trades ab "
                                 f"({interventions} Ablehnungen durch Portfolio und Risk Manager). Bitte pruefen.")
    return out
