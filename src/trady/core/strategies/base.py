"""Strategie-Schnittstelle: Daten rein, Signal raus.

Eine Strategie bekommt die Kerzen einzeln, Kerze fuer Kerze, im Backtest genau
wie im Live-Betrieb. Sie sieht nie die ganze Zeitreihe und kann darum technisch
nicht in die Zukunft schauen. Ihren Verlauf merkt sie sich selbst.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, ClassVar

from trady.core.models import Bar, Candle, OrderType, Signal
from decimal import Decimal

from trady.core.money import ONE, ZERO, dec


class NotRepeatable(RuntimeError):
    """Die Strategie laesst sich aus gespeicherten Angaben nicht neu bauen."""


class Strategy(ABC):
    #: Eindeutiger Name des Plugins
    name: ClassVar[str] = ""
    #: Steckbrief (Bauplan 4): Idee und warum sie funktionieren koennte
    idea: ClassVar[str] = ""
    why: ClassVar[str] = ""
    #: Standardparameter. Bewusst wenige.
    default_params: ClassVar[dict[str, Any]] = {}
    #: Steckbrief (V1.1 final, D): wer auf der Gegenseite Geld verliert und warum
    counterparty: ClassVar[str] = ""
    #: Abstand des Stops unter dem Einstand als Anteil (z. B. 0.10). Grundlage fuer die Positionsgroesse
    #: (Risiko / Abstand zum Stop) und fuer den Stop an der Boerse. Nur die Messlatte hat keinen.
    stop_loss: ClassVar[float | None] = None
    #: Stand der Handelslogik. Wer die Regeln einer Strategie aendert, zaehlt hoch: das ist dann eine neue Version
    #: mit eigener Abschlusspruefung. Reines Umbauen des Codes ohne neue Regeln aendert die Zahl nicht.
    revision: ClassVar[int] = 1
    #: True nur fuer die Messlatte (Kaufen und Halten): kein Stop, kein Kandidat fuer eine Freigabe
    benchmark: ClassVar[bool] = False
    #: swing | daytrading
    area: ClassVar[str] = "swing"

    def __init__(self, markets: list[str], **params: Any) -> None:
        unknown = set(params) - set(self.default_params) - {"order_type"}
        if unknown:
            raise ValueError(f"{self.name}: unbekannte Parameter {sorted(unknown)}")
        self.markets = list(markets)
        self.order_type = OrderType(params.pop("order_type", "market"))
        self.params: dict[str, Any] = {**self.default_params, **params}
        self.bars_seen = 0

    # -- von der Strategie zu liefern ---------------------------------------

    @property
    @abstractmethod
    def warmup(self) -> int:
        """Anzahl Kerzen Vorlauf, bevor Signale gueltig sind."""

    @abstractmethod
    def on_bar(self, ts: int, bars: dict[str, Bar]) -> list[Signal]:
        """Wird bei jedem Kerzenschluss aufgerufen. ``bars`` enthaelt nur die eben geschlossene Kerze je Markt.

        Die Strategie rechnet mit Gleitkommazahlen (Indikatoren). Geld bewegt sie nie selbst:
        sie liefert ein Zielgewicht, den Betrag rechnet der Order-Weg in Decimal.

        Die Strategie meldet bei JEDER Kerze ihren gewuenschten Zielzustand je Markt,
        nicht nur Wechsel. Gehandelt wird nur, wenn sich das Ziel aendert (siehe
        ``TargetTracker``). So stimmt der Zustand auch dann, wenn der Bot mitten in
        einem Trend startet oder neu startet.
        """

    # -- vom Framework ------------------------------------------------------

    def handle_bar(self, ts: int, bars: dict[str, Candle]) -> list[Signal]:
        """Einstiegspunkt fuer Backtest und Live. Unterdrueckt Signale in der Aufwaermphase."""
        signals = self.on_bar(ts, {m: c.bar() if isinstance(c, Candle) else c for m, c in bars.items()})
        self.bars_seen += 1
        if self.bars_seen <= self.warmup:
            return []
        return signals

    def signal(self, market: str, weight: float, reason: str, price: float, **meta: Any) -> Signal:
        """Baut ein Signal in der eingestellten Orderart. Limit liegt auf dem Schlusskurs."""
        if self.order_type is OrderType.LIMIT:
            return Signal(market, weight, reason, OrderType.LIMIT, price, meta)
        return Signal(market, weight, reason, meta=meta)

    @property
    def variant_key(self) -> str:
        """Eindeutig je Strategie, Parametersatz, Orderart und Maerkten (zaehlt als ein Versuch)."""
        params = json.dumps(self.params, sort_keys=True)
        return f"{self.name}|{params}|{self.order_type.value}|{','.join(sorted(self.markets))}"

    def recipe(self) -> dict[str, Any]:
        """Alles, was noetig ist, um genau diese Strategie neu zu bauen (fuer wiederholbare Backtest-Laeufe)."""
        if _REGISTRY.get(self.name) is not type(self):
            raise NotRepeatable(f"Strategie {self.name!r} ist nicht angemeldet und darum nicht wiederholbar")
        return {"name": self.name, "markets": list(self.markets), "params": dict(self.params),
                "order_type": self.order_type.value}

    def stop_distance(self) -> Decimal | None:
        """Abstand des Stops unter dem Einstand. Hat die Strategie einen Parameter ``stop``, gilt der."""
        value = self.params.get("stop", self.stop_loss)
        if value is None:
            return None
        value = dec(str(value))
        if not ZERO < value < ONE:
            raise ValueError(f"{self.name}: Stop-Abstand muss zwischen 0 und 1 liegen, ist {value}")
        return value

    @classmethod
    def profile(cls) -> str:
        params = ", ".join(f"{k}={v}" for k, v in cls.default_params.items()) or "keine"
        stop = cls.default_params.get("stop", cls.stop_loss)
        stop_text = "keiner (Messlatte)" if stop is None else f"{float(stop):.1%} unter dem Einstand"
        return (f"{cls.name} ({cls.area})\n  Idee: {cls.idea}\n  Parameter: {params}\n  Warum: {cls.why}\n"
                f"  Gegenseite: {cls.counterparty or '-'}\n  Stop: {stop_text}")

    @classmethod
    def profile_dict(cls) -> dict[str, Any]:
        """Steckbrief zum Speichern im Register."""
        stop = cls.default_params.get("stop", cls.stop_loss)
        return {"name": cls.name, "area": cls.area, "idea": cls.idea, "why": cls.why,
                "counterparty": cls.counterparty, "stop": None if stop is None else str(stop)}


class TargetTracker:
    """Laesst nur Signale durch, die das Ziel eines Marktes aendern. Backtest und Live nutzen dieselbe Klasse."""

    def __init__(self) -> None:
        self.targets: dict[str, Any] = {}

    def changed(self, signals: list[Signal]) -> list[Signal]:
        out = []
        for sig in signals:
            if self.targets.get(sig.market, ZERO) != sig.target_weight:
                self.targets[sig.market] = sig.target_weight
                out.append(sig)
        return out


_REGISTRY: dict[str, type[Strategy]] = {}


def register(cls: type[Strategy]) -> type[Strategy]:
    """Meldet eine Strategie als Plugin an."""
    if not cls.name:
        raise ValueError("Strategie braucht einen Namen")
    if cls.name in _REGISTRY and _REGISTRY[cls.name] is not cls:
        raise ValueError(f"Strategie {cls.name!r} ist bereits angemeldet")
    if not cls.idea or not cls.why:
        raise ValueError(f"Strategie {cls.name!r} braucht einen Steckbrief (idea, why)")
    if not cls.benchmark:
        if not cls.counterparty:
            raise ValueError(f"Strategie {cls.name!r} braucht im Steckbrief die Gegenseite (wer verliert und warum)")
        if cls.default_params.get("stop", cls.stop_loss) is None:
            raise ValueError(f"Strategie {cls.name!r} braucht einen Stop-Abstand (stop_loss oder Parameter stop)")
    _REGISTRY[cls.name] = cls
    return cls


def get_strategy(name: str) -> type[Strategy]:
    load_builtin()
    try:
        return _REGISTRY[name]
    except KeyError:
        raise KeyError(f"Unbekannte Strategie {name!r}. Vorhanden: {sorted(_REGISTRY)}") from None


def build_from_recipe(recipe: dict[str, Any]) -> Strategy:
    """Gegenstueck zu ``Strategy.recipe``."""
    if "wrap" in recipe:
        if recipe["wrap"] != "volfilter":
            raise ValueError(f"Unbekannte Huelle {recipe['wrap']!r}")
        from trady.core.strategies.vol_filter import VolatilityFilter

        return VolatilityFilter(build_from_recipe(recipe["inner"]), **recipe["params"])
    params = dict(recipe["params"])
    if recipe["order_type"] != "market":
        params["order_type"] = recipe["order_type"]
    return get_strategy(recipe["name"])(list(recipe["markets"]), **params)


def all_strategies() -> dict[str, type[Strategy]]:
    load_builtin()
    return dict(_REGISTRY)


def load_builtin() -> None:
    """Importiert alle mitgelieferten Strategien, damit sie sich anmelden."""
    import importlib
    import pkgutil

    import trady.core.strategies as pkg

    for mod in pkgutil.iter_modules(pkg.__path__):
        if mod.name != "base":
            importlib.import_module(f"trady.core.strategies.{mod.name}")
