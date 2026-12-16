"""Simulierte Boerse fuer die Umgebung ``dev`` (Bauplan V1.1 final, A und H).

Verhaelt sich wie eine echte Boerse hinter der Schnittstelle ``Venue``: Orders haben eine eigene Order-ID,
einen Zustand, den nur die Boerse kennt, Stops liegen an der Boerse, der Kontostand wird hier gefuehrt.
Fuer die Ausfalltests lassen sich Fehler einstellen:

* ``fail_next(methode, art)``: die naechste Anfrage dieser Art scheitert. Arten:
  ``timeout_lost`` (Anfrage nicht angekommen, Antwort bleibt aus), ``timeout_done`` (Anfrage ausgefuehrt, Antwort
  verloren), ``unavailable`` (nicht erreichbar), ``rate_limited`` (Anfragesperre), ``reject`` (Ablehnung).
* ``partial_next(anteil)``: die naechste Ausfuehrung fuellt nur diesen Anteil (Limit bleibt mit Rest offen,
  Market-Rest verfaellt).
* ``duplicate_fills``: jede Ausfuehrung wird doppelt gemeldet (gleiche Ausfuehrungs-ID).
* ``down``: Boerse nicht erreichbar; ``withdrawals_blocked``: Auszahlungen gesperrt; ``halted``: Handel gestoppt.
* Gewichtspunkte je Minute (``weight_limit``); darueber ``VenueRateLimited``.

Der Zustand liegt im Speicher dieses Objekts. Ein Neustart des Bots in einem Test behaelt dasselbe Objekt:
so bleibt "die Boerse" bestehen, waehrend der Bot neu startet.
"""

from __future__ import annotations

import itertools
import time
import uuid
from collections import deque
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Callable

from trady.core.models import Side
from trady.core.money import ONE, ZERO, dec
from trady.trading.exchange.base import MarketInfo
from trady.trading.exchange.venue import (
    AWAITING_TRIGGER, CANCELED, FILLED, LIMIT, MARKET, NEW, PARTIAL, STOP_LOSS, VenueFill, VenueOrder,
    VenueRateLimited, VenueRejected, VenueStatus, VenueTimeout, VenueUnavailable)

# Gewichtspunkte je Anfrage. Offene Orders je Markt 5 steht im Bauplan (J); die uebrigen Werte sind vorlaeufig
# und werden mit der Bitvavo-Doku abgeglichen, bevor die echte Anbindung entsteht.
WEIGHTS = {"place": 1, "get_order": 1, "cancel": 1, "open_orders": 5, "fills": 5, "balances": 5, "status": 1}
FAULTS = ("timeout_lost", "timeout_done", "unavailable", "rate_limited", "reject")


@dataclass
class _Order:
    order: VenueOrder
    quote_reserved: Decimal = ZERO      # gebundenes Guthaben (Kauf)
    base_reserved: Decimal = ZERO       # gebundene Coins (Verkauf, Stop)
    placed_ts: int | None = None        # Zeitpunkt der Annahme; None nur bei einem gespeicherten Zustand ohne das Feld


