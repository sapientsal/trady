from decimal import Decimal as D
import pytest

from tests.conftest import DAY, HOUR, T0, T1, make_candles
from trady.intelligence.dataset import DataQualityError, HoldoutError, HoldoutGuard, load_dataset, months_before
from trady.intelligence.download import download_history
from trady.intelligence.quality import check_candles, fill_small_gaps
from trady.intelligence.sources import CcxtSource, SourceError, SyntheticSource
from trady.core.models import Candle, from_ms


# --- Quellen -----------------------------------------------------------------

class FakeCcxt:
    def __init__(self, rows, fail=0):
        self.rows, self.fail, self.calls = rows, fail, 0

    def fetch_ohlcv(self, market, timeframe, since=None, limit=None):
        self.calls += 1
        if self.fail > 0:
            self.fail -= 1
            raise ConnectionError("Netz weg")
        return [r for r in self.rows if r[0] >= since][:limit]


def test_ccxt_source_drops_open_candle_and_sorts():
    rows = [[T0 + 2 * HOUR, 3, 3, 3, 3, 1], [T0, 1, 1, 1, 1, 1], [T0 + HOUR, 2, 2, 2, 2, 1]]
    # Uhr steht mitten in der dritten Kerze: sie ist noch offen
    src = CcxtSource("bitvavo", client=FakeCcxt(rows), clock=lambda: (T0 + 2.5 * HOUR) / 1000)
    got = src.fetch_candles("BTC/EUR", "1h", T0, 100)
    assert [c.ts for c in got] == [T0, T0 + HOUR]


def test_ccxt_source_retries_then_reports_error():
    slept = []
    src = CcxtSource("bitvavo", client=FakeCcxt([[T0, 1, 1, 1, 1, 1]], fail=2), sleep=slept.append,
                     clock=lambda: (T0 + DAY) / 1000)
    assert len(src.fetch_candles("BTC/EUR", "1h", T0, 10)) == 1
    assert len(slept) == 2
    src = CcxtSource("bitvavo", client=FakeCcxt([], fail=99), sleep=lambda s: None, retries=3)
    with pytest.raises(SourceError):
        src.fetch_candles("BTC/EUR", "1h", T0, 10)


def test_synthetic_source_is_deterministic_and_valid(synthetic):
    a = synthetic.fetch_candles("BTC/EUR", "1d", T0, 500)
    b = SyntheticSource(start=T0, end=T1, seed=7).fetch_candles("BTC/EUR", "1d", T0, 500)
    assert a == b and len(a) == 500
    assert check_candles(a, "BTC/EUR", "1d").ok


# --- Download ----------------------------------------------------------------

def test_download_loads_all_pages_and_is_complete(store, synthetic):
    res = download_history(synthetic, store, "BTC/EUR", "1h", T0, T1)
    expected = (T1 - T0) // HOUR
    assert res.fetched == expected == store.span("synthetic", "BTC/EUR", "1h")[2]
    assert res.pages >= expected / 500
    assert res.report.ok and res.report.coverage == 1.0 and not res.report.gaps
    assert store.conn.execute("SELECT ok FROM data_quality_reports").fetchone()[0] == 1


def test_download_resumes_without_refetching(store, synthetic):
    mid = T0 + 300 * DAY
    download_history(synthetic, store, "BTC/EUR", "1d", T0, mid)
    calls = synthetic.calls
    res = download_history(synthetic, store, "BTC/EUR", "1d", T0, T1)
    assert res.fetched == (T1 - mid) // DAY
    assert synthetic.calls - calls <= 2
    assert res.report.coverage == 1.0


