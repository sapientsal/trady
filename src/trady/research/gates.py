"""Freigabe-Pruefprogramm: Validation -> Challenger nur, wenn ALLE zehn Punkte erfuellt sind (Bauplan V1.1 final, F).

 1. Kontrolltests der Engine gruen
 2. genug unabhaengige Trade-Gruppen, ueber mehrere Marktphasen
 3. untere Grenze des 90-%-Bootstrap-Intervalls der Nettorendite > 0
 4. Deflated Sharpe Ratio >= 0,90
 5. besser als 95 % von 1.000 Zufallsstrategien
 6. besser als Kaufen und Halten bei gleicher Exposition
 7. robust (doppelte Kosten, ohne die besten 5 % der Trades, verschobene Parameter, Mehrheit der Fenster)
 8. Validierung auf dem Handelsmarkt
 9. Abschlusspruefung auf dem unberuehrten Datensatz
10. Critic-Bericht ohne offenen Einwand

Gemessen wird auf den ungesehenen Abschnitten des Walk-Forward, nicht auf Daten, an denen eingestellt wurde.
Statistische Ergebnisse sind Evidenz, kein Beweis kuenftiger Profitabilitaet.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable

from trady.core.config import Config
from trady.core.costs import CostModel
from trady.core.db import Connection, audit, now_ms
from trady.core.models import iso, timeframe_ms
from trady.core.money import ZERO, jsonable
from trady.core.regimes import UNKNOWN, label_candles
from trady.core.strategies.base import Strategy, get_strategy
from trady.core.strategies.vol_filter import VolatilityFilter
from trady.intelligence.agents.llm import LLM, NoKeyLLM
from trady.intelligence.dataset import Dataset
from trady.intelligence.holdout import HoldoutError, HoldoutGuard, exam_lock, exam_running_elsewhere
from trady.intelligence.store import CandleStore
from trady.research import critic as critic_mod
from trady.research import registry, stats
from trady.research import runs as runs_mod
from trady.research.controls import run_engine_controls
from trady.research.engine import Fx, run_backtest
from trady.research.metrics import compute_metrics
from trady.research.runner import MIX, Evaluation, evaluate_strategy, final_exam, run_benchmarks
from trady.research.runs import RunContext, environment
from trady.research.walkforward import walk_forward

DAY_MS = stats.DAY_MS

NAMES = {
    1: "Kontrolltests der Engine",
    2: "Unabhaengige Trade-Gruppen ueber mehrere Marktphasen",
    3: "Bootstrap: untere Grenze der Nettorendite ueber null",
    4: "Deflated Sharpe Ratio",
    5: "Besser als Zufallsstrategien",
    6: "Besser als Kaufen und Halten bei gleicher Exposition",
    7: "Robustheit",
    8: "Validierung auf dem Handelsmarkt",
    9: "Abschlusspruefung auf dem unberuehrten Datensatz",
    10: "Critic ohne offenen Einwand",
}


@dataclass(frozen=True)
class GateConfig:
    min_groups_swing: int = 30
    min_groups_daytrading: int = 100
    min_phases: int = 2
    min_groups_per_phase: int = 3
    bootstrap_level: float = 0.90
    bootstrap_draws: int = 5000
    min_block_days_swing: int = 5
    dsr_challenger: float = 0.90
    dsr_approved: float = 0.95
    random_strategies: int = 1000
    random_percentile: float = 0.95
    similar_risk: float = 1.2
    similar_return: float = 0.9
    clearly_lower_drawdown: float = 0.7
    param_shift: float = 0.2
    seed: int = stats.SEED
    exam_quantile: float = 0.05      # Abschlusspruefung: nicht unter diesem Quantil der Erwartung aus der Validation
    start_shifts: int = 6            # Kriterium 7: Beginn der Daten um 1 bis so viele Kerzen verschieben
    paper_weeks_without_exam: int = 12

    @classmethod
    def from_config(cls, cfg: Config) -> "GateConfig":
        return cls(**{k: cfg.require(f"gates.{k}") for k in cls.__dataclass_fields__})

    def min_groups(self, area: str) -> int:
        return self.min_groups_daytrading if area == "daytrading" else self.min_groups_swing


@dataclass
class Criterion:
    number: int
    passed: bool
    detail: str
    values: dict[str, Any] = field(default_factory=dict)
    condition: str = ""              # bestanden nur mit dieser Auflage

    @property
    def name(self) -> str:
        return NAMES[self.number]


@dataclass
class GateReport:
    version: registry.Version
    criteria: list[Criterion]
    gate_run_id: int | None = None
    research_run_id: int | None = None
    venue_run_id: int | None = None

    @property
    def passed(self) -> bool:
        return len(self.criteria) == 10 and all(c.passed for c in self.criteria)

    @property
    def conditions(self) -> list[str]:
        return [c.condition for c in self.criteria if c.condition]

    def render(self) -> str:
        lines = [f"FREIGABE-PRUEFPROGRAMM  {self.version.label}",
                 f"Familie {self.version.family}, Bereich {self.version.area}, Boerse {self.version.exchange}", ""]
        for c in self.criteria:
            mark = "erfuellt" if c.passed else "NICHT ERFUELLT"
            lines.append(f"{c.number:>2}. {c.name}: {mark}")
            lines.append(f"    {c.detail}")
            if c.condition:
                lines.append(f"    Auflage: {c.condition}")
        lines.append("")
        done = sum(1 for c in self.criteria if c.passed)
        if self.passed:
            lines.append("ERGEBNIS: alle zehn Punkte erfuellt. Die Version darf Challenger werden (Paper Trading).")
        else:
            lines.append(f"ERGEBNIS: {done} von 10 Punkten erfuellt. Die Version bleibt in Validation.")
        lines.append("Statistische Ergebnisse sind Evidenz, kein Beweis kuenftiger Profitabilitaet.")
        return "\n".join(lines)


# --- Hilfen ---------------------------------------------------------------------

def _parts(version: registry.Version) -> tuple[type[Strategy], dict[str, Any], Callable[[Strategy], Strategy] | None, str]:
    """(Klasse, Parameter der Strategie, Huelle oder None, Orderart) aus dem gespeicherten Rezept."""
    recipe, wrap = version.recipe, None
    if "wrap" in recipe:
        wrap_params, recipe = dict(recipe["params"]), recipe["inner"]
        wrap = lambda s: VolatilityFilter(s, **wrap_params)   # noqa: E731
    params = dict(recipe["params"])
    return get_strategy(recipe["name"]), params, wrap, recipe["order_type"]


def embargo_bars(longest_days: float, timeframe: str, area: str, cfg: GateConfig) -> int:
    """Luecke zwischen Entwicklungs- und Testabschnitt: mindestens die laengste Haltedauer, Swing mindestens 5 Tage."""
    days = max(longest_days, cfg.min_block_days_swing if area == "swing" else 0.0)
    return max(1, math.ceil(days * DAY_MS / timeframe_ms(timeframe)))


def block_days(longest_days: float, area: str, cfg: GateConfig) -> int:
    return max(1, math.ceil(longest_days), cfg.min_block_days_swing if area == "swing" else 1)


def _align(a: list[float], b: list[float]) -> tuple[list[float], list[float]]:
    n = min(len(a), len(b))
    return a[:n], b[:n]


def _groups(result, phases, fold_ends: set[int], step: int) -> list[stats.TradeGroup]:
    """Trade-Gruppen. Ein Trade, den nur das Ende eines Walk-Forward-Abschnitts geteilt hat, zaehlt nicht doppelt:
    der Zwangsverkauf am Abschnittsende gilt bis zum Wiedereinstieg als noch offen."""
    trades = []
    for t in result.trades:
        if t.exit_ts in fold_ends or t.exit_ts + step in fold_ends:
            t = type(t)(t.market, t.entry_ts, t.exit_ts + 3 * step, t.qty, t.entry_price, t.exit_price, t.pnl, t.pnl_pct,
                        t.entry_reason, t.exit_reason)
        trades.append(t)
    return stats.trade_groups(trades, phases)


# --- das Programm -----------------------------------------------------------------

def run_gates(
    conn: Connection,
    version: registry.Version,
    research: Dataset,
    costs: CostModel,
    *,
    train_bars: int,
    test_bars: int,
    grid: list[dict[str, Any]] | None = None,
    fx: Fx | None = None,
    venue: Dataset | None = None,
    venue_costs: CostModel | None = None,
    venue_fx: Fx | None = None,
    guard: HoldoutGuard,
    ctx: RunContext | None = None,
    llm: LLM | None = None,
    cfg: GateConfig = GateConfig(),
    initial_capital: Decimal | int | str = 1000,
    control_runs: int = 200,
) -> GateReport:
    """Rechnet alle zehn Kriterien fuer eine Version und speichert das Ergebnis je Kriterium.

    ``research``: Entwicklungsdaten mit langer Historie. ``venue``: Daten des Handelsmarktes, wenn das ein anderer
    Markt ist als ``research`` (z. B. USDC statt Euro). Ohne Angabe muss ``research`` selbst der Handelsmarkt sein.
    ``grid``: nur noch zur Abwehr: gemessen wird immer genau der Parametersatz der Version, ein anderes Raster wird
    abgelehnt.
    """
    current = registry.status(conn, version.id)
    if current == registry.RETIRED:
        raise registry.RegistryError(f"{version.label} ist Retired. Keine Nachbesserung, kein neues Pruefprogramm.")
    if sorted(research.markets) != sorted(version.markets) or research.timeframe != version.timeframe:
        raise registry.RegistryError("Die Forschungsdaten passen nicht zu Maerkten und Zeitrahmen der Version")
    if research.segment != "dev":
        raise registry.RegistryError("Das Pruefprogramm rechnet nur auf Entwicklungsdaten")
    cls, params, wrap, order_type = _parts(version)
    if order_type != "market":
        params = {**params, "order_type": order_type}
    if grid and [dict(g) for g in grid] != [dict(params)]:
        raise registry.RegistryError(
            "Das Pruefprogramm misst genau den Parametersatz der Version. Ein Raster dient nur dazu, vorher eine Version "
            "auszuwaehlen (trady walkforward -g ..., dann trady register).")
    grid = [dict(params)]

    def make(p: dict[str, Any] | None = None) -> Strategy:
        strategy = cls(list(version.markets), **(params if p is None else p))
        return wrap(strategy) if wrap else strategy

    probe = make()
    if probe.variant_key != version.variant_key:
        raise registry.RegistryError("Die Version laesst sich nicht mehr so bauen, wie sie angemeldet wurde")
    _same_code(probe, version)
    step = timeframe_ms(version.timeframe)
    area = version.area
    criteria: list[Criterion] = []

    # 1) Kontrolltests der Engine
    controls = run_engine_controls(costs, runs=control_runs)
    criteria.append(Criterion(1, controls.ok, "; ".join(f"{c.name}: {'ok' if c.ok else 'FEHLER'}" for c in controls.checks),
                              {"seeds": controls.seeds}))

    # Vorlauf: ganzer Entwicklungszeitraum mit dem Parametersatz der Version. Liefert die laengste Haltedauer
    # (fuer die Luecke im Walk-Forward) und den Haertetest mit doppelten Kosten.
    full = evaluate_strategy(conn, lambda: make(), research, costs, initial_capital=initial_capital, fx=fx,
                             min_trades=cfg.min_groups(area), ctx=ctx)
    longest = stats.longest_holding_days(full.result.trades)
    gap = embargo_bars(longest, version.timeframe, area, cfg)
    wf = walk_forward(conn, cls, list(version.markets), research, costs, grid=grid, train_bars=train_bars,
                      test_bars=test_bars, initial_capital=initial_capital, fx=fx, min_trades=cfg.min_groups(area),
                      wrap=wrap, ctx=ctx, gap_bars=gap)
    result = wf.result
    oos_start, oos_end = wf.folds[0].test_start, wf.folds[-1].test_end
    phases = label_candles(research.candles[version.markets[0]], version.timeframe)

    # 2) Trade-Gruppen
    groups = _groups(result, phases, {f.test_end for f in wf.folds}, step)
    per_phase: dict[str, int] = {}
    for g in groups:
        per_phase[g.phase] = per_phase.get(g.phase, 0) + 1
    good_phases = sorted(p for p, n in per_phase.items() if p != UNKNOWN and n >= cfg.min_groups_per_phase)
    need = cfg.min_groups(area)
    criteria.append(Criterion(
        2, len(groups) >= need and len(good_phases) >= cfg.min_phases,
        f"{len(groups)} Gruppen aus {len(result.trades)} Trades (noetig {need}); Phasen mit mindestens "
        f"{cfg.min_groups_per_phase} Gruppen: {', '.join(good_phases) or 'keine'} (noetig {cfg.min_phases})",
        {"groups": len(groups), "trades": len(result.trades), "needed": need, "per_phase": per_phase}))

    # 3) Bootstrap der Tagesergebnisse
    days = stats.daily_returns(result)
    longest_oos = stats.longest_holding_days(result.trades)
    block = block_days(max(longest, longest_oos), area, cfg)
    if len(days) >= 2:
        boot = stats.block_bootstrap(days, block, level=cfg.bootstrap_level, draws=cfg.bootstrap_draws, seed=cfg.seed)
        criteria.append(Criterion(
            3, boot.lower > 0,
            f"Nettorendite {stats.total_return(days):.1%}, {cfg.bootstrap_level:.0%}-Intervall {boot.lower:.1%} bis "
            f"{boot.upper:.1%} ({boot.draws} Ziehungen, Bloecke von {boot.block_days} Tagen, Seed {boot.seed})",
            boot.to_dict()))
    else:
        criteria.append(Criterion(3, False, "zu wenige Tagesergebnisse", {"n_days": len(days)}))

    # 4) Deflated Sharpe Ratio. Versuche = alle Varianten der Familie im Versuchszaehler, mindestens 10
    n_trials, trial_sharpes = registry.family_trials(conn, version.family)
    if len(days) >= 3:
        dsr = stats.deflated_sharpe(days, n_trials, trial_sharpes)
        criteria.append(Criterion(
            4, dsr.dsr >= cfg.dsr_challenger,
            f"DSR {dsr.dsr:.3f} (noetig {cfg.dsr_challenger:.2f}, fuer Approved {cfg.dsr_approved:.2f}); "
            f"{dsr.n_trials} Versuche gezaehlt ({n_trials} im Register)",
            {**dsr.to_dict(), "trials_in_register": n_trials, "approved_level": dsr.dsr >= cfg.dsr_approved}))
    else:
        criteria.append(Criterion(4, False, "zu wenige Tagesergebnisse", {"n_days": len(days)}))

    # 5) Zufallsstrategien mit gleicher Trade-Zahl, Haltedauer und Exposition
    oos_candles = {m: [c for c in research.candles[m] if oos_start <= c.ts < oos_end] for m in version.markets}
    if result.trades:
        rnd = stats.random_comparison(result, oos_candles, costs, order_type=probe.order_type,
                                      n=cfg.random_strategies, seed=cfg.seed)
        criteria.append(Criterion(
            5, rnd.percentile >= cfg.random_percentile,
            f"besser als {rnd.percentile:.1%} von {rnd.n} Zufallsstrategien (noetig {cfg.random_percentile:.0%}); "
            f"Strategie {rnd.actual:.1%}, Zufall im Mittel {rnd.random_mean:.1%}, beste 5 % ab {rnd.random_p95:.1%}",
            rnd.to_dict()))
    else:
        criteria.append(Criterion(5, False, "keine Trades", {}))

    # 6) Kaufen und Halten bei gleicher Exposition
    bench = run_benchmarks(research.slice(None, oos_end), list(version.markets), costs, initial_capital=initial_capital,
                           fx=fx, eval_start=oos_start)[MIX]
    s_days, b_days = _align(days, stats.daily_returns(bench))
    # gleiche DURCHSCHNITTLICHE Exposition: mittlerer investierter Anteil, nicht der Anteil der Zeit im Markt
    exp = stats.exposure_benchmark(s_days, b_days, wf.metrics.invested_share, similar_risk=cfg.similar_risk,
                                   similar_return=cfg.similar_return, clearly_lower=cfg.clearly_lower_drawdown)
    passed6, detail6, values6 = exp.passed, (
        f"Strategie {exp.strategy_return:.1%} bei max Drawdown {exp.strategy_drawdown:.1%}; Kaufen und Halten mit "
        f"{exp.exposure:.0%} Exposition {exp.benchmark_return:.1%} bei {exp.benchmark_drawdown:.1%} "
        f"(im Markt an {wf.metrics.exposure:.0%} der Kerzen)"), {**exp.to_dict(), "time_in_market": wf.metrics.exposure}
    if version.kind == "filter":
        # Ein Filter ist ein eigener Eintrag und muss gegen "Filter aus" bestehen
        off = walk_forward(None, cls, list(version.markets), research, costs, grid=grid, train_bars=train_bars,
                           test_bars=test_bars, initial_capital=initial_capital, fx=fx, gap_bars=gap)
        off_days, on_days = _align(stats.daily_returns(off.result), days)
        vs = stats.exposure_benchmark(on_days, off_days, 1.0, similar_risk=cfg.similar_risk,
                                      similar_return=cfg.similar_return, clearly_lower=cfg.clearly_lower_drawdown)
        passed6 = passed6 and vs.passed
        detail6 += (f"; gegen Filter aus: {vs.strategy_return:.1%} bei {vs.strategy_drawdown:.1%} statt "
                    f"{vs.benchmark_return:.1%} bei {vs.benchmark_drawdown:.1%} ({'besser' if vs.passed else 'nicht besser'})")
        values6["filter_off"] = vs.to_dict()
    criteria.append(Criterion(6, passed6, detail6, values6))

    # 7) Robustheit
    rest, dropped = stats.pnl_without_best(result.trades)
    shifted, skipped = [], []
    eval_start = research.start + probe.warmup * step
    for p in stats.shifted_params({k: v for k, v in params.items() if k != "order_type"}, cfg.param_shift):
        candidate = {**p, **({"order_type": order_type} if order_type != "market" else {})}
        try:
            strategy = make(candidate)
        except ValueError as exc:
            skipped.append({"params": p, "grund": str(exc)})
            continue
        run = run_backtest(strategy, research, costs, initial_capital=initial_capital, fx=fx,
                           eval_start=research.start + strategy.warmup * step, protective_stop=strategy.stop_distance())
        shifted.append({"params": p, "return": compute_metrics(run).total_return})
    # Verschobener Beginn der Daten (BAUPLAN-AENDERUNGEN 09.12.2026). Nur Backtests, kein Eintrag im Versuchszaehler.
    start_shifted = []
    for k in range(1, cfg.start_shifts + 1):
        part = research.slice(start=research.start + k * step)
        strategy = make()
        run = run_backtest(strategy, part, costs, initial_capital=initial_capital, fx=fx,
                           eval_start=part.start + strategy.warmup * step, protective_stop=strategy.stop_distance())
        start_shifted.append({"bars": k, "return": compute_metrics(run).total_return})
    folds_pos = sum(1 for f in wf.folds if f.test.total_return > 0)
    parts = {
        "doppelte Kosten nicht negativ": wf.stressed.total_return >= 0,
        f"ohne die besten 5 % der Trades ({dropped}) nicht negativ": bool(result.trades) and rest >= ZERO,
        f"positiv bei um {cfg.param_shift:.0%} verschobenen Parametern": bool(shifted) and all(s["return"] > 0 for s in shifted),
        "Mehrheit der Walk-Forward-Fenster positiv": folds_pos * 2 > len(wf.folds),
        f"positiv bei um 1 bis {cfg.start_shifts} Kerzen verschobenem Beginn":
            bool(start_shifted) and all(s["return"] > 0 for s in start_shifted),
    }
    if not params or not stats.shifted_params({k: v for k, v in params.items() if k != "order_type"}, cfg.param_shift):
        parts[f"positiv bei um {cfg.param_shift:.0%} verschobenen Parametern"] = full.metrics.total_return > 0
    criteria.append(Criterion(
        7, all(parts.values()), "; ".join(f"{k}: {'ja' if v else 'NEIN'}" for k, v in parts.items())
        + f" (doppelte Kosten {wf.stressed.total_return:.1%}, Rest ohne Beste {rest:.2f}, Fenster {folds_pos}/{len(wf.folds)})",
        {"stressed_return": wf.stressed.total_return, "double_spread_return": wf.spread_stress.total_return,
         "pnl_without_best": str(rest), "dropped": dropped, "shifted": shifted, "skipped": skipped,
         "folds_positive": folds_pos, "folds": len(wf.folds), "eval_start": eval_start,
         "start_shifted": start_shifted}))

    # 8) Handelsmarkt
    venue_run_id = None
    if venue is None:
        ok8 = wf.data_level == "venue" and wf.eligible
        why = "Walk-Forward lief auf dem Handelsmarkt und zaehlt" if ok8 else (
            f"Datenebene {wf.data_level}; {wf.ineligible_reason or 'kein gespeicherter Lauf'}")
        criteria.append(Criterion(8, ok8, why, {"data_level": wf.data_level, "eligible": wf.eligible,
                                                "groups": len(groups), "needed": need}))
    else:
        if sorted(m.split("/")[0] for m in venue.markets) != sorted(m.split("/")[0] for m in version.markets) \
                or venue.timeframe != version.timeframe or venue.segment != "dev":
            raise registry.RegistryError("Die Daten des Handelsmarktes passen nicht zu Coins und Zeitrahmen der Version")

        def make_venue() -> Strategy:
            strategy = cls(list(venue.markets), **params)
            return wrap(strategy) if wrap else strategy

        ev = evaluate_strategy(conn, make_venue, venue, venue_costs or costs, initial_capital=initial_capital, fx=venue_fx,
                               min_trades=need, ctx=ctx)
        venue_run_id = ev.run_id
        v_groups = stats.trade_groups(ev.result.trades)
        quote_ret = None if ev.result.return_quote is None else float(ev.result.return_quote)
        ok8 = ev.data_level == "venue" and ev.eligible and ev.metrics.total_return > 0 and ev.stressed.total_return >= 0
        condition = ""
        if ok8 and len(v_groups) < need:
            condition = (f"Die Historie des Handelsmarktes gibt nur {len(v_groups)} von {need} unabhaengigen Trade-Gruppen her. "
                         "Die Paper-Phase verlaengert sich, bis Backtest und Paper zusammen die Mindestzahl erreichen; "
                         "bis dahin bleibt der Status Challenger.")
        text = (f"{', '.join(venue.markets)}: {ev.metrics.total_return:.1%} in Euro"
                + (f", {quote_ret:.1%} in {ev.result.quote}" if quote_ret is not None else "")
                + f", doppelte Kosten {ev.stressed.total_return:.1%}, {len(v_groups)} Trade-Gruppen (noetig {need})")
        if not (ev.data_level == "venue" and ev.eligible):
            text += f"; zaehlt nicht: Datenebene {ev.data_level}, {ev.ineligible_reason or 'nicht gespeichert'}"
        criteria.append(Criterion(8, ok8, text, {"data_level": ev.data_level, "eligible": ev.eligible,
                                                 "return_eur": ev.metrics.total_return, "return_quote": quote_ret,
                                                 "stressed_return": ev.stressed.total_return, "groups": len(v_groups),
                                                 "needed": need, "from": venue.start, "to": venue.end}, condition))

    # 9) Abschlusspruefung
    criteria.append(_exam_criterion(conn, version, guard, cfg))

    # 10) Critic
    summary = _summary(version, wf, full, criteria, groups, costs)
    reports = critic_mod.review(conn, version.id, summary, llm or NoKeyLLM())
    ok10, why10 = critic_mod.verdict(conn, [r.report_id for r in reports], version_id=version.id)
    criteria.append(Criterion(10, ok10, why10, {"reports": [r.report_id for r in reports]}))

    report = GateReport(version, criteria, research_run_id=wf.run_id, venue_run_id=venue_run_id)
    report.gate_run_id = _store(conn, report, {"bootstrap": cfg.seed, "random": cfg.seed, "controls": controls.seeds},
                                {"gap_bars": gap, "block_days": block, "grid": grid, "train_bars": train_bars,
                                 "oos_daily_returns": [repr(d) for d in days],
                                 "test_bars": test_bars, "full_run": full.run_id, "oos_from": oos_start, "oos_to": oos_end})
    _advance(conn, version.id, report)
    return report


def _summary(version, wf, full, criteria, groups, costs) -> dict[str, Any]:
    """Was der Critic zu sehen bekommt: Steckbrief und Zahlen, keine fremden Texte."""
    result = wf.result
    by_market: dict[str, float] = {}
    for t in result.trades:
        by_market[t.market] = by_market.get(t.market, 0.0) + float(t.pnl)
    by_phase: dict[str, float] = {}
    for g in groups:
        by_phase[g.phase] = by_phase.get(g.phase, 0.0) + float(g.pnl)
    cost = stats.trading_costs(result, costs)
    net = sum(by_market.values())
    gross = net + cost["total"]
    metrics = wf.metrics.to_dict()
    return {
        "steckbrief": version.profile, "name": version.name, "params": version.params, "markets": version.markets,
        "timeframe": version.timeframe, "area": version.area,
        "zeitraum": {"von": iso(wf.folds[0].test_start), "bis": iso(wf.folds[-1].test_end)},
        "metrics": {k: metrics[k] for k in ("total_return", "annual_return", "max_drawdown", "sharpe", "sortino", "calmar",
                                            "profit_factor", "expectancy", "avg_win", "avg_loss", "win_rate", "n_trades",
                                            "exposure", "missed_limits", "limit_fallbacks")},
        "by_phase": wf.metrics.by_phase, "pnl_by_market": by_market, "pnl_by_phase": by_phase,
        "costs": {**cost, "share_of_gross": cost["total"] / gross if gross > 0 else None},
        "flags": list(wf.flags), "folds": {"n": len(wf.folds), "positive": sum(1 for f in wf.folds if f.test.total_return > 0),
                                           "params": [f.params for f in wf.folds]},
        "in_sample_return": full.metrics.total_return,
        "kriterien": [{"nr": c.number, "name": c.name, "erfuellt": c.passed, "detail": c.detail} for c in criteria],
    }


def _store(conn: Connection, report: GateReport, seeds: dict[str, Any], summary: dict[str, Any]) -> int:
    env = environment()
    cur = conn.execute(
        "INSERT INTO gate_runs (ts, version_id, research_run_id, venue_run_id, passed, conditions_json, seeds_json,"
        " git_commit, git_dirty, summary_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (now_ms(), report.version.id, report.research_run_id, report.venue_run_id, report.passed,
         json.dumps(report.conditions, ensure_ascii=False), json.dumps(seeds, sort_keys=True), env["git_commit"],
         env["git_dirty"], json.dumps(summary, sort_keys=True, default=jsonable)))
    gate_run_id = int(cur.fetchone()[0])
    for c in report.criteria:
        conn.execute(
            "INSERT INTO gate_results (gate_run_id, version_id, criterion, name, passed, condition, detail, values_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (gate_run_id, report.version.id, c.number, c.name, c.passed, c.condition, c.detail,
             json.dumps(c.values, sort_keys=True, default=jsonable)))
    conn.commit()
    audit(conn, "gate_run", {"version": report.version.id, "gate_run": gate_run_id, "passed": report.passed,
                             "failed": [c.number for c in report.criteria if not c.passed]})
    return gate_run_id


def _advance(conn: Connection, version_id: int, report: GateReport) -> None:
    """Eine neue Version rueckt mit dem ersten Pruefprogramm bis Validation vor. Challenger wird sie nicht von selbst."""
    current = registry.status(conn, version_id)
    if current == registry.RESEARCH:
        registry.set_status(conn, version_id, registry.BACKTESTING, f"Backtest gespeichert (Lauf {report.research_run_id})")
        current = registry.BACKTESTING
    if current == registry.BACKTESTING:
        registry.set_status(conn, version_id, registry.VALIDATION, f"Freigabe-Pruefprogramm {report.gate_run_id} gelaufen")


def criteria_passed(conn: Connection, version_id: int, numbers: range | list[int]) -> tuple[bool, list[int]]:
    """(alle genannten Kriterien im letzten Pruefprogramm erfuellt?, die nicht erfuellten)."""
    gate = registry.latest_gate_run(conn, version_id)
    if gate is None:
        return False, list(numbers)
    rows = dict(conn.execute("SELECT criterion, passed FROM gate_results WHERE gate_run_id = ?", (gate[0],)).fetchall())
    failed = [n for n in numbers if not rows.get(n)]
    return not failed, failed


# --- Abschlusspruefung je Version ----------------------------------------------------

def exam_name(version: registry.Version) -> str:
    """Schluessel, unter dem der unberuehrte Datensatz fuer diese Version verbraucht wird."""
    return f"{version.family}@{version.exam_key[:16]}"


def run_exam(
    conn: Connection,
    store: CandleStore,
    guard: HoldoutGuard,
    version: registry.Version,
    costs: CostModel,
    *,
    exchange: str | None = None,
    markets: list[str] | None = None,
    fx_market: str | None = None,
    fx_fee: Decimal | str | int = 0,
    max_gap_bars: int | None = None,
    ctx: RunContext | None = None,
    cfg: GateConfig = GateConfig(),
    initial_capital: Decimal | int | str = 1000,
) -> tuple[Evaluation, dict[str, Any]]:
    """Abschlusspruefung einer Version auf dem unberuehrten Datensatz des Handelsmarktes.

    * Je Version genau einmal, und erst wenn die Punkte 1 bis 8 des letzten Pruefprogramms erfuellt sind.
    * Die Irrtumsschwelle wird durch die Zahl der Pruefungen auf diesem Datensatz geteilt (diese mitgezaehlt).
    * Bestanden ist, wenn die untere Grenze der Nettorendite im Block-Bootstrap zu dieser Schwelle ueber null liegt.
    * Durchgefallen heisst Retired. Ein technischer Fehler nach dem Verbrauch zaehlt als durchgefallen: die Daten
      koennen gesehen worden sein.

    ``exchange`` und ``markets``: der Handelsmarkt, wenn die Version auf anderen Daten entwickelt wurde
    (gleiche Coins, z. B. USDC statt Euro).

    Laeuft unter der Sperre des Pruefungsschluessels (``exam_lock``): kein zweiter Prozess startet dieselbe Pruefung
    oder traegt waehrenddessen einen verlorenen Versuch nach. Eine offene Freigabe aus einem abgebrochenen Lauf
    (Abbruch zwischen Freigabe und Verbrauch) wird unter der Sperre mit Grund zurueckgegeben.
    """
    key = exam_name(version)
    with exam_lock(conn, key):
        guard.release_orphans(key, "Abbruch zwischen Freigabe und Verbrauch (offen gebliebene Freigabe, "
                                   "beim naechsten Start unter der Sperre zurueckgegeben)")
        return _run_exam_locked(conn, store, guard, version, costs, exchange=exchange, markets=markets,
                                fx_market=fx_market, fx_fee=fx_fee, max_gap_bars=max_gap_bars, ctx=ctx, cfg=cfg,
                                initial_capital=initial_capital)


def _run_exam_locked(conn: Connection, store: CandleStore, guard: HoldoutGuard, version: registry.Version,
                     costs: CostModel, *, exchange, markets, fx_market, fx_fee, max_gap_bars, ctx, cfg,
                     initial_capital) -> tuple[Evaluation, dict[str, Any]]:
    if settle_lost_exam(conn, version, guard):
        raise registry.RegistryError(f"Der Versuch von {version.label} ist verbraucht, ein frueherer Lauf brach nach dem "
                                     "Verbrauch ab. Das zaehlt als nicht bestanden: Retired.")
    if registry.exam_of(conn, version.exam_key) is not None:
        raise registry.RegistryError(f"{version.label} hat ihre Abschlusspruefung schon abgelegt, der Versuch ist "
                                     "verbraucht. Das geht je Version genau einmal.")
    if registry.status(conn, version.id) == registry.RETIRED:
        raise registry.RegistryError(f"{version.label} ist Retired")
    ok, failed = criteria_passed(conn, version.id, range(1, 9))
    if not ok:
        raise registry.RegistryError("Die Abschlusspruefung gibt es erst, wenn die Punkte 1 bis 8 erfuellt sind. "
                                     f"Offen: {', '.join(str(n) for n in failed)}")
    holdout = guard.current()
    if holdout is None:
        raise registry.RegistryError("Es gibt keinen unberuehrten Datensatz")
    markets = list(markets or version.markets)
    if sorted(m.split("/")[0] for m in markets) != sorted(m.split("/")[0] for m in version.markets):
        raise registry.RegistryError("Die Maerkte der Pruefung passen nicht zu den Coins der Version")
    cls, params, wrap, order_type = _parts(version)
    if order_type != "market":
        params = {**params, "order_type": order_type}
    # Erwartung aus der Validation: Tagesergebnisse der ungesehenen Abschnitte des letzten Pruefprogramms.
    # Wird VOR dem Verbrauch gelesen: fehlt sie, findet die Pruefung nicht statt und der Versuch bleibt erhalten.
    expected = _validation_expectation(conn, version)
    divisor = guard.significance_divisor()      # wievielte Pruefung auf diesem Datensatz (nur festgehalten)
    key = exam_name(version)
    common = dict(set_id=holdout.id, divisor=divisor, alpha=cfg.exam_quantile)
    own = cls(list(version.markets), **params)
    _same_code(wrap(own) if wrap else own, version)
    try:
        ev = final_exam(conn, store, guard, exchange or version.exchange, cls, markets, params, version.timeframe, costs,
                        fx_market=fx_market, fx_fee=fx_fee, max_gap_bars=max_gap_bars, exam_name=key, wrap=wrap,
                        initial_capital=initial_capital, ctx=ctx)
    except HoldoutError:
        raise                               # abgelehnt: nichts verbraucht, steht im Zugriffsprotokoll
    except BaseException as exc:
        # auch Strg+C und Prozessende: ist der Versuch verbraucht, wird das Ergebnis "nicht bestanden" festgehalten
        if guard.used_by(key):
            registry.record_exam(conn, version, run_id=None, lower_bound=None, net_return=None, passed=False,
                                 detail={"fehler": f"{type(exc).__name__}: {exc}"}, **common)
        raise
    # Konsistenzpruefung (BAUPLAN-AENDERUNGEN 09.12.2026): kein eigener Signifikanztest. Bestanden, wenn das
    # Nettoergebnis nach Kosten ueber null liegt UND nicht unter dem 5. Perzentil dessen, was die Validation fuer
    # einen Zeitraum dieser Laenge erwarten liess.
    days = stats.daily_returns(ev.result)
    net = ev.metrics.total_return
    detail: dict[str, Any] = {"n_days": len(days), "trades": len(ev.result.trades), "markets": markets,
                              "rule": "Konsistenz", "gate_run": expected["gate_run"], "block_days": expected["block_days"],
                              "validation_days": len(expected["returns"])}
    floor = None
    if days:
        floor = stats.expected_quantile(expected["returns"], len(days), expected["block_days"], q=cfg.exam_quantile,
                                        draws=cfg.bootstrap_draws, seed=cfg.seed)
    passed = floor is not None and net > 0 and net >= floor
    detail["expected_quantile"] = floor
    registry.record_exam(conn, version, run_id=ev.run_id, lower_bound=floor, net_return=net,
                         passed=passed, detail=detail, **common)
    return ev, {"passed": passed, "lower_bound": floor, "net_return": net, "quantile": cfg.exam_quantile,
                "divisor": divisor}


def _validation_expectation(conn: Connection, version: registry.Version) -> dict[str, Any]:
    """Tagesergebnisse der ungesehenen Abschnitte aus dem letzten Pruefprogramm der Version."""
    gate = registry.latest_gate_run(conn, version.id)
    if gate is None:
        raise registry.RegistryError("Fuer diese Version ist noch kein Pruefprogramm gelaufen")
    summary = json.loads(conn.execute("SELECT summary_json FROM gate_runs WHERE id = ?", (gate[0],)).fetchone()[0])
    raw = summary.get("oos_daily_returns")
    if not raw or len(raw) < 2 or not summary.get("block_days"):
        raise registry.RegistryError("Das letzte Pruefprogramm enthaelt keine Tagesergebnisse der Validation (aelterer "
                                     "Stand). Erst 'trady validate' neu laufen lassen; der Versuch bleibt erhalten.")
    return {"returns": [float(x) for x in raw], "block_days": int(summary["block_days"]),
            "gate_run": summary.get("derived_from", gate[0])}


def _same_code(strategy: Strategy, version: registry.Version) -> None:
    """Eine Version ist Code-Stand + Parametersatz + Datenversion (Bauplan D). Hat sich der Code der Strategie seit
    der Anmeldung geaendert, wird nichts mehr unter dieser Version gerechnet."""
    now = runs_mod.strategy_version(strategy)
    if now != version.code_version:
        raise registry.RegistryError(
            f"Der Code von {version.label} hat sich seit der Anmeldung geaendert (damals {version.code_version[:12]}, "
            f"jetzt {now[:12]}). Geaenderter Code ist eine neue Version: neu rechnen und anmelden.")


def settle_lost_exam(conn: Connection, version: registry.Version, guard: HoldoutGuard) -> bool:
    """Verbrauchter Versuch ohne Ergebnis (Abbruch nach dem Verbrauch): als nicht bestanden nachtragen. Die Daten
    koennen gesehen worden sein, also Retired. Gibt True zurueck, wenn nachgetragen wurde."""
    if registry.exam_of(conn, version.exam_key) is not None or not guard.used_by(exam_name(version)):
        return False
    if exam_running_elsewhere(conn, exam_name(version)):    # Pruefung laeuft gerade: ihr Ergebnis kommt noch
        return False
    registry.record_exam(conn, version, run_id=None, set_id=guard.used_set(exam_name(version)), divisor=1, alpha=0.0, lower_bound=None,
                         net_return=None, passed=False,
                         detail={"fehler": "Versuch verbraucht, aber kein Ergebnis gespeichert (Abbruch nach dem Verbrauch)"})
    return True


def _exam_criterion(conn: Connection, version: registry.Version, guard: HoldoutGuard, cfg: GateConfig) -> Criterion:
    settle_lost_exam(conn, version, guard)
    exam = registry.exam_of(conn, version.exam_key)
    holdout = guard.current()
    if exam is not None:
        return Criterion(9, exam["passed"], f"abgelegt als {exam['divisor']}. Pruefung des Datensatzes: "
                                            f"{'bestanden' if exam['passed'] else 'NICHT bestanden'}", exam)
    if guard.used_by(exam_name(version)) and exam_running_elsewhere(conn, exam_name(version)):
        return Criterion(9, False, "Abschlusspruefung laeuft gerade in einem anderen Prozess, Ergebnis folgt",
                         {"running": True})
    if holdout is None or holdout.consumed:
        return Criterion(9, True, "kein unberuehrter Datensatz verfuegbar", {"holdout": None},
                         f"Statt der Abschlusspruefung mindestens {cfg.paper_weeks_without_exam} Wochen Paper Trading")
    return Criterion(9, False, "noch nicht abgelegt. Die Pruefung geht je Version genau einmal und erst, wenn die "
                               "Punkte 1 bis 8 erfuellt sind", {"exams_so_far": holdout.exams})


def refresh_gates(conn: Connection, version: registry.Version, guard: HoldoutGuard, cfg: GateConfig = GateConfig()) -> GateReport:
    """Zieht die Punkte 9 und 10 nach, ohne neu zu rechnen: die Abschlusspruefung findet erst nach dem Pruefprogramm
    statt, und Einwaende des Critic schliesst der Nutzer danach. Die Punkte 1 bis 8 werden unveraendert aus dem
    letzten Pruefprogramm uebernommen; das Ergebnis ist ein neuer Eintrag, der auf den alten verweist."""
    if registry.status(conn, version.id) == registry.RETIRED:
        raise registry.RegistryError(f"{version.label} ist Retired")
    gate = registry.latest_gate_run(conn, version.id)
    if gate is None:
        raise registry.RegistryError("Fuer diese Version ist noch kein Pruefprogramm gelaufen")
    head = conn.execute("SELECT research_run_id, venue_run_id, seeds_json, summary_json FROM gate_runs WHERE id = ?",
                        (gate[0],)).fetchone()
    rows = conn.execute("SELECT criterion, passed, condition, detail, values_json FROM gate_results WHERE gate_run_id = ?"
                        " ORDER BY criterion", (gate[0],)).fetchall()
    old = {int(r[0]): Criterion(int(r[0]), bool(r[1]), r[3], json.loads(r[4]), r[2]) for r in rows}
    criteria = [old[n] for n in range(1, 9)]
    criteria.append(_exam_criterion(conn, version, guard, cfg))
    reports = list(old[10].values.get("reports", []))
    ok10, why10 = critic_mod.verdict(conn, reports, version_id=version.id) if reports else (False, "kein Critic-Bericht")
    criteria.append(Criterion(10, ok10, why10, {"reports": reports}))
    report = GateReport(version, criteria, research_run_id=head[0], venue_run_id=head[1])
    summary = json.loads(head[3])
    origin = summary.get("derived_from", gate[0])
    report.gate_run_id = _store(conn, report, json.loads(head[2]), {**summary, "derived_from": origin})
    return report
