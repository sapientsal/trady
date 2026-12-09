"""Unveraenderliche Datensaetze (Bauplan V1.1 final, E und G).

Jeder Datenstand, auf dem gerechnet wird, wird mit Pruefsumme UND Inhalt abgelegt. Ein
Backtest-Lauf verweist auf diese Ablage und bleibt so wiederholbar, auch wenn die Kerzentabelle
spaeter ergaenzt oder berichtigt wird. Die Tabelle laesst nur Anfuegen zu.
"""

from __future__ import annotations

import hashlib
import zlib
from dataclasses import dataclass

from trady.core.db import Connection, now_ms
from trady.core.models import Candle, timeframe_ms
from trady.intelligence.holdout import HoldoutError, HoldoutGrant, locked_from, log_access, use_exam_grant

LEVELS = ("venue", "research", "synthetic")
SYNTHETIC = "synthetic"


def source_level(exchange: str, venue_exchange: str) -> str:
    """Datenebene einer Quelle: Handelsplatz (dort wird gehandelt), Forschung (andere Boerse) oder Testdaten."""
    if exchange == SYNTHETIC:
        return "synthetic"
    return "venue" if exchange == venue_exchange else "research"


def _num(value) -> str:
    """Eindeutige Schreibweise einer Zahl: 1.50 und 1.5 sind derselbe Inhalt."""
    text = format(value.normalize(), "f")
    return "0" if text in ("-0", "") else text


def canonical(exchange: str, market: str, timeframe: str, candles: list[Candle]) -> bytes:
    lines = [f"{exchange}|{market}|{timeframe}"]
    lines += [f"{c.ts},{_num(c.open)},{_num(c.high)},{_num(c.low)},{_num(c.close)},{_num(c.volume)}" for c in candles]
    return ("\n".join(lines) + "\n").encode()


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Frozen:
    id: int
    exchange: str
    market: str
    timeframe: str
    level: str
    start: int
    end: int
    n_candles: int
    n_no_trade: int
    checksum: str


def freeze(conn: Connection, exchange: str, market: str, timeframe: str, candles: list[Candle], *,
           level: str, n_no_trade: int = 0) -> Frozen:
    """Legt den Datenstand ab. Derselbe Inhalt wird nur einmal gespeichert."""
    if level not in LEVELS:
        raise ValueError(f"Datenebene muss eine von {LEVELS} sein")
    if not candles:
        raise ValueError(f"{market}: ein leerer Datensatz wird nicht abgelegt")
    data = canonical(exchange, market, timeframe, candles)
    digest = checksum(data)
    start, end = candles[0].ts, candles[-1].ts + timeframe_ms(timeframe)
    row = conn.execute("SELECT id, data_level, n_no_trade FROM datasets WHERE exchange = ? AND market = ? AND timeframe = ?"
                       " AND checksum = ?", (exchange, market, timeframe, digest)).fetchone()
    if row is None:
        row = conn.execute(
            "INSERT INTO datasets (created_ts, exchange, market, timeframe, data_level, ts_from, ts_to, n_candles,"
            " n_no_trade, checksum, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id, data_level, n_no_trade",
            (now_ms(), exchange, market, timeframe, level, start, end, len(candles), n_no_trade, digest,
             zlib.compress(data, 6))).fetchone()
        conn.commit()
    return Frozen(int(row[0]), exchange, market, timeframe, row[1], start, end, len(candles), int(row[2]), digest)


def thaw(conn: Connection, dataset_id: int, *, grant: HoldoutGrant | None = None) -> tuple[Frozen, list[Candle]]:
    """Liest einen abgelegten Datenstand und prueft seine Pruefsumme.

    Reicht er in den gesperrten Bereich des unberuehrten Datensatzes, braucht es eine Freigabe.
    """
    row = conn.execute("SELECT exchange, market, timeframe, data_level, ts_from, ts_to, n_candles, n_no_trade, checksum, payload"
                       " FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
    if row is None:
        raise KeyError(f"Datensatz {dataset_id} gibt es nicht")
    meta = Frozen(dataset_id, row[0], row[1], row[2], row[3], int(row[4]), int(row[5]), int(row[6]), int(row[7]), row[8])
    limit = locked_from(conn)
    covered = isinstance(grant, HoldoutGrant) and grant.covers_dataset(dataset_id, meta.exchange, meta.market)
    if limit is not None and meta.end > limit and covered and grant.purpose == "exam":
        use_exam_grant(conn, grant, f"Datensatz {dataset_id}", internal=False)
    if limit is not None and meta.end > limit and not covered:
        log_access(conn, "research", False, f"Datensatz {dataset_id} ({meta.market}) reicht bis {meta.end}: gesperrt ab {limit}")
        raise HoldoutError(f"Datensatz {dataset_id} enthaelt Kerzen aus dem unberuehrten Datensatz und ist gesperrt.")
    data = zlib.decompress(bytes(row[9]))
    if checksum(data) != meta.checksum:
        raise RuntimeError(f"Datensatz {dataset_id}: Inhalt passt nicht zur Pruefsumme. Die Ablage ist beschaedigt.")
    lines = data.decode().splitlines()
    if lines[0] != f"{meta.exchange}|{meta.market}|{meta.timeframe}":
        raise RuntimeError(f"Datensatz {dataset_id}: Kopfzeile passt nicht zum Eintrag")
    candles = []
    for line in lines[1:]:
        ts, *values = line.split(",")
        candles.append(Candle(int(ts), *values))
    return meta, candles