def test_download_refresh_backfills_a_late_candle(store, synthetic):
    """Eine Kerze, die die Boerse erst nachtraeglich liefert, wird beim naechsten Lauf nachgetragen."""
    mid = T0 + 300 * DAY
    late = mid - 2 * DAY

    class Late:
        name, max_limit = synthetic.name, synthetic.max_limit
        hide = True

        def fetch_candles(self, market, timeframe, since, limit):
            return [c for c in synthetic.fetch_candles(market, timeframe, since, limit) if not (self.hide and c.ts == late)]

    source = Late()
    download_history(source, store, "BTC/EUR", "1d", T0, mid)
    assert late not in {c.ts for c in store.load("synthetic", "BTC/EUR", "1d")}
    source.hide = False
    download_history(source, store, "BTC/EUR", "1d", T0, mid + DAY)             # ohne Nachladen bleibt das Loch
    assert late not in {c.ts for c in store.load("synthetic", "BTC/EUR", "1d")}
    res = download_history(source, store, "BTC/EUR", "1d", T0, mid + 2 * DAY, refresh_bars=5)
    assert late in {c.ts for c in store.load("synthetic", "BTC/EUR", "1d")}
    assert res.report.missing == 0


def test_download_continues_over_empty_pages_and_reports_gap(store):
    # 30 Tage ohne Daten: mehr als eine Seite (max_limit=10)
    hole = {T0 + i * DAY for i in range(50, 80)}
    src = SyntheticSource(start=T0, end=T0 + 200 * DAY, max_limit=10, drop={"BTC/EUR": hole})
    res = download_history(src, store, "BTC/EUR", "1d", T0, T0 + 200 * DAY)
    assert res.fetched == 170
    # Bitvavo-Regel: eine fehlende Kerze heisst "kein Handel". Beim Laden ist das kein Fehler, aber es steht im Bericht.
    # Ob ein Backtest so eine Pause vertraegt, entscheidet load_dataset (siehe test_bitvavo_public.py).
    assert res.report.ok and any("laengste Pause 30" in w for w in res.report.warnings)
    assert res.report.max_gap == 30 and res.report.missing == 30


def test_download_detects_missing_tail(store):
    src = SyntheticSource(start=T0, end=T0 + 100 * DAY)
    res = download_history(src, store, "BTC/EUR", "1d", T0, T0 + 120 * DAY)
    assert not res.report.ok and res.report.gaps[-1][2] == 20
    assert "Daten enden 20 Kerzen vor dem angeforderten Ende" in res.report.errors
    assert download_history(src, store, "BTC/EUR", "1d", T0, T0 + 103 * DAY, resume=False).report.ok     # 3 Kerzen: Handelspause


# --- Qualitaet ---------------------------------------------------------------

def test_quality_finds_gap_outlier_and_broken_candle():
    candles = make_candles([100, 101, 102, 103, 180, 181, 182])
    del candles[2]
    c = candles[-1]
    candles[-1] = Candle(c.ts, c.open, c.close * D("0.9"), c.low, c.close, c.volume)  # Hoch unter Schluss
    rep = check_candles(candles, "BTC/EUR", "1d")
    assert rep.gaps == [(T0 + 2 * DAY, T0 + 2 * DAY, 1)]
    assert [ts for ts, _ in rep.outliers] == [T0 + 4 * DAY]
    assert rep.ohlc_errors == [c.ts]
    assert not rep.ok


def test_quality_flags_duplicates_misalignment_and_wicks():
    candles = make_candles([100, 101, 102])
    rep = check_candles(candles + [candles[-1]], "X", "1d")
    assert rep.duplicates == 1 and not rep.ok
    shifted = [Candle(c.ts + 5, c.open, c.high, c.low, c.close, c.volume) for c in candles]
    assert check_candles(shifted, "X", "1d").misaligned == 3
    c = candles[1]
    candles[1] = Candle(c.ts, c.open, c.high * 3, c.low, c.close, c.volume)
    rep = check_candles(candles, "X", "1d")
    assert len(rep.wick_outliers) == 1 and rep.ok and rep.warnings


def test_quality_empty_is_error():
    assert not check_candles([], "X", "1d").ok


