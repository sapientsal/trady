"""Krakens Kerzen-Archiv als Forschungsdaten (zweite Boerse, Bauplan E).

Quelle (gelesen am 09.12.2026): Hilfe-Artikel "Downloadable historical OHLCVT data" auf support.kraken.com.
Die Dateien liegen auf assets.kraken.com/marketing/institutions/. Je Markt und Intervall eine CSV-Datei ohne
Kopfzeile, Zeile = ``timestamp,open,high,low,close,volume,trades``, Zeit als UNIX-Sekunden. Wie bei Bitvavo
gibt es fuer ein Intervall ohne Handel keine Zeile.

Regeln dieses Moduls:

* Die Datei wird UNVERAENDERT abgelegt und mit Pruefsumme in ``source_files`` festgeschrieben.
* Es wird nichts geglaettet. Doppelte Zeitstempel, falsches Raster oder kaputte Kerzen stehen im Bericht;
  eine Datei mit solchen Fehlern liefert keine Kerzen.
* Die Stichprobe bildet Kerzen aus Krakens oeffentlicher Handelshistorie (``/0/public/Trades``) und
  vergleicht sie mit dem Archiv. Abweichungen werden gemeldet.

Kraken-Daten sind Forschungsdaten. Die abschliessende Validierung laeuft auf den Bitvavo-Maerkten.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterable

from trady.core.db import Connection, audit, now_ms
from trady.core.models import Candle, timeframe_ms
from trady.intelligence.download import save_report
from trady.intelligence.quality import QualityReport, check_candles
from trady.intelligence.sources import SourceError
from trady.intelligence.store import CandleStore

EXCHANGE = "kraken"
PAIRS = {"BTC/EUR": "XBTEUR", "ETH/EUR": "ETHEUR", "XRP/EUR": "XRPEUR"}
INTERVALS = {1: "1m", 5: "5m", 15: "15m", 60: "1h", 240: "4h", 720: "12h", 1440: "1d"}
DAY = 86_400_000


class ArchiveError(RuntimeError):
    """Das Archiv oder eine Datei daraus ist nicht so, wie die Quelle es beschreibt."""


def sha256_file(path: Path, chunk: int = 1 << 22) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()


BASE_URL = "https://assets.kraken.com/marketing/institutions/"
ARCHIVE_NAME = "Kraken_OHLCVT_Full.zip"
SUMS_NAME = "OHLCVT_Full_PARTS_SHA256SUMS.txt"


def _open(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "trady"}), timeout=120)


def parse_sums(text: str) -> dict[str, str]:
    """Zeilen ``<sha256>  <Dateiname>`` aus Krakens Pruefsummen-Datei. Alles andere ist ein Fehler."""
    sums: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 2 or len(parts[0]) != 64 or any(ch not in "0123456789abcdef" for ch in parts[0].lower()):
            raise SourceError(f"Pruefsummen-Datei von Kraken hat eine unerwartete Zeile: {line[:80]!r}")
        name = parts[1].lstrip("*")
        if not name.startswith(ARCHIVE_NAME + ".part") or "/" in name or "\\" in name:
            raise SourceError(f"Pruefsummen-Datei von Kraken nennt eine unerwartete Datei: {name[:80]!r}")
        sums[name] = parts[0].lower()
    if not sums:
        raise SourceError("Pruefsummen-Datei von Kraken ist leer")
    return sums


def fetch_archive(dest: Path, *, open_url: Callable[[str], Any] = _open, base_url: str = BASE_URL,
                  log: Callable[[str], None] = print, chunk: int = 1 << 22) -> tuple[Path, str]:
    """Laedt Krakens Archiv in Teilen, prueft jede Teil-Pruefsumme und setzt das Archiv zusammen.

    Gibt (Pfad, SHA-256 des zusammengesetzten Archivs) zurueck. Ein Teil mit falscher Pruefsumme wird geloescht und
    der Abruf bricht ab; schon vorhandene Teile mit richtiger Pruefsumme werden nicht noch einmal geladen. Die
    Pruefsumme des ganzen Archivs vergleicht erst ``kraken-import`` mit dem veroeffentlichten Wert.
    """
    dest.mkdir(parents=True, exist_ok=True)
    with open_url(base_url + SUMS_NAME) as resp:
        sums = parse_sums(resp.read().decode("ascii"))
    for name in sorted(sums):
        part = dest / name
        if part.exists() and sha256_file(part) == sums[name]:
            log(f"{name}: schon vorhanden, Pruefsumme stimmt")
            continue
        tmp = dest / (name + ".tmp")
        with open_url(base_url + name) as resp, open(tmp, "wb") as fh:
            while block := resp.read(chunk):
                fh.write(block)
        digest = sha256_file(tmp)
        if digest != sums[name]:
            tmp.unlink()
            raise SourceError(f"{name}: Pruefsumme {digest} passt nicht zu Krakens Angabe {sums[name]}. Abbruch.")
        tmp.replace(part)
        log(f"{name}: geladen, Pruefsumme stimmt")
    target = dest / ARCHIVE_NAME
    total = hashlib.sha256()
    with open(target, "wb") as out:
        for name in sorted(sums):
            with open(dest / name, "rb") as fh:
                while block := fh.read(chunk):
                    out.write(block)
                    total.update(block)
    return target, total.hexdigest()


def member_name(market: str, minutes: int) -> str:
    return f"{PAIRS[market]}_{minutes}.csv"


# --- Datei lesen ---------------------------------------------------------------

@dataclass
class ParsedFile:
    candles: list[Candle]              # so wie in der Datei, nichts entfernt, nichts sortiert
    trades: dict[int, int]             # Zeitstempel -> Zahl der Trades laut Archiv
    conflicting_duplicates: int = 0    # gleicher Zeitstempel, anderer Inhalt


def parse_csv(data: bytes, timeframe: str) -> ParsedFile:
    """Liest eine Archivdatei. Eine Zeile, die nicht dem beschriebenen Format entspricht, ist ein Fehler."""
    timeframe_ms(timeframe)
    candles: list[Candle] = []
    trades: dict[int, int] = {}
    seen: dict[int, tuple[str, ...]] = {}
    conflicts = 0
    for number, line in enumerate(data.decode("ascii").splitlines(), 1):
        if not line:
            continue
        parts = tuple(p.strip() for p in line.split(","))
        if len(parts) != 7:
            raise ArchiveError(f"Zeile {number}: erwartet 7 Spalten, gefunden {len(parts)}")
        try:
            ts = int(parts[0]) * 1000
            values = [Decimal(p) for p in parts[1:6]]
            n_trades = int(parts[6])
        except (ValueError, InvalidOperation) as exc:
            raise ArchiveError(f"Zeile {number}: nicht lesbar ({line[:80]!r})") from exc
        if not all(v.is_finite() for v in values):
            raise ArchiveError(f"Zeile {number}: kein endlicher Zahlenwert ({line[:80]!r})")
        if ts in seen and seen[ts] != parts[1:]:
            conflicts += 1
        seen.setdefault(ts, parts[1:])
        candles.append(Candle(ts, *values))
        trades[ts] = n_trades
    return ParsedFile(candles, trades, conflicts)


# --- Datei uebernehmen -----------------------------------------------------------

@dataclass
class ImportResult:
    name: str
    market: str
    timeframe: str
    sha256: str
    size: int
    rows: int
    usable: bool
    report: QualityReport
    note: str = ""
    already_known: bool = False

    def summary(self) -> str:
        state = "uebernommen" if self.usable else "NICHT uebernommen"
        return f"{self.name}: {self.rows} Zeilen, {state}. {self.report.summary()}" + (f" {self.note}" if self.note else "")


def import_member(conn: Connection, store: CandleStore, *, archive: str, archive_sha256: str, market: str, minutes: int,
                  data: bytes, dest_dir: Path, outlier_return: float = 0.35, batch: int = 50_000) -> ImportResult:
    """Legt eine Archivdatei unveraendert ab, prueft sie und uebernimmt ihre Kerzen als Boerse ``kraken``."""
    name, timeframe = member_name(market, minutes), INTERVALS[minutes]
    digest = hashlib.sha256(data).hexdigest()
    target = Path(dest_dir) / archive_sha256[:16] / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if sha256_file(target) != digest:
            raise ArchiveError(f"{target} existiert mit anderem Inhalt. Abgelegte Dateien werden nie ueberschrieben.")
    else:
        target.write_bytes(data)

    parsed = parse_csv(data, timeframe)
    # Handelspausen sind bei Kraken wie bei Bitvavo keine Fehler: die Datei enthaelt nur Intervalle mit Handel.
    report = check_candles(parsed.candles, market, timeframe, outlier_return=outlier_return,
                           max_gap_bars=10**9, min_coverage=0.0)
    if parsed.conflicting_duplicates:
        report.errors.append(f"{parsed.conflicting_duplicates} doppelte Zeitstempel mit unterschiedlichem Inhalt")
    if report.missing:
        report.warnings.append(f"{report.missing} Intervalle ohne Handel ({1 - report.coverage:.2%}), laengste Pause "
                               f"{report.max_gap} Kerzen")
    usable = report.ok
    note = "" if usable else "Datei hat die Datenpruefung nicht bestanden: keine Kerzen uebernommen, nichts geglaettet."
    save_report(conn, EXCHANGE, report)

    known = conn.execute("SELECT 1 FROM source_files WHERE source = ? AND name = ? AND sha256 = ?",
                         (EXCHANGE, name, digest)).fetchone() is not None
    if not known:
        conn.execute(
            "INSERT INTO source_files (source, archive, archive_sha256, name, sha256, bytes, market, timeframe, n_rows,"
            " first_ts, last_ts, usable, note, stored_path, imported_ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (EXCHANGE, archive, archive_sha256, name, digest, len(data), market, timeframe, len(parsed.candles),
             report.first_ts, report.last_ts, usable, note, str(target), now_ms()))
        conn.commit()
        audit(conn, "source_file_imported", {"source": EXCHANGE, "name": name, "sha256": digest, "usable": usable})
    if usable:
        for i in range(0, len(parsed.candles), batch):
            store.upsert(EXCHANGE, market, timeframe, parsed.candles[i:i + batch])
    return ImportResult(name, market, timeframe, digest, len(data), len(parsed.candles), usable, report, note, known)


def import_archive(conn: Connection, store: CandleStore, zip_path: Path, dest_dir: Path, *, archive_sha256: str,
                   markets: Iterable[str] = tuple(PAIRS), log: Callable[[str], None] = print) -> list[ImportResult]:
    """Uebernimmt die Euro-Paare in allen Zeitrahmen aus dem (zusammengesetzten) Archiv."""
    results: list[ImportResult] = []
    with zipfile.ZipFile(zip_path) as archive:
        names = {Path(n).name: n for n in archive.namelist()}
        for market in markets:
            for minutes in INTERVALS:
                name = member_name(market, minutes)
                if name not in names:
                    raise ArchiveError(f"{name} fehlt im Archiv {zip_path.name}")
                data = archive.read(names[name])           # prueft dabei die CRC der Datei im Archiv
                res = import_member(conn, store, archive=zip_path.name, archive_sha256=archive_sha256, market=market,
                                    minutes=minutes, data=data, dest_dir=dest_dir)
                log(res.summary())
                results.append(res)
    return results


# --- Kerzen aus der Handelshistorie ---------------------------------------------

Http = Callable[[str], bytes]


def _http(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "trady-research"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


class KrakenTrades:
    """Oeffentliche Handelshistorie. Kein Schluessel. Hoechstens eine Anfrage je ``pause`` Sekunden."""

    def __init__(self, *, http: Http = _http, clock=time.time, sleep=time.sleep, pause: float = 1.5, retries: int = 5) -> None:
        self._http, self._clock, self._sleep, self._pause, self._retries = http, clock, sleep, pause, retries
        self._last = 0.0
        self.requests = 0

    def _get(self, pair: str, since_ns: int) -> tuple[list[list[Any]], int]:
        url = "https://api.kraken.com/0/public/Trades?" + urllib.parse.urlencode({"pair": pair, "since": since_ns})
        last = ""
        for attempt in range(self._retries):
            wait = self._last + self._pause - self._clock()
            if wait > 0:
                self._sleep(wait)
            self._last = self._clock()
            try:
                body = json.loads(self._http(url), parse_float=Decimal)
            except (OSError, TimeoutError, ValueError) as exc:
                last = f"{type(exc).__name__}: {exc}"
                self._sleep(2 ** attempt)
                continue
            self.requests += 1
            if body.get("error"):
                last = str(body["error"])
                if any("Rate limit" in str(e) for e in body["error"]):
                    self._sleep(10 * (attempt + 1))        # Kraken: Zaehler baut sich mit der Zeit ab
                    continue
                raise SourceError(f"kraken: Anfrage abgelehnt ({last})")
            result = body.get("result")
            rows = [v for k, v in result.items() if k != "last"] if isinstance(result, dict) else []
            if len(rows) != 1 or "last" not in result:
                raise SourceError(f"kraken: unerwartete Antwort fuer Trades {pair}: {str(body)[:200]}")
            return rows[0], int(result["last"])
        raise SourceError(f"kraken: Trades {pair} nicht abrufbar nach {self._retries} Versuchen ({last})")

    def trades_between(self, pair: str, start_ms: int, end_ms: int) -> list[tuple[int, Decimal, Decimal]]:
        """Alle Trades mit ``start <= Zeit < end`` als (Zeit in ms, Preis, Menge), in Handelsreihenfolge."""
        out: list[tuple[int, Decimal, Decimal]] = []
        seen: set[int] = set()
        since = start_ms * 1_000_000 - 1
        while True:
            rows, last = self._get(pair, since)
            for row in rows:
                trade_id = int(row[6])
                ts = int(Decimal(str(row[2])) * 1000)
                if trade_id in seen or ts < start_ms:
                    continue
                if ts >= end_ms:
                    return out
                seen.add(trade_id)
                out.append((ts, Decimal(str(row[0])), Decimal(str(row[1]))))
            if not rows or last <= since:
                return out
            since = last


def candles_from_trades(trades: Iterable[tuple[int, Decimal, Decimal]], timeframe: str) -> tuple[list[Candle], dict[int, int]]:
    """Bildet Kerzen aus Trades. Intervalle ohne Trade bekommen keine Kerze."""
    step = timeframe_ms(timeframe)
    acc: dict[int, list[Any]] = {}
    for ts, price, qty in trades:
        key = ts // step * step
        cur = acc.get(key)
        if cur is None:
            acc[key] = [price, price, price, price, qty, 1]
        else:
            cur[1], cur[2], cur[3] = max(cur[1], price), min(cur[2], price), price
            cur[4] += qty
            cur[5] += 1
    candles = [Candle(ts, *acc[ts][:5]) for ts in sorted(acc)]
    return candles, {ts: acc[ts][5] for ts in acc}


@dataclass
class DayCheck:
    market: str
    day: int                            # Tagesbeginn, ms UTC
    timeframe: str
    archive_candles: int
    rebuilt_candles: int
    n_trades: int
    differences: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.differences


def compare_day(market: str, day: int, timeframe: str, archive: list[Candle], archive_trades: dict[int, int],
                trades: list[tuple[int, Decimal, Decimal]], volume_tolerance: Decimal = Decimal("1e-8")) -> DayCheck:
    """Vergleicht die Archivkerzen eines Tages mit Kerzen aus den Trades. Jede Abweichung wird benannt."""
    rebuilt, counts = candles_from_trades(trades, timeframe)
    check = DayCheck(market, day, timeframe, len(archive), len(rebuilt), len(trades))
    a, b = {c.ts: c for c in archive}, {c.ts: c for c in rebuilt}
    for ts in sorted(a.keys() | b.keys()):
        if ts not in a:
            check.differences.append(f"{ts}: Kerze fehlt im Archiv ({counts[ts]} Trades in der Handelshistorie)")
            continue
        if ts not in b:
            check.differences.append(f"{ts}: Kerze im Archiv, aber kein Trade in der Handelshistorie")
            continue
        for label in ("open", "high", "low", "close"):
            x, y = getattr(a[ts], label), getattr(b[ts], label)
            if x != y:
                check.differences.append(f"{ts}: {label} Archiv {x}, Handelshistorie {y}")
        if abs(a[ts].volume - b[ts].volume) > volume_tolerance:
            check.differences.append(f"{ts}: Umsatz Archiv {a[ts].volume}, Handelshistorie {b[ts].volume}")
        if ts in archive_trades and archive_trades[ts] != counts[ts]:
            check.differences.append(f"{ts}: Zahl der Trades Archiv {archive_trades[ts]}, Handelshistorie {counts[ts]}")
    return check


def sample_days(first_ts: int, last_ts: int, n: int, seed: int) -> list[int]:
    """``n`` zufaellige ganze UTC-Tage zwischen erster und letzter Kerze. Fester Seed: wiederholbar."""
    first, last = -(-first_ts // DAY), last_ts // DAY - 1
    if last - first + 1 < n:
        raise ValueError("Zu wenig Tage fuer die Stichprobe")
    return sorted(d * DAY for d in random.Random(seed).sample(range(first, last + 1), n))


def spot_check(conn: Connection, store: CandleStore, client: KrakenTrades, *, days_per_market: int = 3, seed: int = 1,
               markets: Iterable[str] = tuple(PAIRS), timeframes: tuple[str, ...] = ("1m", "1h", "1d"),
               log: Callable[[str], None] = print) -> list[DayCheck]:
    """Stichprobe: je Markt zufaellige Tage aus der Handelshistorie nachbauen und mit dem Archiv vergleichen.

    Verglichen werden Minuten-, Stunden- und Tageskerzen desselben Tages. Die Zahl der Trades je Kerze kommt aus
    der abgelegten Archivdatei. Das Ergebnis wird im Protokoll festgehalten, Abweichungen werden nicht bereinigt.
    """
    checks: list[DayCheck] = []
    for k, market in enumerate(markets):
        span = store.span(EXCHANGE, market, "1m")
        if span is None:
            raise ArchiveError(f"Keine Minutenkerzen fuer {market} aus dem Archiv gespeichert")
        counts: dict[str, dict[int, int]] = {}
        for timeframe in timeframes:
            row = conn.execute("SELECT stored_path, sha256 FROM source_files WHERE source = ? AND market = ? AND timeframe = ?"
                               " AND usable ORDER BY id DESC LIMIT 1", (EXCHANGE, market, timeframe)).fetchone()
            if row is None:
                raise ArchiveError(f"Keine abgelegte Archivdatei fuer {market} {timeframe}")
            data = Path(row[0]).read_bytes()
            if hashlib.sha256(data).hexdigest() != row[1]:
                raise ArchiveError(f"{row[0]} passt nicht mehr zu ihrer Pruefsumme")
            counts[timeframe] = parse_csv(data, timeframe).trades
        for day in sample_days(span[0], span[1], days_per_market, seed * 1000 + k):
            trades = client.trades_between(PAIRS[market], day, day + DAY)
            for timeframe in timeframes:
                archive = store.load(EXCHANGE, market, timeframe, day, day + DAY)
                check = compare_day(market, day, timeframe, archive, counts[timeframe], trades)
                checks.append(check)
                date = time.strftime("%Y-%m-%d", time.gmtime(day // 1000))
                log(f"{market} {date} {timeframe}: {check.archive_candles} Kerzen im Archiv, {check.rebuilt_candles} aus "
                    f"{check.n_trades} Trades, {'gleich' if check.ok else f'{len(check.differences)} ABWEICHUNGEN'}")
    audit(conn, "kraken_spot_check", {
        "seed": seed, "days_per_market": days_per_market, "checks": len(checks),
        "failed": [{"market": c.market, "day": c.day, "timeframe": c.timeframe, "differences": c.differences[:20],
                    "n_differences": len(c.differences)} for c in checks if not c.ok]})
    return checks
