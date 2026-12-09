"""Speicher fuer Kerzendaten in der Datenbank."""

from __future__ import annotations

from trady.core.db import Connection
from typing import Iterable

from trady.core.models import Candle
from trady.intelligence.holdout import HoldoutError, HoldoutGrant, locked_from, log_access

FULL_ACCESS = ("trading", "ingest")     # Handelsprozess und Daten-Download brauchen die juengsten Kerzen


class CandleStore:
    """Kerzenspeicher mit Sperre fuer den unberuehrten Datensatz.

    Ohne ``full_access`` (also fuer Research) gibt ``load`` keine Kerze aus dem gesperrten Bereich
    heraus, ausser mit einer Freigabe des ``HoldoutGuard``. Ein Versuch wird protokolliert und
    abgelehnt, nicht still gekuerzt.
    """

    def __init__(self, conn: Connection, *, full_access: str | None = None) -> None:
        if full_access is not None and full_access not in FULL_ACCESS:
            raise ValueError(f"full_access muss einer von {FULL_ACCESS} sein")
        self.conn = conn
        self.full_access = full_access

    def _check_lock(self, exchange: str, market: str, timeframe: str, end: int | None, grant: HoldoutGrant | None) -> None:
        if self.full_access is not None:
            return
        limit = locked_from(self.conn)
        detail = f"{exchange} {market} {timeframe} bis {end}"
        if isinstance(grant, HoldoutGrant):
            if grant.covers(exchange, market):
                return
            log_access(self.conn, "research", False, f"{detail}: Freigabe {grant.access_id} gilt nicht fuer diesen Markt")
            raise HoldoutError(f"Die Freigabe gilt nicht fuer {exchange} {market}.")
        if limit is None:
            log_access(self.conn, "research", False, f"{detail}: Grenze noch nicht festgeschrieben")
            raise HoldoutError("Die Grenze des unberuehrten Datensatzes ist noch nicht festgeschrieben. "
                               "Research darf vorher keine Kerzen lesen.")
        if end is None or end > limit:
            log_access(self.conn, "research", False, f"{detail}: gesperrt ab {limit}")
            raise HoldoutError(f"Kerzen ab {limit} gehoeren zum unberuehrten Datensatz und sind fuer Research gesperrt "
                               f"(angefragt bis {end}).")

    def upsert(self, exchange: str, market: str, timeframe: str, candles: Iterable[Candle]) -> int:
        rows = [(exchange, market, timeframe, c.ts, c.open, c.high, c.low, c.close, c.volume) for c in candles]
        self.conn.executemany(
            "INSERT INTO candles (exchange, market, timeframe, ts, open, high, low, close, volume)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (exchange, market, timeframe, ts) DO UPDATE SET"
            " open = excluded.open, high = excluded.high, low = excluded.low, close = excluded.close, volume = excluded.volume",
            rows,
        )
        self.conn.commit()
        return len(rows)

    def load(self, exchange: str, market: str, timeframe: str,
             start: int | None = None, end: int | None = None, *, grant: HoldoutGrant | None = None) -> list[Candle]:
        """Kerzen mit ``start <= ts < end``, aufsteigend."""
        self._check_lock(exchange, market, timeframe, end, grant)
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
