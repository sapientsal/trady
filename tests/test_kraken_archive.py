"""Krakens Kerzen-Archiv: unveraendert ablegen, pruefen, nichts glaetten, Stichprobe gegen die Handelshistorie."""

import hashlib
import json
import zipfile
from decimal import Decimal as D

import pytest

from trady.intelligence import kraken_archive as ka
from trady.intelligence.sources import SourceError
from trady.intelligence.store import CandleStore

HOUR = 3_600_000
T0 = 1_600_000_000 // 3600 * 3600          # Sekunden, auf Stundenraster


def csv(rows):
    return "".join(",".join(str(x) for x in r) + "\n" for r in rows).encode()


def hourly(n=48, skip=()):
    return [(T0 + i * 3600, "100.5", "101.0", "99.5", "100.0", "1.25000000", 7) for i in range(n) if i not in skip]


def test_parse_reads_decimals_and_seconds():
    parsed = ka.parse_csv(csv(hourly(3)), "1h")
    c = parsed.candles[1]
    assert (c.ts, c.open, c.high, c.low, c.close, c.volume) == ((T0 + 3600) * 1000, D("100.5"), D("101.0"), D("99.5"), D("100.0"), D("1.25"))
    assert parsed.trades[c.ts] == 7 and parsed.conflicting_duplicates == 0


@pytest.mark.parametrize("line", ["1,2,3", "x,1,1,1,1,1,1", "1600000000,1,NaN,1,1,1,1", "1600000000,1,1,1,1,1,1.5"])
def test_parse_refuses_a_broken_line(line):
    with pytest.raises(ka.ArchiveError, match="Zeile 1"):
        ka.parse_csv(line.encode(), "1h")


def test_import_stores_the_file_unchanged_with_checksum(conn, tmp_path):
    data = csv(hourly(48, skip={10, 11}))
    store = CandleStore(conn, full_access="ingest")
    res = ka.import_member(conn, store, archive="A.zip", archive_sha256="ab" * 32, market="BTC/EUR", minutes=60, data=data,
                           dest_dir=tmp_path)
    digest = hashlib.sha256(data).hexdigest()
    row = conn.execute("SELECT name, sha256, bytes, market, timeframe, n_rows, usable, stored_path, archive_sha256 FROM source_files").fetchone()
    assert row[:7] == ("XBTEUR_60.csv", digest, len(data), "BTC/EUR", "1h", 46, True) and row[8] == "ab" * 32
    assert open(row[7], "rb").read() == data and res.sha256 == digest and res.usable
    # Handelspause ist eine Angabe, kein Fehler, und wird nicht aufgefuellt
    assert res.report.missing == 2 and len(store.load("kraken", "BTC/EUR", "1h")) == 46
    assert any("ohne Handel" in w for w in res.report.warnings)
    assert conn.execute("SELECT ok FROM data_quality_reports WHERE exchange = 'kraken'").fetchone()[0] == 1
    # derselbe Inhalt noch einmal: kein zweiter Eintrag
    again = ka.import_member(conn, store, archive="A.zip", archive_sha256="ab" * 32, market="BTC/EUR", minutes=60, data=data,
                             dest_dir=tmp_path)
    assert again.already_known and conn.execute("SELECT COUNT(*) FROM source_files").fetchone()[0] == 1


def test_stored_file_is_never_overwritten(conn, tmp_path):
    store = CandleStore(conn, full_access="ingest")
    kw = dict(archive="A.zip", archive_sha256="ab" * 32, market="BTC/EUR", minutes=60, dest_dir=tmp_path)
    ka.import_member(conn, store, data=csv(hourly(24)), **kw)
    with pytest.raises(ka.ArchiveError, match="nie ueberschrieben"):
        ka.import_member(conn, store, data=csv(hourly(25)), **kw)


@pytest.mark.parametrize("rows, text", [
    (hourly(5) + [(T0 + 2 * 3600, "1", "2", "1", "2", "1", 1)], "nicht aufsteigend"),                         # Zeit laeuft zurueck
    (hourly(5)[:3] + [(T0 + 2 * 3600, "100.5", "101.0", "99.5", "100.0", "1.25000000", 7)] + hourly(5)[3:], "doppelt"),
    (hourly(5)[:3] + [(T0 + 2 * 3600, "1", "2", "1", "2", "1", 1)] + hourly(5)[3:], "unterschiedlichem Inhalt"),
    (hourly(5) + [(T0 + 5 * 3600 + 60, "100", "101", "99", "100", "1", 1)], "Raster"),
    (hourly(5) + [(T0 + 5 * 3600, "100", "99", "101", "100", "1", 1)], "unmoeglichen Werten"),
])
def test_bad_file_is_reported_and_gives_no_candles(conn, tmp_path, rows, text):
    store = CandleStore(conn, full_access="ingest")
    res = ka.import_member(conn, store, archive="A.zip", archive_sha256="cd" * 32, market="ETH/EUR", minutes=60,
                           data=csv(rows), dest_dir=tmp_path)
    assert not res.usable and not res.report.ok, res.report.summary()
    assert text.lower() in " ".join(res.report.errors).lower(), res.report.errors
    assert store.load("kraken", "ETH/EUR", "1h") == []                       # nichts geglaettet, nichts uebernommen
    usable, note = conn.execute("SELECT usable, note FROM source_files").fetchone()
    assert usable is False and "nicht bestanden" in note                     # die Datei selbst ist trotzdem abgelegt


