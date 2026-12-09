"""Oeffentliche Bitvavo-Marktdaten: gebaut nach der Doku, hier gegen eine nachgestellte Schnittstelle geprueft.

Der Lese-Test gegen die echte Schnittstelle steht in ``docs/BITVAVO.md`` (09.12.2026).
"""

import json
import urllib.parse
from decimal import Decimal as D

import pytest

from trady.core.models import Candle
from trady.intelligence.bitvavo_public import MAX_CANDLES, BitvavoPublic, to_bitvavo
from trady.intelligence.dataset import DataQualityError, allowed_gap_bars, load_dataset
from trady.intelligence.download import download_history
from trady.intelligence.holdout import HoldoutGuard
from trady.intelligence.sources import SourceError
from trady.intelligence.store import CandleStore

HOUR = 3_600_000
T0 = 1_700_000_000_000 // HOUR * HOUR


class Clock:
    def __init__(self, now_ms):
        self.t = now_ms / 1000
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds


class FakeBitvavo:
    """Antwortet wie die echte Schnittstelle: Fenster start/end, juengste Kerze zuerst, Kerzen ohne Handel fehlen."""

    def __init__(self, clock, *, missing=(), limit=1000):
        self.clock, self.missing, self.limit = clock, set(missing), limit
        self.calls, self.remaining = [], limit
        self.fail = []                      # vorbereitete Antworten (Status, Body) oder Ausnahmen

    def __call__(self, url):
        parsed = urllib.parse.urlparse(url)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        self.calls.append((parsed.path, query))
        if self.fail:
            item = self.fail.pop(0)
            if isinstance(item, Exception):
                raise item
            return item[0], {}, item[1]
        self.remaining -= 1
        headers = {"bitvavo-ratelimit-remaining": str(self.remaining), "bitvavo-ratelimit-limit": str(self.limit),
                   "bitvavo-ratelimit-resetat": str(int(self.clock() * 1000) + 30_000)}
        if parsed.path.endswith("/candles"):
            start, end, limit = int(query["start"]), int(query["end"]), int(query["limit"])
            assert limit <= MAX_CANDLES and start % HOUR == 0 and end % HOUR == 0
            rows = [[ts, "100", "101", "99", "100.5", "2"] for ts in range(start, end, HOUR) if ts not in self.missing]
            rows = sorted(rows, reverse=True)[:limit]
            return 200, headers, json.dumps(rows).encode()
        if parsed.path.endswith("/book"):
            return 200, headers, json.dumps({"market": "BTC-EUR", "nonce": 1, "bids": [["99.5", "1.5"], ["99", "2"]],
                                             "asks": [["100.5", "0.7"]]}).encode()
        return 200, headers, json.dumps({"time": int(self.clock() * 1000)}).encode()


def client(now=T0 + 5000 * HOUR, **kw):
    clock = Clock(now)
    fake = FakeBitvavo(clock, **kw)
    return BitvavoPublic(http=fake, clock=clock, sleep=clock.sleep), fake, clock


def test_candles_are_requested_as_an_aligned_window_and_returned_ascending_as_decimals():
    src, fake, _ = client()
    rows = src.fetch_candles("BTC/EUR", "1h", T0 + 1, 5000)                 # nicht auf dem Raster, mehr als erlaubt
    path, query = fake.calls[0]
    assert path == "/v2/BTC-EUR/candles"
    assert query == {"interval": "1h", "limit": "1440", "start": str(T0 + HOUR), "end": str(T0 + HOUR + 1440 * HOUR)}
    assert len(rows) == 1440 and [c.ts for c in rows] == sorted(c.ts for c in rows) and rows[0].ts == T0 + HOUR
    assert rows[0] == Candle(T0 + HOUR, D("100"), D("101"), D("99"), D("100.5"), D("2"))
    assert isinstance(rows[0].close, D)


def test_open_candle_is_never_returned():
    src, fake, _ = client(now=T0 + 10 * HOUR + 1234)
    rows = src.fetch_candles("BTC/EUR", "1h", T0, 1440)
    assert [c.ts for c in rows] == [T0 + i * HOUR for i in range(10)]         # die elfte laeuft noch
    assert fake.calls[0][1]["end"] == str(T0 + 10 * HOUR)
    assert src.fetch_candles("BTC/EUR", "1h", T0 + 10 * HOUR, 5) == [] and len(fake.calls) == 1   # nichts Abgeschlossenes: keine Anfrage


