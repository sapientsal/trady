"""Ausfuehrungsschicht: einheitliche Schnittstelle fuer Paper und (spaeter) echte Boerse.

Die Handels-Engine kennt nur diese Schnittstelle. Ob dahinter virtuelles Geld
oder Bitvavo steht, entscheidet die Verdrahtung, nicht der Handelscode.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal

from trady.core.money import DUST, ONE, ZERO, dec

import hashlib
from dataclasses import dataclass
from typing import Protocol

from trady.core.models import Candle, OrderType, Side


class ExecutionError(RuntimeError):
    """Fehler der Boerse oder der Verbindung. Wird protokolliert und gemeldet, nie verschluckt."""


class OrderInvalid(ValueError):
    """Order verletzt die Regeln der Boerse (Mindestgroesse, Mindestwert, Genauigkeit)."""


@dataclass(frozen=True)
class MarketInfo:
    market: str
    min_qty: Decimal = ZERO
    min_notional: Decimal = ZERO
    qty_decimals: int = 8
    price_decimals: int = 8
    quote_decimals: int = 8

    def __post_init__(self) -> None:
        object.__setattr__(self, "min_qty", dec(self.min_qty))
        object.__setattr__(self, "min_notional", dec(self.min_notional))


@dataclass
class ExecOrder:
    client_order_id: str
    market: str
    side: Side
    order_type: OrderType
    qty: Decimal = ZERO            # Stueckzahl (Verkauf, Limit-Kauf)
    notional: Decimal = ZERO       # Betrag in Quote-Waehrung (Market-Kauf)
    limit_price: Decimal | None = None
    expected_price: Decimal = ZERO

    def __post_init__(self) -> None:
        self.qty, self.notional, self.expected_price = dec(self.qty), dec(self.notional), dec(self.expected_price)
        if self.limit_price is not None:
            self.limit_price = dec(self.limit_price)


@dataclass(frozen=True)
class ExecFill:
    client_order_id: str
    qty: Decimal
    price: Decimal
    fee: Decimal                  # in Quote-Waehrung
    ts: int
    exchange_order_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("qty", "price", "fee"):
            object.__setattr__(self, name, dec(getattr(self, name)))


class Executor(Protocol):
    mode: str                   # paper | live

    def market_info(self, market: str) -> MarketInfo: ...

    def fill_market(self, order: ExecOrder, ref_price: Decimal, ts: int) -> ExecFill | None:
        """Fuehrt eine Market-Order aus. ``ref_price`` ist der aktuelle Kurs (im Paper-Modus Grundlage der Simulation)."""

    def check_limit(self, order: ExecOrder, bar: Candle, ts: int) -> ExecFill | None:
        """Prueft, ob eine liegende Limit-Order auf dieser Kerze gefuellt wurde."""

    def limit_reached(self, order: ExecOrder, bar: Candle) -> bool:
        """True, wenn der Kurs das Limit auf dieser Kerze erreicht hat. Bucht nichts."""

    def place_limit(self, order: ExecOrder, ts: int) -> None: ...

    def cancel(self, order: ExecOrder) -> None: ...

    def fees(self, market: str) -> tuple[Decimal, Decimal]:
        """(Maker, Taker) fuer diesen Markt. Live werden sie ueber die API abgefragt."""

    def set_stop(self, key: str, market: str, qty: Decimal, stop_price: Decimal | None) -> None:
        """Legt den Stop-Loss einer Position an die Boerse (``stop_price=None`` loescht ihn).

        ``key`` kennzeichnet die Position (Strategie und Markt).
        """

    def check_stop(self, key: str, market: str, bar: Candle, ts: int) -> tuple[Decimal, Decimal] | None:
        """(Preis, Gebuehrensatz), falls der Stop auf dieser Kerze ausgeloest wurde."""

    def settle_stop(self, order: ExecOrder, price: Decimal, fee_rate: Decimal, ts: int) -> ExecFill:
        """Verbucht einen ausgeloesten Stop."""

    def balances(self) -> dict[str, Decimal]:
        """Bestaende laut Boerse, fuer den Abgleich."""


def new_client_order_id(account_id: int, mode: str, strategy: str, market: str, signal_ts: int, side: Side,
                        kind: str = "signal") -> str:
    """Eindeutige, vom Bot vergebene Order-ID.

    Sie haengt nur vom Anlass ab (Konto, Strategie, Markt, Signalzeit, Seite).
    Wird derselbe Anlass nach einem Absturz noch einmal verarbeitet, entsteht
    dieselbe ID, und die Datenbank lehnt die zweite Order ab. So kann dieselbe
    Order nie doppelt abgeschickt werden.
    """
    raw = f"{account_id}|{mode}|{strategy}|{market}|{signal_ts}|{side.value}|{kind}"
    return f"t{account_id}-{hashlib.sha256(raw.encode()).hexdigest()[:20]}"


def _floor(value: Decimal, decimals: int) -> Decimal:
    """Rundet auf die erlaubte Zahl an Nachkommastellen ab. Exakt, ohne Gleitkomma."""
    return value.quantize(ONE.scaleb(-decimals), rounding=ROUND_DOWN)


def validate_order(order: ExecOrder, info: MarketInfo, ref_price: Decimal) -> ExecOrder:
    """Prueft Mindestgroesse, Mindestwert und Genauigkeit vor dem Absenden.

    Mengen werden auf die erlaubte Genauigkeit ABgerundet (nie mehr als gewollt).
    Wirft ``OrderInvalid``, wenn die Order danach zu klein ist.
    """
    if order.side is Side.BUY and order.order_type is OrderType.MARKET:
        notional = _floor(order.notional, info.quote_decimals)
        if notional <= 0 or notional < info.min_notional:
            raise OrderInvalid(f"{order.market}: Betrag {order.notional:.2f} unter Mindestwert {info.min_notional}")
        order.notional = notional
        return order
    qty = _floor(order.qty, info.qty_decimals)
    price = order.limit_price if order.limit_price else ref_price
    if order.limit_price is not None:
        order.limit_price = order.limit_price.quantize(ONE.scaleb(-info.price_decimals), rounding=ROUND_HALF_EVEN)
        price = order.limit_price
    if qty <= 0 or qty < info.min_qty:
        raise OrderInvalid(f"{order.market}: Menge {order.qty:.10f} unter Mindestgroesse {info.min_qty}")
    if qty * price < info.min_notional:
        raise OrderInvalid(f"{order.market}: Wert {qty * price:.2f} unter Mindestwert {info.min_notional}")
    order.qty = qty
    return order
