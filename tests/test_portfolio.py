"""Portfolio Manager nach Bauplan V1.1 final, Abschnitt C (Phase 3)."""

import json
from decimal import Decimal as D

import pytest

from trady.core.sizing import floor_qty
from trady.core.config import load_config
from trady.trading import portfolio as pm
from trady.trading.portfolio import PortfolioConfig, PortfolioManager, Want
from trady.trading.risk.config import RiskConfig
from trady.trading.risk.rules import Book, Exposure

TS = 1_796_601_600_000


def risk_cfg():
    return RiskConfig.from_config(load_config())


def pcfg(**kw):
    args = dict(ranking=("sma_trend", "breakout", "rsi_reversion"), max_per_coin=D("0.20"), max_per_strategy=D("0.20"),
                approved_amount_eur=D("100"), pot_share={"swing": D("1"), "daytrading": D("0")})
    args.update(kw)
    return PortfolioConfig(**args)


def manager(conn, mode="paper", statuses=None, **kw):
    return PortfolioManager(conn, risk_cfg(), pcfg(**kw), mode=mode, statuses=statuses or {},
                            min_notional=lambda market: D("5"), qty_decimals=lambda market: 8)


def book(exposures=(), **kw):
    args = dict(equity=D("1000"), peak=D("1000"), day_start=D("1000"), week_start=D("1000"), exposures=exposures)
    args.update(kw)
    return Book(**args)


def enter(strategy="sma_trend", market="BTC/EUR", area="swing", price="100", stop="90"):
    return Want(strategy, area, market, "enter", D(price), D(stop), D("0.005"), "Signal")


def leave(strategy="sma_trend", market="BTC/EUR"):
    return Want(strategy, "swing", market, "exit", D("100"), None, D("0"), "Signal")


def held(strategy, market, qty="0.4", price="100", stop="90", area="swing"):
    return Exposure(strategy, area, market, D(qty), D(price), D(stop), D("0.0025"))


def rows(conn):
    return conn.execute("SELECT strategy, market, action, approved, qty, reason, detail_json FROM portfolio_decisions"
                        " ORDER BY id").fetchall()


def test_config_comes_from_the_portfolio_section():
    c = PortfolioConfig.from_config(load_config())
    assert c.pot_share["daytrading"] == 0 and c.pot_share["swing"] == 1
    assert c.ranking[:3] == ("sma_trend", "breakout", "rsi_reversion")
    assert c.max_per_coin == D("0.20") and c.max_per_strategy == D("0.20") and c.approved_amount_eur == D("100")


def test_entry_goes_through_the_risk_manager_and_is_journaled(conn):
    out = manager(conn).decide([enter()], positions=[], pending=[], book=book(), ts=TS)
    assert len(out) == 1 and out[0].action == "entry" and out[0].qty == floor_qty(D("5") / D("10.5"), 8)
    r = rows(conn)[0]
    assert (r["strategy"], r["action"], r["approved"]) == ("sma_trend", "entry", True) and "Risiko" in r["reason"]
    assert out[0].decision_id is not None and out[0].stop == D("90")


def test_day_trading_pot_is_zero(conn):
    out = manager(conn).decide([enter(area="daytrading", market="BTC/USDC")], positions=[], pending=[],
                               book=book(usdc_eur=D("1")), ts=TS)
    assert out == [] and "Day-Trading-Topf" in rows(conn)[0]["reason"] and not rows(conn)[0]["approved"]


def test_fixed_ranking_decides_who_gets_the_room(conn):
    # Rest im offenen Gesamtrisiko reicht nur fuer einen Einstieg
    full = held("other", "XRP/EUR", qty="1", stop="90.5")          # Risiko 9,5 + 0,25 von 15
    wants = [enter("breakout", "ETH/EUR"), enter("sma_trend", "BTC/EUR")]
    out = manager(conn).decide(wants, positions=[full], pending=[], book=book((full,)), ts=TS)
    assert [o.strategy for o in out] == ["sma_trend"]                   # Rang 1 zuerst, Rang 2 bekommt den Rest nicht
    refused = [r for r in rows(conn) if not r["approved"]][0]
    assert refused["strategy"] == "breakout"
    assert manager(conn).decide([enter("unbekannt")], positions=[], pending=[], book=book(), ts=TS) == []
    assert "Rangfolge" in rows(conn)[-1]["reason"]


def test_cap_per_coin(conn):
    mine = held("breakout", "BTC/EUR", qty="1.95", stop="99.9")        # 195 von 200 in BTC
    out = manager(conn).decide([enter("sma_trend", "BTC/EUR")], positions=[mine], pending=[], book=book((mine,)), ts=TS)
    assert out[0].qty == D("0.05") and "Coin" in json.loads(rows(conn)[0]["detail_json"])["limited_by"]


