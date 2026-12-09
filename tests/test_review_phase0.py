"""Tests zu den Funden des unabhaengigen Pruefberichts fuer Phase 0 (REVIEW.md, F1 bis F20).

Jeder Test stellt den gemeldeten Fehler nach und war vor der Korrektur rot.
"""

import json
import re
from decimal import Decimal as D
from pathlib import Path

import psycopg
import pytest

from tests.conftest import DAY, T0, T1, make_candles
from tests.test_trading import COSTS, M, MARKETS, Scripted, equity_curve, setup
from trady.core import db
from trady.core.config import Config, ConfigError, load_config
from trady.core.costs import market_fill_price
from trady.core.models import Candle, OrderType, Side, Signal
from trady.core.notify import Notifier
from trady.intelligence.dataset import DataQualityError, Dataset, HoldoutError, HoldoutGuard, load_dataset
from trady.intelligence.download import download_history
from trady.research.engine import BacktestResult, run_backtest
from trady.research.walkforward import _chain
from trady.trading.engine import TradingEngine
from trady.trading.exchange.base import ExecutionError
from trady.trading.exchange.paper import PaperExecutor
from trady.trading.replay import replay
from trady.trading.risk import config as rc
from trady.trading.risk.limits import RiskLimitError, load_limits, seed_limits, set_limit
from trady.trading.risk.manager import RiskManager
from trady.trading.setup import build_paper, strategy_factories

SRC = Path(__file__).resolve().parents[1] / "src" / "trady"


def reopen(conn, strategy, *, account_id=1, **kw):
    """Neustart: neue Engine auf derselben Datenbank, ohne neues Guthaben."""
    alerts = []
    engine = TradingEngine(conn, PaperExecutor(conn, COSTS, account_id=account_id), RiskManager(conn, account_id),
                           account_id=account_id, notify=lambda k, t: alerts.append((k, t)), **kw)
    engine.alerts = alerts
    engine.add_strategy(strategy, timeframe="1d", capital=1000.0)
    return engine


def limit(market, weight, price):
    return Signal(market, weight, order_type=OrderType.LIMIT, limit_price=price)


def bar(i, open_, high, low, close):
    return Candle(T0 + i * DAY, open_, high, low, close, 100)


# --- F1: Verkaeufe gehen nicht verloren -------------------------------------

def test_failed_sell_is_retried_until_it_fills():
    conn, engine = setup()
    real, fails = engine.executor.fill_market, {"left": 2}

    def flaky(order, ref_price, ts):
        if order.side is Side.SELL and fails["left"]:
            fails["left"] -= 1
            raise ExecutionError("Zeitueberschreitung")
        return real(order, ref_price, ts)

    engine.executor.fill_market = flaky
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]}), timeframe="1d", capital=1000.0)
    candles = make_candles([100] * 8)
    replay(engine, "1d", {M: candles[:5]}, clock=engine.clock)
    assert engine._positions() and not engine.connection_ok            # zwei Versuche gescheitert, Position noch offen
    sell = conn.execute("SELECT status, error FROM orders WHERE side = 'sell'").fetchall()
    assert len(sell) == 1 and sell[0]["status"] == "new" and "Zeitueberschreitung" in sell[0]["error"]
    replay(engine, "1d", {M: candles[5:]}, clock=engine.clock)
    assert engine._positions() == [] and engine.connection_ok
    assert conn.execute("SELECT status FROM orders WHERE side = 'sell'").fetchall() == [("filled",)]
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'order_retry'").fetchone()[0] == 2
    assert sum("wird wiederholt" in t for k, t in engine.alerts if k == "fehler") == 2
    assert engine.reconcile() == []


def test_kill_switch_sells_even_after_a_connection_error():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=1000.0)
    replay(engine, "1d", {M: make_candles([100, 100, 100])}, clock=engine.clock)
    assert engine._positions()
    engine.connection_ok = False                                       # die Verbindung galt zuletzt als gestoert
    engine.kill("Test", actor="admin", prices={M: D(100)})
    assert engine._positions() == [] and engine.connection_ok


# --- F2: Stop auf der Einstiegskerze ----------------------------------------

