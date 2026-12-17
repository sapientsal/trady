"""Gemeinsame Groessenfunktion fuer Backtest und Order-Weg (BAUPLAN-AENDERUNGEN, 10.12.2026, Engine-Version 2)."""

import inspect
import json
from decimal import Decimal as D

import pytest

from trady.core import sizing
from trady.core.costs import CostModel
from trady.core.models import Candle, Signal
from trady.core.sizing import Exposure, SizeLimits, floor_qty, size_entry
from trady.intelligence.dataset import Dataset
from trady.research import engine as research_engine
from trady.research.engine import ENGINE_VERSION, Sizing, run_backtest
from trady.research.runs import record_run, rerun
from trady.trading import portfolio
from trady.trading.exchange.base import MarketInfo
from trady.trading.risk import rules
from trady.trading.risk.config import RiskConfig
from trady.trading.risk.rules import PositionCaps

import tests.test_trading as T

M = "BTC/EUR"
DAY = 86_400_000


def limits(**kw):
    base = dict(risk_per_trade=D("0.01"), max_cost_share_of_risk=D("0.5"), max_open_risk=D("0.05"),
                risk_block=("BTC",), max_committed_pot=D("1"), pot_name="Swing", max_committed=D("1"),
                max_per_coin=None, strategy_cap=None)
    base.update(kw)
    return SizeLimits(**base)


def size(exposures=(), decimals=None, min_notional=0, **kw):
    return size_entry(strategy="s", area="swing", market=M, price=D("100"), stop=D("90"), cost_rate=D("0"),
                      capital=D("1000"), exposures=exposures, limits=limits(**kw), qty_decimals=decimals,
                      min_notional=min_notional)


def test_size_is_risk_divided_by_loss_per_unit():
    s = size()
    assert s.approved and s.qty == D("1") and s.risk == D("10") and s.limited_by == ""   # 10 EUR Risiko / 10 je Stueck


def test_quantity_is_rounded_down_to_the_exchange_decimals_never_up():
    s = size_entry(strategy="s", area="swing", market=M, price=D("100"), stop=D("97"), cost_rate=D("0"),
                   capital=D("1000"), exposures=(), limits=limits(), qty_decimals=2)
    assert s.qty == D("3.33")                                       # 10 / 3 = 3,333...
    assert floor_qty(D("0.129"), 2) == D("0.12") and floor_qty(D("0.12"), 2) == D("0.12")


@pytest.mark.parametrize("kw, exposures, qty, name", [
    (dict(max_per_coin=D("0.05")), (), D("0.5"), "Obergrenze je Coin"),                 # 50 EUR / 100
    (dict(strategy_cap=D("30")), (), D("0.3"), "Obergrenze je Strategie"),
    (dict(max_committed=D("0.08")), (), D("0.8"), "gebundenes Kapital insgesamt"),
    (dict(max_committed_pot=D("0.07")), (), D("0.7"), "gebundenes Kapital Swing"),
    (dict(max_open_risk=D("0.015")), (Exposure("x", "swing", "ETH/EUR", D("1"), D("100"), D("95")),),
     D("1"), ""),                                                                       # 10 Platz, braucht 10
    (dict(max_open_risk=D("0.012")), (Exposure("x", "swing", "ETH/EUR", D("1"), D("100"), D("95")),),
     D("0.7"), "offenes Gesamtrisiko"),                                                 # 12 - 5 = 7 Platz
])
def test_every_limit_shrinks_the_size(kw, exposures, qty, name):
    s = size(exposures=exposures, **kw)
    assert s.qty == qty and s.limited_by.startswith(name)


def test_coin_cap_counts_the_same_coin_in_every_market_and_strategy():
    other = Exposure("andere", "daytrading", "BTC/USDC", D("1"), D("150"), D("140"))
    assert size(exposures=(other,), max_per_coin=D("0.2")).qty == D("0.5")              # 200 - 150 = 50 EUR


def test_exhausted_limit_refuses_and_says_which():
    held = Exposure("s", "swing", M, D("2"), D("100"), D("90"))
    s = size(exposures=(held,), strategy_cap=D("200"))
    assert not s.approved and "Obergrenze je Strategie" in s.reason and "ausgeschoepft" in s.reason


def test_minimum_value_is_checked_after_rounding():
    assert not size(decimals=0, max_per_coin=D("0.09")).approved                          # 0,9 -> 0
    assert not size(min_notional=D("101")).approved
    assert size(min_notional=D("100")).approved


