from decimal import Decimal as D
import time

import pytest

from trady.core.config import Config, load_config
from trady.trading.exchange.base import ExecOrder, ExecutionError
from trady.trading.exchange.bitvavo import (LIVE_ENV, LIVE_PHRASE, BitvavoExecutor, LiveTradingDisabled, exchange_uuid,
                                     live_allowed)
from trady.core.limiter import RateLimiter
from trady.core.models import Candle, OrderType, Side

M = "BTC/EUR"
ON = Config({"general": {"environment": "live"}, "live": {"enabled": True}})
ENV = {"TRADY_ENV": "live", LIVE_ENV: LIVE_PHRASE}


class FakeBitvavo:
    """Nachbau der ccxt-Schnittstelle. Zeichnet jede Anfrage auf."""

    def __init__(self, drift_ms=0, fill=True, partial=False):
        self.calls, self.orders, self.drift, self.fill, self.partial = [], {}, drift_ms, fill, partial
        self.n = 0

    def fetch_time(self):
        self.calls.append(("fetch_time",))
        return time.time() * 1000 + self.drift

    def load_markets(self):
        self.calls.append(("load_markets",))
        return {M: {"limits": {"amount": {"min": 0.0001}, "cost": {"min": 5.0}}, "precision": {"amount": 8}}}

    def fetch_trading_fee(self, market):
        self.calls.append(("fetch_trading_fee", market))
        return {"maker": 0.0015, "taker": 0.0025}

    def create_order(self, market, type_, side, amount, price, params):
        self.calls.append(("create_order", market, type_, side, amount, price, dict(params)))
        self.n += 1
        oid = f"ex-{self.n}"
        is_stop = "stopLossPrice" in params
        status = "open" if (type_ == "limit" or is_stop or not self.fill) else "closed"
        # die Boerse bekommt Zahlen als Text und antwortet mit Text: nie Gleitkomma fuer Geld
        assert all(isinstance(v, str) for v in (amount, price, params.get("amountQuote"), params.get("stopLossPrice")) if v is not None)
        px = D(price or "100")
        qty = D(amount) if amount is not None else D(params["amountQuote"]) / px
        filled = qty * (D("0.4") if self.partial else 1) if status == "closed" or self.partial else D(0)
        if self.partial:
            status = "canceled"
        self.orders[oid] = {"id": oid, "status": status, "filled": str(filled), "average": str(px), "amount": str(qty),
                            "fee": {"cost": str(filled * px * D("0.0025"))}}
        return dict(self.orders[oid])

    def fetch_order(self, oid, market):
        self.calls.append(("fetch_order", oid))
        return dict(self.orders[oid])

    def cancel_order(self, oid, market):
        self.calls.append(("cancel_order", oid))
        self.orders[oid]["status"] = "canceled"

    def fetch_balance(self):
        self.calls.append(("fetch_balance",))
        return {"total": {"EUR": 500.0, "BTC": 0.01, "ETH": 0}}

    def withdraw(self, *a, **k):          # darf nie aufgerufen werden
        raise AssertionError("Auszahlung!")


def make(client=None, **kw):
    kw.setdefault("sleep", lambda s: None)
    return BitvavoExecutor(client or FakeBitvavo(), cfg=ON, env=ENV, **kw)


# --- Freigabe ---------------------------------------------------------------

def test_live_trading_is_off_by_default():
    assert load_config().get("live.enabled") is False
    assert not live_allowed(load_config(), ENV)                    # Konfiguration aus
    assert not live_allowed(ON, {})                                # Umgebungsvariable fehlt
    assert not live_allowed(ON, {"TRADY_ENV": "live", LIVE_ENV: "ja"})
    assert not live_allowed(ON, {"TRADY_ENV": "paper", LIVE_ENV: LIVE_PHRASE})        # nur in der Umgebung live
    assert not live_allowed(Config({"general": {"environment": "paper"}, "live": {"enabled": True}}), ENV)
    assert not live_allowed(Config({"general": {"environment": "live"}, "live": {"enabled": "ja"}}), ENV)
    assert live_allowed(ON, ENV)
    for cfg, env in ((load_config(), ENV), (ON, {}), (Config({}), {})):
        client = FakeBitvavo()
        with pytest.raises(LiveTradingDisabled):
            BitvavoExecutor(client, cfg=cfg, env=env)
        assert client.calls == []                                  # ohne Freigabe geht keine einzige Anfrage raus


def test_adapter_cannot_withdraw():
    names = [n.lower() for n in dir(BitvavoExecutor)]
    assert not any(word in n for n in names for word in ("withdraw", "auszahl", "transfer"))


def test_clock_drift_blocks_start():
    with pytest.raises(ExecutionError, match="Serveruhr"):
        make(FakeBitvavo(drift_ms=5000))


# --- Orders -----------------------------------------------------------------

