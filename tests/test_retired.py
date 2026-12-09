"""Stillgelegte Familien (Entscheidung des Nutzers vom 09.12.2026): Day Trading pausiert, momentum_rotation Retired."""

from decimal import Decimal

import pytest

from trady.core.config import ConfigError, load_config
from trady.core.strategies.base import all_strategies
from trady.research import explore as ex
from trady.core import retired
from trady.research import registry
from trady.research.runner import evaluate_strategy
from trady.trading.risk.limits import load_limits, seed_limits
from trady.trading.setup import strategy_factories
from tests.test_explore import COSTS, CTX, MARKETS, data  # noqa: F401  (Fixture)

DAY_FAMILIES = {"vwap_reversion", "opening_range_breakout", "intraday_momentum", "volatility_squeeze"}


def test_the_decided_families_are_retired_and_exist():
    assert set(retired.RETIRED_FAMILIES) == DAY_FAMILIES | {"momentum_rotation"}
    known = all_strategies()
    for name, why in retired.RETIRED_FAMILIES.items():
        assert name in known
        assert "09.12.2026" in why and "%" in why                     # Entscheidung und Ergebnis stehen im Grund
    assert retired.retired_reason("momentum_rotation+volfilter") == retired.RETIRED_FAMILIES["momentum_rotation"]
    assert retired.retired_reason("sma_trend") is None


def test_default_config_has_no_retired_strategy_and_day_pot_zero(conn):
    cfg = load_config()
    assert not [n for n in cfg.require("paper.strategies") if retired.retired_reason(n)]
    assert not [n for n in cfg.require("research.blocks") if retired.retired_reason(n)]
    assert not [n for n in cfg.require("learning.grids") if retired.retired_reason(n)]
    seed_limits(conn, cfg)
    assert load_limits(conn).pots["daytrading"].capital_share == 0
    assert not [n for n, (_, f) in strategy_factories(cfg, conn).items() if f().area == "daytrading"]


def test_paper_refuses_a_retired_strategy(conn):
    cfg = load_config()
    cfg.raw["paper"]["strategies"] = {"sma_trend": "1d", "momentum_rotation": "1d"}
    with pytest.raises(ConfigError, match="stillgelegt"):
        strategy_factories(cfg, conn)


def test_research_refuses_retired_blocks():
    with pytest.raises(ex.ExploreError, match="stillgelegt"):
        ex.candidates({"vwap_reversion": {"entry_dev": [0.01]}})


def test_no_new_version_of_a_retired_family_and_existing_ones_are_retired(conn, data, monkeypatch):  # noqa: F811
    cls = all_strategies()["sma_trend"]
    run_id = evaluate_strategy(conn, lambda: cls(MARKETS, fast=5, slow=30), data, COSTS, ctx=CTX).run_id
    v = registry.register_version(conn, run_id)
    assert registry.apply_retired_families(conn) == []
    monkeypatch.setitem(retired.RETIRED_FAMILIES, "sma_trend", "Testgrund 09.12.2026, -1 %")
    with pytest.raises(registry.RegistryError, match="stillgelegt"):
        registry.register_version(conn, run_id)
    assert registry.apply_retired_families(conn) == [v.id]
    assert registry.status(conn, v.id) == "retired"
    row = conn.execute("SELECT reason, actor FROM strategy_status_log WHERE version_id = ? ORDER BY id DESC LIMIT 1",
                       (v.id,)).fetchone()
    assert tuple(row) == ("Testgrund 09.12.2026, -1 %", "system")
    assert registry.apply_retired_families(conn) == []                 # zweiter Lauf aendert nichts


def test_unallocated_capital_is_a_reserve_that_reconciles(capsys):
    from trady.apps import cli
    from trady.core import db
    from trady.trading.setup import build_paper

    assert cli.main(["--synthetic", "paper", "--ticks", "1"]) == 0
    assert "Kapital 1000.00 (Start 1000.00)" in capsys.readouterr().out
    conn = db.connect()
    engine, _ = build_paper(conn, load_config(), agents=False, read_only=True)
    allocated = sum(r[0] for r in conn.execute("SELECT allocated FROM sleeves").fetchall())
    assert allocated + engine.reserve("EUR") == 1000                    # Day-Trading-Anteil 0: 30 % bleiben Reserve
    assert abs(engine.reserve("EUR") - 300) < Decimal("0.000001")
    assert engine.reconcile() == [] and not engine.halted
    with pytest.raises(ValueError, match="mehr Kapital"):
        build_paper(conn, load_config(), agents=False)[0].set_reserve("EUR", -1)


def test_strategies_command_marks_retired(capsys):
    from trady.apps import cli

    assert cli.main(["strategies"]) == 0
    out = capsys.readouterr().out
    assert out.count("STILLGELEGT (Retired)") == 5
