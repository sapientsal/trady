"""Sicherheitsregel: Geldbetraege, Preise und Stueckzahlen sind Decimal, nie float."""

import ast
from decimal import Decimal as D
from pathlib import Path

import pytest

from tests.conftest import T0, make_candles
from trady.core import db
from trady.core.costs import CostModel
from trady.core.models import Candle, Fill, OrderType, Side, Signal
from trady.core.money import dec, floor_to, jsonable
from trady.core.strategies.buy_and_hold import BuyAndHold
from trady.intelligence.dataset import Dataset
from trady.intelligence.store import CandleStore
from trady.research.engine import run_backtest
from trady.trading.exchange.base import ExecFill, ExecOrder, MarketInfo
from trady.trading.exchange.paper import PaperExecutor

SRC = Path(__file__).resolve().parents[1] / "src" / "trady"
# In diesen Modulen wird Geld bewegt oder berechnet. Dort ist Gleitkomma ganz verboten.
MONEY_MODULES = ["core/money.py", "core/costs.py", "trading/engine.py", "trading/exchange/paper.py", "trading/exchange/base.py",
                 "trading/exchange/bitvavo.py", "trading/risk/manager.py", "trading/risk/limits.py", "trading/setup.py",
                 "research/engine.py", "intelligence/agents/llm.py"]
ALLOWED_FLOATS = {("core/money.py", "isinstance")}      # nur die Typpruefung in dec()


@pytest.mark.parametrize("module", MONEY_MODULES)
def test_money_modules_contain_no_float_arithmetic(module):
    tree = ast.parse((SRC / module).read_text())
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, float):
            bad.append((node.lineno, "Gleitkomma-Konstante", node.value))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "float":
            bad.append((node.lineno, "float()", ""))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
            bad.append((node.lineno, "Potenz (ergibt bei negativem Exponenten Gleitkomma)", ""))
    if module == "trading/exchange/bitvavo.py":
        bad = [b for b in bad if b[2] != 0.5]           # Wartezeit in Sekunden zwischen zwei Abfragen, kein Geld
    assert bad == []


def test_dec_refuses_everything_that_is_not_a_clean_number():
    assert dec("0.1") + dec("0.2") == D("0.3") and dec(0.1) == D("0.1") and dec(7) == D(7)
    assert 0.1 + 0.2 != 0.3                              # genau deshalb
    for bad in (float("nan"), float("inf"), "NaN", "Infinity"):
        with pytest.raises(ValueError):
            dec(bad)
    for bad in (None, True, [1], b"1"):
        with pytest.raises(TypeError):
            dec(bad)
    with pytest.raises(ArithmeticError):
        dec("abc")
    assert floor_to(D("0.123456789"), D("0.0001")) == D("0.1234") and floor_to(D("0.9999"), D("0.001")) == D("0.999")
    assert jsonable(D("1.10")) == "1.10"
    with pytest.raises(TypeError):
        jsonable(object())


def test_models_hold_decimal_even_when_fed_floats():
    c = Candle(T0, 100.1, 101, 99.5, "100.3", 7)
    assert all(isinstance(v, D) for v in (c.open, c.high, c.low, c.close, c.volume)) and c.open == D("100.1")
    assert all(isinstance(v, float) for v in c.bar()[1:])
    s = Signal("BTC/EUR", 0.3, order_type=OrderType.LIMIT, limit_price=99.99)
    assert s.target_weight == D("0.3") and s.limit_price == D("99.99")
    f = Fill(T0, "BTC/EUR", Side.BUY, 0.1, 100.1, 100, 0.025, OrderType.MARKET, T0)
    assert (f.qty, f.price, f.fee) == (D("0.1"), D("100.1"), D("0.025"))
    assert isinstance(ExecOrder("x", "BTC/EUR", Side.BUY, OrderType.MARKET, notional=10.5).notional, D)
    assert isinstance(ExecFill("x", 0.1, 100.0, 0.02, T0).fee, D)
    assert isinstance(MarketInfo("BTC/EUR", min_notional=5.0).min_notional, D)
    assert all(isinstance(v, D) for v in vars(CostModel(0.0015, 0.0025, 0.001, 0.001)).values())
    with pytest.raises(ValueError):
        Candle(T0, float("nan"), 1, 1, 1, 1)


def test_database_returns_decimal_and_keeps_every_digit(conn):
    ex = PaperExecutor(conn, CostModel.free())
    for _ in range(10):
        ex.deposit("EUR", "0.1")
    assert ex.balances() == {"EUR": D("1.0")}            # zehnmal 0,1 ist genau 1, mit float waere es 0.9999999999999999
    ex.deposit("BTC", "0.000000000000000001")
    assert ex.balances()["BTC"] == D("1e-18") and isinstance(ex.balances()["BTC"], D)
    CandleStore(conn).upsert("x", "BTC/EUR", "1d", [Candle(T0, "0.1", "0.3", "0.1", "0.2", "1.23456789")])
    (loaded,) = CandleStore(conn, full_access="ingest").load("x", "BTC/EUR", "1d")
    assert loaded == Candle(T0, D("0.1"), D("0.3"), D("0.1"), D("0.2"), D("1.23456789")) and isinstance(loaded.close, D)


def test_backtest_money_is_decimal_and_buy_and_hold_is_exact():
    """Kaufen und Halten ergibt exakt die Kursentwicklung minus Gebuehren, auf die letzte Stelle."""
    costs = CostModel(maker_fee="0.0015", taker_fee="0.0025", slippage=0, half_spread=0)
    candles = make_candles([100, 100, 137, 211.5], opens=[100, 100, 100, 137])
    res = run_backtest(BuyAndHold(["BTC/EUR"]), Dataset("t", "1d", {"BTC/EUR": candles}, "dev"), costs, initial_capital=1000)
    (fill,) = res.fills
    qty = D(1000) / (D(100) * D("1.0025"))
    assert fill.qty == qty and fill.fee == qty * 100 * D("0.0025")
    assert fill.qty * fill.price + fill.fee == 1000                       # kein Cent bleibt uebrig oder fehlt
    assert res.final_equity == qty * D("211.5")
    assert all(isinstance(v, D) for _, v in res.equity) and isinstance(res.fees, D) and isinstance(res.final_equity, D)
    free = run_backtest(BuyAndHold(["BTC/EUR"]), Dataset("t", "1d", {"BTC/EUR": candles}, "dev"), CostModel.free(), initial_capital=1000)
    assert free.final_equity == D(1000) * D("211.5") / 100                # ohne Kosten: exakt die Kursentwicklung
