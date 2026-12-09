"""Der Research-Prozess: eigener Prozess neben dem Handel (Bauplan V1.1, A).

Er liest dieselbe Datenbank, sendet aber nie eine Order. Aufgaben:
taeglicher Abgleich Paper gegen Backtest, laufende Vorwaertstests pruefen,
monatliche Neu-Optimierung als Vorschlag.
"""

from __future__ import annotations

from trady.core.db import Connection
import time
from itertools import product
from typing import Callable

from trady.core.config import Config
from trady.core.costs import CostModel
from trady.core.db import audit, kv_get, kv_set
from trady.core.notify import Notifier
from trady.intelligence.dataset import DataQualityError, HoldoutError, HoldoutGuard, allowed_gap_bars, load_dataset
from trady.intelligence.store import CandleStore
from trady.research.runs import RunContext
from trady.research.compare import compare_paper_to_backtest
from trady.research.proposals import Stage2Jobs
from trady.trading.risk.limits import RiskLimitError
from trady.trading.setup import build_paper, strategy_factories

DAY_MS = 86_400_000


class ResearchJobs:
    def __init__(self, conn: Connection, cfg: Config, exchange: str, *, notifier: Notifier | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.conn, self.cfg, self.exchange, self._clock = conn, cfg, exchange, clock
        self.notifier = notifier or Notifier.from_env(conn)
        self.store = CandleStore(conn)
        quote = cfg.require("paper.quote")
        self.costs = CostModel.from_config(cfg, quote)
        markets = [f"{coin}/{quote}" for coin in cfg.require("general.coins")]
        guard = HoldoutGuard(conn, cfg.require("data.holdout_months"))

        def dataset_for(timeframe: str):
            try:
                return load_dataset(self.store, exchange, markets, timeframe, guard,    # nur Entwicklungsdaten
                                    max_gap_bars=allowed_gap_bars(timeframe, cfg.require("data.max_no_trade_hours")))
            except (DataQualityError, HoldoutError) as exc:
                audit(conn, "research_no_dataset", {"timeframe": timeframe, "error": str(exc)}, actor="research")
                return None

        grids = {name: [dict(zip(g, combo)) for combo in product(*g.values())] for name, g in cfg.require("learning.grids").items()}
        self.stage2 = Stage2Jobs(conn, self.store, exchange, markets, self.costs, dataset_for=dataset_for,
                                 timeframes=dict(cfg.require("paper.strategies")), grids=grids, clock=clock,
                                 every_days=int(cfg.require("learning.reoptimize_days")),
                                 min_trades={a: cfg.require(f"backtest.min_trades_{a}") for a in ("swing", "daytrading")},
                                 suspicion=cfg.require("suspicion"), ctx=RunContext.from_config(cfg))

    def compare(self) -> list:
        """Abgleich Paper gegen Backtest (Bauplan 6). Liest den Stand des Handelsprozesses, veraendert ihn nicht."""
        try:
            engine, _ = build_paper(self.conn, self.cfg, notifier=self.notifier, agents=False, read_only=True)
        except RiskLimitError:      # der Handelsprozess lief noch nie: es gibt nichts zu vergleichen
            return []
        factories = {name: factory for name, (_, factory) in strategy_factories(self.cfg, self.conn).items()}
        # Der Vergleich rechnet genau die Kerzen nach, auf denen Paper gehandelt hat. Die liegen im gesperrten Bereich.
        # Er dient dem Betrieb (stimmt Paper mit dem Backtest ueberein?), nicht der Entwicklung von Strategien.
        return compare_paper_to_backtest(engine, CandleStore(self.conn, full_access="trading"), self.exchange, factories, self.costs,
                                         tolerance=self.cfg.require("paper.deviation_tolerance"), notify=self.notifier.send,
                                         max_no_trade_hours=self.cfg.require("data.max_no_trade_hours"))

    def tick(self) -> None:
        now = int(self._clock() * 1000)
        day = str(now // DAY_MS)
        if kv_get(self.conn, "research:compare_day") != day:
            kv_set(self.conn, "research:compare_day", day)
            self.stage2._safe("abgleich paper gegen backtest", self.compare)
        self.stage2.tick()

    def run_forever(self, interval: float = 600.0, sleep: Callable[[float], None] = time.sleep) -> None:
        while True:
            self.tick()
            sleep(interval)
