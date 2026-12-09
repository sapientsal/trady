"""Auswertung des Trade-Tagebuchs. Reine Auswertung: hier wird nichts verschoben und nichts ausgeloest.

- Marktphasen: welche Strategie funktioniert in welcher Phase.
- Agenten: welcher Agent lag im Schattenmodus richtig, wie haette er als Filter gewirkt.

Die fruehere automatische Kapital-Umverteilung ist mit Bauplan V1.1 (C) entfallen.
"""

from __future__ import annotations

from trady.core.money import ZERO

import json
from trady.core.db import Connection
from typing import Any


DAY = 86_400_000


# -- Marktphasen lernen ------------------------------------------------------

def phase_stats(conn: Connection, account_id: int = 1, mode: str = "paper") -> dict[tuple[str, str], dict[str, float]]:
    rows = conn.execute(
        "SELECT strategy, COALESCE(market_phase, 'unbekannt') AS phase, COUNT(*) AS n, COUNT(*) FILTER (WHERE pnl > 0) AS wins, AVG(pnl_pct) AS avg,"
        " SUM(pnl) AS pnl FROM journal WHERE account_id = ? AND mode = ? AND pnl IS NOT NULL GROUP BY strategy, phase",
        (account_id, mode)).fetchall()
    return {(r["strategy"], r["phase"]): {"trades": r["n"], "win_rate": r["wins"] / r["n"], "avg_pct": r["avg"], "pnl": r["pnl"]}
            for r in rows}


def phase_factor(stats: dict[tuple[str, str], dict[str, float]], strategy: str, phase: str | None, min_trades: int = 10) -> float:
    """Gewicht fuer die aktuelle Marktphase. Ohne genug eigene Trades in dieser Phase: 1 (kein Urteil)."""
    st = stats.get((strategy, phase or "unbekannt"))
    if st is None or st["trades"] < min_trades:
        return 1.0
    return 1.25 if st["avg_pct"] > 0 else 0.75


# -- Agenten bewerten --------------------------------------------------------

def agent_scores(conn: Connection, account_id: int = 1, mode: str = "paper", since: int = 0) -> dict[str, dict[str, Any]]:
    """Je Agent: wie oft lag er richtig, und wie waere das Ergebnis gewesen, wenn er als Filter Trades blockiert haette."""
    out: dict[str, dict[str, Any]] = {}
    rows = conn.execute("SELECT pnl, agent_opinion_json FROM journal WHERE account_id = ? AND mode = ? AND pnl IS NOT NULL AND ts >= ?",
                        (account_id, mode, since)).fetchall()
    for row in rows:
        for agent, op in json.loads(row["agent_opinion_json"] or "{}").items():
            s = out.setdefault(agent, {"trades": 0, "urteile": 0, "richtig": 0, "blockiert": 0, "pnl_alle": ZERO, "pnl_mit_filter": ZERO})
            s["trades"] += 1
            s["pnl_alle"] += row["pnl"]
            verdict = op.get("verdict")
            if verdict != "ablehnen":
                s["pnl_mit_filter"] += row["pnl"]
            else:
                s["blockiert"] += 1
            if verdict in ("zustimmen", "ablehnen"):
                s["urteile"] += 1
                s["richtig"] += int((verdict == "zustimmen") == (row["pnl"] > 0))
    for s in out.values():
        s["trefferquote"] = s["richtig"] / s["urteile"] if s["urteile"] else None
        s["filter_effekt"] = s["pnl_mit_filter"] - s["pnl_alle"]
    return out