def test_missing_intervals_stay_missing_they_mean_no_trade():
    gone = {T0 + 3 * HOUR, T0 + 4 * HOUR}
    src, _, _ = client(missing=gone)
    rows = src.fetch_candles("XRP/USDC", "1h", T0, 10)
    assert len(rows) == 8 and not gone & {c.ts for c in rows}


def test_unknown_interval_and_market_format_are_rejected():
    src, fake, _ = client()
    with pytest.raises(ValueError, match="Intervall"):
        src.fetch_candles("BTC/EUR", "3h", T0, 10)
    with pytest.raises(ValueError, match="BASIS/QUOTE"):
        src.fetch_candles("BTCEUR", "1h", T0, 10)
    assert to_bitvavo("XRP/USDC") == "XRP-USDC" and fake.calls == []
    with pytest.raises(ValueError):
        BitvavoPublic(max_limit=2000)


def test_client_waits_before_the_rate_limit_is_used_up():
    src, fake, clock = client(limit=203)
    src.fetch_candles("BTC/EUR", "1h", T0, 10)          # Rest 202: ueber der Reserve
    src.fetch_candles("BTC/EUR", "1h", T0, 10)          # Rest 201
    assert clock.slept == []
    src.fetch_candles("BTC/EUR", "1h", T0, 10)          # Rest 200 = Reserve ...
    assert clock.slept == [] and src.remaining == 200
    src.fetch_candles("BTC/EUR", "1h", T0, 10)          # ... darum wird VOR dieser Anfrage bis zum Zuruecksetzen gewartet
    assert clock.slept == [30.5] and len(fake.calls) == 4


def test_blocked_client_stops_instead_of_hammering():
    src, fake, clock = client()
    fake.fail = [(429, b'{"errorCode":105,"error":"Rate limit exceeded"}')]
    with pytest.raises(SourceError, match="gesperrt"):
        src.fetch_candles("BTC/EUR", "1h", T0, 10)
    assert len(fake.calls) == 1 and clock.slept == []


def test_server_errors_and_lost_connections_are_retried_then_reported():
    src, fake, clock = client()
    fake.fail = [(503, b"down"), ConnectionResetError("weg")]
    assert len(src.fetch_candles("BTC/EUR", "1h", T0, 10)) == 10
    assert len(fake.calls) == 3 and clock.slept == [1, 2]
    fake.fail = [(500, b"x")] * 4
    with pytest.raises(SourceError, match="nicht abrufbar nach 4 Versuchen"):
        src.fetch_candles("BTC/EUR", "1h", T0, 10)
    fake.fail = [(400, b'{"errorCode":205,"error":"market parameter is invalid."}')]
    with pytest.raises(SourceError, match="abgelehnt"):
        src.fetch_candles("XXX/EUR", "1h", T0, 10)


def test_malformed_candles_are_an_error_not_a_guess():
    src, fake, _ = client()
    fake.fail = [(200, b'[[1700002800000, "1", "2"]]')]
    with pytest.raises(SourceError, match="unerwartete Kerze"):
        src.fetch_candles("BTC/EUR", "1h", T0, 10)
    fake.fail = [(200, b'{"error": "x"}')]
    with pytest.raises(SourceError, match="unerwartete Antwort"):
        src.fetch_candles("BTC/EUR", "1h", T0, 10)


def test_order_book_is_decimal_and_best_first():
    src, fake, _ = client()
    book = src.fetch_order_book("BTC/EUR", 5000)
    assert fake.calls[0] == ("/v2/BTC-EUR/book", {"depth": "1000"})
    assert book == {"bids": [[D("99.5"), D("1.5")], [D("99"), D("2")]], "asks": [[D("100.5"), D("0.7")]]}


# --- Laden und Regel "keine Kerze = kein Handel" ------------------------------

