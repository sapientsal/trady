"""Gemeinsame Datentypen. Zeitstempel sind immer Millisekunden seit Epoche, UTC."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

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


@dataclass(frozen=True, slots=True)
class Candle:
    """Eine Kerze. ``ts`` ist die Eroeffnungszeit; bekannt ist sie erst bei ``ts + Zeitrahmen``."""

    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float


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
    target_weight: float
    reason: str = ""
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not 0.0 <= self.target_weight <= 1.0:
            raise ValueError("Long-only ohne Hebel: target_weight muss in [0, 1] liegen")
        if self.order_type is OrderType.LIMIT and (self.limit_price is None or self.limit_price <= 0):
            raise ValueError("Limit-Signal braucht einen positiven limit_price")


@dataclass(frozen=True, slots=True)
class Fill:
    """Eine (simulierte oder echte) Ausfuehrung."""

    ts: int
    market: str
    side: Side
    qty: float
    price: float            # tatsaechlicher Preis je Einheit, in Quote-Waehrung
    expected_price: float   # Preis, den das Signal erwartet hat (Drift-Ueberwachung)
    fee: float              # in Quote-Waehrung
    order_type: OrderType
    signal_ts: int
    reason: str = ""
