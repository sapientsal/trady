import pytest

from trady.intelligence.spread import CcxtOrderBook, analyze, compare_quotes, impact, record_sample


class FakeBook:
    name = "fake"

    def __init__(self, books):
        self.books = books

    def fetch_order_book(self, market, depth=25):
        return self.books[market]


def book(mid, spread, size=1.0):
    half = mid * spread / 2
    return {"bids": [[mid - half, size], [mid - 2 * half, size]], "asks": [[mid + half, size], [mid + 2 * half, size]]}


def test_impact_walks_the_book():
    asks = [[101.0, 1.0], [102.0, 1.0]]
    assert impact(asks, 50.5, 100.0) == pytest.approx(0.01)
    # 101 auf Stufe 1, 102 auf Stufe 2: Durchschnittspreis 101.5
    assert impact(asks, 203.0, 100.0) == pytest.approx(0.015, rel=1e-3)
    assert impact(asks, 1000.0, 100.0) is None


def test_record_rejects_empty_or_crossed_book(conn):
    src = FakeBook({"A": {"bids": [], "asks": [[1, 1]]}, "B": {"bids": [[2, 1]], "asks": [[1, 1]]}})
    assert not record_sample(conn, src, "A")
    assert not record_sample(conn, src, "B")
    assert conn.execute("SELECT COUNT(*) FROM spread_samples").fetchone()[0] == 0


def test_analyze_and_choose_cheaper_quote(conn):
    # USDC: enger Spread, niedrige Gebuehr. EUR: weiter Spread, hoehere Gebuehr.
    src = FakeBook({"BTC/USDC": book(50_000, 0.0004), "BTC/EUR": book(46_000, 0.0010)})
    for ts in range(5):
        assert record_sample(conn, src, "BTC/USDC", ts=ts)
        assert record_sample(conn, src, "BTC/EUR", ts=ts)
    usdc = analyze(conn, "fake", "BTC/USDC", taker_fee=0.0005)
    eur = analyze(conn, "fake", "BTC/EUR", taker_fee=0.0025)
    assert usdc.samples == 5 and usdc.mean_spread == pytest.approx(0.0004)
    assert usdc.round_trip_cost == pytest.approx(2 * (0.0005 + 0.0002))
    assert eur.round_trip_cost == pytest.approx(2 * (0.0025 + 0.0005))
    best, costs = compare_quotes({"USDC": [usdc], "EUR": [eur]})
    assert best == "USDC" and costs["USDC"] < costs["EUR"]


def test_thin_book_gives_no_recommendation(conn):
    src = FakeBook({"XRP/USDC": book(0.5, 0.001, size=10)})  # nur ~10 USDC Tiefe
    record_sample(conn, src, "XRP/USDC", ts=1)
    stats = analyze(conn, "fake", "XRP/USDC", taker_fee=0.0005, order_notional=250)
    assert stats.thin_book_share == 1.0 and stats.round_trip_cost is None
    assert compare_quotes({"USDC": [stats]}) == (None, {})
    assert analyze(conn, "fake", "ETH/USDC", taker_fee=0.0005) is None


def test_ccxt_order_book_adapter():
    class Client:
        def fetch_order_book(self, market, depth):
            return {"bids": [["99", "1", 3]], "asks": [["101", "2"]]}

    assert CcxtOrderBook(client=Client()).fetch_order_book("BTC/EUR") == {"bids": [[99.0, 1.0]], "asks": [[101.0, 2.0]]}
