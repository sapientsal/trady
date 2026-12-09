"""Simulierte Boerse (Phase 3): Verhalten wie eine Boerse und jede einstellbare Fehlerart."""

import uuid
from decimal import Decimal as D

import pytest

from trady.core.models import Side
from trady.trading.exchange.base import MarketInfo
from trady.trading.exchange.simulated import SimulatedExchange
from trady.trading.exchange.venue import (CANCELED, FILLED, PARTIAL, VenueRateLimited, VenueRejected, VenueTimeout,
                                          VenueUnavailable, total_filled)

M = "BTC/EUR"


class Clock:
    def __init__(self):
        self.now = 1_700_000_000_000

    def __call__(self):
        return self.now


def ex(**kw):
    clock = Clock()
    x = SimulatedExchange(balances={"EUR": 1000}, slippage="0", clock=clock,
                          market_info={M: MarketInfo(M, min_qty="0.0001", min_notional="5")}, **kw)
    x.set_price(M, 100)
    x.clock = clock
    return x


def cid(name):
    """Eigene Order-ID: bei Bitvavo eine UUID."""
    return str(uuid.uuid5(uuid.NAMESPACE_OID, name))


def buy(x, name, **kw):
    return x.place(M, Side.BUY, kw.pop("order_type", "market"), client_order_id=cid(name), operator_id=1, **kw)


def test_market_buy_fills_and_books_balance_with_fee():
    x = ex()
    o = buy(x, "a", amount=D("2"))
    assert o.status == FILLED and o.filled == 2 and o.fills[0].price == 100
    assert x.balances() == {"EUR": D("1000") - 200 - D("0.5"), "BTC": D("2")}
    assert x.get_order(M, cid("a")) == o and x.get_order(M, cid("nie-gesendet")) is None


def test_market_buy_by_quote_amount():
    x = ex()
    o = buy(x, "a", amount_quote=D("100.25"))
    assert o.status == FILLED and o.filled == 1


def test_limit_order_waits_and_fills_when_price_reaches_it_then_stop_triggers():
    x = ex()
    o = buy(x, "l", order_type="limit", amount=D("1"), price=D("90"))
    assert o.status == "new" and x.open_orders(M) == [o]
    assert x.set_price(M, 95) == []
    fills = x.set_price(M, 89)
    assert len(fills) == 1 and fills[0].price == 90 and x.get_order(M, cid("l")).status == FILLED
    stop = x.place(M, Side.SELL, "stopLoss", client_order_id=cid("s"), operator_id=1, amount=D("1"), trigger_price=D("80"))
    assert stop.status == "awaitingTrigger"
    x.set_price(M, 79)
    assert x.get_order(M, cid("s")).status == FILLED and "BTC" not in x.balances()


def test_operator_id_and_unique_client_order_id_are_required():
    x = ex()
    with pytest.raises(VenueRejected, match="operatorId"):
        x.place(M, Side.BUY, "market", client_order_id=cid("a"), operator_id=0, amount=D("1"))
    buy(x, "a", amount=D("1"))
    with pytest.raises(VenueRejected, match="schon vergeben"):
        buy(x, "a", amount=D("1"))
    with pytest.raises(VenueRejected, match="keine UUID"):
        x.place(M, Side.BUY, "market", client_order_id="t1-abc", operator_id=1, amount=D("1"))


def test_rejections_for_balance_and_minimum_size():
    x = ex()
    with pytest.raises(VenueRejected, match="Zu wenig EUR"):
        buy(x, "a", amount=D("20"))
    with pytest.raises(VenueRejected, match="Mindestwert"):
        buy(x, "b", amount=D("0.01"))
    with pytest.raises(VenueRejected, match="Zu wenig BTC"):
        x.place(M, Side.SELL, "market", client_order_id=cid("c"), operator_id=1, amount=D("1"))
    assert x.balances() == {"EUR": D("1000")}


def test_timeout_after_execution_leaves_the_order_at_the_exchange():
    x = ex()
    x.fail_next("place", "timeout_done")
    with pytest.raises(VenueTimeout):
        buy(x, "a", amount=D("1"))
    assert x.get_order(M, cid("a")).status == FILLED            # nachfragen zeigt: ausgefuehrt


def test_timeout_before_arrival_leaves_nothing():
    x = ex()
    x.fail_next("place", "timeout_lost")
    with pytest.raises(VenueTimeout):
        buy(x, "a", amount=D("1"))
    assert x.get_order(M, cid("a")) is None and x.balances() == {"EUR": D("1000")}


def test_unavailable_rate_limit_and_reject_faults():
    x = ex()
    x.fail_next("place", "unavailable")
    with pytest.raises(VenueUnavailable):
        buy(x, "a", amount=D("1"))
    x.fail_next("place", "rate_limited")
    with pytest.raises(VenueRateLimited):
        buy(x, "a", amount=D("1"))
    x.fail_next("place", "reject")
    with pytest.raises(VenueRejected):
        buy(x, "a", amount=D("1"))
    assert x.get_order(M, cid("a")) is None
    x.down = True
    with pytest.raises(VenueUnavailable):
        x.balances()


def test_weight_limit_per_minute():
    x = ex(weight_limit=12)
    x.open_orders(M)
    x.open_orders(M)
    with pytest.raises(VenueRateLimited):
        x.open_orders(M)
    x.clock.now += 60_001
    x.open_orders(M)


def test_partial_fill_limit_keeps_rest_open_market_rest_expires():
    x = ex()
    x.partial_next("0.5")
    o = buy(x, "l", order_type="limit", amount=D("2"), price=D("100"))
    assert o.status == PARTIAL and o.filled == 1 and x.open_orders(M)
    x.set_price(M, 99)
    assert x.get_order(M, cid("l")).status == FILLED and x.get_order(M, cid("l")).filled == 2
    x.partial_next("0.25")
    m = buy(x, "m", amount=D("4"))
    assert m.status == CANCELED and m.filled == 1


def test_duplicate_messages_count_once():
    x = ex()
    buy(x, "a", amount=D("1"))
    x.duplicate_fills = True
    o = x.get_order(M, cid("a"))
    assert len(o.fills) == 2 and total_filled(o.fills) == 1
    assert len(x.fills(M)) == 2 and total_filled(x.fills(M)) == 1


def test_cancel_and_status():
    x = ex()
    buy(x, "l", order_type="limit", amount=D("1"), price=D("50"))
    assert x.cancel(M, cid("l"), operator_id=1) is None                  # Antwort ohne Zustand (wie Bitvavo)
    assert x.get_order(M, cid("l")).status == CANCELED and x.open_orders(M) == []
    with pytest.raises(VenueRejected, match="240"):
        x.cancel(M, cid("l"), operator_id=1)
    x.withdrawals_blocked = True
    assert x.status().withdrawals is False and x.status().trading is True
    x.halted = True
    assert x.status().trading is False
    with pytest.raises(VenueRejected, match="gestoppt"):
        buy(x, "b", amount=D("1"))