def test_market_orders_use_quote_amount_and_stable_uuid():
    client = FakeBitvavo()
    ex = make(client)
    buy = ExecOrder("t1-abc", M, Side.BUY, OrderType.MARKET, notional=200.0)
    fill = ex.fill_market(buy, 100.0, ts=1)
    call = [c for c in client.calls if c[0] == "create_order"][0]
    assert call[1:6] == (M, "market", "buy", None, None)
    assert call[6]["amountQuote"] == "200.0" and call[6]["operatorId"] == 1
    assert call[6]["clientOrderId"] == exchange_uuid("t1-abc") == exchange_uuid("t1-abc") != exchange_uuid("t1-abd")
    assert fill.qty == 2 and fill.price == 100 and fill.fee == D("0.5")
    assert fill.exchange_order_id == "ex-1"

    sell = ex.fill_market(ExecOrder("t1-def", M, Side.SELL, OrderType.MARKET, qty=1.5), 100.0, ts=2)
    assert sell.qty == D("1.5") and [c for c in client.calls if c[0] == "create_order"][1][4] == "1.5"


def test_partial_or_unfilled_market_order_raises_instead_of_guessing():
    with pytest.raises(ExecutionError, match="nur"):
        make(FakeBitvavo(partial=True)).fill_market(ExecOrder("a", M, Side.SELL, OrderType.MARKET, qty=1.0), 100.0, 1)
    with pytest.raises(ExecutionError, match="nicht gefuellt"):
        make(FakeBitvavo(fill=False)).fill_market(ExecOrder("a", M, Side.SELL, OrderType.MARKET, qty=1.0), 100.0, 1)


def test_limit_orders_are_post_only_and_polled():
    client = FakeBitvavo()
    ex = make(client)
    order = ExecOrder("lim", M, Side.BUY, OrderType.LIMIT, qty=1.0, limit_price=95.0)
    bar = Candle(0, 1, 1, 1, 1, 1)
    assert ex.check_limit(order, bar, 1) is None                   # noch nicht platziert
    ex.place_limit(order, 1)
    assert [c for c in client.calls if c[0] == "create_order"][0][6]["postOnly"] is True
    assert ex.check_limit(order, bar, 2) is None                   # liegt noch im Buch
    client.orders["ex-1"].update(status="closed", filled="1.0", average="95.0", fee={"cost": "0.14"})
    fill = ex.check_limit(order, bar, 3)
    assert (fill.qty, fill.price, fill.fee) == (1, 95, D("0.14"))

    other = ExecOrder("lim2", M, Side.SELL, OrderType.LIMIT, qty=1.0, limit_price=120.0)
    ex.place_limit(other, 4)
    ex.cancel(other)
    assert ("cancel_order", "ex-2") in client.calls


def test_stop_loss_sits_at_the_exchange_and_is_replaced_not_duplicated():
    client = FakeBitvavo()
    ex = make(client)
    ex.set_stop("s|BTC/EUR", M, 0.5, 90.0)
    stop = [c for c in client.calls if c[0] == "create_order"][0]
    assert stop[2:5] == ("market", "sell", "0.5") and stop[6]["stopLossPrice"] == "90.0"
    bar = Candle(0, 1, 1, 1, 1, 1)
    assert ex.check_stop("s|BTC/EUR", M, bar, 1) is None
    ex.set_stop("s|BTC/EUR", M, 0.8, 92.0)                         # Position vergroessert: alter Stop weg, neuer hin
    assert ("cancel_order", "ex-1") in client.calls and len([c for c in client.calls if c[0] == "create_order"]) == 2
    client.orders["ex-2"].update(status="closed", filled="0.8", average="91.5", fee={"cost": str(D("0.8") * D("91.5") * D("0.0025"))})
    price, fee_rate = ex.check_stop("s|BTC/EUR", M, bar, 2)
    assert price == D("91.5") and fee_rate == D("0.0025")
    ex.set_stop("s|BTC/EUR", M, 0.0, None)                         # nichts mehr zu loeschen
    assert len([c for c in client.calls if c[0] == "cancel_order"]) == 1


def test_fees_market_rules_and_balances_come_from_the_exchange():
    client = FakeBitvavo()
    ex = make(client)
    assert ex.fees(M) == (D("0.0015"), D("0.0025")) and ex.fees(M) == (D("0.0015"), D("0.0025"))
    assert [c for c in client.calls if c[0] == "fetch_trading_fee"] == [("fetch_trading_fee", M)]   # nur einmal gefragt
    info = ex.market_info(M)
    assert (info.min_qty, info.min_notional, info.qty_decimals, info.quote_decimals) == (D("0.0001"), 5, 8, 2)
    assert ex.balances() == {"EUR": 500, "BTC": D("0.01")}


def test_every_request_goes_through_the_limiter_and_errors_surface():
    now, slept = [0.0], []
    limiter = RateLimiter(rate=1, burst=2, clock=lambda: now[0], sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    ex = make(limiter=limiter)
    ex.balances()
    ex.balances()
    assert len(slept) == 1                                          # 3 Anfragen (Uhr + 2x Bestand) bei Burst 2

    class Broken(FakeBitvavo):
        def fetch_balance(self):
            raise ConnectionError("Netz weg")

    with pytest.raises(ExecutionError, match="Netz weg"):
        make(Broken()).balances()