def test_backtest_survives_stop_on_entry_candle_and_matches_paper():
    candles = [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 80, 90), bar(2, 90, 91, 89, 90), bar(3, 90, 91, 89, 90)]
    script = {0: [Signal(M, 1.0)]}
    backtest = run_backtest(Scripted([M], script), Dataset("s", "1d", {M: candles}, "dev"), COSTS, protective_stop="0.08")
    assert backtest.stops == 1 and len(backtest.trades) == 1
    trade = backtest.trades[0]
    assert trade.entry_ts == trade.exit_ts == candles[1].ts and trade.pnl < 0
    conn, engine = setup(stop_pct={"swing": "0.08"})
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=1000.0)
    replay(engine, "1d", {M: candles}, clock=engine.clock)
    assert equity_curve(conn, "scripted")[-1][1] == backtest.final_equity      # Paper und Backtest: derselbe Betrag
    assert conn.execute("SELECT COUNT(*) FROM orders WHERE order_type = 'stop' AND status = 'filled'").fetchone()[0] == 1


# --- F3: Risikokonfiguration ------------------------------------------------

def test_risk_config_row_from_a_non_human_is_refused_even_with_valid_checksum(conn):
    rc.seed(conn, load_config())
    data = {**rc.current(conn).to_dict(), "daily_loss": "0.039"}
    conn.execute("INSERT INTO risk_config_versions (account_id, ts, actor, reason, config_json, checksum) VALUES (1, 1, 'agent', 'x', ?, ?)",
                 (json.dumps(data, sort_keys=True), rc.checksum(data)))
    conn.commit()
    with pytest.raises(rc.RiskConfigError, match="nicht von einem Menschen"):
        rc.current(conn)


def test_trading_setup_seeds_and_checks_the_risk_config_and_cli_shows_it(conn, capsys):
    from trady.apps import cli

    build_paper(conn, load_config())
    assert rc.current(conn).daily_loss == D("0.015")
    assert cli.main(["risk-config", "show"]) == 0
    out = capsys.readouterr().out
    assert "max_open_risk" in out and "ab Phase 3" in out             # ehrlich: noch nicht im Order-Weg durchgesetzt
    assert cli.main(["risk-config", "set", "daily_loss", "0.02", "--actor", "research-agent", "--reason", "x"]) == 2
    assert cli.main(["risk-config", "set", "daily_loss", "0.02", "--actor", "admin"]) == 2          # ohne Grund
    assert cli.main(["risk-config", "set", "daily_loss", "0.02", "--actor", "admin", "--reason", "Test"]) == 0
    assert rc.current(db.connect()).daily_loss == D("0.02")
    readme = (SRC.parents[1] / "README.md").read_text()
    assert "noch nicht durchgesetzt" in readme or "ab Phase 3" in readme


# --- F4: fremde Umgebung wird nicht migriert --------------------------------

def test_upgrade_does_not_touch_the_database_of_another_environment(pg_admin_url):
    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS fremd WITH (FORCE)")
        admin.execute("CREATE DATABASE fremd")
    url = pg_admin_url.rsplit("/", 1)[0] + "/fremd"
    db.upgrade(url, "live", revision="0002")                           # eine live-Datenbank auf altem Stand

    def state():
        with psycopg.connect(url) as raw:
            version = raw.execute("SELECT version_num FROM alembic_version").fetchone()[0]
            pk = raw.execute("SELECT COUNT(*) FROM information_schema.key_column_usage WHERE constraint_name = 'kv_pkey'").fetchone()[0]
            return version, pk

    assert state() == ("0002", 1)
    with pytest.raises(db.DatabaseError, match="gehoert zur Umgebung 'live'"):
        db.upgrade(url, "dev")
    assert state() == ("0002", 1)                                      # nichts wurde veraendert
    db.upgrade(url, "live")
    assert state() == (db.SCHEMA_HEAD, 2)
    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        admin.execute("DROP DATABASE fremd WITH (FORCE)")


# --- F5: Stornierung auch an der Boerse -------------------------------------

def test_open_limit_orders_are_cancelled_at_the_exchange_too():
    conn, engine = setup(limit_ttl_bars=5)
    cancelled = []
    engine.executor.cancel = lambda order: cancelled.append(order.client_order_id)
    engine.add_strategy(Scripted([M], {0: [limit(M, 1.0, 50)], 1: [limit(M, 0.5, 50)]}), timeframe="1d", capital=1000.0)
    replay(engine, "1d", {M: make_candles([100, 100, 100])}, clock=engine.clock)
    rows = conn.execute("SELECT client_order_id, status FROM orders ORDER BY id").fetchall()
    assert [r["status"] for r in rows] == ["cancelled", "new"]
    assert cancelled == [rows[0]["client_order_id"]]


