"""Schnittstelle zur Boerse fuer den Order State Manager (Bauplan V1.1 final, H und J).

Anders als ``Executor`` (alter Weg, rechnet Ausfuehrungen selbst) beschreibt ``Venue`` eine echte Boerse:
Orders werden gesendet und haben danach einen Zustand, den nur die Boerse kennt. Antworten koennen verloren
gehen, verspaetet oder doppelt kommen. Die simulierte Boerse (``simulated.py``) und spaeter die Bitvavo-Anbindung
haben genau diese Schnittstelle.

Was an Bitvavo-Einzelheiten hier steht (eigene Order-ID, operatorId Pflicht, Gewichtspunkte), stammt aus
docs/BITVAVO.md. Vor dem Bau der echten Anbindung wird es gegen die offizielle Doku geprueft (offener Punkt 3).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from trady.core.models import Side
from trady.core.money import ZERO, dec
from trady.trading.exchange.base import ExecutionError, MarketInfo

# Zustaende einer Order laut Boerse (Teilmenge der Bitvavo-Zustaende, die der Bot unterscheiden muss)
# (Bitvavo-Doku, docs/BITVAVO.md). Einen Zustand "abgelehnt" gibt es an der Boerse nicht: eine Ablehnung ist
# eine Fehlerantwort (VenueRejected).
NEW, PARTIAL, FILLED, CANCELED, EXPIRED, AWAITING_TRIGGER = (
    "new", "partiallyFilled", "filled", "canceled", "expired", "awaitingTrigger")
OPEN_STATES = frozenset({NEW, PARTIAL, AWAITING_TRIGGER})
FINAL_STATES = frozenset({FILLED, CANCELED, EXPIRED})

MARKET, LIMIT, STOP_LOSS = "market", "limit", "stopLoss"


class VenueTimeout(ExecutionError):
    """Keine Antwort in der Zeit (Bitvavo Fehler 109). Ob die Boerse die Anfrage ausgefuehrt hat, ist UNBEKANNT."""


class VenueUnavailable(ExecutionError):
    """Boerse nicht erreichbar. Die Anfrage ist sicher nicht angekommen."""


class VenueRateLimited(ExecutionError):
    """Anfragesperre (Gewichtspunkte aufgebraucht). Die Anfrage ist nicht ausgefuehrt."""


class VenueRejected(ExecutionError):
    """Die Boerse lehnt die Anfrage ab (z. B. zu wenig Guthaben, Mindestgroesse). Nichts ausgefuehrt."""


@dataclass(frozen=True)
class VenueFill:
    fill_id: str                    # Ausfuehrungs-ID der Boerse, eindeutig
    client_order_id: str
    market: str
    side: Side
    qty: Decimal
    price: Decimal
    fee: Decimal | None              # None, solange die Ausfuehrung nicht abgerechnet ist (Bitvavo: settled=false)
    fee_currency: str | None
    ts: int

    def __post_init__(self) -> None:
        for name in ("qty", "price", "fee"):
            if getattr(self, name) is not None:
                object.__setattr__(self, name, dec(getattr(self, name)))


@dataclass(frozen=True)
class VenueOrder:
    client_order_id: str              # UUID
    exchange_order_id: str
    market: str
    side: Side
    order_type: str
    status: str
    amount: Decimal                  # Stueckzahl (bei Market-Kauf nach Betrag: ausgefuehrte Menge)
    filled: Decimal
    price: Decimal | None = None      # Limit
    trigger_price: Decimal | None = None
    fills: tuple[VenueFill, ...] = field(default=())

    @property
    def open(self) -> bool:
        return self.status in OPEN_STATES


@dataclass(frozen=True)
class VenueStatus:
    trading: bool                    # Handel moeglich (keine Stoerung, keine Wartung)
    withdrawals: bool                # Auszahlungen moeglich
    detail: str = ""


class Venue(Protocol):
    """Was der Order State Manager von einer Boerse braucht. Alle Betraege Decimal, Zeiten UTC in ms."""

    def place(self, market: str, side: Side, order_type: str, *, client_order_id: str, operator_id: int,
              amount: Decimal | None = None, amount_quote: Decimal | None = None, price: Decimal | None = None,
              trigger_price: Decimal | None = None) -> VenueOrder: ...

    def get_order(self, market: str, client_order_id: str) -> VenueOrder | None:
        """Order nach eigener ID. ``None``: die Boerse kennt sie nicht (nie angekommen)."""

    def cancel(self, market: str, client_order_id: str, *, operator_id: int) -> None:
        """Storniert. Die Antwort nennt keinen Zustand (Bitvavo): danach mit ``get_order`` nachsehen."""

    def open_orders(self, market: str) -> list[VenueOrder]: ...

    def fills(self, market: str, since_ts: int = 0) -> list[VenueFill]: ...

    def balances(self) -> dict[str, Decimal]:
        """Gesamtbestand je Waehrung (frei und in Orders gebunden)."""

    def status(self) -> VenueStatus: ...

    def market_info(self, market: str) -> MarketInfo: ...

    def weight_remaining(self) -> int:
        """Verbleibende Gewichtspunkte der laufenden Minute (Bitvavo: Kopfzeile bitvavo-ratelimit-remaining)."""


def total_filled(fills: list[VenueFill] | tuple[VenueFill, ...]) -> Decimal:
    """Ausgefuehrte Menge; doppelt gemeldete Ausfuehrungen (gleiche ID) zaehlen einmal."""
    seen: dict[str, Decimal] = {}
    for f in fills:
        seen.setdefault(f.fill_id, f.qty)
    return sum(seen.values(), ZERO)
