"""Vollstaendige Pruefung einer Strategie auf den Entwicklungsdaten.

Ein Aufruf rechnet: die Strategie wie signalisiert, den Worst Case mit reinen
Market-Orders, den Haertetest mit doppelten Kosten und die Messlatte Kaufen und
Halten (je Coin und als Mischung). Jeder Aufruf zaehlt als Versuch.
"""

from __future__ import annotations

from decimal import Decimal

from trady.core.db import Connection
from dataclasses import dataclass, field
from typing import Callable

from trady.core.costs import CostModel, FxSeries
from trady.research.engine import BacktestResult, Fx, run_backtest
from trady.research.experiments import count_variants, record_experiment, sharpe_hurdle
from trady.research.lookahead import check_no_lookahead
from trady.research.runs import RunContext, record_run
from trady.intelligence.frozen import source_level
from trady.core.money import dec
from trady.research.metrics import Metrics, compute_metrics
from trady.core.regimes import PHASES, label_candles
from trady.research.stats import trade_groups
from trady.research.suspicion import suspicion_flags
from trady.intelligence.dataset import Dataset, HoldoutGuard, load_dataset
from trady.intelligence.spread import MIN_MEASURED_DAYS, measured_days
from trady.intelligence.store import CandleStore
from trady.core.models import iso, timeframe_ms
from trady.core.strategies.base import Strategy
from trady.core.strategies.buy_and_hold import BuyAndHold

MIX = "Mischung"
LEVEL_NAMES = {"venue": "Handelsplatzdaten", "research": "Forschungsdaten", "synthetic": "TESTDATEN (synthetisch)"}


#: Kennzeichen: der Stop kommt aus dem Steckbrief der Strategie
STRATEGY_STOP = "strategy"


@dataclass
class Evaluation:
    strategy: str
    variant_key: str
    timeframe: str
    start: int
    end: int
    segment: str
    result: BacktestResult
    metrics: Metrics
    worst_case: Metrics            # nur Market-Orders
    stressed: Metrics              # doppelte Kosten
    benchmarks: dict[str, Metrics]
    flags: list[str]
    n_variants: int
    sharpe_hurdle: float
    lookahead_cuts: int
    data_notes: list[str] = field(default_factory=list)
    exchange: str = ""
    data_level: str = ""             # venue (Handelsplatz) | research (Forschung) | synthetic (Testdaten)
    spread_stress: Metrics | None = None   # nur der Spread verdoppelt
    min_groups: int = 0              # Mindestzahl unabhaengiger Trade-Gruppen fuer eine Freigabe
    run_id: int | None = None        # Kennung des gespeicherten Laufs (trady rerun <id>)
    eligible: bool = False           # zaehlt fuer Freigaben
    ineligible_reason: str = ""

    @property
    def beats_buy_and_hold(self) -> bool:
        """Messlatte: besser als Kaufen und Halten der Mischung UND jedes einzelnen gehandelten Coins."""
        return all(self.metrics.total_return > b.total_return for b in self.benchmarks.values())

    @property
    def beats_mix(self) -> bool:
        return self.metrics.total_return > self.benchmarks[MIX].total_return

    @property
    def passed(self) -> bool:
        """Besteht nur, wer die Messlatte schlaegt, die Huerde nimmt und keinen Alarm ausloest."""
        return self.beats_buy_and_hold and not self.flags and self.metrics.sharpe >= self.sharpe_hurdle

    def render(self) -> str:
        def row(name: str, m: Metrics) -> str:
            win = f"{m.win_rate:>8.0%}" if m.win_rate is not None else f"{'-':>8}"
            return (f"{name:<28}{m.total_return:>10.1%}{m.annual_return:>9.1%}{m.max_drawdown:>9.1%}"
                    f"{m.sharpe:>8.2f}{win}{m.n_trades:>8}{m.exposure:>10.0%}")

        lines = [
            f"Strategie {self.strategy}  [{self.variant_key}]",
            f"Zeitraum {iso(self.start)} bis {iso(self.end)} ({self.metrics.years:.1f} Jahre, {self.timeframe}, "
            f"Abschnitt: {self.segment}), Ergebnis in Euro nach Kosten",
            f"Datenebene: {LEVEL_NAMES.get(self.data_level, 'nicht belegt')}, Markt: {', '.join(self.result.markets)}"
            f" auf {self.exchange or '?'}",
        ]
        if self.result.quote and self.result.quote != "EUR" and self.result.return_quote is not None:
            lines.append(f"Rendite in {self.result.quote}: {self.result.return_quote:.1%}, in Euro: {self.metrics.total_return:.1%}")
        lines += [
            "",
            f"{'':<28}{'Rendite':>10}{'p.a.':>9}{'max DD':>9}{'Sharpe':>8}{'Treffer':>8}{'Trades':>8}{'im Markt':>10}",
            row(self.strategy, self.metrics),
            row("  nur Market-Orders", self.worst_case),
            row("  doppelte Kosten", self.stressed),
        ]
        if self.spread_stress is not None:
            lines.append(row("  doppelter Spread", self.spread_stress))
        for name, m in self.benchmarks.items():
            lines.append(row(f"Kaufen+Halten {name}", m))
        lines.append("")
        if self.metrics.by_phase:
            lines.append("Ergebnis je Marktphase (Strategie / Kaufen+Halten Mischung):")
            mix = self.benchmarks[MIX].by_phase
            for phase in PHASES:
                if phase in self.metrics.by_phase:
                    own = self.metrics.by_phase[phase]
                    ref = mix.get(phase, {"return": 0.0})
                    lines.append(f"  {phase:<12}{own['return']:>9.1%} / {ref['return']:>8.1%}   ({int(own['bars'])} Kerzen)")
            lines.append("")
        groups = len(trade_groups(self.result.trades))
        lines.append(f"Unabhaengige Trade-Gruppen: {groups} aus {self.metrics.n_trades} Trades"
                     + (f" (fuer eine Freigabe noetig: {self.min_groups})" if self.min_groups else ""))
        lines.append(f"Verpasste Limit-Orders: {self.metrics.missed_limits}, Limit-Ausstiege als Market nachgeholt: "
                     f"{self.metrics.limit_fallbacks}, Gebuehren: {self.metrics.fees:.2f}")
        lines.append(f"Zukunftsdaten-Pruefung: bestanden an {self.lookahead_cuts} Stichtagen")
        lines.append(f"Bisher getestete Varianten: {self.n_variants}, noetige Sharpe Ratio: {self.sharpe_hurdle:.2f} "
                     f"(erreicht: {self.metrics.sharpe:.2f})")
        lines.append(f"Schlaegt Kaufen und Halten: {'JA' if self.beats_buy_and_hold else 'NEIN'}"
                     f" (Mischung: {'ja' if self.beats_mix else 'nein'})")
        for flag in self.flags:
            lines.append(f"  ! {flag}")
        for note in self.data_notes:
            lines.append(f"  Daten: {note}")
        if self.run_id is not None:
            counts = "zaehlt fuer Freigaben" if self.eligible else f"zaehlt NICHT fuer Freigaben ({self.ineligible_reason})"
            lines.append(f"Lauf {self.run_id} gespeichert, {counts}. Wiederholen: trady rerun {self.run_id}")
        lines.append(f"Gesamturteil: {'BESTANDEN (vorlaeufig, Walk-Forward steht aus)' if self.passed else 'NICHT BESTANDEN'}")
        return "\n".join(lines)


