"""Historie vollstaendig laden: alle Seiten, danach Vollstaendigkeit pruefen."""

from __future__ import annotations

import json
from trady.core.db import Connection
from dataclasses import dataclass

from trady.intelligence.quality import QualityReport, check_candles
from trady.intelligence.sources import CandleSource
from trady.intelligence.store import CandleStore
from trady.core.db import now_ms
from trady.core.money import jsonable
from trady.core.models import timeframe_ms


@dataclass
class DownloadResult:
    market: str
    timeframe: str
    pages: int
    fetched: int
    report: QualityReport


def download_history(
    source: CandleSource,
    store: CandleStore,
    market: str,
    timeframe: str,
    start: int,
    end: int,
    *,
    resume: bool = True,
    max_empty_pages: int = 10_000,
    quality_kwargs: dict | None = None,
    max_tail_bars: int = 3,
    refresh_bars: int = 0,
) -> DownloadResult:
    """Laedt alle Kerzen mit ``start <= ts < end`` seitenweise und prueft sie.

    Eine leere Seite beendet den Download nicht: Boersen lassen Zeitraeume ohne
    Handel aus. Es wird um eine Seitenlaenge weitergesprungen, bis ``end``
    erreicht ist. Erst die Pruefung danach entscheidet, ob die Historie taugt.
    """
    step = timeframe_ms(timeframe)
    cursor = -(-start // step) * step
    if resume:
        span = store.span(source.name, market, timeframe)
        if span and span[0] <= cursor <= span[1]:
            # Vorhandene Daten nicht erneut laden - bis auf die letzten ``refresh_bars`` Kerzen: eine Kerze, die
            # die Boerse erst nachtraeglich liefert, wird so beim naechsten Lauf nachgetragen.
            cursor = max(cursor, span[1] + step - refresh_bars * step)
    pages = fetched = empty = 0
    page_span = source.max_limit * step

    while cursor < end:
        batch = [c for c in source.fetch_candles(market, timeframe, cursor, source.max_limit) if cursor <= c.ts < end]
        pages += 1
        if not batch:
            empty += 1
            if empty > max_empty_pages:
                raise RuntimeError(f"{market} {timeframe}: zu viele leere Seiten, Download abgebrochen")
            cursor += page_span
            continue
        store.upsert(source.name, market, timeframe, batch)
        fetched += len(batch)
        next_cursor = batch[-1].ts + step
        if next_cursor <= cursor:
            raise RuntimeError(f"{market} {timeframe}: Datenquelle liefert keine neuen Kerzen (ts={cursor})")
        cursor = next_cursor

    candles = store.load(source.name, market, timeframe, start, end)
    # Der Markt muss nicht seit ``start`` existieren: geprueft wird ab der ersten Kerze.
    expected_start = candles[0].ts if candles else start
    # Bitvavo laesst Intervalle ohne Handel aus (Doku: "zero trades are represented by zero candlesticks").
    # Eine fehlende Kerze ist darum beim Laden kein Fehler, sondern eine Angabe ueber den Markt. Wie viel
    # "kein Handel" ein Backtest vertraegt, entscheidet ``load_dataset``.
    kwargs = {"max_gap_bars": 10**9, "min_coverage": 0.0, **(quality_kwargs or {})}
    report = check_candles(candles, market, timeframe, expected_start=expected_start, expected_end=end, **kwargs)
    tail = (end - candles[-1].ts) // step - 1 if candles else 0
    if tail > max_tail_bars:
        # Am Ende fehlt mehr, als eine Handelspause erklaert: die Quelle liefert nicht bis heute. Das ist ein Fehler.
        report.errors.append(f"Daten enden {tail} Kerzen vor dem angeforderten Ende")
    if report.missing:
        report.warnings.append(f"{report.missing} Intervalle ohne Handel ({1 - report.coverage:.2%}), laengste Pause "
                               f"{report.max_gap} Kerzen")
    if candles and candles[0].ts > start + step:
        report.warnings.append("Historie beginnt spaeter als angefordert (Markt juenger oder Daten fehlen)")
    save_report(store.conn, source.name, report)
    return DownloadResult(market, timeframe, pages, fetched, report)


def save_report(conn: Connection, exchange: str, report: QualityReport) -> None:
    data = report.to_dict()
    for key in ("gaps", "outliers", "wick_outliers", "ohlc_errors"):
        data[key] = data[key][:200]  # Bericht klein halten, Zaehler bleiben vollstaendig
    conn.execute(
        "INSERT INTO data_quality_reports (exchange, market, timeframe, created_ts, ok, report_json) VALUES (?, ?, ?, ?, ?, ?)",
        (exchange, report.market, report.timeframe, now_ms(), int(report.ok), json.dumps(data, default=jsonable)),
    )
    conn.commit()
