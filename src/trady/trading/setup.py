"""Verdrahtet den Paper-Betrieb aus der Konfiguration."""

from __future__ import annotations

from trady.core.db import Connection
import time
from typing import Any, Callable

from trady.intelligence.agents.service import AgentWorker, build_agents
from trady.core.costs import CostModel
from trady.core.config import Config, ConfigError
from trady.intelligence.store import CandleStore
from trady.core.db import DEFAULT_ACCOUNT_ID, audit, kv_get, kv_set
from trady.trading.exchange.paper_venue import PaperVenue
from trady.trading.osm import OrderStateManager
from trady.trading.portfolio import PortfolioConfig, PortfolioManager
from trady.trading.risk.rules import RiskState
from trady.trading.report import LearningLoop
from trady.core import db, heartbeat
from trady.core.money import dec
from trady.core.notify import Notifier
from trady.trading.risk import config as risk_config
from trady.trading.risk.limits import load_limits, seed_limits
from trady.core.strategies.base import Strategy, get_strategy
from trady.core.retired import retired_reason
from trady.trading.engine import TradingEngine
from trady.trading.runner import LiveRunner, process_lock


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
    quote = cfg.require("paper.quote")
    markets = [f"{coin}/{quote}" for coin in cfg.require("general.coins")]
    out = {}
    for name, timeframe in cfg.require("paper.strategies").items():
        if retired_reason(name):
            raise ConfigError(f"[paper.strategies] nennt {name}, diese Familie ist stillgelegt: {retired_reason(name)}")
        cls = get_strategy(name)
        params = active_params(conn, name) if conn is not None else {}
        out[name] = (timeframe, (lambda c=cls, p=params: c(markets, **p)))
    return out