class SimulatedExchange:
    def __init__(self, *, balances: dict[str, Decimal | str | int] | None = None, maker_fee: Decimal | str = "0.0015",
                 taker_fee: Decimal | str = "0.0025", slippage: Decimal | str = "0.0005",
                 market_info: dict[str, MarketInfo] | None = None, clock: Callable[[], int] | None = None,
                 weight_limit: int = 1000) -> None:
        self._balances: dict[str, Decimal] = {k: dec(v) for k, v in (balances or {}).items()}
        self.maker_fee, self.taker_fee, self.slippage = dec(maker_fee), dec(taker_fee), dec(slippage)
        self._info = market_info or {}
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._prices: dict[str, Decimal] = {}
        self._orders: dict[str, _Order] = {}              # nach eigener Order-ID
        self._fills: list[VenueFill] = []
        self._ids = itertools.count(1)
        self._faults: dict[str, deque[str]] = {}
        self._partial: deque[Decimal] = deque()
        self.duplicate_fills = False
        self.down = False
        self.withdrawals_blocked = False
        self.halted = False
        self.weight_limit = weight_limit
        self._weights: deque[tuple[int, int]] = deque()
        self.calls: list[tuple[str, str]] = []           # (Methode, Markt) fuer Tests: was wurde gefragt

    # -- Fehler einstellen ----------------------------------------------------

    def fail_next(self, method: str, kind: str, times: int = 1) -> None:
        if kind not in FAULTS or method not in WEIGHTS:
            raise ValueError(f"Unbekannter Fehler {method}/{kind}")
        self._faults.setdefault(method, deque()).extend([kind] * times)

    def partial_next(self, share: Decimal | str) -> None:
        share = dec(share)
        if not ZERO < share < ONE:
            raise ValueError("Anteil einer Teilausfuehrung muss zwischen 0 und 1 liegen")
        self._partial.append(share)

    # -- Markt ------------------------------------------------------------------

    def market_info(self, market: str) -> MarketInfo:
        return self._info.get(market, MarketInfo(market))

    def deposit(self, asset: str, amount: Decimal | str | int) -> None:
        self._balances[asset] = self._balances.get(asset, ZERO) + dec(amount)

    def set_price(self, market: str, price: Decimal | str | int) -> list[VenueFill]:
        """Neuer Kurs. Loest Stops und erreichte Limits aus. Gibt die dabei entstandenen Ausfuehrungen zurueck."""
        price = dec(price)
        if price <= 0:
            raise ValueError("Kurs muss positiv sein")
        self._prices[market] = price
        made: list[VenueFill] = []
        for rec in list(self._orders.values()):
            o = rec.order
            if o.market != market or not o.open:
                continue
            if o.order_type == STOP_LOSS and price <= o.trigger_price:
                made += self._execute(rec, self._fill_price(market, Side.SELL), self.taker_fee, o.amount - o.filled,
                                      final=True)
            elif o.order_type == LIMIT and ((o.side is Side.BUY and price <= o.price) or
                                            (o.side is Side.SELL and price >= o.price)):
                made += self._execute(rec, o.price, self.maker_fee, o.amount - o.filled, final=False)
        return made

    def price(self, market: str) -> Decimal:
        if market not in self._prices:
            raise VenueRejected(f"{market}: kein Kurs")
        return self._prices[market]

    # -- Schnittstelle Venue ----------------------------------------------------

    def weight_remaining(self) -> int:
        now = self._clock()
        return self.weight_limit - sum(w for t, w in self._weights if t > now - 60_000)

    def _enter(self, method: str, market: str = "") -> str | None:
        """Gemeinsamer Eingang jeder Anfrage: Erreichbarkeit, Gewichtspunkte, eingestellter Fehler."""
        self.calls.append((method, market))
        if self.down:
            raise VenueUnavailable("Boerse nicht erreichbar")
        now = self._clock()
        while self._weights and self._weights[0][0] <= now - 60_000:
            self._weights.popleft()
        used = sum(w for _, w in self._weights)
        if used + WEIGHTS[method] > self.weight_limit:
            raise VenueRateLimited(f"Anfragesperre: {used} von {self.weight_limit} Gewichtspunkten verbraucht")
        self._weights.append((now, WEIGHTS[method]))
        queue = self._faults.get(method)
        fault = queue.popleft() if queue else None
        if fault == "unavailable":
            raise VenueUnavailable("Boerse nicht erreichbar (eingestellter Fehler)")
        if fault == "rate_limited":
            raise VenueRateLimited("Anfragesperre (eingestellter Fehler)")
        if fault == "timeout_lost":
            raise VenueTimeout("Zeitueberschreitung (Anfrage nicht angekommen)")
        if fault == "reject":
            raise VenueRejected("Abgelehnt (eingestellter Fehler)")
        return fault                      # timeout_done: erst ausfuehren, dann Antwort verlieren

    def place(self, market: str, side: Side, order_type: str, *, client_order_id: str, operator_id: int,
              amount: Decimal | None = None, amount_quote: Decimal | None = None, price: Decimal | None = None,
              trigger_price: Decimal | None = None) -> VenueOrder:
        fault = self._enter("place", market)
        if not isinstance(operator_id, int) or isinstance(operator_id, bool) or operator_id <= 0:
            raise VenueRejected("operatorId fehlt oder ist keine positive Zahl")
        try:
            uuid.UUID(client_order_id)
        except (ValueError, TypeError, AttributeError):
            raise VenueRejected(f"clientOrderId {client_order_id!r} ist keine UUID") from None
        if client_order_id in self._orders:
            raise VenueRejected(f"clientOrderId {client_order_id} ist schon vergeben (Fehler 220)")
        if self.halted:
            raise VenueRejected(f"{market}: Handel gestoppt")
        if order_type not in (MARKET, LIMIT, STOP_LOSS):
            raise VenueRejected(f"Ordertyp {order_type!r} unbekannt")
        base, quote = market.split("/")
        info = self.market_info(market)
        ref = self.price(market)
        amount = None if amount is None else dec(amount)
        amount_quote = None if amount_quote is None else dec(amount_quote)
        if order_type == MARKET and (amount is None) == (amount_quote is None):
            raise VenueRejected("Market-Order braucht genau eines: amount oder amountQuote")
        if order_type != MARKET and amount is None:
            raise VenueRejected("Limit- und Stop-Order brauchen amount")
        if order_type == LIMIT and (price is None or dec(price) <= 0):
            raise VenueRejected("Limit-Order braucht einen positiven Preis")
        if order_type == STOP_LOSS and (side is not Side.SELL or trigger_price is None or dec(trigger_price) <= 0):
            raise VenueRejected("Stop-Order nur als Verkauf mit positivem Ausloesekurs")
        if amount is not None and (amount <= 0 or amount < info.min_qty):
            raise VenueRejected(f"{market}: Menge {amount} unter Mindestgroesse {info.min_qty}")
        value = amount_quote if amount_quote is not None else amount * dec(price or trigger_price or ref)
        if value < info.min_notional:
            raise VenueRejected(f"{market}: Wert {value} unter Mindestwert {info.min_notional}")
        rec = _Order(VenueOrder(client_order_id, f"x{next(self._ids)}", market, side, order_type,
                                AWAITING_TRIGGER if order_type == STOP_LOSS else NEW,
                                amount if amount is not None else ZERO, ZERO,
                                None if price is None else dec(price),
                                None if trigger_price is None else dec(trigger_price)), placed_ts=self._clock())
        # Guthaben pruefen und binden
        if side is Side.BUY:
            need = amount_quote if amount_quote is not None else amount * (dec(price) if order_type == LIMIT else ref) * (
                ONE + self.slippage + self.taker_fee)
            if self._free(quote) < need:
                raise VenueRejected(f"Zu wenig {quote}: frei {self._free(quote)}, noetig {need}")
            rec.quote_reserved = need
        else:
            if self._free(base) < amount:
                raise VenueRejected(f"Zu wenig {base}: frei {self._free(base)}, noetig {amount}")
            rec.base_reserved = amount
        self._orders[client_order_id] = rec
        if order_type == MARKET:
            qty = amount if amount is not None else amount_quote / (self._fill_price(market, side) * (ONE + self.taker_fee))
            self._execute(rec, self._fill_price(market, side), self.taker_fee, qty, final=True)
        elif order_type == LIMIT and ((side is Side.BUY and ref <= rec.order.price) or
                                      (side is Side.SELL and ref >= rec.order.price)):
            self._execute(rec, rec.order.price, self.maker_fee, rec.order.amount, final=False)
        if fault == "timeout_done":
            raise VenueTimeout("Zeitueberschreitung (Anfrage ausgefuehrt, Antwort verloren)")
        return self._view(rec)

    def get_order(self, market: str, client_order_id: str) -> VenueOrder | None:
        self._enter("get_order", market)
        rec = self._orders.get(client_order_id)
        return None if rec is None or rec.order.market != market else self._view(rec)

    def cancel(self, market: str, client_order_id: str, *, operator_id: int) -> None:
        fault = self._enter("cancel", market)
        if not isinstance(operator_id, int) or isinstance(operator_id, bool) or operator_id <= 0:
            raise VenueRejected("operatorId fehlt oder ist keine positive Zahl")
        rec = self._orders.get(client_order_id)
        if rec is None or rec.order.market != market or not rec.order.open:
            raise VenueRejected(f"Order {client_order_id} gibt es nicht oder sie ist nicht mehr aktiv (Fehler 240)")
        rec.order = replace(rec.order, status=CANCELED)
        rec.quote_reserved = rec.base_reserved = ZERO
        if fault == "timeout_done":
            raise VenueTimeout("Zeitueberschreitung (Stornierung ausgefuehrt, Antwort verloren)")

    def open_orders(self, market: str) -> list[VenueOrder]:
        self._enter("open_orders", market)
        return [self._view(r) for r in self._orders.values() if r.order.market == market and r.order.open]

    def fills(self, market: str, since_ts: int = 0) -> list[VenueFill]:
        self._enter("fills", market)
        out = [f for f in self._fills if f.market == market and f.ts >= since_ts]
        return [f for f in out for _ in range(2)] if self.duplicate_fills else out

    def balances(self) -> dict[str, Decimal]:
        self._enter("balances")
        return {k: v for k, v in self._balances.items() if v != 0}

    def status(self) -> VenueStatus:
        self._enter("status")
        return VenueStatus(trading=not self.halted, withdrawals=not self.withdrawals_blocked,
                           detail="Handel gestoppt" if self.halted else "")

    # -- intern -------------------------------------------------------------------

    def _free(self, asset: str) -> Decimal:
        held = ZERO
        for rec in self._orders.values():
            if rec.order.open:
                base, quote = rec.order.market.split("/")
                held += rec.quote_reserved if asset == quote else ZERO
                held += rec.base_reserved if asset == base else ZERO
        return self._balances.get(asset, ZERO) - held

    def _fill_price(self, market: str, side: Side) -> Decimal:
        ref = self.price(market)
        return ref * (ONE + self.slippage) if side is Side.BUY else ref * (ONE - self.slippage)

    def _execute(self, rec: _Order, price: Decimal, fee_rate: Decimal, qty: Decimal, *, final: bool) -> list[VenueFill]:
        """Fuehrt (einen Teil) einer Order aus und bucht das Konto. ``final``: ein Rest verfaellt (Market, Stop)."""
        if self._partial:
            qty = qty * self._partial.popleft()
            partial = True
        else:
            partial = False
        o = rec.order
        base, quote = o.market.split("/")
        fee = qty * price * fee_rate
        if o.side is Side.BUY:
            self._balances[base] = self._balances.get(base, ZERO) + qty
            self._balances[quote] = self._balances.get(quote, ZERO) - qty * price - fee
        else:
            self._balances[base] = self._balances.get(base, ZERO) - qty
            self._balances[quote] = self._balances.get(quote, ZERO) + qty * price - fee
        fill = VenueFill(f"f{next(self._ids)}", o.client_order_id, o.market, o.side, qty, price, fee, quote, self._clock())
        self._fills.append(fill)
        filled = o.filled + qty
        amount = o.amount if o.amount > 0 else filled
        if partial and not final:
            status = PARTIAL
        elif partial and final:
            status = CANCELED          # Rest einer Market- oder Stop-Order verfaellt
        else:
            status = FILLED
        rec.order = replace(o, status=status, filled=filled, amount=amount, fills=o.fills + (fill,))
        if status == PARTIAL:
            if o.side is Side.BUY:
                rec.quote_reserved = max(ZERO, rec.quote_reserved - qty * price - fee)
            else:
                rec.base_reserved = max(ZERO, rec.base_reserved - qty)
        else:
            rec.quote_reserved = rec.base_reserved = ZERO
        return [fill]

    def _view(self, rec: _Order) -> VenueOrder:
        o = rec.order
        return replace(o, fills=o.fills + o.fills) if self.duplicate_fills else o
