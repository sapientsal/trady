"""Positionsgroesse: EINE Funktion fuer Backtest und Order-Weg (BAUPLAN-AENDERUNGEN, 10.12.2026, Punkt a).

Der Risk Manager (ueber den Portfolio Manager) und die Backtest-Engine rufen beide ``size_entry`` auf. Es gibt
keine zweite Kopie der Formel. Die Funktion rechnet:

1. Kostenregel: erwartete Kosten hoechstens ``max_cost_share_of_risk`` des Trade-Risikos, sonst kein Einstieg.
2. Groesse nach Risiko: Risiko je Trade (Anteil des Kapitals) / Verlust je Stueck bis zum Stop samt Kosten.
3. Verkleinern auf den Platz unter jeder Grenze, in dieser Reihenfolge: offenes Gesamtrisiko, gebundenes Kapital
   im Topf, gebundenes Kapital insgesamt, Hoechstanteil je Coin, Hoechstanteil je Strategie. Ist eine Grenze schon
   erreicht: kein Einstieg.
4. Abrunden auf die Nachkommastellen der Boerse (nie aufrunden), dann Mindestwert der Boerse pruefen.

Werte sind Decimal. Kapital und Werte in der Quote-Waehrung des Marktes (im Order-Weg Euro).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from typing import Iterable

from trady.core.costs import CostModel
from trady.core.money import ONE, ZERO, dec


@dataclass(frozen=True)
class Exposure:
    """Offene Position oder offene Einstiegs-Order. ``cost_rate``: Kosten des Verkaufs als Anteil des Werts."""

    strategy: str
    area: str
    market: str
    qty: Decimal
    price: Decimal
    stop: Decimal
    cost_rate: Decimal = ZERO

    def __post_init__(self) -> None:
        for name in ("qty", "price", "stop", "cost_rate"):
            object.__setattr__(self, name, dec(getattr(self, name)))

    @property
    def value(self) -> Decimal:
        return self.qty * self.price

    @property
    def risk(self) -> Decimal:
        return max(ZERO, self.qty * (self.price - self.stop)) + self.value * self.cost_rate


@dataclass(frozen=True)
class SizeLimits:
    """Die Grenzen, die die Groesse bestimmen. Anteile beziehen sich auf ``capital``."""

    risk_per_trade: Decimal
    max_cost_share_of_risk: Decimal
    max_open_risk: Decimal
    risk_block: tuple[str, ...]
    max_committed_pot: Decimal
    pot_name: str
    max_committed: Decimal
    max_per_coin: Decimal | None              # None: keine Coin-Grenze (Risk Manager allein, ohne Portfolio Manager)
    strategy_cap: Decimal | None              # fester Betrag je Strategie; None: keine Strategie-Grenze

    def __post_init__(self) -> None:
        for name in ("risk_per_trade", "max_cost_share_of_risk", "max_open_risk", "max_committed_pot", "max_committed"):
            object.__setattr__(self, name, dec(getattr(self, name)))
        for name in ("max_per_coin", "strategy_cap"):
            if getattr(self, name) is not None:
                object.__setattr__(self, name, dec(getattr(self, name)))
        object.__setattr__(self, "risk_block", tuple(self.risk_block))


@dataclass(frozen=True)
class Size:
    """Ergebnis. ``qty`` 0 heisst: kein Einstieg, ``reason`` sagt warum."""

    qty: Decimal
    reason: str
    risk: Decimal = ZERO
    limited_by: str = ""

    @property
    def approved(self) -> bool:
        return self.qty > 0


def sell_cost_rate(costs: CostModel) -> Decimal:
    """Kosten eines Verkaufs zum Marktpreis als Anteil des Werts: Taker-Gebuehr, halber Spread, Slippage."""
    return costs.taker_fee + costs.half_spread + costs.slippage


def entry_cost_rate(costs: CostModel) -> Decimal:
    """Erwartete Kosten eines Trades (Kauf und Verkauf) als Anteil des Einstiegswerts. Grundlage der Kostenregel und
    Teil des Risikos je Stueck."""
    return 2 * sell_cost_rate(costs)


def floor_qty(qty: Decimal, decimals: int) -> Decimal:
    """Abrunden auf die Nachkommastellen der Boerse. Nie aufrunden: sonst waere die Order groesser als erlaubt."""
    return dec(qty).quantize(ONE.scaleb(-decimals), rounding=ROUND_DOWN)


def price_jump_refusal(last_return: Decimal | None, max_jump: Decimal) -> str | None:
    """Kurssprung-Schutz (Bauplan 7, technische Sicherung): hat sich der Schlusskurs der Signalkerze gegenueber der
    Kerze davor um mehr als ``max_jump`` bewegt (hinauf oder hinunter), gibt es in diesem Markt keinen Einstieg.
    Liefert den Grund der Ablehnung oder ``None``. EINE Funktion fuer Backtest und Order-Weg (P3-F13).

    Warum: die Groesse wird zum Schlusskurs der Signalkerze gerechnet, gekauft wird zur naechsten Eroeffnung. Nach
    einem Ausreisser oder Absturz passen Kurs, Stop und Risiko nicht mehr zusammen. Ausstiege betrifft das nie."""
    max_jump = dec(max_jump)
    if max_jump <= 0:
        raise ValueError(f"max_price_jump muss groesser als 0 sein, ist {max_jump}")
    if last_return is None or abs(dec(last_return)) <= max_jump:
        return None
    return (f"Ungewoehnlicher Kurssprung {dec(last_return):+.2%} in der Signalkerze (Grenze {max_jump:.0%}): "
            "kein Einstieg")


def _coin(market: str) -> str:
    return market.split("/")[0]


def size_entry(*, strategy: str, area: str, market: str, price: Decimal, stop: Decimal, cost_rate: Decimal,
               capital: Decimal, exposures: Iterable[Exposure], limits: SizeLimits, qty_decimals: int | None,
               min_notional: Decimal | int | str = 0) -> Size:
    """Groesse eines Einstiegs. ``exposures``: alle offenen Positionen und offenen Einstiegs-Orders (samt der im
    selben Takt schon geplanten). ``qty_decimals`` None: nicht runden (nur fuer den Risk Manager allein)."""
    price, stop, cost_rate, capital = dec(price), dec(stop), dec(cost_rate), dec(capital)
    exposures = tuple(exposures)
    if not ZERO < stop < price:
        return Size(ZERO, f"Stop {stop} muss ueber 0 und unter dem Einstieg {price} liegen")
    if capital <= 0:
        return Size(ZERO, f"kein Kapital ({capital})")
    cost = price * cost_rate
    per_unit = price - stop + cost
    if cost > limits.max_cost_share_of_risk * per_unit:
        return Size(ZERO, f"Kostenregel: erwartete Kosten {cost / per_unit:.1%} des Trade-Risikos, erlaubt "
                          f"{limits.max_cost_share_of_risk:.0%}")
    qty = limits.risk_per_trade * capital / per_unit
    limited = ""
    # Offenes Gesamtrisiko (Risiken aller offenen Positionen werden addiert)
    room = limits.max_open_risk * capital - sum((e.risk for e in exposures), ZERO)
    if room <= 0:
        return Size(ZERO, f"offenes Gesamtrisiko erreicht ({limits.max_open_risk:.1%} des Kapitals, Risikoblock "
                          f"{', '.join(limits.risk_block)})")
    if room / per_unit < qty:
        qty, limited = room / per_unit, (f"offenes Gesamtrisiko ({limits.max_open_risk:.1%}, Risikoblock "
                                         f"{', '.join(limits.risk_block)})")
    # Gebundenes Kapital und Hoechstanteile, gemessen am Positionswert
    rooms = [
        (limits.max_committed_pot * capital - sum((e.value for e in exposures if e.area == area), ZERO),
         f"gebundenes Kapital {limits.pot_name} ({limits.max_committed_pot:.0%})"),
        (limits.max_committed * capital - sum((e.value for e in exposures), ZERO),
         f"gebundenes Kapital insgesamt ({limits.max_committed:.0%})"),
    ]
    if limits.max_per_coin is not None:
        rooms.append((limits.max_per_coin * capital
                      - sum((e.value for e in exposures if _coin(e.market) == _coin(market)), ZERO),
                      f"Obergrenze je Coin ({limits.max_per_coin:.0%})"))
    if limits.strategy_cap is not None:
        rooms.append((limits.strategy_cap - sum((e.value for e in exposures if e.strategy == strategy), ZERO),
                      f"Obergrenze je Strategie ({limits.strategy_cap:.2f} EUR)"))
    for room_value, name in rooms:
        if room_value <= 0:
            return Size(ZERO, f"{name} ausgeschoepft")
        if room_value / price < qty:
            qty, limited = room_value / price, name
    if qty_decimals is not None:
        qty = floor_qty(qty, qty_decimals)
    if qty <= 0 or qty * price < dec(min_notional):
        return Size(ZERO, f"Nach den Grenzen ({limited or 'Risiko je Trade'}) bleibt ein Wert von {qty * price:.2f}, "
                          f"unter dem Mindestwert {dec(min_notional)}")
    why = (f"Risiko {qty * per_unit:.2f} EUR ({limits.risk_per_trade:.2%} von {capital:.2f})"
           + (f", verkleinert: {limited}" if limited else ""))
    return Size(qty, why, qty * per_unit, limited)
