"""Automatische Pruefung auf Zukunftsdaten.

Idee: Die Daten NACH einem Stichtag werden verfaelscht. Aendert sich dadurch
irgendein Signal oder irgendein Kapitalwert VOR dem Stichtag, hat die Strategie
(oder die Engine) in die Zukunft geschaut.
"""

from __future__ import annotations

from decimal import Decimal

import inspect
import random
from typing import Callable

from trady.core.costs import CostModel
from trady.research.engine import run_backtest
from trady.intelligence.dataset import Dataset
from trady.core.models import Candle, timeframe_ms
from trady.core.strategies.base import Strategy


class LookaheadDetected(AssertionError):
    pass


def _factor(x: float) -> Decimal:
    return Decimal(str(round(x, 6)))


def scramble_future(dataset: Dataset, cut: int, seed: int = 1, direction: int = 1) -> Dataset:
    """Kopie des Datensatzes, in der alle Kerzen mit ``ts >= cut`` verfaelscht sind.

    ``direction=+1``: die Zukunft steigt stark, ``-1``: sie faellt stark. Wer in
    die Zukunft schaut, verhaelt sich in den beiden Faellen unterschiedlich.
    """
    rng = random.Random(seed)
    out: dict[str, list[Candle]] = {}
    for market, candles in dataset.candles.items():
        new = []
        for c in candles:
            if c.ts < cut:
                new.append(c)
                continue
            level = c.close * _factor(rng.uniform(2.0, 5.0) if direction > 0 else rng.uniform(0.2, 0.5))
            move = _factor(rng.uniform(1.02, 1.10))
            o, cl = (level, level * move) if direction > 0 else (level * move, level)
            volume = c.volume * _factor(rng.uniform(3, 10) if direction > 0 else rng.uniform(0.1, 0.3))
            new.append(Candle(c.ts, o, max(o, cl) * Decimal("1.05"), min(o, cl) * Decimal("0.95"), cl, volume))
        out[market] = new
    return Dataset(dataset.exchange, dataset.timeframe, out, dataset.segment)


def _make(factory: Callable[..., Strategy], dataset: Dataset) -> Strategy:
    """Fabriken duerfen den Datensatz des Laufs entgegennehmen (z. B. um ihn an die Strategie zu reichen)."""
    return factory(dataset) if inspect.signature(factory).parameters else factory()


def check_no_lookahead(
    factory: Callable[..., Strategy],
    dataset: Dataset,
    *,
    cuts: int = 3,
    costs: CostModel | None = None,
    **engine_kwargs,
) -> int:
    """Wirft ``LookaheadDetected``, wenn verfaelschte Zukunft die Vergangenheit aendert.

    Liefert die Anzahl der geprueften Stichtage.
    """
    costs = costs or CostModel.free()
    step = timeframe_ms(dataset.timeframe)
    reference = run_backtest(_make(factory, dataset), dataset, costs, **engine_kwargs)
    span = dataset.end - dataset.start
    checked = 0
    for k in range(1, cuts + 1):
        cut = dataset.start + (span * k // (cuts + 1)) // step * step
        for direction in (1, -1):
            scrambled = scramble_future(dataset, cut, seed=k, direction=direction)
            other = run_backtest(_make(factory, scrambled), scrambled, costs, **engine_kwargs)
            # Die Kerze mit ts = cut-step schliesst bei cut: Signale bis dahin muessen gleich sein
            if [x for x in reference.signals if x[0] < cut] != [x for x in other.signals if x[0] < cut]:
                raise LookaheadDetected(f"Signale vor {cut} haengen von spaeteren Daten ab")
            if [x for x in reference.equity if x[0] <= cut] != [x for x in other.equity if x[0] <= cut]:
                raise LookaheadDetected(f"Kapitalkurve vor {cut} haengt von spaeteren Daten ab")
        checked += 1
    return checked
