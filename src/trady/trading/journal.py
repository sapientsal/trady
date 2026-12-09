"""Trade-Tagebuch (Bauplan 7): jeder abgeschlossene Trade mit Begruendung.

Ein Eintrag entsteht, wenn eine Position vollstaendig geschlossen ist. Er
enthaelt Strategie, Signal, Marktphase, Agenten-Meinung und Ergebnis und ist
danach unveraenderbar. Entscheidungen werden anhand dieser Daten getroffen.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal

from trady.core.money import DUST, ONE, ZERO, dec, jsonable

import json
from trady.core.db import Connection, Row
from typing import Any


def agent_opinions(conn: Connection, signal_id: int | None) -> dict[str, Any]:
    """Was die Agenten im Schattenmodus zu diesem Signal gesagt haben."""
    if signal_id is None:
        return {}
    rows = conn.execute(
        "SELECT agent, verdict, importance, reasoning FROM agent_evaluations WHERE signal_id = ? ORDER BY id",
        (signal_id,)).fetchall()
    return {r["agent"]: {"verdict": r["verdict"], "importance": r["importance"], "reasoning": r["reasoning"]} for r in rows}


def write_journal_entry(conn: Connection, *, account_id: int, mode: str, strategy: str, market: str,
                        entry_ts: int, exit_ts: int, entry_price: Decimal, exit_price: Decimal, qty: Decimal, pnl: Decimal,
                        pnl_pct: Decimal, signal_reason: str, exit_reason: str, signal_id: int | None,
                        market_phase: str | None) -> int:
    cur = conn.execute(
        "INSERT INTO journal (account_id, ts, strategy, market, mode, entry_ts, exit_ts, entry_price, exit_price, qty,"
        " pnl, pnl_pct, signal_reason, exit_reason, signal_id, market_phase, agent_opinion_json)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (account_id, exit_ts, strategy, market, mode, entry_ts, exit_ts, entry_price, exit_price, qty, pnl, pnl_pct,
         signal_reason, exit_reason, signal_id, market_phase, json.dumps(agent_opinions(conn, signal_id), default=jsonable)),
    )
    return int(cur.fetchone()[0])


def journal_entries(conn: Connection, *, account_id: int = 1, mode: str | None = None,
                    strategy: str | None = None, limit: int = 100) -> list[Row]:
    sql, args = "SELECT * FROM journal WHERE account_id = ?", [account_id]
    if mode:
        sql += " AND mode = ?"
        args.append(mode)
    if strategy:
        sql += " AND strategy = ?"
        args.append(strategy)
    sql += " ORDER BY exit_ts DESC, id DESC LIMIT ?"
    args.append(limit)
    return conn.execute(sql, args).fetchall()


def journal_stats(conn: Connection, *, account_id: int = 1, mode: str = "paper",
                  group_by: str = "strategy") -> dict[str, dict[str, Decimal]]:
    """Trades, Trefferquote und Ergebnis, gruppiert nach Strategie oder Marktphase."""
    if group_by not in ("strategy", "market_phase", "market"):
        raise ValueError("group_by muss strategy, market_phase oder market sein")
    rows = conn.execute(
        f"SELECT {group_by} AS k, COUNT(*) AS n, COUNT(*) FILTER (WHERE pnl > 0) AS wins, SUM(pnl) AS pnl, AVG(pnl_pct) AS avg_pct"
        f" FROM journal WHERE account_id = ? AND mode = ? GROUP BY {group_by}", (account_id, mode)).fetchall()
    return {str(r["k"]): {"trades": r["n"], "win_rate": r["wins"] / r["n"], "pnl": r["pnl"], "avg_pct": r["avg_pct"]}
            for r in rows}