def test_failed_cancel_at_the_exchange_halts_trading():
    conn, engine = setup(limit_ttl_bars=5)

    def broken(order):
        raise ExecutionError("Boerse antwortet nicht")

    engine.executor.cancel = broken
    engine.add_strategy(Scripted([M], {0: [limit(M, 1.0, 50)], 1: [limit(M, 0.5, 50)]}), timeframe="1d", capital=1000.0)
    replay(engine, "1d", {M: make_candles([100, 100, 100])}, clock=engine.clock)
    assert engine.halted and any(k == "fehler" and "Stornierung" in t for k, t in engine.alerts)
    assert conn.execute("SELECT status FROM orders ORDER BY id").fetchall() == [("new",)]      # keine zweite Order daneben


# --- F6: kein Hebel bei Limit-Kaeufen ---------------------------------------

def test_limit_buys_never_overdraw_the_sleeve():
    two = MARKETS[:2]
    script = {0: [limit(two[0], 1.0, 90)], 1: [limit(two[0], 1.0, 90), limit(two[1], 1.0, 90)]}
    candles = {m: [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 99, 100), bar(2, 100, 101, 85, 95), bar(3, 95, 96, 94, 95)]
               for m in two}
    conn, engine = setup(limit_ttl_bars=5)
    engine.add_strategy(Scripted(two, script), timeframe="1d", capital=1000.0)
    replay(engine, "1d", candles, clock=engine.clock)
    cash = engine._sleeve("scripted")["cash"]
    assert cash >= 0 and len(engine._positions()) == 1
    assert engine.reconcile() == []
    backtest = run_backtest(Scripted(two, script), Dataset("s", "1d", candles, "dev"), COSTS, limit_ttl_bars=5)
    assert equity_curve(conn, "scripted")[-1][1] == backtest.final_equity


# --- F7: Staubreste ---------------------------------------------------------

def test_rounding_dust_is_booked_and_never_halts_the_bot():
    rounds = 240                                                       # der Pruefer sah den Halt nach 224 Runden
    script = {i: [Signal(M, 1.0 if i % 2 == 0 else 0.0)] for i in range(2 * rounds)}
    conn, engine = setup()
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=1000.0)
    replay(engine, "1d", {M: make_candles([100 + (i % 7) for i in range(2 * rounds + 2)])}, clock=engine.clock)
    assert conn.execute("SELECT COUNT(*) FROM journal").fetchone()[0] >= rounds - 1
    dust = engine.dust("BTC")
    held = sum((p["qty"] for p in engine._positions()), D(0))
    assert dust > 0 and engine.executor.balances()["BTC"] == dust + held       # jeder Rest ist gebucht, auf die Stelle genau
    assert engine.reconcile() == [] and not engine.halted
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'dust_booked'").fetchone()[0] > 0
    conn.execute("UPDATE paper_balances SET amount = amount + 0.001 WHERE asset = 'BTC'")      # echte Abweichung
    assert engine.reconcile() and engine.halted


# --- F8: Konto-ID wirkt ueberall --------------------------------------------

