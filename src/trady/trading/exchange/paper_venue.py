"""Paper-Boerse: die simulierte Boerse mit echten Kursen, gespeichert in der Datenbank (Bauplan V1.1 final, A).

* Dieselbe Schnittstelle ``Venue`` wie die echte Boerse; der Order State Manager merkt keinen Unterschied.
* Ausfuehrungsregeln aus ``core.costs``, genau wie im Backtest: Market-Order zum Kurs plus halber Spread und
  Slippage; Limit erst, wenn der Kurs klar durch das Limit handelt; Stop zum Stop-Kurs oder bei Kursluecke zur
  schlechteren Eroeffnung.
* ``set_price`` setzt nur den aktuellen Kurs (Grundlage fuer Market-Orders). Limits und Stops prueft ``apply_bar``
  mit der ganzen Kerze, so wie der Backtest.
* Nach jeder Aenderung wird der ganze Zustand gespeichert (eine Zeile je Konto und Modus). Ein Neustart des
  Handelsprozesses findet die Boerse so vor, wie er sie verlassen hat.
"""

from __future__ import annotations

import itertools
import json
from decimal import Decimal
from typing import Any, Callable

from trady.core.costs import CostModel, limit_is_filled, stop_fill_price
from trady.core.db import DEFAULT_ACCOUNT_ID, Connection, now_ms
from trady.core.models import Candle, Side
from trady.core.money import ZERO, dec
from trady.trading.exchange.base import MarketInfo
from trady.trading.exchange.simulated import SimulatedExchange, _Order
from trady.trading.exchange.venue import LIMIT, STOP_LOSS, VenueFill, VenueOrder


def _num(v: Decimal | None) -> str | None:
    return None if v is None else str(v)


def _fill_out(f: VenueFill) -> dict[str, Any]:
    return {"fill_id": f.fill_id, "client_order_id": f.client_order_id, "market": f.market, "side": f.side.value,
            "qty": _num(f.qty), "price": _num(f.price), "fee": _num(f.fee), "fee_currency": f.fee_currency, "ts": f.ts}


def _fill_in(d: dict[str, Any]) -> VenueFill:
    return VenueFill(d["fill_id"], d["client_order_id"], d["market"], Side(d["side"]), dec(d["qty"]), dec(d["price"]),
                     None if d["fee"] is None else dec(d["fee"]), d["fee_currency"], int(d["ts"]))


