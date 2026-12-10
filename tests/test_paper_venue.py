"""Paper-Boerse: Regeln des Backtests, Zustand uebersteht einen Neustart."""

import uuid
from decimal import Decimal as D

import pytest

from trady.core.costs import CostModel, market_fill_price, stop_fill_price
from trady.core.models import Candle, Side
from trady.trading.exchange.paper_venue import PaperVenue
from trady.trading.exchange.venue import CANCELED, FILLED, NEW

M = "BTC/EUR"
COSTS = CostModel(maker_fee=D("0.0015"), taker_fee=D("0.0025"), slippage=D("0.0005"), half_spread=D("0.0003"),
                  limit_through=D("0.0002"))


def cid():
    return str(uuid.uuid4())


def venue(conn, mode="paper"):
    v = PaperVenue(conn, COSTS, mode=mode)
    return v


def bar(o, h, l, c):
    return Candle(0, D(o), D(h), D(l), D(c), D(1))


def test_market_order_uses_backtest_price_and_fee(conn):
    v = venue(conn)
    v.deposit("EUR", 1000)
    v.set_price(M, 100)
    o = v.place(M, Side.BUY, "market", client_order_id=cid(), operator_id=1, amount=D("2"))
    price = market_fill_price(D(100), True, COSTS)
    assert o.status == FILLED and o.fills[0].price == price
    assert o.fills[0].fee == D(2) * price * COSTS.taker_fee


def test_set_price_alone_never_triggers_stops_or_limits(conn):
    v = venue(conn)
    v.deposit("BTC", 1)
    v.deposit("EUR", 1000)
    v.set_price(M, 100)
    stop = v.place(M, Side.SELL, "stopLoss", client_order_id=cid(), operator_id=1, amount=D(1), trigger_price=D(90))
    lim = v.place(M, Side.BUY, "limit", client_order_id=cid(), operator_id=1, amount=D(1), price=D(95))
    v.set_price(M, 50)
    assert v.get_order(M, stop.client_order_id).open and v.get_order(M, lim.client_order_id).open


def test_stop_fills_like_the_backtest_including_gap(conn):
    v = venue(conn)
    v.deposit("BTC", 2)
    v.set_price(M, 100)
    a = v.place(M, Side.SELL, "stopLoss", client_order_id=cid(), operator_id=1, amount=D(1), trigger_price=D(90))
    v.apply_bar(M, bar(95, 96, 89, 92))
    assert v.get_order(M, a.client_order_id).fills[0].price == stop_fill_price(D(90), bar(95, 96, 89, 92), COSTS)
    b = v.place(M, Side.SELL, "stopLoss", client_order_id=cid(), operator_id=1, amount=D(1), trigger_price=D(90))
    v.apply_bar(M, bar(80, 85, 79, 84))                           # Kursluecke: Eroeffnung unter dem Stop
    assert v.get_order(M, b.client_order_id).fills[0].price == market_fill_price(D(80), False, COSTS)


def test_limit_needs_to_trade_through(conn):
    v = venue(conn)
    v.deposit("EUR", 1000)
    v.set_price(M, 100)
    o = v.place(M, Side.BUY, "limit", client_order_id=cid(), operator_id=1, amount=D(1), price=D(95))
    v.apply_bar(M, bar(100, 101, 95, 99))                         # beruehrt, nicht durch
    assert v.get_order(M, o.client_order_id).status == NEW
    v.apply_bar(M, bar(99, 100, D("94.9"), 98))
    got = v.get_order(M, o.client_order_id)
    assert got.status == FILLED and got.fills[0].price == D(95)
    assert got.fills[0].fee == D(95) * COSTS.maker_fee


def test_stops_are_checked_before_limits_on_the_same_bar(conn):
    v = venue(conn)
    v.deposit("BTC", 2)
    v.set_price(M, 100)
    lim = v.place(M, Side.SELL, "limit", client_order_id=cid(), operator_id=1, amount=D(1), price=D(110))
    stop = v.place(M, Side.SELL, "stopLoss", client_order_id=cid(), operator_id=1, amount=D(1), trigger_price=D(90))
    made = v.apply_bar(M, bar(100, 115, 85, 100))
    assert [f.client_order_id for f in made] == [stop.client_order_id, lim.client_order_id]
    assert v.price(M) == D(100)


def test_state_survives_a_restart(conn):
    v = venue(conn)
    v.deposit("EUR", 1000)
    v.set_price(M, 100)
    bought = v.place(M, Side.BUY, "market", client_order_id=cid(), operator_id=1, amount=D(1))
    stop = v.place(M, Side.SELL, "stopLoss", client_order_id=cid(), operator_id=1, amount=bought.filled,
                   trigger_price=D(90))
    lim = v.place(M, Side.BUY, "limit", client_order_id=cid(), operator_id=1, amount=D(1), price=D(80))
    before = (v.balances(), v.open_orders(M), v.fills(M))
    again = venue(conn)
    assert (again.balances(), again.open_orders(M), again.fills(M)) == before
    assert again.price(M) == D(100)
    assert again._free("EUR") == v._free("EUR") and again._free("BTC") == 0
    # neue IDs nach dem Neustart kollidieren nicht mit alten
    again.cancel(M, lim.client_order_id, operator_id=1)
    again.apply_bar(M, bar(95, 96, 85, 88))
    got = again.get_order(M, stop.client_order_id)
    assert got.status == FILLED
    ids = [f.fill_id for f in again.fills(M)]
    assert len(ids) == len(set(ids))
    assert venue(conn).get_order(M, lim.client_order_id).status == CANCELED


def test_modes_and_accounts_are_separate(conn):
    paper, dev = venue(conn, "paper"), venue(conn, "dev")
    paper.deposit("EUR", 5)
    assert dev.balances() == {} and venue(conn, "paper").balances() == {"EUR": D(5)}
    with pytest.raises(ValueError):
        PaperVenue(conn, COSTS, mode="live")


def test_two_processes_share_one_exchange(conn):
    from trady.core import db
    other = db.connect()
    try:
        a, b = venue(conn), PaperVenue(other, COSTS, mode="paper")
        a.deposit("EUR", 1000)
        a.set_price(M, 100)
        o = b.place(M, Side.BUY, "limit", client_order_id=cid(), operator_id=1, amount=D(1), price=D(90))
        assert [x.client_order_id for x in a.open_orders(M)] == [o.client_order_id]
        a.cancel(M, o.client_order_id, operator_id=1)              # a sieht die Order von b und storniert sie
        b.set_price(M, 120)                                         # b ueberschreibt die Stornierung nicht
        assert b.open_orders(M) == [] and a.price(M) == D(120)
    finally:
        other.close()
