"""Neurechnung der Swing-Strategien aus Phase 2: Engine-Version 1 (Zielgewicht) gegen Version 2 (Groesse nach
Risiko, BAUPLAN-AENDERUNGEN 10.12.2026). Ergebnis in docs/PHASE2-ERGEBNISSE.md.

Aufruf (Datenbank mit den Tageskerzen VOR dem unberuehrten Datensatz, eigene Wegwerf-Datenbank empfohlen):

    git show 8888061:src/trady/research/engine.py > /tmp/engine_v1.py
    TRADY_ENV=dev TRADY_DATABASE_URL=... python scripts/phase2_engine2_vergleich.py /tmp/engine_v1.py

Nichts wird gespeichert (keine Experimente, keine Laeufe): die Neurechnung zaehlt nicht im Versuchszaehler.
Gelesen wird nur das Entwicklungssegment; der unberuehrte Datensatz bleibt unberuehrt.
"""

import importlib.util
import json
import sys
from datetime import datetime, timezone

from trady.core import db
from trady.core.config import load_config
from trady.core.costs import CostModel
from trady.core.strategies.base import get_strategy
from trady.intelligence.dataset import allowed_gap_bars, load_dataset
from trady.intelligence.holdout import HoldoutGuard
from trady.intelligence.store import CandleStore
from trady.research import runner
from trady.research.stats import trade_groups

MARKETS = ["BTC/EUR", "ETH/EUR", "XRP/EUR"]
START = {"bitvavo": "2021-12-09", "kraken": "2018-01-13"}       # wie in Phase 2
STRATEGIES = ("sma_trend", "breakout", "rsi_reversion")         # momentum_rotation und Day Trading: Retired


def main(old_engine: str) -> None:
    spec = importlib.util.spec_from_file_location("engine_v1", old_engine)
    v1 = importlib.util.module_from_spec(spec)
    sys.modules["engine_v1"] = v1
    spec.loader.exec_module(v1)
    new_run = runner.run_backtest
    cfg = load_config()
    conn = db.connect()
    store, guard = CandleStore(conn), HoldoutGuard(conn, cfg.require("data.holdout_months"))
    costs = CostModel.from_config(cfg, "EUR")
    gap = allowed_gap_bars("1d", cfg.require("data.max_no_trade_hours"))
    try:
        for exchange, day in START.items():
            start = int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
            data = load_dataset(store, exchange, MARKETS, "1d", guard, start=start, max_gap_bars=gap)
            for name in STRATEGIES:
                cls = get_strategy(name)
                row = {"exchange": exchange, "strategy": name}
                for label, fn in (("alt", v1.run_backtest), ("neu", new_run)):
                    runner.run_backtest = fn
                    ev = runner.evaluate_strategy(None, lambda: cls(MARKETS), data, costs, lookahead_cuts=0,
                                                  initial_capital=cfg.require("backtest.initial_capital_eur"))
                    m = ev.metrics
                    row[label] = {"years": m.years, "return": m.total_return,
                                  "double_spread": ev.spread_stress.total_return,
                                  "buy_and_hold": ev.benchmarks[runner.MIX].total_return, "max_drawdown": m.max_drawdown,
                                  "trades": m.n_trades, "groups": len(trade_groups(ev.result.trades)),
                                  "invested": m.invested_share, "sharpe": m.sharpe,
                                  "refused": len(getattr(ev.result, "refusals", [])),
                                  "jump_refused": sum("Kurssprung" in r[2] for r in getattr(ev.result, "refusals", []))}
                print(json.dumps(row), flush=True)
    finally:
        runner.run_backtest = new_run


if __name__ == "__main__":
    main(sys.argv[1])