def build_paper(conn: Connection, cfg: Config, *, source: Any = None, prices: Any = None,
                notifier: Notifier | None = None, clock: Callable[[], float] = time.time,
                sleep: Callable[[float], None] = time.sleep, ping: Callable[[], None] | None = None,
                account_id: int = DEFAULT_ACCOUNT_ID, agents: Any = None,
                read_only: bool = False) -> tuple[TradingEngine, LiveRunner | None]:
    """Baut Engine und (falls eine Datenquelle uebergeben wird) die Dauerschleife.

    ``read_only=True`` (Status, Research): nichts wird angelegt oder veraendert, weder Grenzen noch
    Guthaben noch Strategien. Gibt es noch keine Grenzen, wirft ``load_limits`` einen ``RiskLimitError``.
    """
    if read_only and source is not None:
        raise ValueError("read_only und Dauerschleife schliessen sich aus")
    if not read_only:
        process_lock(conn, account_id, "paper")          # vor allem anderen: ein Handelsprozess je Konto
        seed_limits(conn, cfg, account_id)
        risk_config.seed(conn, cfg, account_id)
    limits = load_limits(conn, account_id)          # noch nie gestartet: RiskLimitError (Status, Research)
    # Ohne gueltige Risikokonfiguration (V1.1 B) startet der Handel nicht.
    rcfg = risk_config.current(conn, account_id)
    notifier = notifier or Notifier.from_env(conn)
    quote = cfg.require("paper.quote")
    costs = CostModel.from_config(cfg, quote)
    capital = dec(cfg.require("paper.capital_eur"))
    mode = "paper"
    ms = lambda: int(clock() * 1000)              # eine Uhr fuer Handelsprozess, Paper-Boerse und Warteschlange
    venue = PaperVenue(conn, costs, mode=mode, account_id=account_id, clock=ms)
    funded = f"paper_funded:{account_id}"       # Schluesseltext wie vor Migration 0003, damit Bestand gilt
    if not read_only and kv_get(conn, funded, account_id=account_id) is None:     # virtuelles Startkapital genau einmal einbuchen
        venue.deposit(quote, capital)
        kv_set(conn, funded, str(capital), account_id=account_id)
    elif not read_only and kv_get(conn, "paper_venue_carried", account_id=account_id) is None:
        # Bestand aus dem alten Order-Weg (Tabelle paper_balances) einmal auf die Paper-Boerse uebernehmen, damit ein
        # laufender Paper-Betrieb weder sein Kapital verliert noch es doppelt bekommt
        old = conn.execute("SELECT asset, amount FROM paper_balances WHERE account_id = ? AND amount <> 0 ORDER BY asset",
                           (account_id,)).fetchall()
        if old and venue.balances() == {}:
            for row in old:
                venue.deposit(row["asset"], dec(row["amount"]))
            audit(conn, "paper_balances_carried", {r["asset"]: str(r["amount"]) for r in old}, account_id=account_id)
    if not read_only:
        kv_set(conn, "paper_venue_carried", "1", account_id=account_id)
    alert = lambda text: notifier.send("stopp", text)
    osm = OrderStateManager(conn, venue, mode=mode, operator_id=int(cfg.require("live.operator_id")),
                            account_id=account_id, alert=alert, clock=ms,
                            max_orders_per_minute=int(cfg.require("orders.max_per_minute")))
    portfolio = PortfolioManager(conn, rcfg, PortfolioConfig.from_config(cfg), mode=mode, account_id=account_id,
                                 min_notional=lambda market: venue.market_info(market).min_notional,
                                 qty_decimals=lambda market: venue.market_info(market).qty_decimals)
    engine = TradingEngine(conn, osm, portfolio, RiskState(conn, rcfg, account_id), costs=costs, quote=quote,
                           exchange="paper", account_id=account_id, notify=notifier, clock=clock, sleep=sleep,
                           read_only=read_only,
                           max_data_age_candles=str(cfg.require("risk.max_data_age_candles")),
                           max_price_jump=str(cfg.require("risk.max_price_jump")))

    factories = strategy_factories(cfg, conn)
    by_pot: dict[str, list[str]] = {}
    for name, (_, factory) in factories.items():
        by_pot.setdefault(factory().area, []).append(name)
    for pot, names in by_pot.items():
        share = capital * limits.pots[pot].capital_share / len(names)
        for name in names:
            timeframe, factory = factories[name]
            engine.add_strategy(factory(), timeframe=timeframe, capital=share, pot=pot)
    if not read_only:       # was keinem Topf zugeteilt ist (z. B. Day Trading mit Anteil 0), bleibt als Reserve liegen
        allocated = dec(conn.execute("SELECT COALESCE(SUM(allocated), 0) FROM sleeves WHERE account_id = ? AND mode = ?",
                                     (account_id, engine.mode)).fetchone()[0])
        engine.set_reserve(quote, dec(kv_get(conn, funded, account_id=account_id)) - allocated)

    if source is None:
        return engine, None
    store = CandleStore(conn, full_access="trading")

    background = []
    if agents is not False and cfg.require("agents.enabled"):
        if agents is None:      # eigene Verbindung: die Agenten laufen in ihrem eigenen Faden (AgentWorker)
            agent_conn = db.connect()
            agents = build_agents(agent_conn, cfg, clock=clock, notify=Notifier.from_env(agent_conn).send)
        if agents.conn is conn:
            raise ConfigError("Die Agenten brauchen eine eigene Datenbankverbindung (eigener Faden).")
        agents.attach(engine)
        background.append(AgentWorker(agents).ensure)
    background.append(LearningLoop(engine, notifier, clock=clock).tick)
    runner = LiveRunner(engine, source, prices, store, notifier, clock=clock, sleep=sleep, ping=ping,
                        background=background, max_no_trade_hours=cfg.require("data.max_no_trade_hours"))
    return engine, runner


def health(conn: Connection, *, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    age = heartbeat.age_seconds(conn, clock=clock)
    return {"alive": age is not None and age <= heartbeat.MAX_AGE_S, "heartbeat_age_seconds": age}
