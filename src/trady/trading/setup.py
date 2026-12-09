"""Verdrahtet den Paper-Betrieb aus der Konfiguration."""

from __future__ import annotations

from trady.core.db import Connection
import time
from typing import Any, Callable

from trady.intelligence.agents.service import build_agents
from trady.core.costs import CostModel
from trady.core.config import Config
from trady.intelligence.store import CandleStore
from trady.core.db import DEFAULT_ACCOUNT_ID, kv_get, kv_set
from trady.trading.exchange.paper import PaperExecutor
from trady.trading.report import LearningLoop
from trady.core import heartbeat
from trady.core.money import dec
from trady.core.notify import Notifier
from trady.trading.risk.limits import load_limits, seed_limits
from trady.trading.risk.manager import RiskManager
from trady.core.strategies.base import Strategy, get_strategy
from trady.trading.engine import TradingEngine
from trady.trading.runner import LiveRunner


def active_params(conn: Connection, strategy: str, account_id: int = DEFAULT_ACCOUNT_ID) -> dict[str, Any]:
    """Parameter aus dem zuletzt vom Admin uebernommenen Vorschlag. Ohne Vorschlag: Standardwerte."""
    import json

    row = conn.execute("SELECT payload_json FROM proposals WHERE account_id = ? AND strategy = ? AND kind = 'parameter'"
                       " AND status = 'uebernommen' ORDER BY decided_ts DESC, id DESC LIMIT 1", (account_id, strategy)).fetchone()
    return json.loads(row["payload_json"]).get("params", {}) if row else {}


def strategy_factories(cfg: Config, conn: Connection | None = None) -> dict[str, tuple[str, Callable[[], Strategy]]]:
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


def build_paper(conn: Connection, cfg: Config, *, source: Any = None, prices: Any = None,
                notifier: Notifier | None = None, clock: Callable[[], float] = time.time,
                sleep: Callable[[float], None] = time.sleep, ping: Callable[[], None] | None = None,
                account_id: int = DEFAULT_ACCOUNT_ID, agents: Any = None) -> tuple[TradingEngine, LiveRunner | None]:
    """Baut Engine und (falls eine Datenquelle uebergeben wird) die Dauerschleife."""
    seed_limits(conn, cfg, account_id)
    limits = load_limits(conn, account_id)
    notifier = notifier or Notifier.from_env(conn)
    quote = cfg.get("paper.quote", "EUR")
    costs = CostModel.from_config(cfg, quote)
    if cfg.get("paper.capital_eur") is None:
        raise KeyError("paper.capital_eur fehlt in der Konfiguration")
    capital = dec(cfg.get("paper.capital_eur"))
    executor = PaperExecutor(conn, costs, account_id=account_id)
    funded = f"paper_funded:{account_id}"
    if kv_get(conn, funded) is None:        # virtuelles Startkapital genau einmal einbuchen
        executor.deposit(quote, capital)
        kv_set(conn, funded, str(capital))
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

    background = []
    if agents is not False and cfg.get("agents.enabled", False):
        agents = agents or build_agents(conn, cfg, clock=clock, notify=notifier.send)
        agents.attach(engine)
        background.append(agents.process)
    background.append(LearningLoop(engine, notifier, clock=clock).tick)
    runner = LiveRunner(engine, source, prices, store, notifier, clock=clock, sleep=sleep, ping=ping,
                        background=background)
    return engine, runner


def health(conn: Connection, *, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    age = heartbeat.age_seconds(conn, clock=clock)
    return {"alive": age is not None and age <= heartbeat.MAX_AGE_S, "heartbeat_age_seconds": age}