def test_outlier_is_reported(conn, tmp_path):
    rows = hourly(5) + [(T0 + 5 * 3600, "100", "200", "100", "200", "1", 1)]
    res = ka.import_member(conn, CandleStore(conn, full_access="ingest"), archive="A.zip", archive_sha256="cd" * 32,
                           market="XRP/EUR", minutes=60, data=csv(rows), dest_dir=tmp_path)
    assert len(res.report.outliers) == 1


def test_import_archive_takes_all_timeframes_and_needs_every_file(conn, tmp_path):
    path = tmp_path / "K.zip"
    with zipfile.ZipFile(path, "w") as z:
        for pair in ka.PAIRS.values():
            for minutes in ka.INTERVALS:
                step = minutes * 60
                z.writestr(f"{pair}_{minutes}.csv", csv([(T0 // step * step + i * step, "1", "2", "1", "2", "1", 1) for i in range(30)]))
        z.writestr("XBTUSD_60.csv", csv(hourly(3)))
    store = CandleStore(conn, full_access="ingest")
    out = ka.import_archive(conn, store, path, tmp_path / "raw", archive_sha256="ef" * 32, log=lambda s: None)
    assert len(out) == 21 and all(r.usable for r in out)
    assert {r.timeframe for r in out} == {"1m", "5m", "15m", "1h", "4h", "12h", "1d"}
    assert conn.execute("SELECT COUNT(*) FROM source_files").fetchone()[0] == 21
    assert conn.execute("SELECT COUNT(DISTINCT market) FROM candles WHERE exchange = 'kraken'").fetchone()[0] == 3
    with zipfile.ZipFile(tmp_path / "L.zip", "w") as z:
        z.writestr("XBTEUR_1.csv", csv(hourly(3)))
    with pytest.raises(ka.ArchiveError, match="fehlt im Archiv"):
        ka.import_archive(conn, store, tmp_path / "L.zip", tmp_path / "raw2", archive_sha256="ef" * 32, log=lambda s: None)


def test_kraken_candles_are_research_data():
    from trady.intelligence.frozen import source_level
    assert source_level("kraken", "bitvavo") == "research"


# --- Stichprobe gegen die Handelshistorie ---------------------------------------

TRADES = [(T0 * 1000 + 1_000, D("100"), D("0.5")), (T0 * 1000 + 30_000, D("103"), D("0.25")),
          (T0 * 1000 + 59_999, D("99"), D("1")), (T0 * 1000 + 3 * 60_000, D("101"), D("2"))]


def test_candles_from_trades():
    candles, counts = ka.candles_from_trades(TRADES, "1m")
    assert [(c.ts, c.open, c.high, c.low, c.close, c.volume) for c in candles] == [
        (T0 * 1000, D("100"), D("103"), D("99"), D("99"), D("1.75")), (T0 * 1000 + 180_000, D("101"), D("101"), D("101"), D("101"), D("2"))]
    assert counts == {T0 * 1000: 3, T0 * 1000 + 180_000: 1}           # Minuten ohne Trade: keine Kerze


def test_compare_day_names_every_difference():
    good, counts = ka.candles_from_trades(TRADES, "1m")
    assert ka.compare_day("BTC/EUR", T0 * 1000, "1m", good, counts, TRADES).ok
    from trady.core.models import Candle
    bad = [Candle(good[0].ts, D("100"), D("104"), D("99"), D("99"), D("1.80")),
           Candle(T0 * 1000 + 60_000, D("1"), D("1"), D("1"), D("1"), D("1"))]
    check = ka.compare_day("BTC/EUR", T0 * 1000, "1m", bad, {good[0].ts: 4}, TRADES)
    text = "\n".join(check.differences)
    assert not check.ok and len(check.differences) == 5
    for part in ("high Archiv 104", "Umsatz Archiv 1.80", "Zahl der Trades Archiv 4", "kein Trade in der Handelshistorie",
                 "fehlt im Archiv"):
        assert part in text


def test_sample_days_is_reproducible_and_inside_the_data():
    a = ka.sample_days(10 * ka.DAY + 5, 500 * ka.DAY, 3, seed=1)
    assert a == ka.sample_days(10 * ka.DAY + 5, 500 * ka.DAY, 3, seed=1) != ka.sample_days(10 * ka.DAY + 5, 500 * ka.DAY, 3, seed=2)
    assert len(set(a)) == 3 and all(11 * ka.DAY <= d <= 498 * ka.DAY and d % ka.DAY == 0 for d in a)


class FakeKraken:
    def __init__(self, pages):
        self.pages, self.urls = list(pages), []

    def __call__(self, url):
        self.urls.append(url)
        return json.dumps(self.pages.pop(0)).encode()


def page(rows, last):
    return {"error": [], "result": {"XXBTZEUR": rows, "last": str(last)}}


def test_trades_client_pages_dedupes_and_stops_at_the_end():
    start = T0 * 1000
    sec = T0
    http = FakeKraken([
        page([["100.0", "0.5", sec - 0.5, "b", "m", "", 1], ["100.0", "0.5", sec + 1.25, "b", "m", "", 2],
              ["101.0", "0.5", sec + 2.5, "s", "l", "", 3]], (sec + 2) * 10**9 + 500_000_000),
        page([["101.0", "0.5", sec + 2.5, "s", "l", "", 3], ["102.0", "1.0", sec + 50, "b", "m", "", 4],
              ["103.0", "1.0", sec + 61, "b", "m", "", 5]], (sec + 61) * 10**9),
    ])
    client = ka.KrakenTrades(http=http, clock=lambda: 0.0, sleep=lambda s: None)
    trades = client.trades_between("XBTEUR", start, start + 60_000)
    assert trades == [(start + 1250, D("100.0"), D("0.5")), (start + 2500, D("101.0"), D("0.5")), (start + 50_000, D("102.0"), D("1.0"))]
    assert "since=" + str(start * 1_000_000 - 1) in http.urls[0] and client.requests == 2


def test_trades_client_reports_errors():
    client = ka.KrakenTrades(http=FakeKraken([{"error": ["EQuery:Unknown asset pair"]}]), clock=lambda: 0.0, sleep=lambda s: None)
    with pytest.raises(SourceError, match="Unknown asset pair"):
        client.trades_between("NOPE", 0, 1)
    client = ka.KrakenTrades(http=FakeKraken([{"error": [], "result": {"last": "1"}}]), clock=lambda: 0.0, sleep=lambda s: None)
    with pytest.raises(SourceError, match="unerwartete Antwort"):
        client.trades_between("XBTEUR", 0, 1)


# --- Abruf des Archivs (kraken-fetch) -------------------------------------------

class _Resp:
    def __init__(self, data: bytes):
        import io
        self._io = io.BytesIO(data)

    def read(self, n=-1):
        return self._io.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _server(parts: dict[str, bytes], sums_text: str | None = None, calls: list | None = None):
    import hashlib
    text = sums_text if sums_text is not None else "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in parts.items())

    def open_url(url: str):
        name = url.rsplit("/", 1)[1]
        if calls is not None:
            calls.append(name)
        return _Resp(text.encode() if name == ka.SUMS_NAME else parts[name])
    return open_url


def test_fetch_archive_verifies_parts_and_joins_them(tmp_path):
    import hashlib
    parts = {f"{ka.ARCHIVE_NAME}.part0{i}": bytes([i]) * (1000 + i) for i in range(3)}
    calls: list[str] = []
    path, digest = ka.fetch_archive(tmp_path, open_url=_server(parts, calls=calls), log=lambda _: None, chunk=256)
    whole = b"".join(parts[n] for n in sorted(parts))
    assert path.read_bytes() == whole and digest == hashlib.sha256(whole).hexdigest()
    # zweiter Abruf: vorhandene, richtige Teile werden nicht noch einmal geladen
    calls.clear()
    ka.fetch_archive(tmp_path, open_url=_server(parts, calls=calls), log=lambda _: None)
    assert calls == [ka.SUMS_NAME]


def test_fetch_archive_stops_on_a_part_with_wrong_checksum(tmp_path):
    import hashlib
    good = {f"{ka.ARCHIVE_NAME}.part00": b"a" * 100, f"{ka.ARCHIVE_NAME}.part01": b"b" * 100}
    sums = "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in good.items())
    tampered = {**good, f"{ka.ARCHIVE_NAME}.part01": b"b" * 99 + b"X"}
    with pytest.raises(ka.SourceError, match="part01: Pruefsumme"):
        ka.fetch_archive(tmp_path, open_url=_server(tampered, sums), log=lambda _: None)
    assert not (tmp_path / ka.ARCHIVE_NAME).exists()                       # kein zusammengesetztes Archiv
    assert not (tmp_path / f"{ka.ARCHIVE_NAME}.part01").exists() and not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("text", ["", "<html>Fehler</html>\n", "abc  Kraken_OHLCVT_Full.zip.part00\n",
                                  "0" * 64 + "  ../../etc/passwd\n", "0" * 64 + "  andere_datei.zip\n"])
def test_fetch_archive_refuses_an_unexpected_checksum_file(tmp_path, text):
    with pytest.raises(ka.SourceError):
        ka.fetch_archive(tmp_path, open_url=_server({}, text), log=lambda _: None)
    assert not [p for p in tmp_path.iterdir()]
