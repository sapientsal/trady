"""Kostenregel (Bauplan V1.1 final, B): Trade nur, wenn die erwarteten Kosten hoechstens 15 % des Trade-Risikos sind.

Trade-Risiko = Verlust am Stop inklusive geschaetzter Kosten, als Anteil der Position: Stop-Abstand + Kosten.
Kosten = Ein- und Ausstieg zusammen, als Anteil der Position.

Dieses Modul rechnet nur aus, ob eine Strategie mit ihrem Stop-Abstand die Regel auf einem Markt erfuellen KANN.
Es entscheidet nichts: durchgesetzt wird die Regel je Trade vom Risk Manager (Phase 3).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from trady.core.costs import CostModel
from trady.core.money import ONE, ZERO, dec


@dataclass(frozen=True)
class CostCase:
    name: str
    costs: Decimal               # Hin- und Rueckweg, Anteil der Position
    risk: Decimal                # Stop-Abstand + Kosten
    share: Decimal               # Kosten / Risiko
    ok: bool
    min_stop: Decimal            # kleinster Stop-Abstand, mit dem die Regel in diesem Fall erfuellt ist


def round_trip_costs(costs: CostModel) -> dict[str, Decimal]:
    """Kosten fuer Hin- und Rueckweg je Ausfuehrungsart. Eine Market-Order zahlt Taker-Gebuehr, halben Spread und
    Slippage; eine Limit-Order die Maker-Gebuehr. Ein ausgeloester Stop ist immer eine Market-Order."""
    market = costs.taker_fee + costs.half_spread + costs.slippage
    limit = costs.maker_fee
    return {
        "Market rein, Market raus": 2 * market,
        "Limit rein, Market raus (z. B. Stop)": limit + market,
        "Limit rein, Limit raus": 2 * limit,
    }


def check(stop: Decimal | str | float, costs: CostModel, max_share: Decimal | str = "0.15") -> list[CostCase]:
    stop, max_share = dec(str(stop)), dec(str(max_share))
    if stop <= ZERO or not ZERO < max_share < ONE:
        raise ValueError("Stop-Abstand und Grenze muessen positiv sein")
    out = []
    for name, c in round_trip_costs(costs).items():
        risk = stop + c
        # c <= max * (stop + c)  <=>  stop >= c * (1 - max) / max
        out.append(CostCase(name, c, risk, c / risk, c <= max_share * risk, c * (ONE - max_share) / max_share))
    return out
