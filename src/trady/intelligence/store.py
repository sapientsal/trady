"""Speicher fuer Kerzendaten in der Datenbank."""

from __future__ import annotations

import sqlite3
from typing import Iterable

from trady.core.models import Candle


class CandleStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def upsert(self, exchange: str, market: str, timeframe: str, candles: Iterable[Candle]) -> int:
        rows = [(exchange, market, timeframe, c.ts, c.open, c.high, c.low, c.close, c.volume) for c in candles]
        self.conn.executemany(
            "INSERT OR REPLACE INTO candles (exchange, market, timeframe, ts, open, high, low, close, volume)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        self.conn.commit()
        return len(rows)

    def load(self, exchange: str, market: str, timeframe: str,
             start: int | None = None, end: int | None = None) -> list[Candle]:
        """Kerzen mit ``start <= ts < end``, aufsteigend."""
        sql = "SELECT ts, open, high, low, close, volume FROM candles WHERE exchange = ? AND market = ? AND timeframe = ?"
        args: list = [exchange, market, timeframe]
        if start is not None:
            sql += " AND ts >= ?"
            args.append(start)
        if end is not None:
            sql += " AND ts < ?"
            args.append(end)
        sql += " ORDER BY ts"
        return [Candle(*row) for row in self.conn.execute(sql, args)]

    def span(self, exchange: str, market: str, timeframe: str) -> tuple[int, int, int] | None:
        """(erste ts, letzte ts, Anzahl) oder None, wenn nichts gespeichert ist."""
        row = self.conn.execute(
            "SELECT MIN(ts), MAX(ts), COUNT(*) FROM candles WHERE exchange = ? AND market = ? AND timeframe = ?",
            (exchange, market, timeframe),
        ).fetchone()
        return None if row[2] == 0 else (row[0], row[1], row[2])
