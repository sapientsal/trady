"""Gemeinsame Datentypen. Zeitstempel sind immer Millisekunden seit Epoche, UTC."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, NamedTuple

from trady.core.money import ONE, ZERO, dec

TIMEFRAME_MS: dict[str, int] = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "4h": 14_400_000,
    "6h": 21_600_000,
    "8h": 28_800_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
}

MS_PER_YEAR = 365.25 * 86_400_000


def timeframe_ms(timeframe: str) -> int:
    try:
        return TIMEFRAME_MS[timeframe]
    except KeyError:
        raise ValueError(f"Unbekannter Zeitrahmen: {timeframe!r}") from None


def to_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def from_ms(ts: int) -> datetime:
    return datetime.fromtimestamp(ts / 1000, tz=timezone.utc)


def iso(ts: int) -> str:
    return from_ms(ts).strftime("%Y-%m-%d %H:%M")


class Bar(NamedTuple):
    """Kerze als Gleitkommazahlen: nur fuer Indikatoren und Kennzahlen, nie fuer Geld."""

    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class Candle:
    """Eine Kerze. ``ts`` ist die Eroeffnungszeit; bekannt ist sie erst bei ``ts + Zeitrahmen``. Preise sind Decimal."""

    ts: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    def __post_init__(self) -> None:
        for name in ("open", "high", "low", "close", "volume"):
            object.__setattr__(self, name, dec(getattr(self, name)))

    def bar(self) -> Bar:
        return Bar(self.ts, float(self.open), float(self.high), float(self.low), float(self.close), float(self.volume))


class OrderType(str, Enum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"       # Stop-Loss an der Boerse (nur Verkauf)


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True, slots=True)
class Signal:
    """Ausgabe einer Strategie: Zielgewicht fuer einen Markt.

    ``target_weight`` ist der gewuenschte Anteil des Strategiekapitals in diesem
    Markt (0.0 = Cash, 1.0 = voll investiert). Long-only: nie negativ.
    Bei ``order_type=LIMIT`` ist ``limit_price`` Pflicht.
    """

    market: str
    target_weight: Decimal
    reason: str = ""
    order_type: OrderType = OrderType.MARKET
    limit_price: Decimal | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "target_weight", dec(self.target_weight))
        if self.limit_price is not None:
            object.__setattr__(self, "limit_price", dec(self.limit_price))
        if not ZERO <= self.target_weight <= ONE:
            raise ValueError("Long-only ohne Hebel: target_weight muss in [0, 1] liegen")
        if self.order_type is OrderType.LIMIT and (self.limit_price is None or self.limit_price <= 0):
            raise ValueError("Limit-Signal braucht einen positiven limit_price")


@dataclass(frozen=True, slots=True)
class Fill:
    """Eine (simulierte oder echte) Ausfuehrung."""

    ts: int
    market: str
    side: Side
    qty: Decimal
    price: Decimal            # tatsaechlicher Preis je Einheit, in Quote-Waehrung
    expected_price: Decimal   # Preis, den das Signal erwartet hat (Drift-Ueberwachung)
    fee: Decimal              # in Quote-Waehrung
    order_type: OrderType
    signal_ts: int
    reason: str = ""

    def __post_init__(self) -> None:
        for name in ("qty", "price", "expected_price", "fee"):
            object.__setattr__(self, name, dec(getattr(self, name)))
