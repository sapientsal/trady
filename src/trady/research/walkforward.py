"""Walk-Forward-Validierung (Bauplan 5).

Die Daten werden in Abschnitte geteilt. Auf Abschnitt A werden die Parameter
eingestellt, auf dem ungesehenen Abschnitt B wird getestet, dann wird
weitergeschoben. Nur das Ergebnis auf den ungesehenen Abschnitten zaehlt.
"""

from __future__ import annotations

import hashlib
import json
from trady.core.db import Connection
from dataclasses import dataclass, field
from typing import Any

from trady.core.db import audit
from trady.core.costs import CostModel
from trady.research.engine import BacktestResult, Fx, run_backtest
from trady.research.experiments import count_variants, record_experiment, sharpe_hurdle
from trady.research.metrics import Metrics, compute_metrics
from trady.core.regimes import label_candles
from trady.research.runner import LEVEL_NAMES, MIX, STRATEGY_STOP, run_benchmarks
from trady.research.runs import RunContext, record_run
from trady.intelligence.frozen import source_level
from decimal import Decimal

from trady.core.money import ONE, ZERO, dec
from trady.research.suspicion import suspicion_flags
from trady.intelligence.dataset import Dataset
from trady.core.models import iso, timeframe_ms
from trady.core.strategies.base import Strategy

MAX_GRID = 12   # keine massenhaften Parameter-Suchen (Bauplan 4)


class TooLittleData(ValueError):
    """Die Daten reichen nicht fuer ein einziges Fenster aus Vorlauf, Training, Abstand und Test."""


@dataclass
class Fold:
    train_start: int
    train_end: int
    test_start: int
    test_end: int
    params: dict[str, Any]
    train_sharpe: float
    test: Metrics


@dataclass
class WalkForwardResult:
    strategy: str
    timeframe: str
    markets: list[str]
    folds: list[Fold]
    metrics: Metrics                 # verkettete ungesehene Abschnitte
    worst_case: Metrics
    stressed: Metrics
    benchmarks: dict[str, Metrics]
    flags: list[str]
    grid_size: int
    n_variants: int
    sharpe_hurdle: float
    result: BacktestResult = field(repr=False, default=None)  # type: ignore[assignment]
    spread_stress: Metrics | None = None   # nur der Spread verdoppelt
    exchange: str = ""
    data_level: str = ""
    run_id: int | None = None
    eligible: bool = False
    ineligible_reason: str = ""

    @property
    def beats_buy_and_hold(self) -> bool:
        return all(self.metrics.total_return > b.total_return for b in self.benchmarks.values())

    @property
    def beats_mix(self) -> bool:
        return self.metrics.total_return > self.benchmarks[MIX].total_return

    @property
    def passed(self) -> bool:
        return self.beats_buy_and_hold and not self.flags and self.metrics.sharpe >= self.sharpe_hurdle

    def render(self) -> str:
        def row(name: str, m: Metrics) -> str:
            win = f"{m.win_rate:>8.0%}" if m.win_rate is not None else f"{'-':>8}"
            return (f"{name:<28}{m.total_return:>10.1%}{m.annual_return:>9.1%}{m.max_drawdown:>9.1%}"
                    f"{m.sharpe:>8.2f}{win}{m.n_trades:>8}{m.exposure:>10.0%}")

        first, last = self.folds[0], self.folds[-1]
        lines = [
            f"Walk-Forward {self.strategy} auf {', '.join(self.markets)} ({self.timeframe})",
            f"{len(self.folds)} Abschnitte, ungesehen getestet von {iso(first.test_start)} bis {iso(last.test_end)}, "
            f"{self.grid_size} Parametersaetze je Abschnitt zur Auswahl",
            f"Datenebene: {LEVEL_NAMES.get(self.data_level, 'nicht belegt')}, Boerse: {self.exchange or '?'}",
        ]
        if self.result is not None and self.result.quote != "EUR" and self.result.return_quote is not None:
            lines.append(f"Rendite in {self.result.quote}: {self.result.return_quote:.1%}, in Euro: {self.metrics.total_return:.1%}")
        lines += [
            "",
            f"{'NUR UNGESEHENE DATEN':<28}{'Rendite':>10}{'p.a.':>9}{'max DD':>9}{'Sharpe':>8}{'Treffer':>8}{'Trades':>8}{'im Markt':>10}",
            row(self.strategy, self.metrics),
            row("  nur Market-Orders", self.worst_case),
            row("  doppelte Kosten", self.stressed),
        ]
        if self.spread_stress is not None:
            lines.append(row("  doppelter Spread", self.spread_stress))
        lines += [row(f"Kaufen+Halten {name}", m) for name, m in self.benchmarks.items()]
        lines += ["", "Je Abschnitt (eingestellt auf den Daten davor, getestet auf ungesehenen):"]
        for f in self.folds:
            params = ", ".join(f"{k}={v}" for k, v in f.params.items()) or "-"
            lines.append(f"  {iso(f.test_start)[:10]} bis {iso(f.test_end)[:10]}: {f.test.total_return:>8.1%} "
                         f"(Sharpe davor {f.train_sharpe:5.2f}, danach {f.test.sharpe:5.2f})  [{params}]")
        positive = sum(1 for f in self.folds if f.test.total_return > 0)
        lines += [
            "",
            f"Abschnitte im Plus: {positive} von {len(self.folds)}",
            f"Bisher getestete Varianten: {self.n_variants}, noetige Sharpe Ratio: {self.sharpe_hurdle:.2f} "
            f"(erreicht: {self.metrics.sharpe:.2f})",
            f"Schlaegt Kaufen und Halten auf ungesehenen Daten: {'JA' if self.beats_buy_and_hold else 'NEIN'}"
            f" (Mischung: {'ja' if self.beats_mix else 'nein'})",
        ]
        lines += [f"  ! {flag}" for flag in self.flags]
        if self.run_id is not None:
            counts = "zaehlt fuer Freigaben" if self.eligible else f"zaehlt NICHT fuer Freigaben ({self.ineligible_reason})"
            lines.append(f"Lauf {self.run_id} gespeichert, {counts}. Wiederholen: trady rerun {self.run_id}")
        lines.append(f"Gesamturteil: {'BESTANDEN (Abschlusspruefung steht aus)' if self.passed else 'NICHT BESTANDEN'}")
        return "\n".join(lines)