def test_two_accounts_in_one_database_never_see_each_other(conn):
    cfg = load_config()
    conn.execute("INSERT INTO accounts (id, name, base_currency, created_ts) VALUES (2, 'zweites Konto', 'EUR', 0)")
    conn.commit()
    engines = {}
    for account in (1, 2):
        seed_limits(conn, cfg, account)
        for pot in ("swing", "daytrading"):
            set_limit(conn, pot, "max_position_pct", 1, actor="admin", account_id=account)
        executor = PaperExecutor(conn, COSTS, account_id=account)
        executor.deposit("EUR", 1000 * account)
        engine = TradingEngine(conn, executor, RiskManager(conn, account), account_id=account)
        engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=1000 * account)
        engines[account] = engine
    candles = make_candles([100, 100, 100, 100])
    replay(engines[1], "1d", {M: candles})

    def count(table, account):
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE account_id = ?", (account,)).fetchone()[0]

    for table in ("orders", "trades", "positions", "signals", "equity_snapshots"):
        assert count(table, 1) > 0 and count(table, 2) == 0, table
    assert conn.execute("SELECT COUNT(*) FROM signals WHERE account_id = 0").fetchone()[0] == 0
    assert engines[2]._positions() == [] and engines[2]._pending() == [] and engines[2]._last_processed("1d") == -1
    assert engines[2].executor.balances() == {"EUR": D(2000)} and engines[2].total_equity() == D(2000)

    # Halt, Notabschaltung und Grenzen von Konto 1 gelten nicht fuer Konto 2
    conn.execute("UPDATE paper_balances SET amount = amount * 0.5 WHERE asset = 'BTC' AND account_id = 1")
    assert engines[1].reconcile() and engines[1].halted and not engines[2].halted
    engines[1].risk.activate_kill_switch("Test")
    assert not engines[2].risk.killed
    set_limit(conn, "global", "total_loss_pct", "0.11", actor="admin", account_id=1)
    assert load_limits(conn, 2).total_loss_pct == D("0.30")

    replay(engines[2], "1d", {M: candles})                            # Konto 2 handelt trotzdem ganz normal
    assert len(engines[2]._positions()) == 1 and count("trades", 2) == 1
    assert engines[2]._positions()[0]["qty"] == 2 * conn.execute(
        "SELECT qty FROM trades WHERE account_id = 1").fetchone()[0]
    assert engines[2].reconcile() == []
    assert db.kv_get(conn, "x", account_id=1) is None
    db.kv_set(conn, "x", "eins", account_id=1)
    db.kv_set(conn, "x", "zwei", account_id=2)
    assert (db.kv_get(conn, "x", account_id=1), db.kv_get(conn, "x", account_id=2), db.kv_get(conn, "x")) == ("eins", "zwei", None)


# --- F9, F15, F20: Dauerschleife --------------------------------------------

def test_missing_candle_of_one_market_is_logged_and_reported_once():
    from tests.test_runner import HOUR, build

    conn, world, engine, runner = build()
    runner.start()
    gap = {world.now + HOUR, world.now + 2 * HOUR}
    original = world.fetch_candles
    world.fetch_candles = lambda market, tf, since, limit: [
        c for c in original(market, tf, since, limit) if not (market == "ETH/EUR" and c.ts in gap)]
    for _ in range(6):
        world.now += HOUR
        runner.tick()
    rows = conn.execute("SELECT payload_json FROM audit_log WHERE event = 'data_gap' ORDER BY id").fetchall()
    assert len(rows) == 2 and all(json.loads(r[0])["market"] == "ETH/EUR" for r in rows)
    assert sum("Datenluecke: keine Kerze fuer ETH/EUR" in t for t in world.sent) == 1
    assert sum("Datenluecke beendet" in t for t in world.sent) == 1


def test_database_loss_raises_an_alarm_without_the_database_and_stops():
    from tests.test_runner import build

    conn, world, engine, runner = build()

    def dead():
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    runner.tick = dead
    with pytest.raises(psycopg.OperationalError):
        runner.run_forever(interval=0)
    assert any("Datenbank nicht erreichbar" in t for t in world.sent)
    # ein Datenbankfehler beim Kerzenholen gilt nicht als "Datenquelle weg"
    del runner.tick
    runner.started = True
    world.fetch_candles = lambda *a: dead()
    world.now += 3_600_000
    with pytest.raises(psycopg.OperationalError):
        runner.tick()
    assert not any("Datenquelle nicht erreichbar" in t for t in world.sent)


def test_second_trading_process_for_the_same_account_is_refused(new_database):
    from tests.test_runner import build

    _, _, _, first = build()
    first.start()
    _, _, _, second = build()                                          # zweite Verbindung, dieselbe Datenbank
    with pytest.raises(RuntimeError, match="laeuft bereits ein Handelsprozess"):
        second.start()
    first.engine.conn.close()                                          # Prozess endet: die Sperre ist frei
    second.start()


# --- F10: Marktphase --------------------------------------------------------

