"""Leistung einer Strategie aus ihren Kapital-Schnappschuessen."""

from __future__ import annotations

from trady.core.db import Connection


def twr(conn: Connection, account_id: int, mode: str, strategy: str, since: int | None = None,
        until: int | None = None) -> float:
    """Rendite der Strategie zwischen ``since`` und ``until`` (ohne Angabe: seit dem Start). Kennzahl, kein Geldbetrag."""
    sleeve = conn.execute("SELECT allocated FROM sleeves WHERE account_id = ? AND strategy = ? AND mode = ?",
                          (account_id, strategy, mode)).fetchone()
    if sleeve is None:
        raise KeyError(f"Strategie {strategy!r} hat kein Kapital in {mode}")
    snaps = conn.execute("SELECT ts, equity FROM equity_snapshots WHERE account_id = ? AND strategy = ? AND mode = ? ORDER BY ts",
                         (account_id, strategy, mode)).fetchall()
    prev = sleeve["allocated"]
    growth = 1.0
    for snap in snaps:
        if until is not None and snap["ts"] > until:
            break
        if prev > 0 and (since is None or snap["ts"] > since):
            growth *= float(snap["equity"] / prev)
        prev = snap["equity"]
    return growth - 1.0