def run_benchmarks(dataset: Dataset, markets: list[str], costs: CostModel, **engine_kwargs) -> dict[str, BacktestResult]:
    out = {m.split("/")[0]: run_backtest(BuyAndHold([m]), dataset, costs, **engine_kwargs) for m in markets}
    out[MIX] = run_backtest(BuyAndHold(list(markets)), dataset, costs, **engine_kwargs)
    return out


def evaluate_strategy(
    conn: Connection | None,
    factory: Callable[[], Strategy],
    dataset: Dataset,
    costs: CostModel,
    *,
    initial_capital: float = 1000.0,
    fx: Fx | None = None,
    min_trades: int = 30,
    suspicion: dict | None = None,
    kind: str = "backtest",
    lookahead_cuts: int = 3,
    ctx: RunContext | None = None,
    protective_stop: Decimal | str | None = STRATEGY_STOP,
) -> Evaluation:
    """``protective_stop``: Stop an der Boerse als Anteil unter dem Einstand. Ohne Angabe gilt der Stop-Abstand
    aus dem Steckbrief der Strategie (die Messlatte hat keinen)."""
    probe = factory()
    stop = probe.stop_distance() if protective_stop == STRATEGY_STOP else protective_stop
    step = timeframe_ms(dataset.timeframe)
    # Gemessen wird erst nach der Aufwaermphase, fuer Strategie und Messlatte gleich
    eval_start = dataset.start + probe.warmup * step
    bench_kwargs = dict(initial_capital=initial_capital, fx=fx, eval_start=eval_start)
    kwargs = dict(bench_kwargs, protective_stop=stop)

    cuts = check_no_lookahead(factory, dataset, cuts=lookahead_cuts) if lookahead_cuts else 0

    reference = dataset.candles[probe.markets[0]]
    phases = label_candles(reference, dataset.timeframe)

    result = run_backtest(factory(), dataset, costs, **kwargs)
    metrics = compute_metrics(result, phases)
    worst = compute_metrics(run_backtest(factory(), dataset, costs, order_mode="market_only", **kwargs), phases)
    stressed = compute_metrics(run_backtest(factory(), dataset, costs.stressed(2.0), **kwargs), phases)
    spread2 = compute_metrics(run_backtest(factory(), dataset, costs.double_spread(), **kwargs), phases)
    benchmarks = {name: compute_metrics(r, phases)
                  for name, r in run_benchmarks(dataset, probe.markets, costs, **bench_kwargs).items()}

    flags = suspicion_flags(metrics, min_trades=min_trades, **(suspicion or {}))
    if stressed.total_return <= 0 < metrics.total_return:
        flags.append("HAERTETEST: mit doppelten Kosten nicht mehr im Plus")

    n_variants = 1
    run_id, eligible, reason = None, False, ""
    level = ctx.level(dataset.exchange, list(probe.markets), probe.area) if ctx else source_level(dataset.exchange, "")
    if conn is not None:
        record_experiment(conn, strategy=probe.name, params=probe.params, variant_key=probe.variant_key, kind=kind,
                          data_from=result.start, data_to=result.end, metrics=metrics.to_dict(), flags=flags)
        n_variants = count_variants(conn)
        stored = {**metrics.to_dict(), "return_double_spread": spread2.total_return, "quote": result.quote,
                  "return_quote": None if result.return_quote is None else float(result.return_quote)}
        run_id = record_run(conn, kind=kind, strategy=factory(), dataset=dataset, costs=costs, fx=fx,
                            result=result, metrics=stored,
                            spec={"engine": {"initial_capital": format(dec(initial_capital), "f"), "eval_start": eval_start,
                                             "protective_stop": None if stop is None else format(dec(stop), "f")}},
                            seeds={"lookahead": list(range(1, cuts + 1))}, ctx=ctx)
        eligible, reason = conn.execute("SELECT eligible, ineligible_reason FROM backtest_runs WHERE id = ?", (run_id,)).fetchone()

    notes = [f"{m}: {n} Kerzen ohne Handel flach aufgefuellt" for m, n in dataset.filled.items() if n]
    if conn is not None and level == "venue":
        unmeasured = [m for m in dataset.candles if measured_days(conn, dataset.exchange, m) < MIN_MEASURED_DAYS]
        if unmeasured:
            # Ehrlich bleiben: "Handelsplatzdaten" heisst hier nur Kerzen und Gebuehren des Marktes
            notes.append(f"Spread und Tiefe fuer {', '.join(unmeasured)} sind ANGENOMMEN, nicht gemessen (weniger als "
                         f"{MIN_MEASURED_DAYS} Tage Aufzeichnung). Die Validierung auf dem Handelsmarkt ist damit nicht bestanden.")
    return Evaluation(
        strategy=probe.name, variant_key=probe.variant_key, timeframe=dataset.timeframe,
        start=result.start, end=result.end, segment=dataset.segment, result=result, metrics=metrics,
        worst_case=worst, stressed=stressed, spread_stress=spread2, min_groups=min_trades, benchmarks=benchmarks,
        flags=flags, n_variants=n_variants,
        sharpe_hurdle=sharpe_hurdle(n_variants, metrics.years), lookahead_cuts=cuts, data_notes=notes,
        exchange=dataset.exchange, data_level=level, run_id=run_id, eligible=bool(eligible), ineligible_reason=reason,
    )