def test_market_phase_uses_a_fixed_reference_and_never_mixes_markets():
    conn, engine = setup()
    engine.add_strategy(Scripted(["BTC/EUR", "ETH/EUR"], {}), timeframe="1d", capital=1000.0)
    seen = []

    class Recorder:
        def update(self, price):
            seen.append(price)
            return "bulle"

    engine._regime["1d"] = Recorder()
    btc, eth = make_candles([100, 101, 102]), make_candles([5, 6, 7])
    engine.on_close("1d", btc[0].ts, {"BTC/EUR": btc[0], "ETH/EUR": eth[0]})
    engine.on_close("1d", btc[1].ts, {"ETH/EUR": eth[1]})              # BTC-Kerze fehlt: keine neue Aussage
    engine.on_close("1d", btc[2].ts, {"BTC/EUR": btc[2], "ETH/EUR": eth[2]})
    assert seen == [100.0, 102.0] and engine.phase["1d"] == "bulle"
    # Rendite der letzten Kerze je Zeitrahmen: eine 1h-Kerze verfaelscht die Tagesrendite nicht
    engine._observe("1h", {"BTC/EUR": Candle(btc[2].ts, 500, 500, 500, 500, 1)})
    assert engine.last_return[("1d", "BTC/EUR")] == D(102) / D(100) - 1


# --- F11: Neustart ----------------------------------------------------------

def test_restart_keeps_an_open_limit_order_untouched():
    script = {0: [limit(M, 1.0, 90)]}
    candles = [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 99, 100), bar(2, 100, 101, 95, 96), bar(3, 96, 97, 85, 90),
               bar(4, 90, 91, 89, 90)]
    conn, engine = setup(limit_ttl_bars=10)
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=1000.0)
    replay(engine, "1d", {M: candles[:2]}, clock=engine.clock)
    order = conn.execute("SELECT id, status FROM orders").fetchall()
    assert len(order) == 1 and order[0]["status"] == "new"

    again = reopen(conn, Scripted([M], script), limit_ttl_bars=10)     # Neustart mitten im Trade
    again.warm_up("1d", {M: candles[:2]})
    replay(again, "1d", {M: candles[2:]})
    rows = conn.execute("SELECT id, status FROM orders").fetchall()
    assert [(r["id"], r["status"]) for r in rows] == [(order[0]["id"], "filled")]      # dieselbe Order, nie storniert
    assert conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1             # kein doppeltes Signal
    assert conn.execute("SELECT price, ts FROM trades").fetchall() == [(D(90), candles[3].ts)]
    backtest = run_backtest(Scripted([M], script), Dataset("s", "1d", {M: candles}, "dev"), COSTS, limit_ttl_bars=10)
    assert equity_curve(conn, "scripted")[-1][1] == backtest.final_equity


def test_crash_between_order_and_bookkeeping_neither_loses_nor_doubles_the_order():
    script = {0: [Signal(M, 1.0)]}
    candles = make_candles([100, 100, 100])
    conn, engine = setup()
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=1000.0)
    engine.on_close("1d", candles[0].ts, {M: candles[0]})
    # Absturz, bevor "Kerze verarbeitet" gespeichert wurde
    conn.execute("DELETE FROM kv WHERE key LIKE '%last_close%'")
    conn.commit()
    again = reopen(conn, Scripted([M], script))
    again.on_close("1d", candles[0].ts, {M: candles[0]})               # dieselbe Kerze noch einmal
    assert conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1
    assert conn.execute("SELECT status FROM orders").fetchall() == [("new",)]
    again.on_open("1d", candles[1].ts, {M: candles[1].open})           # ausgefuehrt zur naechsten Kerze, nicht spaeter
    assert conn.execute("SELECT ts FROM trades").fetchall() == [(candles[1].ts,)]


def test_the_same_candle_is_never_processed_twice():
    conn, engine = setup()
    strategy = Scripted([M], {0: [Signal(M, 1.0)]})
    engine.add_strategy(strategy, timeframe="1d", capital=1000.0)
    candle = make_candles([100])[0]
    for _ in range(3):
        engine.on_close("1d", candle.ts, {M: candle})
    assert strategy.i == 1                                             # die Strategie hat die Kerze genau einmal gesehen
    assert conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'duplicate_order_blocked'").fetchone()[0] == 0


# --- F14: keine stillen Standardwerte ---------------------------------------

def test_missing_config_value_stops_instead_of_guessing(conn):
    raw = json.loads(json.dumps(load_config().raw))
    del raw["paper"]["quote"]
    with pytest.raises(ConfigError, match="paper.quote"):
        strategy_factories(Config(raw))
    with pytest.raises(ConfigError, match="paper.quote"):
        build_paper(conn, Config(raw))
    offenders = [f"{p.relative_to(SRC)}:{n}" for p in SRC.rglob("*.py") for n, line in enumerate(p.read_text().splitlines(), 1)
                 if re.search(r"\bcfg\.get\([^()]*,", line)]
    assert offenders == []                                             # nirgends mehr ein Ersatzwert aus dem Code


