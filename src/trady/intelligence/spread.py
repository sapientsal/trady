"""Spread und Orderbuchtiefe aufzeichnen und auswerten (Bauplan 2: USDC oder Euro).

Gewaehlt wird der Markt mit den niedrigeren Gesamtkosten (Gebuehr plus Spread
plus Preiswirkung der eigenen Ordergroesse). Die Aufzeichnung braucht nur
oeffentliche Marktdaten, keinen Schluessel.
"""

from __future__ import annotations

from trady.core.money import dec, jsonable

import json
from trady.core.db import Connection
from dataclasses import dataclass
from typing import Any, Protocol

from trady.core.db import now_ms


class OrderBookSource(Protocol):
    name: str

    def fetch_order_book(self, market: str, depth: int = 25) -> dict[str, list[list[float]]]:
        """``{"bids": [[preis, menge], ...], "asks": [[preis, menge], ...]}``, beste zuerst."""
        ...


class CcxtOrderBook:
    def __init__(self, exchange_id: str = "bitvavo", *, client: Any = None) -> None:
        self.name = exchange_id
        if client is None:
            import ccxt

            client = getattr(ccxt, exchange_id)({"enableRateLimit": True})
        self._client = client

    def fetch_order_book(self, market: str, depth: int = 25) -> dict[str, list[list[float]]]:
        book = self._client.fetch_order_book(market, depth)
        return {"bids": [[dec(p), dec(q)] for p, q, *_ in book["bids"]],
                "asks": [[dec(p), dec(q)] for p, q, *_ in book["asks"]]}


def record_sample(conn: Connection, source: OrderBookSource, market: str, *, depth: int = 25,
                  ts: int | None = None) -> bool:
    """Speichert einen Orderbuch-Schnappschuss. Liefert False bei leerem oder gekreuztem Buch."""
    book = source.fetch_order_book(market, depth)
    if not book["bids"] or not book["asks"]:
        return False
    book = {side: [[dec(p), dec(q)] for p, q in book[side]] for side in ("bids", "asks")}
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    if bid <= 0 or ask <= bid:
        return False
    conn.execute(
        "INSERT INTO spread_samples (exchange, market, ts, bid, ask, depth_json) VALUES (?, ?, ?, ?, ?, ?)",
        (source.name, market, ts if ts is not None else now_ms(), bid, ask, json.dumps(book, default=jsonable)),
    )
    conn.commit()
    return True


def impact(levels: list[list[float]], notional: float, mid: float) -> float | None:
    """Preiswirkung einer Market-Order ueber ``notional`` (Quote-Waehrung) relativ zur Mitte.

    Enthaelt den halben Spread. ``None``, wenn das Buch dafuer zu duenn ist.
    """
    remaining, cost, qty = float(notional), 0.0, 0.0     # Auswertung ist Statistik, kein Geld
    for price, amount in levels:
        price, amount = float(price), float(amount)
        take = min(remaining, price * amount)
        cost += take
        qty += take / price
        remaining -= take
        if remaining <= 1e-12:
            return abs(cost / qty - mid) / mid
    return None


@dataclass
class SpreadStats:
    market: str
    samples: int
    mean_spread: float          # (Brief - Geld) / Mitte
    median_spread: float
    mean_half_spread_impact: float | None   # Kosten einer Seite fuer die Ordergroesse, inkl. halbem Spread
    thin_book_share: float      # Anteil der Schnappschuesse, in denen die Order nicht ins Buch passt
    taker_fee: float

    @property
    def round_trip_cost(self) -> float | None:
        """Kauf und Verkauf als Market-Order: 2 x (Gebuehr + Preiswirkung)."""
        if self.mean_half_spread_impact is None:
            return None
        return 2 * (self.taker_fee + self.mean_half_spread_impact)


def analyze(conn: Connection, exchange: str, market: str, *, taker_fee: float,
            order_notional: float = 250.0) -> SpreadStats | None:
    rows = conn.execute(
        "SELECT bid, ask, depth_json FROM spread_samples WHERE exchange = ? AND market = ? ORDER BY ts",
        (exchange, market),
    ).fetchall()
    if not rows:
        return None
    spreads, impacts, thin = [], [], 0
    for bid, ask, depth_json in rows:
        bid, ask = float(bid), float(ask)
        mid = (bid + ask) / 2
        spreads.append((ask - bid) / mid)
        book = json.loads(depth_json)
        buy, sell = impact(book["asks"], order_notional, mid), impact(book["bids"], order_notional, mid)
        if buy is None or sell is None:
            thin += 1
        else:
            impacts.append((buy + sell) / 2)
    spreads.sort()
    return SpreadStats(
        market=market,
        samples=len(rows),
        mean_spread=sum(spreads) / len(spreads),
        median_spread=spreads[len(spreads) // 2],
        mean_half_spread_impact=sum(impacts) / len(impacts) if impacts else None,
        thin_book_share=thin / len(rows),
        taker_fee=float(taker_fee),
    )


def compare_quotes(stats: dict[str, list[SpreadStats]]) -> tuple[str | None, dict[str, float]]:
    """Vergleicht Quote-Waehrungen ueber alle Coins. Liefert (Empfehlung, mittlere Kosten je Quote).

    Eine Quote ohne vollstaendige Messung fuer alle Coins bekommt keine Empfehlung.
    """
    costs: dict[str, float] = {}
    for quote, items in stats.items():
        values = [s.round_trip_cost for s in items]
        if items and all(v is not None for v in values):
            costs[quote] = sum(values) / len(values)  # type: ignore[arg-type]
    best = min(costs, key=costs.get) if costs else None
    return best, costs


MIN_MEASURED_DAYS = 7          # Bauplan J: Spread und Tiefe eine Woche messen, bevor ein Ergebnis darauf baut


def measured_days(conn: Connection, exchange: str, market: str) -> int:
    """Zahl der UTC-Tage, an denen fuer diesen Markt Spread und Tiefe gemessen wurden (0, wenn nie).

    Gezaehlt werden Tage mit Messung, nicht der Abstand zwischen erster und letzter: zwei Proben im Abstand von
    acht Tagen sind zwei Tage, keine Woche.
    """
    return int(conn.execute("SELECT COUNT(DISTINCT ts / 86400000) FROM spread_samples WHERE exchange = ? AND market = ?",
                            (exchange, market)).fetchone()[0])
