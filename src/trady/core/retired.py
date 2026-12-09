"""Strategie-Familien, die der Nutzer stillgelegt hat (Status Retired fuer die ganze Familie).

Liegt bewusst ausserhalb der Strategie-Module: deren Quelltext geht in die Pruefsumme jeder Version ein.
Eine Familie hier heisst: keine neue Version, keine Research-Variante, kein Paper-Betrieb, und jede vorhandene
Version im Register wird vom System mit diesem Grund auf Retired gesetzt.
Aendern nur auf Entscheidung des Nutzers (mit Datum, siehe docs/BAUPLAN-AENDERUNGEN.md).
"""

from __future__ import annotations

_DAY = ("Entscheidung des Nutzers vom 09.12.2026: Day Trading pausiert. Ergebnis Phase 2: verliert nach Kosten auf "
        "USDC (docs/PHASE2-ERGEBNISSE.md)")

RETIRED_FAMILIES: dict[str, str] = {
    "vwap_reversion": _DAY + "; ungesehen -48,7 %, Pruefprogramm 2 von 10",
    "opening_range_breakout": _DAY + "; ungesehen -24,9 %, Pruefprogramm 3 von 10",
    "intraday_momentum": _DAY + "; ungesehen -65,4 %, Pruefprogramm 2 von 10",
    "volatility_squeeze": _DAY + "; ungesehen -39,9 %, Pruefprogramm 2 von 10",
    "momentum_rotation": ("Entscheidung des Nutzers vom 09.12.2026: Ergebnis haengt am Starttag (Kraken ab 2018: "
                          "-34,9 % bis +657,1 % je nach Starttag, docs/PHASE2-ERGEBNISSE.md)"),
}


def family_of(name: str) -> str:
    return name.split("+")[0]


def retired_reason(name: str) -> str | None:
    """Grund, wenn die Familie der Strategie ``name`` stillgelegt ist, sonst None."""
    return RETIRED_FAMILIES.get(family_of(name))
