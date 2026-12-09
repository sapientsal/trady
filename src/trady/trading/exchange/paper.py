"""Paper-Ausfuehrung: virtuelles Geld, dieselben Kostenregeln wie im Backtest."""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal

from trady.core.money import DUST, ONE, ZERO, dec

from trady.core.db import Connection

from trady.core.costs import CostModel, limit_is_filled, market_fill_price, stop_fill_price
from trady.core.db import DEFAULT_ACCOUNT_ID
from trady.trading.exchange.base import ExecFill, ExecOrder, MarketInfo
from trady.core.models import Candle, Side


class PaperExecutor:
    """Simuliert Ausfuehrungen und fuehrt ein eigenes Kontobuch (wie eine Boerse).

    Das Kontobuch ist unabhaengig von der Buchfuehrung der Handels-Engine. Der
    regelmaessige Abgleich vergleicht beide, genau wie spaeter mit dem echten Konto.
    """

    mode = "paper"

    def __init__(self, conn: Connection, costs: CostModel | dict[str, CostModel], *,
                 account_id: int = DEFAULT_ACCOUNT_ID, market_info: dict[str, MarketInfo] | None = None) -> None:
        self.conn = conn
        self.account_id = account_id
        self._costs = costs
        self._info = market_info or {}
        self._stops: dict[str, tuple[Decimal, Decimal]] = {}

    def costs(self, market: str) -> CostModel:
        if isinstance(self._costs, CostModel):
            return self._costs
        return self._costs[market.split("/")[1]]

    def market_info(self, market: str) -> MarketInfo:
        return self._info.get(market, MarketInfo(market))

    # -- Kontobuch ----------------------------------------------------------

    def deposit(self, asset: str, amount: Decimal) -> None:
        self._book(asset, dec(amount))
        self.conn.commit()

    def _book(self, asset: str, delta: Decimal) -> None:
        self.conn.execute(
            "INSERT INTO paper_balances (account_id, asset, amount) VALUES (?, ?, ?)"
            " ON CONFLICT (account_id, asset) DO UPDATE SET amount = paper_balances.amount + excluded.amount",
            (self.account_id, asset, delta),
        )

    def balances(self) -> dict[str, Decimal]:
        rows = self.conn.execute("SELECT asset, amount FROM paper_balances WHERE account_id = ?", (self.account_id,))
        return {asset: amount for asset, amount in rows}

    def _settle(self, order: ExecOrder, qty: Decimal, price: Decimal, fee: Decimal, ts: int) -> ExecFill:
        base, quote = order.market.split("/")
        if order.side is Side.BUY:
            self._book(base, qty)
            self._book(quote, -(qty * price + fee))
        else:
            self._book(base, -qty)
            self._book(quote, qty * price - fee)
        self.conn.commit()
        return ExecFill(order.client_order_id, qty, price, fee, ts)

    # -- Ausfuehrung --------------------------------------------------------

    def fill_market(self, order: ExecOrder, ref_price: Decimal, ts: int) -> ExecFill | None:
        costs = self.costs(order.market)
        buy = order.side is Side.BUY
        price = market_fill_price(dec(ref_price), buy, costs)
        qty = order.notional / (price * (ONE + costs.taker_fee)) if buy else order.qty
        if qty <= 0:
            return None
        return self._settle(order, qty, price, qty * price * costs.taker_fee, ts)

    def place_limit(self, order: ExecOrder, ts: int) -> None:
        return None     # liegt nur im Orderbuch der Engine

    def check_limit(self, order: ExecOrder, bar: Candle, ts: int) -> ExecFill | None:
        costs = self.costs(order.market)
        assert order.limit_price is not None
        if not limit_is_filled(order.limit_price, bar, order.side is Side.BUY, costs):
            return None
        return self._settle(order, order.qty, order.limit_price, order.qty * order.limit_price * costs.maker_fee, ts)

    def limit_reached(self, order: ExecOrder, bar: Candle) -> bool:
        assert order.limit_price is not None
        return limit_is_filled(order.limit_price, bar, order.side is Side.BUY, self.costs(order.market))

    def cancel(self, order: ExecOrder) -> None:
        return None

    def fees(self, market: str) -> tuple[Decimal, Decimal]:
        costs = self.costs(market)
        return costs.maker_fee, costs.taker_fee

    def set_stop(self, key: str, market: str, qty: Decimal, stop_price: Decimal | None) -> None:
        if stop_price is None or qty <= 0:
            self._stops.pop(key, None)
        else:
            self._stops[key] = (qty, stop_price)

    def check_stop(self, key: str, market: str, bar: Candle, ts: int) -> tuple[Decimal, Decimal] | None:
        stop = self._stops.get(key)
        if stop is None:
            return None
        costs = self.costs(market)
        price = stop_fill_price(stop[1], bar, costs)
        return None if price is None else (price, costs.taker_fee)

    def settle_stop(self, order: ExecOrder, price: Decimal, fee_rate: Decimal, ts: int) -> ExecFill:
        """Bucht einen ausgeloesten Stop ins Kontobuch."""
        return self._settle(order, order.qty, price, order.qty * price * fee_rate, ts)