def _chain(parts: list[BacktestResult], template: BacktestResult, capital: float) -> BacktestResult:
    out = BacktestResult(
        strategy=template.strategy, params={}, variant_key=template.variant_key, markets=template.markets,
        timeframe=template.timeframe, initial_capital=capital, start=parts[0].start, end=parts[-1].end,
    )
    out.initial_quote = parts[0].initial_quote
    for part in parts:
        out.equity += part.equity
        out.equity_quote += part.equity_quote
        out.invested += part.invested
        out.invested_share += part.invested_share
        out.fills += part.fills
        out.trades += part.trades
        out.signals += part.signals
        out.fees += part.fees
        out.missed_limits += part.missed_limits
        out.limit_fallbacks += part.limit_fallbacks
        out.cancelled += part.cancelled
        out.stops += part.stops
        out.rejected += part.rejected
    out.open_positions = parts[-1].open_positions
    return out


def walk_forward(
    conn: Connection | None,
    cls: type[Strategy],
    markets: list[str],
    dataset: Dataset,
    costs: CostModel,
    *,
    grid: list[dict[str, Any]] | None = None,
    train_bars: int,
    test_bars: int,
    initial_capital: float = 1000.0,
    fx: Fx | None = None,
    min_trades: int = 30,
    suspicion: dict | None = None,
    wrap=None,
    ctx: RunContext | None = None,
    protective_stop: Decimal | str | None = STRATEGY_STOP,
    gap_bars: int = 0,
) -> WalkForwardResult:
    """``grid``: Liste von Parametersaetzen (hoechstens 12). Ohne Angabe: nur die Standardwerte.

    ``wrap``: optionale Huelle um jede Strategie (z. B. Volatilitaetsfilter).
    ``gap_bars``: Luecke zwischen Entwicklungs- und Testabschnitt. Sie soll mindestens so lang sein wie die
    laengste Haltedauer (Bauplan F), damit kein Trade aus dem Entwicklungsabschnitt in den Test hineinreicht.
    """
    if gap_bars < 0:
        raise ValueError("gap_bars darf nicht negativ sein")
    grid = grid or [{}]
    initial_capital = dec(initial_capital)
    if len(grid) > MAX_GRID:
        raise ValueError(f"Zu viele Parametersaetze ({len(grid)}). Erlaubt sind hoechstens {MAX_GRID}.")
    step = timeframe_ms(dataset.timeframe)

    def make(params: dict[str, Any]) -> Strategy:
        strategy = cls(markets, **params)
        return wrap(strategy) if wrap else strategy

    valid, skipped = [], []
    for params in grid:
        try:
            make(params)
            valid.append(params)
        except ValueError as exc:       # unsinnige Kombination (z. B. fast >= slow): nicht pruefen, aber festhalten
            skipped.append({"params": params, "grund": str(exc)})
    if not valid:
        raise ValueError(f"Kein gueltiger Parametersatz: {skipped}")
    if skipped and conn is not None:
        audit(conn, "walkforward_params_skipped", {"skipped": skipped})
    grid = valid
    probe = make(grid[0])
    # Stop an der Boerse: aus dem Steckbrief der Strategie, je Parametersatz (ein Parameter ``stop`` gilt vor)
    def stop_of(strategy: Strategy) -> Decimal | None:
        return strategy.stop_distance() if protective_stop == STRATEGY_STOP else \
            (None if protective_stop is None else dec(protective_stop))
    warmup = max(make(p).warmup for p in grid)
    times = sorted({c.ts for m in markets for c in dataset.candles[m]})
    if len(times) < warmup + train_bars + gap_bars + test_bars:
        raise TooLittleData(
            f"Zu wenig Daten fuer Walk-Forward mit diesen Abschnittslaengen: {len(times)} Kerzen vorhanden, noetig "
            f"{warmup + train_bars + gap_bars + test_bars} (Vorlauf {warmup} + Training {train_bars} + Abstand {gap_bars} "
            f"+ Test {test_bars}). Kuerzere Abschnitte waehlen (--train-days, --test-days).")

    folds: list[Fold] = []
    parts: dict[str, list[BacktestResult]] = {"main": [], "worst": [], "stress": [], "spread": []}
    # Tauschgebuehr Euro <-> Quote-Waehrung: getauscht wird einmal am Anfang und (in der Bewertung) einmal am Ende,
    # nicht in jedem Testabschnitt. Die Abschnitte rechnen darum ohne Tauschgebuehr; der Hintausch wird vom
    # Startkapital abgezogen, der Ruecktausch von jedem Punkt der zusammengesetzten Wertkurve.
    keep = ONE - (fx.fee if fx is not None else ZERO)
    fold_fx = fx.without_fee() if fx is not None else None
    capital = {k: dec(initial_capital) * keep for k in parts}
    i = warmup
    while i + train_bars + gap_bars + test_bars <= len(times):
        train_start, train_end = times[i], times[i + train_bars]
        test_start = times[i + train_bars + gap_bars]
        last = i + train_bars + gap_bars + test_bars
        test_end = times[last] if last < len(times) else times[-1] + step

        # 1) Einstellen: bester Parametersatz auf den Daten VOR dem Testabschnitt
        train_set = dataset.slice(train_start - warmup * step, train_end)
        best_params, best_sharpe = grid[0], float("-inf")
        for params in grid:
            run = run_backtest(make(params), train_set, costs, initial_capital=initial_capital, fx=fx,
                               eval_start=train_start, protective_stop=stop_of(make(params)))
            sharpe = compute_metrics(run).sharpe
            if sharpe > best_sharpe:
                best_params, best_sharpe = params, sharpe

        # 2) Testen auf dem ungesehenen Abschnitt. Vorlauf fuer Indikatoren kommt aus den Daten davor.
        #    Jeder Abschnitt beginnt in bar und endet in bar: der Ausstieg am Ende kostet Gebuehr und Spread.
        test_set = dataset.slice(test_start - warmup * step, test_end)
        stop = stop_of(make(best_params))
        runs = {
            "main": run_backtest(make(best_params), test_set, costs, initial_capital=capital["main"], fx=fold_fx,
                                 eval_start=test_start, liquidate_at_end=True, protective_stop=stop),
            "worst": run_backtest(make(best_params), test_set, costs, initial_capital=capital["worst"], fx=fold_fx,
                                  eval_start=test_start, order_mode="market_only", liquidate_at_end=True,
                                  protective_stop=stop),
            "stress": run_backtest(make(best_params), test_set, costs.stressed(2.0), initial_capital=capital["stress"],
                                   fx=fold_fx, eval_start=test_start, liquidate_at_end=True, protective_stop=stop),
            "spread": run_backtest(make(best_params), test_set, costs.double_spread(), initial_capital=capital["spread"],
                                   fx=fold_fx, eval_start=test_start, liquidate_at_end=True, protective_stop=stop),
        }
        for key, run in runs.items():
            parts[key].append(run)
            capital[key] = run.final_equity
        folds.append(Fold(train_start, train_end, test_start, test_end, dict(make(best_params).params), best_sharpe,
                          compute_metrics(runs["main"])))
        i += test_bars

    phases = label_candles(dataset.candles[markets[0]], dataset.timeframe)
    chained = {k: _chain(v, v[0], initial_capital) for k, v in parts.items()}
    if keep != ONE:
        for run in chained.values():
            run.equity = [(ts, value * keep) for ts, value in run.equity]
    metrics = compute_metrics(chained["main"], phases)
    worst = compute_metrics(chained["worst"], phases)
    stressed = compute_metrics(chained["stress"], phases)
    spread2 = compute_metrics(chained["spread"], phases)

    oos = dataset.slice(None, folds[-1].test_end)
    benchmarks = {
        name: compute_metrics(r, phases)
        for name, r in run_benchmarks(oos, markets, costs, initial_capital=initial_capital, fx=fx,
                                      eval_start=folds[0].test_start).items()
    }

    flags = suspicion_flags(metrics, min_trades=min_trades, **(suspicion or {}))
    if stressed.total_return <= 0 < metrics.total_return:
        flags.append("HAERTETEST: mit doppelten Kosten nicht mehr im Plus")

    n_variants = len(grid)
    run_id, eligible, reason = None, False, ""
    level = ctx.level(dataset.exchange, list(markets), probe.area) if ctx else source_level(dataset.exchange, "")
    if conn is not None:
        # Jeder ausprobierte Parametersatz zaehlt als Versuch
        for params in grid:
            s = make(params)
            record_experiment(conn, strategy=s.name, params=s.params, variant_key=s.variant_key,
                              kind="walkforward-train", data_from=folds[0].train_start, data_to=folds[-1].train_end,
                              metrics={}, flags=[])
        digest = hashlib.sha1(json.dumps([grid, train_bars, test_bars] + ([gap_bars] if gap_bars else []),
                                         sort_keys=True).encode()).hexdigest()[:10]
        record_experiment(conn, strategy=probe.name, params={"grid": grid},
                          variant_key=f"wf|{probe.name}|{digest}|{','.join(sorted(markets))}", kind="walkforward",
                          data_from=folds[0].test_start, data_to=folds[-1].test_end,
                          metrics=metrics.to_dict(), flags=flags)
        n_variants = count_variants(conn)
        stored = {**metrics.to_dict(), "return_double_spread": spread2.total_return, "quote": chained["main"].quote,
                  "return_quote": None if chained["main"].return_quote is None else float(chained["main"].return_quote)}
        run_id = record_run(conn, kind="walkforward", strategy=probe, dataset=dataset, costs=costs, fx=fx,
                            result=chained["main"], metrics=stored,
                            spec={"walkforward": {"grid": grid, "train_bars": train_bars, "test_bars": test_bars,
                                                  "initial_capital": format(initial_capital, "f"),
                                                  "gap_bars": gap_bars,
                                                  "protective_stop": protective_stop if protective_stop in (None, STRATEGY_STOP)
                                                  else format(dec(protective_stop), "f")}},
                            seeds={}, ctx=ctx)
        eligible, reason = conn.execute("SELECT eligible, ineligible_reason FROM backtest_runs WHERE id = ?", (run_id,)).fetchone()

    return WalkForwardResult(
        strategy=probe.name, timeframe=dataset.timeframe, markets=list(markets), folds=folds, metrics=metrics,
        worst_case=worst, stressed=stressed, spread_stress=spread2, benchmarks=benchmarks, flags=flags,
        grid_size=len(grid),
        n_variants=n_variants, sharpe_hurdle=sharpe_hurdle(n_variants, metrics.years), result=chained["main"],
        exchange=dataset.exchange, data_level=level, run_id=run_id, eligible=bool(eligible), ineligible_reason=reason,
    )


def expand_grid(options: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """Alle Kombinationen, z. B. ``{"fast": [20, 50], "slow": [100, 200]}`` -> 4 Parametersaetze."""
    grid: list[dict[str, Any]] = [{}]
    for key, values in options.items():
        grid = [{**g, key: v} for g in grid for v in values]
    if len(grid) > MAX_GRID:
        raise ValueError(f"Zu viele Kombinationen ({len(grid)}). Erlaubt sind hoechstens {MAX_GRID}.")
    return grid