def test_cap_per_strategy(conn):
    mine = held("sma_trend", "ETH/EUR", qty="1.9", stop="99.9")        # 190 von 200 fuer diese Strategie
    out = manager(conn).decide([enter("sma_trend", "BTC/EUR")], positions=[mine], pending=[], book=book((mine,)), ts=TS)
    assert out[0].qty == D("0.1") and "Strategie" in json.loads(rows(conn)[0]["detail_json"])["limited_by"]


def test_opposite_signals_on_one_coin_cancel_the_entry_exit_still_runs(conn):
    mine = held("breakout", "BTC/EUR")
    out = manager(conn).decide([enter("sma_trend", "BTC/EUR"), leave("breakout", "BTC/EUR")], positions=[mine], pending=[],
                               book=book((mine,)), ts=TS)
    assert [(o.strategy, o.action) for o in out] == [("breakout", "exit")] and out[0].qty == D("0.4")
    assert any("Gegensignal" in r["reason"] for r in rows(conn) if not r["approved"])


def test_exit_without_position_and_entry_while_holding_are_refused_with_reason(conn):
    mine = held("sma_trend", "BTC/EUR")
    out = manager(conn).decide([leave("breakout", "ETH/EUR"), enter("sma_trend", "BTC/EUR")], positions=[mine],
                               pending=[], book=book((mine,)), ts=TS)
    assert out == []
    reasons = [r["reason"] for r in rows(conn)]
    assert any("keine Position" in x for x in reasons) and any("bereits" in x for x in reasons)


def test_pending_entry_order_blocks_a_second_entry(conn):
    waiting = held("sma_trend", "BTC/EUR")
    out = manager(conn).decide([enter("sma_trend", "BTC/EUR")], positions=[], pending=[waiting], book=book((waiting,)), ts=TS)
    assert out == [] and "bereits" in rows(conn)[0]["reason"]


def test_daily_loss_closes_day_positions_only(conn):
    day = held("vwap", "BTC/USDC", area="daytrading")
    swing = held("sma_trend", "ETH/EUR")
    out = manager(conn).decide([], positions=[day, swing], pending=[], book=book((day, swing), equity=D("980")), ts=TS)
    assert [(o.strategy, o.market, o.action, o.qty) for o in out] == [("vwap", "BTC/USDC", "close_day", D("0.4"))]


def test_drawdown_stop_asks_for_flattening(conn):
    out = manager(conn).decide([enter()], positions=[], pending=[], book=book(peak=D("1200"), equity=D("1000"),
                                                                              day_start=D("1000"), week_start=D("1000")), ts=TS)
    assert [o.action for o in out] == ["flatten"]
    assert any(r["action"] == "flatten" and r["approved"] for r in rows(conn))
    assert any(r["action"] == "entry" and not r["approved"] for r in rows(conn))


def test_live_only_approved_and_champions_trade_approved_with_small_fixed_amount(conn):
    statuses = {"sma_trend": "approved", "breakout": "champion", "rsi_reversion": "challenger"}
    m = manager(conn, mode="live", statuses=statuses)
    out = m.decide([enter("rsi_reversion", "XRP/EUR")], positions=[], pending=[], book=book(), ts=TS)
    assert out == [] and "challenger" in rows(conn)[-1]["reason"]
    mine = held("sma_trend", "ETH/EUR", qty="0.9", stop="99.9")         # 90 von 100 EUR fest
    out = m.decide([enter("sma_trend", "BTC/EUR")], positions=[mine], pending=[], book=book((mine,)), ts=TS)
    assert out[0].qty == D("0.1")
    out = m.decide([enter("breakout", "XRP/EUR")], positions=[], pending=[], book=book(), ts=TS)
    assert out[0].qty == floor_qty(D("5") / D("10.5"), 8)                             # Champion: gleiches Risiko je Trade


def test_no_capital_shift_after_short_term_performance():
    import inspect
    src = inspect.getsource(pm)
    for word in ("pnl", "return", "sharpe", "win"):
        assert f"{word}_" not in src.lower() or word == "return"        # keine Leistungszahl in der Zuteilung
    assert "performance" not in src.lower()


def test_decisions_are_immutable(conn):
    manager(conn).decide([enter()], positions=[], pending=[], book=book(), ts=TS)
    with pytest.raises(Exception):
        conn.execute("UPDATE portfolio_decisions SET approved = false")