# --- F16: Status und Research veraendern nichts -----------------------------

def _row_counts(conn):
    conn.commit()
    tables = [r[0] for r in conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' ORDER BY 1").fetchall()]
    return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}


def test_status_and_research_are_read_only(conn, capsys):
    from trady.apps import cli
    from trady.intelligence.agents.service import AgentService
    from trady.research.jobs import ResearchJobs

    cfg = load_config()
    before = _row_counts(conn)
    with pytest.raises(RiskLimitError):
        build_paper(conn, cfg, read_only=True)                         # noch nie gestartet: nichts wird angelegt
    assert cli.main(["--synthetic", "status"]) == 0 and "noch nie gestartet" in capsys.readouterr().out
    assert ResearchJobs(conn, cfg, "synthetic", notifier=Notifier(conn)).compare() == []
    assert _row_counts(conn) == before

    build_paper(conn, cfg)                                             # der Handelsprozess richtet ein
    before = _row_counts(conn)
    engine, _ = build_paper(conn, cfg, read_only=True)
    assert set(engine.slots) == set(cfg.require("paper.strategies"))
    ResearchJobs(conn, cfg, "synthetic", notifier=Notifier(conn)).compare()
    assert cli.main(["--synthetic", "status"]) == 0
    assert _row_counts(conn) == before
    candle = make_candles([100])[0]
    for call in (lambda: engine.on_close("1d", candle.ts, {M: candle}), lambda: engine.on_open("1d", candle.ts, {M: D(100)}),
                 lambda: engine.flatten({M: D(100)}, candle.ts)):
        with pytest.raises(RuntimeError, match="nur zum Ansehen"):
            call()
    service = AgentService(conn)
    service.attach(engine)
    assert not any(isinstance(v, TradingEngine) for v in vars(service).values())      # Agenten halten keine Engine


# --- F17: Holdout -----------------------------------------------------------

def test_holdout_is_only_consumed_by_a_real_evaluation_and_not_twice_via_wrapper_names(store, synthetic, conn):
    download_history(synthetic, store, "BTC/EUR", "1d", T0, T1)
    guard = HoldoutGuard(conn, 6)
    load_dataset(store, "synthetic", ["BTC/EUR"], "1d", guard)
    h_start, _ = guard.boundary()
    broken = conn.execute("SELECT ts FROM candles WHERE ts > ? ORDER BY ts LIMIT 1", (h_start + 10 * DAY,)).fetchone()[0]
    saved = conn.execute("SELECT * FROM candles WHERE ts >= ? AND ts < ?", (broken, broken + 10 * DAY)).fetchall()
    conn.execute("DELETE FROM candles WHERE ts >= ? AND ts < ?", (broken, broken + 10 * DAY))     # grosse Luecke im Holdout
    conn.commit()
    kw = dict(segment="holdout", variant_key="v1")
    with pytest.raises(DataQualityError):
        load_dataset(store, "synthetic", ["BTC/EUR"], "1d", guard, strategy="sma_trend", **kw)
    assert not guard.used_by("sma_trend")                              # der einmalige Versuch ist nicht verbraucht
    cols = list(saved[0].keys())
    conn.executemany(f"INSERT INTO candles ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", saved)
    conn.commit()
    load_dataset(store, "synthetic", ["BTC/EUR"], "1d", guard, strategy="sma_trend", **kw)
    assert guard.used_by("sma_trend") and guard.used_by("sma_trend+volfilter")
    for name in ("sma_trend", "sma_trend+volfilter", "sma_trend+regime+volfilter"):
        with pytest.raises(HoldoutError, match="bereits verbraucht"):
            load_dataset(store, "synthetic", ["BTC/EUR"], "1d", guard, strategy=name, **kw)
    assert conn.execute("SELECT COUNT(*) FROM holdout_usage").fetchone()[0] == 1


# --- F18: Walk-Forward ------------------------------------------------------

