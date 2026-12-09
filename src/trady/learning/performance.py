"""Leistung einer Strategie, bereinigt um Kapitalverschiebungen (zeitgewichtete Rendite)."""

from __future__ import annotations

import sqlite3


def twr(conn: sqlite3.Connection, account_id: int, mode: str, strategy: str, since: int | None = None,
        until: int | None = None) -> float:
    """Rendite der Strategie zwischen ``since`` und ``until``. Zu- und Abfluesse zaehlen nicht als Gewinn oder Verlust."""
    sleeve = conn.execute("SELECT allocated FROM sleeves WHERE account_id = ? AND strategy = ? AND mode = ?",
                          (account_id, strategy, mode)).fetchone()
    if sleeve is None:
        return 0.0
    transfers = conn.execute("SELECT ts, amount FROM capital_transfers WHERE account_id = ? AND mode = ? AND strategy = ? ORDER BY ts",
                             (account_id, mode, strategy)).fetchall()
    snaps = conn.execute("SELECT ts, equity FROM equity_snapshots WHERE account_id = ? AND strategy = ? AND mode = ? ORDER BY ts",
                         (account_id, strategy, mode)).fetchall()
    prev_ts = -1
    prev_equity = sleeve["allocated"] - sum(t["amount"] for t in transfers)     # Startkapital vor allen Verschiebungen
    growth, i = 1.0, 0
    for snap in snaps:
        flow = 0.0
        while i < len(transfers) and transfers[i]["ts"] <= snap["ts"]:
            flow += transfers[i]["amount"]
            i += 1
        if until is not None and snap["ts"] > until:
            break
        if prev_equity > 0 and (since is None or snap["ts"] > since):
            growth *= (snap["equity"] - flow) / prev_equity
        prev_ts, prev_equity = snap["ts"], snap["equity"]
    return growth - 1.0
