"""Misstrauens-Alarm: zu gute Ergebnisse werden als "erst pruefen" markiert, nicht als Gewinner."""

from __future__ import annotations

from trady.backtest.metrics import Metrics

CHECK_FIRST = "ERST PRUEFEN"
TOO_FEW = "ZU WENIGE TRADES"


def suspicion_flags(
    m: Metrics,
    *,
    min_trades: int,
    max_annual_return: float = 0.30,
    max_sharpe: float = 2.0,
    min_curve_r2: float = 0.97,
) -> list[str]:
    flags = []
    if m.annual_return > max_annual_return:
        flags.append(f"{CHECK_FIRST}: Jahresrendite {m.annual_return:.0%} ueber {max_annual_return:.0%}")
    if m.sharpe > max_sharpe:
        flags.append(f"{CHECK_FIRST}: Sharpe Ratio {m.sharpe:.2f} ueber {max_sharpe:.1f}")
    if m.curve_r2 > min_curve_r2 and m.total_return > 0:
        flags.append(f"{CHECK_FIRST}: auffaellig glatte Gewinnkurve (R² {m.curve_r2:.3f})")
    if m.n_trades < min_trades:
        flags.append(f"{TOO_FEW}: {m.n_trades} von mindestens {min_trades}. Ergebnis ist Zufall, keine Aussage")
    return flags
