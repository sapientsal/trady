"""Kennzahlen je Strategie (Bauplan 5)."""

from __future__ import annotations

import math
from decimal import Decimal
from dataclasses import asdict, dataclass, field

from trady.research.engine import BacktestResult
from trady.core.regimes import UNKNOWN
from trady.core.models import MS_PER_YEAR, timeframe_ms
from trady.research.stats import sortino, trade_stats


@dataclass
class Metrics:
    total_return: float          # netto, in Euro
    annual_return: float
    max_drawdown: float          # positiv, z. B. 0.35 = -35 %
    sharpe: float
    volatility: float            # pro Jahr
    win_rate: float | None       # Anteil gewonnener abgeschlossener Trades
    n_trades: int                # abgeschlossene Trades
    open_trades: int
    missed_limits: int
    limit_fallbacks: int
    fees: Decimal                # Quote-Waehrung
    exposure: float              # Anteil der Zeit im Markt
    years: float
    curve_r2: float              # Glaette der Gewinnkurve (1.0 = Gerade)
    by_phase: dict[str, dict[str, float]] = field(default_factory=dict)
    sortino: float = 0.0
    calmar: float = 0.0               # Jahresrendite / max Drawdown
    profit_factor: float | None = None
    expectancy: float | None = None   # Erwartungswert je Trade, Quote-Waehrung
    avg_win: float | None = None
    avg_loss: float | None = None
    invested_share: float = 0.0       # durchschnittlich investierter Anteil des Kapitals

    def to_dict(self) -> dict:
        out = asdict(self)
        out["fees"] = str(self.fees)
        return out


def curve_r2(values: list[float]) -> float:
    """R² einer Geraden durch die logarithmierte Kapitalkurve."""
    n = len(values)
    if n < 3 or min(values) <= 0:
        return 0.0
    ys = [math.log(v) for v in values]
    mx, my = (n - 1) / 2, sum(ys) / n
    sxx = sum((i - mx) ** 2 for i in range(n))
    syy = sum((y - my) ** 2 for y in ys)
    if syy <= 1e-18:
        return 0.0
    sxy = sum((i - mx) * (y - my) for i, y in enumerate(ys))
    return (sxy * sxy) / (sxx * syy)


def compute_metrics(res: BacktestResult, phases: dict[int, str] | None = None) -> Metrics:
    """``phases``: Marktphase je Schlusszeit (siehe ``regimes.label_candles``)."""
    step = timeframe_ms(res.timeframe)
    bars_per_year = MS_PER_YEAR / step
    values = [float(res.initial_capital)] + [float(v) for _, v in res.equity]      # Kennzahlen sind Statistik, kein Geld
    returns = [b / a - 1 for a, b in zip(values, values[1:])]
    years = len(returns) / bars_per_year

    total = values[-1] / values[0] - 1
    annual = (values[-1] / values[0]) ** (1 / years) - 1 if years > 0 and values[-1] > 0 else -1.0

    peak, max_dd = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        max_dd = max(max_dd, 1 - v / peak)

    mean = sum(returns) / len(returns)
    var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1) if len(returns) > 1 else 0.0
    std = math.sqrt(var)
    sharpe = mean / std * math.sqrt(bars_per_year) if std > 1e-15 else 0.0

    wins = sum(1 for t in res.trades if t.pnl > 0)
    by_phase: dict[str, dict[str, float]] = {}
    if phases is not None:
        growth: dict[str, float] = {}
        count: dict[str, int] = {}
        times = [res.start] + [t for t, _ in res.equity]
        for i, r in enumerate(returns):
            # Phase, die zu Beginn dieser Kerze bekannt war
            phase = phases.get(times[i], UNKNOWN)
            growth[phase] = growth.get(phase, 1.0) * (1 + r)
            count[phase] = count.get(phase, 0) + 1
        by_phase = {p: {"return": growth[p] - 1, "bars": count[p]} for p in growth}

    return Metrics(
        total_return=total, annual_return=annual, max_drawdown=max_dd, sharpe=sharpe,
        volatility=std * math.sqrt(bars_per_year),
        win_rate=wins / len(res.trades) if res.trades else None,
        n_trades=len(res.trades), open_trades=len(res.open_positions),
        missed_limits=res.missed_limits, limit_fallbacks=res.limit_fallbacks, fees=res.fees,
        exposure=sum(res.invested) / len(res.invested) if res.invested else 0.0,
        invested_share=float(sum(res.invested_share) / len(res.invested_share)) if res.invested_share else 0.0,
        years=years, curve_r2=curve_r2(values), by_phase=by_phase,
        sortino=sortino(returns, bars_per_year), calmar=annual / max_dd if max_dd > 1e-12 else 0.0,
        **trade_stats(res.trades),
    )