def test_liquidation_at_the_end_of_a_section_costs_fees_and_counts_as_a_trade():
    candles = make_candles([100, 100, 110])
    data = Dataset("s", "1d", {M: candles}, "dev")
    script = {0: [Signal(M, 1.0)]}
    plain = run_backtest(Scripted([M], script), data, COSTS)
    res = run_backtest(Scripted([M], script), data, COSTS, liquidate_at_end=True)
    buy = market_fill_price(D(100), True, COSTS)
    qty = D(1000) / (buy * (1 + COSTS.taker_fee))
    sell = market_fill_price(D(110), False, COSTS)
    assert res.final_equity == qty * sell * (1 - COSTS.taker_fee)      # von Hand: Verkauf mit Spread, Slippage, Gebuehr
    assert res.final_equity < plain.final_equity == qty * 110
    assert res.open_positions == {} or all(v == 0 for v in res.open_positions.values())
    assert [(t.exit_reason, t.pnl == res.final_equity - 1000) for t in res.trades] == [("Abschnittsende", True)]
    assert plain.trades == [] and plain.open_positions


def test_chained_sections_keep_stops_rejections_and_cancellations():
    def part(n):
        r = BacktestResult(strategy="s", params={}, variant_key="v", markets=[M], timeframe="1d", initial_capital=D(1000),
                           start=T0, end=T0 + DAY)
        r.stops, r.rejected, r.cancelled = n, 2 * n, 3 * n
        return r

    chained = _chain([part(1), part(2)], part(0), 1000)
    assert (chained.stops, chained.rejected, chained.cancelled) == (3, 6, 9)


# --- F19: unveraenderliche Tabellen -----------------------------------------

IMMUTABLE = ["audit_log", "trades", "journal", "holdout_usage", "transactions", "transaction_lots", "risk_config_versions",
             "guard_events"]


def test_exactly_the_expected_tables_are_immutable(conn):
    rows = conn.execute(
        "SELECT c.relname, t.tgtype FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_proc p ON p.oid = t.tgfoid"
        " WHERE p.proname = 'trady_immutable' AND NOT t.tgisinternal").fetchall()
    by_table = {}
    for name, tgtype in rows:
        by_table.setdefault(name, set()).add(tgtype)
    assert sorted(by_table) == sorted(IMMUTABLE)
    assert all(len(kinds) == 2 for kinds in by_table.values())         # Zeilen-Trigger und TRUNCATE-Trigger


@pytest.mark.parametrize("table", IMMUTABLE)
def test_immutable_tables_reject_update_delete_and_truncate_with_real_rows(conn, table):
    rc.seed(conn, load_config())
    db.audit(conn, "x")
    conn.execute("INSERT INTO holdout_usage (ts, strategy, variant_key, holdout_from, holdout_to) VALUES (1, 's', 'v', 1, 2)")
    conn.execute("INSERT INTO trades (account_id, ts, strategy, market, side, qty, price, expected_price, fee, fee_currency, mode)"
                 " VALUES (1, 1, 's', 'BTC/EUR', 'buy', 1, 1, 1, 0, 'EUR', 'paper')")
    conn.execute("INSERT INTO journal (account_id, ts, strategy, market, mode, entry_ts, entry_price, qty) VALUES (1, 1, 's', 'BTC/EUR', 'paper', 1, 1, 1)")
    conn.execute("INSERT INTO guard_events (account_id, ts, guard, state) VALUES (1, 1, 'stablecoin', 'ok')")
    tx = ("INSERT INTO transactions (account_id, mode, ts, kind, market, asset, qty, price, quote_asset, exchange, eur_value,"
          " eur_rate, eur_rate_source, source, recorded_ts) VALUES (1, 'paper', ?, ?, 'BTC/EUR', 'BTC', 1, 100, 'EUR', 'paper',"
          " 100, 1, 'EUR', 'paper_fill', 1) RETURNING id")
    buy_id = conn.execute(tx, (1, "buy")).fetchone()[0]
    sell_id = conn.execute(tx, (2, "sell")).fetchone()[0]
    conn.execute("INSERT INTO transaction_lots (account_id, mode, asset, buy_tx_id, sell_tx_id, qty, cost_eur, proceeds_eur,"
                 " acquired_ts, disposed_ts, holding_days) VALUES (1, 'paper', 'BTC', ?, ?, 1, 100, 100, 1, 2, 0)", (buy_id, sell_id))
    conn.commit()
    count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    assert count >= 1
    for sql in (f"UPDATE {table} SET id = id + 1000", f"DELETE FROM {table}", f"TRUNCATE {table} CASCADE"):
        with pytest.raises(db.Error, match="unveraenderbar"):
            conn.execute(sql)
    assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == count
