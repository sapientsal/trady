"""Geld, Preise und Stueckzahlen sind ``Decimal``, nie ``float`` (Sicherheitsregel).

Gleitkommazahlen kommen nur an zwei Stellen vor: in Kennzahlen und Indikatoren
(Statistik, kein Geld) und an der Grenze zu fremden Daten. Dort wandelt ``dec``
sie ueber ihre kuerzeste Dezimaldarstellung um, also ohne Binaer-Rauschen.
"""

from __future__ import annotations

import math
import re
from decimal import ROUND_DOWN, Decimal
from typing import Any

ZERO = Decimal(0)
ONE = Decimal(1)
DUST = Decimal("1e-12")


def dec(value: Any) -> Decimal:
    """Wandelt in Decimal. Unendlich, NaN, bool und None sind Fehler, kein stiller Ersatzwert."""
    if isinstance(value, Decimal):
        out = value
    elif isinstance(value, bool) or value is None:
        raise TypeError(f"Kein Geldbetrag: {value!r}")
    elif isinstance(value, int):
        return Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Kein gueltiger Geldbetrag: {value!r}")
        return Decimal(repr(value))
    elif isinstance(value, str):
        out = Decimal(value)
    else:
        raise TypeError(f"Kein Geldbetrag: {value!r}")
    if not out.is_finite():
        raise ValueError(f"Kein gueltiger Geldbetrag: {value!r}")
    return out


def canon(value: Any) -> Decimal:
    """Derselbe Wert in eindeutiger Schreibweise ohne Exponent und ohne Nullen am Ende (8730.0 -> 8730).

    Rechnerisch gleich, aber die Schreibweise geht in Pruefsummen ein: Kerzen aus dem Kerzenspeicher und aus einem
    abgelegten Datensatz muessen gleich aussehen, sonst meldet ``trady rerun`` eine Abweichung, wo keine ist.
    """
    text = format(dec(value).normalize(), "f")
    return Decimal("0" if text in ("-0", "") else text)


_PLAIN_NUMBER = re.compile(r"[0-9]+(\.[0-9]+)?")


def parse_exchange_number(value: Any) -> Decimal:
    """Zahl aus einer Boersenantwort. Nur die schlichte Schreibweise wie in der Bitvavo-Doku ("123.45"): kein
    Leerzeichen, kein Unterstrich, kein Exponent, kein Vorzeichen. Alles andere ist ein Fehler (offener Punkt 25)."""
    if not isinstance(value, str) or not _PLAIN_NUMBER.fullmatch(value):
        raise ValueError(f"Keine Zahl in der Schreibweise der Boerse: {value!r}")
    return Decimal(value)


def dec_or_none(value: Any) -> Decimal | None:
    return None if value is None else dec(value)


def floor_to(value: Decimal, step: Decimal) -> Decimal:
    """Rundet auf ein Vielfaches von ``step`` ab (Stueckelung der Boerse). Nie aufrunden: sonst fehlt Guthaben."""
    if step <= 0:
        raise ValueError("Schrittweite muss positiv sein")
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def jsonable(value: Any) -> Any:
    """Fuer ``json.dumps(default=...)``: Decimal als Text, damit keine Stelle verloren geht."""
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Nicht als JSON darstellbar: {type(value).__name__}")