def final_exam(
    conn: Connection,
    store: CandleStore,
    guard: HoldoutGuard,
    exchange: str,
    cls: type[Strategy],
    markets: list[str],
    params: dict,
    timeframe: str,
    costs: CostModel,
    fx_market: str | None = None,
    max_gap_bars: int | None = None,
    fx_fee: Decimal | str | int = 0,
    exam_name: str | None = None,
    wrap: Callable[[Strategy], Strategy] | None = None,
    **kwargs,
) -> Evaluation:
    """Abschlusspruefung auf dem unberuehrten Datensatz. Geht je Strategie genau einmal.

    Der Zugriff wird vor dem Rechnen unveraenderbar protokolliert. Ein zweiter
    Versuch (auch mit anderen Parametern) wird abgelehnt.
    ``fx_market``: Markt fuer den Euro-Kurs der Quote-Waehrung (z. B. ``USDC/EUR``). Er wird mit derselben
    Freigabe geladen wie die Kerzen der Pruefung.
    """
    def make() -> Strategy:
        strategy = cls(markets, **params)
        return wrap(strategy) if wrap else strategy

    probe = make()
    # ``exam_name``: Schluessel, unter dem der Versuch verbraucht wird. Das Register uebergibt hier den Schluessel
    # der Version (je Version genau eine Pruefung); ohne Angabe gilt der Name der Strategie.
    # load_dataset prueft Kerzen und Euro-Kurs und verbraucht den Versuch erst danach
    dataset = load_dataset(store, exchange, markets, timeframe, guard, segment="holdout",
                           strategy=exam_name or probe.name, variant_key=probe.variant_key, warmup_bars=probe.warmup,
                           max_gap_bars=max_gap_bars, fx_market=fx_market)
    if fx_market is not None:
        kwargs["fx"] = FxSeries(dataset.fx_candles, timeframe, exchange=exchange, market=fx_market, fee=fx_fee)
    return evaluate_strategy(conn, make, dataset, costs, kind="holdout", **kwargs)