def test_fill_small_gaps_uses_only_previous_close():
    candles = make_candles([100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111])
    del candles[2:4]      # kleine Luecke (2)
    del candles[3:7]      # grosse Luecke (4) bleibt offen
    filled, n = fill_small_gaps(candles, "1d", max_gap_bars=3)
    assert n == 2
    for c in filled[2:4]:
        assert (c.open, c.high, c.low, c.close, c.volume) == (101, 101, 101, 101, 0.0)
    assert check_candles(filled, "X", "1d", max_gap_bars=3).max_gap == 4


# --- Unberuehrter Datensatz --------------------------------------------------

def test_months_before():
    assert from_ms(months_before(T1, 6)).strftime("%Y-%m-%d") == "2023-07-01"
    assert from_ms(months_before(T0 + 30 * DAY, 2)).strftime("%Y-%m-%d") == "2021-11-30"   # 31. Januar minus 2 Monate: letzter Novembertag


@pytest.fixture
def loaded(store, synthetic):
    for m in ("BTC/EUR", "ETH/EUR"):
        download_history(synthetic, store, m, "1d", T0, T1)
    return store


def test_dev_dataset_never_contains_holdout(loaded, conn):
    guard = HoldoutGuard(conn, months=6)
    ds = load_dataset(loaded, "synthetic", ["BTC/EUR", "ETH/EUR"], "1d", guard)
    h_start, h_end = guard.boundary()
    assert h_end == T1 and from_ms(h_start).strftime("%Y-%m-%d") == "2023-07-01"
    assert ds.end == h_start
    assert all(c.ts < h_start for cs in ds.candles.values() for c in cs)


def test_holdout_boundary_does_not_move_with_new_data(loaded, conn):
    guard = HoldoutGuard(conn)
    load_dataset(loaded, "synthetic", ["BTC/EUR"], "1d", guard)
    before = guard.boundary()
    later = SyntheticSource(start=T0, end=T1 + 90 * DAY)
    download_history(later, loaded, "BTC/EUR", "1d", T0, T1 + 90 * DAY)
    ds = load_dataset(loaded, "synthetic", ["BTC/EUR"], "1d", guard)
    assert guard.boundary() == before and ds.end == before[0]


def test_holdout_can_be_used_exactly_once_per_strategy(loaded, conn):
    guard = HoldoutGuard(conn)
    load_dataset(loaded, "synthetic", ["BTC/EUR"], "1d", guard)
    with pytest.raises(HoldoutError):
        load_dataset(loaded, "synthetic", ["BTC/EUR"], "1d", guard, segment="holdout")
    ds = load_dataset(loaded, "synthetic", ["BTC/EUR"], "1d", guard, segment="holdout",
                      strategy="sma", variant_key="sma|50,200")
    h_start, h_end = guard.boundary()
    assert ds.start == h_start and ds.end == h_end and ds.segment == "holdout"
    with pytest.raises(HoldoutError):
        load_dataset(loaded, "synthetic", ["BTC/EUR"], "1d", guard, segment="holdout",
                     strategy="sma", variant_key="sma|20,100")
    events = [r[0] for r in conn.execute("SELECT event FROM audit_log")]
    assert events == ["holdout_pinned", "holdout_used"]


def test_dataset_refuses_bad_data(store, conn):
    hole = {T0 + i * DAY for i in range(50, 80)}
    src = SyntheticSource(start=T0, end=T1, drop={"BTC/EUR": hole})
    download_history(src, store, "BTC/EUR", "1d", T0, T1)
    with pytest.raises(DataQualityError):
        load_dataset(store, "synthetic", ["BTC/EUR"], "1d", HoldoutGuard(conn))


def test_dataset_fills_small_gaps_and_reports(store, conn):
    src = SyntheticSource(start=T0, end=T1, drop={"BTC/EUR": {T0 + 10 * DAY, T0 + 11 * DAY}})
    download_history(src, store, "BTC/EUR", "1d", T0, T1)
    ds = load_dataset(store, "synthetic", ["BTC/EUR"], "1d", HoldoutGuard(conn), max_gap_bars=3)
    assert ds.filled["BTC/EUR"] == 2
    assert ds.candles["BTC/EUR"][10].volume == 0.0
