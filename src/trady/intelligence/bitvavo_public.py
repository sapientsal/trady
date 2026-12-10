"""Oeffentliche Marktdaten von Bitvavo: Kerzen und Orderbuch. Kein Schluessel, keine Orders.

Gebaut nach der offiziellen Doku (gelesen am 09.12.2026, Fakten in ``docs/BITVAVO.md``):

* ``GET /{market}/candles``: hoechstens 1440 Kerzen je Anfrage, Antwort von der juengsten zur aeltesten.
  Fuer ein Intervall ohne Handel gibt es KEINE Kerze. Gewicht 1.
* ``GET /{market}/book``: Orderbuch, Gewicht 1.
* 1000 Gewichtspunkte je Minute. Wer ohne Anmeldung darueber geht, ist 15 Minuten gesperrt. Darum
  liest dieser Client nach jeder Antwort den Restwert aus den Kopfzeilen und wartet rechtzeitig.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from typing import Any, Callable

from trady.core.money import parse_exchange_number
from trady.core.models import Candle, timeframe_ms
from trady.intelligence.sources import SourceError

BASE_URL = "https://api.bitvavo.com/v2"
MAX_CANDLES = 1440
INTERVALS = ("1m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d")
BAN_SECONDS = 15 * 60 + 30   # Doku: 15 Minuten Sperre nach Ueberschreitung, dazu etwas Abstand
RESERVE = 200          # so viele Gewichtspunkte bleiben immer uebrig (Bauplan J: zentraler Zaehler mit Reserve)

Http = Callable[[str], tuple[int, dict[str, str], bytes]]


def _http(url: str) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": "trady-marketdata", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def to_bitvavo(market: str) -> str:
    base, sep, quote = market.partition("/")
    if not sep or not base or not quote:
        raise ValueError(f"Markt muss die Form BASIS/QUOTE haben: {market!r}")
    return f"{base}-{quote}"


class BitvavoPublic:
    """Kerzen und Orderbuch. Erfuellt ``CandleSource`` und ``OrderBookSource``."""

    name = "bitvavo"

    def __init__(self, *, http: Http = _http, retries: int = 4, clock=time.time, sleep=time.sleep,
                 max_limit: int = MAX_CANDLES, reserve: int = RESERVE,
                 load_ban: Callable[[], float] | None = None, save_ban: Callable[[float], None] | None = None) -> None:
        if not 1 <= max_limit <= MAX_CANDLES:
            raise ValueError(f"Bitvavo liefert hoechstens {MAX_CANDLES} Kerzen je Anfrage")
        self.max_limit = max_limit
        self._http, self._retries, self._clock, self._sleep, self._reserve = http, retries, clock, sleep, reserve
        self.remaining: int | None = None        # Gewichtspunkte laut letzter Antwort
        self.reset_at: int | None = None         # ms
        self.requests = 0
        # Sekunden; bis dahin geht keine Anfrage raus (Sperre nach 429). Die Sperre gilt der IP-Adresse, also auch
        # anderen Prozessen und nach einem Neustart: mit ``load_ban``/``save_ban`` wird sie gemeinsam gemerkt.
        self.banned_until = 0.0
        self._load_ban, self._save_ban = load_ban, save_ban

    # -- Anfragen -----------------------------------------------------------

    def _wait_for_budget(self) -> None:
        if self.remaining is None or self.reset_at is None or self.remaining > self._reserve:
            return
        wait = self.reset_at / 1000 - self._clock()
        if wait > 0:
            self._sleep(wait + 0.5)
        self.remaining = None

    def _get(self, path: str, params: dict[str, Any]) -> Any:
        url = f"{BASE_URL}{path}?{urllib.parse.urlencode(params)}" if params else f"{BASE_URL}{path}"
        last = ""
        for attempt in range(self._retries):
            if self._load_ban is not None:
                self.banned_until = max(self.banned_until, self._load_ban())
            if self._clock() < self.banned_until:
                raise SourceError(f"bitvavo: gesperrt nach Ueberschreitung des Anfragelimits, noch "
                                  f"{self.banned_until - self._clock():.0f} s. Keine Anfrage gesendet.")
            self._wait_for_budget()
            try:
                status, headers, body = self._http(url)
            except (OSError, TimeoutError) as exc:           # Verbindung weg: mit wachsendem Abstand erneut
                last = f"{type(exc).__name__}: {exc}"
                self._sleep(2 ** attempt)
                continue
            self.requests += 1
            try:
                if "bitvavo-ratelimit-remaining" in headers and "bitvavo-ratelimit-resetat" in headers:
                    self.remaining = int(headers["bitvavo-ratelimit-remaining"])
                    self.reset_at = int(headers["bitvavo-ratelimit-resetat"])
                if status == 200:
                    return json.loads(body, parse_float=Decimal)
            except ValueError as exc:                        # kaputte Antwort trotz Status 200: nicht raten
                raise SourceError(f"bitvavo: unlesbare Antwort auf {path}: {exc}") from exc
            last = f"HTTP {status}: {body[:200].decode(errors='replace')}"
            if status == 429:
                # Gesperrt. Nicht weiter anklopfen: jede weitere Anfrage wuerde die Sperre nur verlaengern.
                # Doku: 15 Minuten. Die Sperre gilt fuer jeden weiteren Aufruf dieses Clients.
                self.banned_until = self._clock() + BAN_SECONDS
                if self._save_ban is not None:
                    self._save_ban(self.banned_until)
                raise SourceError(f"bitvavo: Anfragelimit ueberschritten, gesperrt ({last})")
            if 400 <= status < 500:
                raise SourceError(f"bitvavo: Anfrage abgelehnt ({last})")
            self._sleep(2 ** attempt)
        raise SourceError(f"bitvavo: {path} nicht abrufbar nach {self._retries} Versuchen ({last})")

    # -- Kerzen -------------------------------------------------------------

    def fetch_candles(self, market: str, timeframe: str, since: int, limit: int) -> list[Candle]:
        """Bis zu ``limit`` abgeschlossene Kerzen mit ``ts >= since``, aufsteigend.

        Gefragt wird genau das Fenster ``[since, since + limit * Kerzenlaenge)``. Fehlen darin Kerzen,
        gab es in diesen Intervallen keinen Handel: Bitvavo laesst sie aus.
        """
        if timeframe not in INTERVALS:
            raise ValueError(f"Bitvavo kennt das Intervall {timeframe!r} nicht. Erlaubt: {INTERVALS}")
        step = timeframe_ms(timeframe)
        limit = max(1, min(limit, self.max_limit))
        start = -(-since // step) * step                       # auf das Raster aufrunden (Doku: muss exakt passen)
        now = int(self._clock() * 1000)
        end = min(start + limit * step, (now // step) * step)   # nur abgeschlossene Kerzen
        if end <= start:
            return []
        rows = self._get(f"/{to_bitvavo(market)}/candles", {"interval": timeframe, "limit": limit, "start": start, "end": end})
        if not isinstance(rows, list):
            raise SourceError(f"bitvavo: unerwartete Antwort fuer Kerzen {market}: {str(rows)[:200]}")
        out: dict[int, Candle] = {}
        for row in rows:
            if not isinstance(row, list) or len(row) != 6:
                raise SourceError(f"bitvavo: unerwartete Kerze fuer {market}: {str(row)[:200]}")
            ts = int(row[0])
            if ts % step or not start <= ts < end:
                continue                                        # nicht im angefragten Fenster: nie uebernehmen
            out[ts] = Candle(ts, *(str(v) for v in row[1:]))
        return [out[ts] for ts in sorted(out)]

    # -- Kurse --------------------------------------------------------------

    def fetch_prices(self, markets: list[str]) -> dict[str, Decimal]:
        """Letzter gehandelter Kurs je Markt (``GET /ticker/price``, Gewicht 1 je Markt). Erfuellt ``PriceSource``."""
        out: dict[str, Decimal] = {}
        for market in markets:
            row = self._get("/ticker/price", {"market": to_bitvavo(market)})
            if not isinstance(row, dict) or row.get("market") != to_bitvavo(market) or "price" not in row:
                raise SourceError(f"bitvavo: unerwartete Antwort fuer Kurs {market}: {str(row)[:200]}")
            try:
                price = parse_exchange_number(row["price"])
            except ValueError as exc:
                raise SourceError(f"bitvavo: ungueltiger Kurs fuer {market}: {row['price']!r}") from exc
            if not price.is_finite() or price <= 0:
                raise SourceError(f"bitvavo: ungueltiger Kurs fuer {market}: {row['price']!r}")
            out[market] = price
        return out

    # -- Orderbuch ----------------------------------------------------------

    def fetch_order_book(self, market: str, depth: int = 25) -> dict[str, list[list[Decimal]]]:
        book = self._get(f"/{to_bitvavo(market)}/book", {"depth": max(1, min(depth, 1000))})
        if not isinstance(book, dict) or "bids" not in book or "asks" not in book:
            raise SourceError(f"bitvavo: unerwartete Antwort fuer Orderbuch {market}: {str(book)[:200]}")
        try:
            return {side: [[parse_exchange_number(p), parse_exchange_number(q)] for p, q in book[side]]
                    for side in ("bids", "asks")}
        except (ValueError, TypeError) as exc:
            raise SourceError(f"bitvavo: ungueltiger Wert im Orderbuch {market}: {exc}") from exc

    def server_time(self) -> int:
        return int(self._get("/time", {})["time"])