def test_cost_rule_and_invalid_stop_refuse():
    s = size_entry(strategy="s", area="swing", market=M, price=D("100"), stop=D("99"), cost_rate=D("0.01"),
                   capital=D("1000"), exposures=(), limits=limits(max_cost_share_of_risk=D("0.15")), qty_decimals=8)
    assert not s.approved and "Kostenregel" in s.reason
    assert not size_entry(strategy="s", area="swing", market=M, price=D("100"), stop=D("100"), cost_rate=D("0"),
                          capital=D("1000"), exposures=(), limits=limits(), qty_decimals=8).approved


def test_there_is_no_second_copy_of_the_formula():
    """Risk Manager, Portfolio Manager und Backtest rechnen keine Groesse selbst, sie rufen ``size_entry``."""
    for module in (rules, portfolio, research_engine):
        src = inspect.getsource(module)
        assert "/ per_unit" not in src and "risk_per_trade_swing *" not in src
    assert "size_entry(" in inspect.getsource(rules.assess_entry)
    assert "assess_entry(" in inspect.getsource(portfolio.PortfolioManager._entry)
    assert "size_entry(" in inspect.getsource(research_engine.run_backtest)
    assert inspect.getsource(sizing).count("def size_entry") == 1


# --- Backtest mit der Groessenfunktion --------------------------------------------------

class Scripted(T.Scripted):
    pass


def candles(prices):
    return [Candle(i * DAY, D(p), D(p) + 1, D(p) - 1, D(p), D(1)) for i, p in enumerate(prices)]


def test_backtest_sizes_by_risk_with_the_order_path_limits():
    risk = RiskConfig.from_config(T.load_config())
    s = Sizing(risk, PositionCaps(D("0.2"), D("0.2")), lambda m: MarketInfo(m, qty_decimals=3), max_price_jump=D("0.15"))
    data = Dataset("s", "1d", {M: candles([100] * 6)}, "dev")
    res = run_backtest(Scripted([M], {0: [Signal(M, 1.0)]}), data, CostModel.free(), protective_stop="0.10",
                       initial_capital=1000, sizing=s)
    expected = size_entry(strategy="scripted", area="swing", market=M, price=D("100"), stop=D("90"), cost_rate=D("0"),
                          capital=D("1000"), exposures=(), limits=rules.size_limits(risk, "swing", D("1000"),
                                                                                     s.caps), qty_decimals=3)
    assert res.sizing == "risk" and res.engine_version == ENGINE_VERSION == 3
    assert res.fills[0].qty == expected.qty == D("0.5")          # 0,5 % von 1000 / 10 je Stueck = 0,5
    assert res.sizing_spec["market_info"][M]["qty_decimals"] == 3


def test_weight_change_while_invested_does_not_trade_like_the_order_path():
    data = Dataset("s", "1d", {M: candles([100] * 6)}, "dev")
    script = {0: [Signal(M, 1.0)], 2: [Signal(M, 0.5)], 4: [Signal(M, 0)]}
    res = run_backtest(Scripted([M], script), data, CostModel.free(), protective_stop="0.10")
    assert [f.side.value for f in res.fills] == ["buy", "sell"] and len(res.trades) == 1


def test_without_stop_the_benchmark_keeps_target_weights():
    data = Dataset("s", "1d", {M: candles([100] * 4)}, "dev")
    res = run_backtest(Scripted([M], {0: [Signal(M, 1.0)]}), data, CostModel.free(), initial_capital=1000)
    assert res.sizing == "weight" and res.fills[0].qty == D("10")


def test_runs_store_the_engine_version_and_old_runs_are_not_rerun_with_new_code(conn):
    data = Dataset("synthetic", "1d", {M: candles([100] * 6)}, "dev")

    def store(version):
        res = run_backtest(T.SmaTrend([M], fast=1, slow=2), data, CostModel.free(), protective_stop="0.15")
        res.engine_version = version
        return record_run(conn, kind="backtest", strategy=T.SmaTrend([M], fast=1, slow=2), dataset=data,
                          costs=CostModel.free(), fx=None, result=res, metrics={},
                          spec={"engine": {"protective_stop": "0.15"}}, seeds={}, ctx=None)

    new = store(ENGINE_VERSION)
    spec = json.loads(conn.execute("SELECT spec_json FROM backtest_runs WHERE id = ?", (new,)).fetchone()[0])
    assert spec["engine_version"] == 3 and spec["sizing"]["mode"] == "risk"
    assert rerun(conn, new).matches
    # ein Lauf der Version 1 bleibt gespeichert, wird aber nicht mit dem neuen Code wiederholt
    old = store(1)
    with pytest.raises(ValueError, match="Engine-Version 1"):
        rerun(conn, old)
    assert conn.execute("SELECT COUNT(*) FROM backtest_runs WHERE id = ?", (old,)).fetchone()[0] == 1