class PaperVenue(SimulatedExchange):
    def __init__(self, conn: Connection, costs: CostModel, *, mode: str = "paper", account_id: int = DEFAULT_ACCOUNT_ID,
                 market_info: dict[str, MarketInfo] | None = None, clock: Callable[[], int] | None = None) -> None:
        if mode not in ("dev", "paper"):
            raise ValueError("Die Paper-Boerse gibt es nur in dev und paper")
        super().__init__(maker_fee=costs.maker_fee, taker_fee=costs.taker_fee,
                         slippage=costs.half_spread + costs.slippage, market_info=market_info, clock=clock,
                         weight_limit=1_000_000)
        self.conn, self.costs, self.mode, self.account_id = conn, costs, mode, account_id
        self._busy = False
        self._load()

    # -- Speicher --------------------------------------------------------------------

    KEEP_FINAL_ORDERS = 500          # erledigte Orders, die die Boerse noch kennt (Bitvavo: Handelsverlauf begrenzt)
    KEEP_FILLS = 2000

    def _prune(self) -> None:
        final = [cid for cid, rec in self._orders.items() if not rec.order.open]
        for cid in final[:max(0, len(final) - self.KEEP_FINAL_ORDERS)]:
            del self._orders[cid]
        needed = {f.fill_id for rec in self._orders.values() for f in rec.order.fills}
        cut = len(self._fills) - self.KEEP_FILLS
        self._fills = [f for i, f in enumerate(self._fills) if i >= cut or f.fill_id in needed]

    def _state(self) -> dict[str, Any]:
        self._prune()
        next_id = next(self._ids)
        self._ids = itertools.count(next_id)
        orders = []
        for rec in self._orders.values():
            o = rec.order
            orders.append({"client_order_id": o.client_order_id, "exchange_order_id": o.exchange_order_id,
                           "market": o.market, "side": o.side.value, "order_type": o.order_type, "status": o.status,
                           "amount": _num(o.amount), "filled": _num(o.filled), "price": _num(o.price),
                           "trigger_price": _num(o.trigger_price), "fills": [f.fill_id for f in o.fills],
                           "quote_reserved": _num(rec.quote_reserved), "base_reserved": _num(rec.base_reserved),
                           "placed_ts": rec.placed_ts})
        return {"next_id": next_id, "balances": {k: _num(v) for k, v in self._balances.items()},
                "prices": {k: _num(v) for k, v in self._prices.items()},
                "fills": [_fill_out(f) for f in self._fills], "orders": orders}

    def _save(self) -> None:
        self.conn.execute(
            "INSERT INTO sim_venue_state (account_id, mode, state_json, updated_ts) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (account_id, mode) DO UPDATE SET state_json = excluded.state_json, updated_ts = excluded.updated_ts",
            (self.account_id, self.mode, json.dumps(self._state(), sort_keys=True), now_ms()))
        self.conn.commit()

    def _load(self, lock: bool = False) -> None:
        """Liest den gespeicherten Zustand. Mehrere Prozesse (Bot und Notabschaltung) teilen sich so eine Boerse;
        veraendernde Anfragen sperren die Zeile bis zum Speichern."""
        row = self.conn.execute("SELECT state_json FROM sim_venue_state WHERE account_id = ? AND mode = ?"
                                + (" FOR UPDATE" if lock else ""), (self.account_id, self.mode)).fetchone()
        if row is None:
            return
        s = json.loads(row[0])
        self._ids = itertools.count(int(s["next_id"]))
        self._balances = {k: dec(v) for k, v in s["balances"].items()}
        self._prices = {k: dec(v) for k, v in s["prices"].items()}
        self._fills = [_fill_in(f) for f in s["fills"]]
        by_id = {f.fill_id: f for f in self._fills}
        self._orders = {}
        for d in s["orders"]:
            order = VenueOrder(d["client_order_id"], d["exchange_order_id"], d["market"], Side(d["side"]),
                               d["order_type"], d["status"], dec(d["amount"]), dec(d["filled"]),
                               None if d["price"] is None else dec(d["price"]),
                               None if d["trigger_price"] is None else dec(d["trigger_price"]),
                               tuple(by_id[i] for i in d["fills"]))
            # Zustand von vor dem 16.12.2026 kennt den Zeitpunkt der Order nicht: dann gilt in ``apply_bar`` der
            # Kerzenbeginn (bisheriges Verhalten), ausdruecklich und nur dort
            placed = d.get("placed_ts")
            self._orders[d["client_order_id"]] = _Order(order, dec(d["quote_reserved"]), dec(d["base_reserved"]),
                                                        None if placed is None else int(placed))

    # -- jede Anfrage liest den gespeicherten Stand; veraendernde sperren und speichern -------------

    def _call(self, fn: Callable[..., Any], *args: Any, write: bool, **kwargs: Any) -> Any:
        if self._busy:                                  # Aufruf innerhalb einer Anfrage: Stand ist schon geladen
            return fn(*args, **kwargs)
        self._busy = True
        try:
            self._load(lock=write)
            try:
                return fn(*args, **kwargs)
            finally:
                if write:
                    self._save()
                else:
                    self.conn.commit()
        finally:
            self._busy = False

    def place(self, *args: Any, **kwargs: Any) -> VenueOrder:
        return self._call(super().place, *args, write=True, **kwargs)

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        return self._call(super().cancel, *args, write=True, **kwargs)

    def deposit(self, asset: str, amount: Decimal | str | int) -> None:
        return self._call(super().deposit, asset, amount, write=True)

    def get_order(self, market: str, client_order_id: str) -> VenueOrder | None:
        return self._call(super().get_order, market, client_order_id, write=False)

    def open_orders(self, market: str) -> list[VenueOrder]:
        return self._call(super().open_orders, market, write=False)

    def fills(self, market: str, since_ts: int = 0) -> list[VenueFill]:
        return self._call(super().fills, market, since_ts, write=False)

    def balances(self) -> dict[str, Decimal]:
        return self._call(super().balances, write=False)

    def price(self, market: str) -> Decimal:
        return self._call(super().price, market, write=False)

    def set_price(self, market: str, price: Decimal | str | int) -> list[VenueFill]:
        """Nur der aktuelle Kurs. Limits und Stops prueft ``apply_bar`` (Regeln des Backtests)."""
        price = dec(price)
        if price <= 0:
            raise ValueError("Kurs muss positiv sein")

        def run() -> list[VenueFill]:
            self._prices[market] = price
            return []
        return self._call(run, write=True)

    def apply_bar(self, market: str, bar: Candle) -> list[VenueFill]:
        """Prueft liegende Stops und Limits gegen eine abgeschlossene Kerze. Stops zuerst (vorsichtig: bei einer
        Kerze, die beides erreicht, gilt der Stop)."""
        def run() -> list[VenueFill]:
            clock = self._clock
            try:
                return check()
            finally:
                self._clock = clock

        def check() -> list[VenueFill]:
            made: list[VenueFill] = []
            recs = [r for r in self._orders.values() if r.order.market == market and r.order.open]
            for rec in sorted(recs, key=lambda r: r.order.order_type != STOP_LOSS):
                o = rec.order
                # Wie im Backtest: Ausfuehrung in dieser Kerze. Aber nie vor der Order selbst: ein Stop, der 30 s nach
                # Kerzenbeginn gesetzt wurde, kann nicht zum Kerzenbeginn ausgefuehrt sein (sonst laege der Verkauf
                # vor dem Kauf, P3-F01). Preis und Menge bleiben die des Backtests.
                when = bar.ts if rec.placed_ts is None else max(bar.ts, rec.placed_ts)
                self._clock = lambda when=when: when
                if o.order_type == STOP_LOSS:
                    price = stop_fill_price(o.trigger_price, bar, self.costs)
                    if price is not None:
                        made += self._execute(rec, price, self.taker_fee, o.amount - o.filled, final=True)
                elif o.order_type == LIMIT and limit_is_filled(o.price, bar, o.side is Side.BUY, self.costs):
                    made += self._execute(rec, o.price, self.maker_fee, o.amount - o.filled, final=False)
            self._prices[market] = bar.close
            return made
        return self._call(run, write=True)

    def total_value(self, quote: str) -> Decimal:
        """Kontowert in der Quote-Waehrung zum aktuellen Kurs (fuer Anzeige und Abgleich)."""
        balances = self.balances()
        return balances.get(quote, ZERO) + sum((q * self.price(f"{a}/{quote}") for a, q in balances.items()
                                                if a != quote and q), ZERO)
