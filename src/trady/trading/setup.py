"""Verdrahtet den Paper-Betrieb aus der Konfiguration."""

from __future__ import annotations

import sqlite3
import time
from typing import Any, Callable

from trady.agents.service import build_agents
from trady.backtest.costs import CostModel
from trady.config import Config
from trady.data.store import CandleStore
from trady.db import DEFAULT_ACCOUNT_ID, kv_get, kv_set
from trady.execution.paper import PaperExecutor
from trady.learning.report import LearningLoop
from trady.learning.stage2 import ResearchAgent, Stage2Jobs, active_params
from trady.ops import heartbeat
from trady.ops.notify import Notifier
from trady.risk.limits import load_limits, seed_limits
from trady.risk.manager import RiskManager
from trady.strategies.base import Strategy, get_strategy
from trady.trading.compare import compare_paper_to_backtest
from trady.trading.engine import TradingEngine
from trady.trading.runner import LiveRunner


def strategy_factories(cfg: Config, conn: sqlite3.Connection | None = None) -> dict[str, tuple[str, Callable[[], Strategy]]]:
    """Name -> (Zeitrahmen, Fabrik) fuer alle Strategien aus ``[paper.strategies]``.

    Mit ``conn`` gelten die Parameter aus uebernommenen Vorschlaegen des Lernkreislaufs.
    """
    quote = cfg.get("paper.quote", "EUR")
    markets = [f"{coin}/{quote}" for coin in cfg.get("general.coins")]
    out = {}
    for name, timeframe in (cfg.get("paper.strategies") or {}).items():
        cls = get_strategy(name)
        params = active_params(conn, name) if conn is not None else {}
        out[name] = (timeframe, (lambda c=cls, p=params: c(markets, **p)))
    return out


def build_paper(conn: sqlite3.Connection, cfg: Config, *, source: Any = None, prices: Any = None,
                notifier: Notifier | None = None, clock: Callable[[], float] = time.time,
                sleep: Callable[[float], None] = time.sleep, ping: Callable[[], None] | None = None,
                account_id: int = DEFAULT_ACCOUNT_ID, agents: Any = None) -> tuple[TradingEngine, LiveRunner | None]:
    """Baut Engine und (falls eine Datenquelle uebergeben wird) die Dauerschleife."""
    seed_limits(conn, cfg, account_id)
    limits = load_limits(conn, account_id)
    notifier = notifier or Notifier.from_env(conn)
    quote = cfg.get("paper.quote", "EUR")
    costs = CostModel.from_config(cfg, quote)
    capital = float(cfg.get("paper.capital_eur", 1000.0))
    executor = PaperExecutor(conn, costs, account_id=account_id)
    funded = f"paper_funded:{account_id}"
    if kv_get(conn, funded) is None:        # virtuelles Startkapital genau einmal einbuchen
        executor.deposit(quote, capital)
        kv_set(conn, funded, repr(capital))
    risk = RiskManager(conn, account_id, clock=clock, on_alert=lambda text: notifier.send("stopp", text))
    stop_pct = {pot: p.exchange_stop_pct for pot, p in limits.pots.items() if p.exchange_stop_pct}
    engine = TradingEngine(conn, executor, risk, account_id=account_id, notify=notifier, stop_pct=stop_pct, clock=clock)

    factories = strategy_factories(cfg, conn)
    by_pot: dict[str, list[str]] = {}
    for name, (_, factory) in factories.items():
        by_pot.setdefault(factory().area, []).append(name)
    for pot, names in by_pot.items():
        share = capital * limits.pots[pot].capital_share / len(names)
        for name in names:
            timeframe, factory = factories[name]
            engine.add_strategy(factory(), timeframe=timeframe, capital=share, pot=pot)

    if source is None:
        return engine, None
    store = CandleStore(conn)

    def daily() -> None:
        compare_paper_to_backtest(engine, store, source.name, {n: f for n, (_, f) in factories.items()}, costs,
                                  tolerance=cfg.get("paper.deviation_tolerance", 0.02), notify=notifier)

    background = []
    if agents is not False and cfg.get("agents.enabled", False):
        agents = agents or build_agents(conn, cfg, clock=clock, notify=notifier.send)
        agents.attach(engine)
        background.append(agents.process)
    background.append(stage2_jobs(conn, cfg, store, source.name, costs, clock=clock,
                                  llm=getattr(getattr(agents, "analyse", None), "llm", None) if agents else None).tick)
    background.append(LearningLoop(engine, notifier, clock=clock).tick)
    runner = LiveRunner(engine, source, prices, store, notifier, clock=clock, sleep=sleep, ping=ping, daily=daily,
                        background=background)
    return engine, runner


def stage2_jobs(conn: sqlite3.Connection, cfg: Config, store: CandleStore, exchange: str, costs: CostModel, *,
                clock: Callable[[], float] = time.time, llm: Any = None) -> Stage2Jobs:
    from itertools import product

    from trady.agents.llm import MeteredLLM
    from trady.data.dataset import HoldoutGuard, load_dataset

    quote = cfg.get("paper.quote", "EUR")
    markets = [f"{coin}/{quote}" for coin in cfg.get("general.coins")]
    guard = HoldoutGuard(conn, cfg.get("data.holdout_months", 6))

    def dataset_for(timeframe: str):
        try:
            return load_dataset(store, exchange, markets, timeframe, guard)     # nur Entwicklungsdaten, nie der unberuehrte Datensatz
        except Exception:
            return None

    grids = {name: [dict(zip(g, combo)) for combo in product(*g.values())] for name, g in (cfg.get("learning.grids") or {}).items()}
    research = None
    if llm is not None:
        inner = getattr(llm, "inner", llm)
        research = ResearchAgent(MeteredLLM(conn, inner, "research", max_cost_per_day=cfg.get("agents.max_cost_usd_per_day"), clock=clock))
    return Stage2Jobs(conn, store, exchange, markets, costs, dataset_for=dataset_for, timeframes=dict(cfg.get("paper.strategies") or {}),
                      grids=grids, research=research, clock=clock, every_days=int(cfg.get("learning.reoptimize_days", 30)),
                      max_ideas=int(cfg.get("learning.research_ideas", 3)),
                      min_trades={a: cfg.get(f"backtest.min_trades_{a}", 30) for a in ("swing", "daytrading")}, suspicion=cfg.get("suspicion"))


def health(conn: sqlite3.Connection, *, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    age = heartbeat.age_seconds(conn, clock=clock)
    return {"alive": age is not None and age <= heartbeat.MAX_AGE_S, "heartbeat_age_seconds": age}