def test_download_pages_with_1440_and_treats_missing_candles_as_no_trade(conn):
    gone = {T0 + i * HOUR for i in list(range(100, 105)) + list(range(2000, 2030)) + list(range(2870, 2890))}
    src, fake, _ = client(missing=gone)
    store = CandleStore(conn, full_access="ingest")
    res = download_history(src, store, "XRP/USDC", "1h", T0, T0 + 4000 * HOUR)
    assert res.fetched == 4000 - len(gone) and res.pages == 3
    assert all(int(q["limit"]) == 1440 for _, q in fake.calls)
    assert res.report.ok                                             # fehlende Kerzen sind beim Laden kein Fehler
    assert res.report.missing == len(gone) and res.report.max_gap == 30
    assert any("Intervalle ohne Handel" in w and "laengste Pause 30" in w for w in res.report.warnings)
    stored = json.loads(conn.execute("SELECT report_json FROM data_quality_reports").fetchone()[0])
    assert stored["missing"] == len(gone) and stored["ok"] is True


def test_download_report_with_outliers_can_be_stored(conn):
    """Echte Daten (XRP/EUR, 2019 bis 2026) haben Kurssprungs-Ausreisser: der Bericht muss sich speichern lassen."""
    from trady.intelligence.sources import SyntheticSource

    class Jumpy(SyntheticSource):
        def fetch_candles(self, market, timeframe, since, limit):
            rows = super().fetch_candles(market, timeframe, since, limit)
            return [Candle(c.ts, c.open, c.high * 3, c.low, c.close * 2, c.volume) if c.ts == T0 + 50 * HOUR else c for c in rows]

    res = download_history(Jumpy(start=T0, end=T0 + 200 * HOUR), CandleStore(conn, full_access="ingest"), "BTC/EUR", "1h",
                           T0, T0 + 200 * HOUR)
    assert len(res.report.outliers) == 2 and conn.execute("SELECT COUNT(*) FROM data_quality_reports").fetchone()[0] == 1


@pytest.mark.parametrize("timeframe, hours, bars", [("1h", 8, 8), ("15m", 8, 32), ("1m", 8, 480), ("1d", 8, 0), ("1h", 2, 2), ("4h", 24, 6)])
def test_allowed_gap_is_a_time_span_not_a_candle_count(timeframe, hours, bars):
    assert allowed_gap_bars(timeframe, hours) == bars


def test_dataset_fills_no_trade_pauses_up_to_the_limit_and_refuses_longer_ones_with_a_usable_start(conn):
    gone = {T0 + i * HOUR for i in list(range(300, 320)) + list(range(900, 908))}           # 20 h Pause, spaeter 8 h Pause
    src, _, _ = client(missing=gone, now=T0 + 9000 * HOUR)
    store = CandleStore(conn, full_access="ingest")
    download_history(src, store, "XRP/USDC", "1h", T0, T0 + 9000 * HOUR)
    guard, research = HoldoutGuard(conn), CandleStore(conn)
    with pytest.raises(DataQualityError) as err:
        load_dataset(research, "bitvavo", ["XRP/USDC"], "1h", guard, max_gap_bars=allowed_gap_bars("1h", 8))
    assert "Luecke von 20 Kerzen" in str(err.value)
    from trady.core.models import iso
    assert f"Letzte zu lange Handelspause endet {iso(T0 + 320 * HOUR)}" in str(err.value)
    data = load_dataset(research, "bitvavo", ["XRP/USDC"], "1h", guard, start=T0 + 320 * HOUR,
                        max_gap_bars=allowed_gap_bars("1h", 8))
    assert data.start == T0 + 320 * HOUR and data.filled == {"XRP/USDC": 8}
    filled = [c for c in data.candles["XRP/USDC"] if T0 + 900 * HOUR <= c.ts < T0 + 908 * HOUR]
    assert len(filled) == 8 and all(c.volume == 0 and c.open == c.high == c.low == c.close == D("100.5") for c in filled)
    # ohne Angabe gilt dieselbe Regel (8 Stunden), eine engere Grenze lehnt die 8-Stunden-Pause ab
    assert load_dataset(research, "bitvavo", ["XRP/USDC"], "1h", guard, start=T0 + 320 * HOUR).filled == {"XRP/USDC": 8}
    with pytest.raises(DataQualityError, match="Luecke von 8 Kerzen"):
        load_dataset(research, "bitvavo", ["XRP/USDC"], "1h", guard, start=T0 + 320 * HOUR, max_gap_bars=3)
