"""Tests zu den Funden des unabhaengigen Pruefberichts fuer Phase 0 (REVIEW.md, F1 bis F20).

Jeder Test stellt einen gemeldeten Fehler nach. Die Nachpruefung hat die Korrekturen per Mutation
zurueckgenommen und geprueft, dass die Tests dann rot werden (REVIEW-NACHPRUEFUNG.md).

Phase 3: Der alte Order-Weg (PaperExecutor, RiskManager, Tabelle orders) ist ersetzt durch Strategie -> Portfolio
Manager -> Risk Manager -> Order State Manager -> Paper-Boerse. Die Tests zum Handelsprozess pruefen denselben Fund
jetzt auf dem neuen Weg. Wo ein Fund nur den alten Weg betraf, steht beim Test, was ihn ersetzt (DECISIONS.md, 236).
"""

import json
import re
from decimal import Decimal as D
from pathlib import Path

import psycopg
import pytest

from tests.conftest import DAY, T0, T1, make_candles
from tests.test_trading import COSTS, M, MARKETS, Scripted, build, count, run, setup
import tests.test_trading as T
from trady.core import db
from trady.core.config import Config, ConfigError, load_config
from trady.core.costs import market_fill_price
from trady.core.models import Candle, OrderType, Signal
from trady.core.notify import Notifier
from trady.intelligence.dataset import DataQualityError, Dataset, HoldoutError, HoldoutGuard, load_dataset
from trady.intelligence.download import download_history
from trady.research.engine import BacktestResult, run_backtest
from trady.research.walkforward import _chain
from trady.trading.engine import TradingEngine
from trady.trading.exchange.base import MarketInfo
from trady.trading.osm import StopFlags
from trady.trading.replay import replay
from trady.trading.risk import config as rc
from trady.trading.risk.limits import RiskLimitError
from trady.trading.setup import build_paper, strategy_factories

SRC = Path(__file__).resolve().parents[1] / "src" / "trady"
CAP = D(1000)


def reopen(conn, strategy, *, account_id=1, **kw):
    """Neustart: neue Engine auf derselben Datenbank, ohne neues Guthaben."""
    engine = build(conn, account_id=account_id, **kw)
    engine.add_strategy(strategy, timeframe="1d", capital=CAP)
    return engine


def limit(market, weight, price):
    return Signal(market, weight, order_type=OrderType.LIMIT, limit_price=price)


def bar(i, open_, high, low, close):
    return Candle(T0 + i * DAY, open_, high, low, close, 100)


def states(conn, purpose=None):
    where = "WHERE purpose = ?" if purpose else ""
    return [(r["purpose"], r["state"]) for r in
            conn.execute(f"SELECT purpose, state FROM osm_orders {where} ORDER BY id", (purpose,) if purpose else ())]


# --- F1: Verkaeufe gehen nicht verloren -------------------------------------

def test_failed_sell_is_retried_until_it_fills():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]}), timeframe="1d", capital=CAP)
    candles = make_candles([100] * 8)
    run(engine, {M: candles[:3]})
    for i in (3, 4):                                                   # zwei Verkaufsversuche scheitern
        engine.venue.fail_next("place", "reject")
        run(engine, {M: candles[i:i + 1]})
    assert engine._positions()
    assert len([o for o in engine.venue.open_orders(M) if o.order_type == "stopLoss"]) == 1    # dazwischen geschuetzt
    run(engine, {M: candles[5:]})
    assert engine._positions() == []
    assert [s for _, s in states(conn, "exit")] == ["rejected", "rejected", "filled"]
    # zwei gescheiterte Versuche: einmal protokolliert, einmal gemeldet
    assert count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'order_retry'") == 1
    assert sum("Verkauf gescheitert, wird wiederholt" in t for k, t in engine.alerts if k == "fehler") == 1
    assert engine.reconcile() == []


def test_kill_switch_sells_even_after_a_connection_error():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=CAP)
    run(engine, {M: make_candles([100, 100, 100])})
    assert engine._positions()
    engine.connection_ok = False                                       # die Verbindung galt zuletzt als gestoert
    engine.kill("Test", actor="admin")
    assert engine._positions() == [] and engine.osm.flags.level() == "flatten"
    assert engine.venue.balances().get("BTC", D(0)) == 0


# --- F2: Stop auf der Einstiegskerze ----------------------------------------

def test_backtest_survives_stop_on_entry_candle_and_matches_paper():
    candles = [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 80, 90), bar(2, 90, 91, 89, 90), bar(3, 90, 91, 89, 90)]
    script = {0: [Signal(M, 1.0)]}
    conn, engine = setup()
    engine.add_strategy(Scripted([M], script, stop=0.08), timeframe="1d", capital=CAP)
    run(engine, {M: candles})
    backtest = run_backtest(Scripted([M], script), Dataset("s", "1d", {M: candles}, "dev"), COSTS, protective_stop="0.08",
                            sizing=T.sizing_of(engine))
    assert backtest.stops == 1 and len(backtest.trades) == 1
    trade = backtest.trades[0]
    assert trade.entry_ts == trade.exit_ts == candles[1].ts and trade.pnl < 0
    paper = conn.execute("SELECT * FROM journal").fetchall()
    assert T.assert_same_trades(paper, backtest) == 0                   # derselbe Stop-Preis, dieselbe Menge
    assert states(conn, "stop") == [("stop", "filled")]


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
    assert "max_open_risk" in out and "im Order-Weg durch" in out      # seit Phase 3 durchgesetzt
    assert cli.main(["risk-config", "set", "daily_loss", "0.02", "--actor", "research-agent", "--reason", "x"]) == 2
    assert cli.main(["risk-config", "set", "daily_loss", "0.02", "--actor", "admin"]) == 2          # ohne Grund
    assert cli.main(["risk-config", "set", "daily_loss", "0.02", "--actor", "admin", "--reason", "Test"]) == 0
    assert rc.current(db.connect()).daily_loss == D("0.02")
    readme = (SRC.parents[1] / "README.md").read_text()
    assert "Risk Manager sie im Order-Weg durch" in readme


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
    conn, engine = setup(limit_ttl_bars=2)
    engine.add_strategy(Scripted([M], {0: [limit(M, 1.0, 50)]}), timeframe="1d", capital=CAP)
    run(engine, {M: make_candles([100, 100, 100, 100])})
    assert states(conn) == [("entry", "cancelled")]                    # nach zwei Kerzen abgelaufen
    assert engine.venue.open_orders(M) == []                           # auch an der Boerse weg


def test_failed_cancel_at_the_exchange_halts_trading():
    """Neuer Weg: eine nicht stornierte Limit-Order bleibt im Bot bekannt, blockiert jeden zweiten Einstieg im Markt
    und sperrt neue Einstiege, bis die Boerse wieder antwortet."""
    conn, engine = setup(limit_ttl_bars=1)
    engine.add_strategy(Scripted([M], {0: [limit(M, 1.0, 50)], 2: [Signal(M, 0.5)]}), timeframe="1d", capital=CAP)
    candles = make_candles([100] * 4)
    run(engine, {M: candles[:1]})
    engine.venue.fail_next("cancel", "unavailable", times=3)
    engine.venue.fail_next("get_order", "unavailable", times=3)
    run(engine, {M: candles[1:3]})
    assert any(k == "fehler" and "nicht storniert" in t for k, t in engine.alerts) and not engine.connection_ok
    assert count(conn, "SELECT COUNT(*) FROM osm_orders WHERE purpose = 'entry'") == 1     # keine zweite Order daneben
    assert len(engine.venue.open_orders(M)) == 1


# --- F6: kein Hebel bei Limit-Kaeufen ---------------------------------------

def test_limit_buys_never_overdraw_the_sleeve():
    """Neuer Weg: die Groesse kommt vom Risk Manager, gebundenes Kapital ist begrenzt (max_committed), wartende
    Limit-Kaeufe zaehlen mit. Mehrere Limit-Kaeufe zugleich ueberziehen weder Konto noch Grenze."""
    two = MARKETS[:2]
    script = {0: [limit(two[0], 1.0, 90), limit(two[1], 1.0, 90)]}
    candles = {m: [bar(0, 100, 101, 99, 100), bar(1, 100, 101, 85, 95), bar(2, 95, 96, 94, 95)] for m in two}
    conn, engine = setup(limit_ttl_bars=5, max_open_risk="0.2", risk_per_trade_swing="0.05", max_committed="0.6",
                         max_committed_swing="0.6")
    engine.add_strategy(Scripted(two, script, stop=0.1), timeframe="1d", capital=CAP)
    run(engine, candles)
    positions = engine._positions()
    committed = sum((p["qty"] * 90 for p in positions), D(0))         # zum Limitpreis gekauft
    assert len(positions) == 2 and committed <= D("0.6") * CAP
    assert engine.venue.balances()["EUR"] > 0 and engine.reconcile() == []


# --- F7: Staubreste ---------------------------------------------------------

def test_rounding_dust_is_booked_and_never_halts_the_bot():
    rounds = 60
    script = {i: [Signal(M, 1.0 if i % 2 == 0 else 0.0)] for i in range(2 * rounds)}
    info = {M: MarketInfo(M, min_qty="0.0001", qty_decimals=4)}
    conn, engine = setup(info=info)
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=CAP)
    run(engine, {M: make_candles([100 + (i % 7) for i in range(2 * rounds + 2)])})
    assert count(conn, "SELECT COUNT(*) FROM journal") >= rounds - 1
    assert engine.reconcile() == [] and not engine.halted               # jeder Rest ist gebucht
    held = sum((p["qty"] for p in engine._positions()), D(0))
    assert engine.venue.balances().get("BTC", D(0)) == held
    engine.venue.deposit("BTC", "0.001")                                # echte Abweichung
    assert engine.reconcile() and engine.halted


# --- F8: Konto-ID wirkt ueberall --------------------------------------------

def test_two_accounts_in_one_database_never_see_each_other(conn):
    conn.execute("INSERT INTO accounts (id, name, base_currency, created_ts) VALUES (2, 'zweites Konto', 'EUR', 0)")
    conn.commit()
    engines = {}
    for account in (1, 2):
        engine = build(conn, account_id=account, capital=str(1000 * account))
        engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1d", capital=D(1000 * account))
        engines[account] = engine
    candles = make_candles([100, 100, 100, 100])
    run(engines[1], {M: candles})

    def rows(table, account):
        return count(conn, f"SELECT COUNT(*) FROM {table} WHERE account_id = ?", account)

    for table in ("osm_orders", "trades", "positions", "signals", "equity_snapshots", "portfolio_decisions"):
        assert rows(table, 1) > 0 and rows(table, 2) == 0, table
    assert engines[2]._positions() == [] and engines[2]._last_processed("1d") == -1
    assert engines[2].venue.balances() == {"EUR": D(2000)} and engines[2].total_equity() == D(2000)

    # Halt, Notabschaltung und Grenzen von Konto 1 gelten nicht fuer Konto 2
    engines[1].venue.deposit("BTC", "0.5")
    assert engines[1].reconcile() and engines[1].halted and not engines[2].halted
    engines[1].kill("Test", actor="admin")
    assert StopFlags(conn, 2).level() == "none"
    rc.change(conn, "daily_loss", "0.011", actor="admin", reason="Test", account_id=1)
    assert rc.current(conn, 2).daily_loss == D("0.015")

    run(engines[2], {M: candles})                                      # Konto 2 handelt trotzdem ganz normal
    assert len(engines[2]._positions()) == 1 and rows("trades", 2) >= 1
    assert engines[2].reconcile() == []
    assert db.kv_get(conn, "x", account_id=1) is None
    db.kv_set(conn, "x", "eins", account_id=1)
    db.kv_set(conn, "x", "zwei", account_id=2)
    assert (db.kv_get(conn, "x", account_id=1), db.kv_get(conn, "x", account_id=2), db.kv_get(conn, "x")) == ("eins", "zwei", None)


# --- F9, F15, F20: Dauerschleife --------------------------------------------

def test_missing_candle_of_one_market_is_logged_and_reported_once():
    """Seit Phase 1 gilt die Bitvavo-Regel: eine kurze Pause ist "kein Handel" (tests/test_no_trade.py).
    Eine Datenluecke ist erst, was laenger dauert als erlaubt. Die wird protokolliert und einmal gemeldet."""
    from tests.test_runner import HOUR, build

    conn, world, engine, runner = build()
    runner.max_no_trade_hours = 3
    runner.start()
    gap = {world.now + i * HOUR for i in range(1, 6)}                  # 5 Stunden ohne ETH-Kerze, erlaubt sind 3
    original = world.fetch_candles
    world.fetch_candles = lambda market, tf, since, limit: [
        c for c in original(market, tf, since, limit) if not (market == "ETH/EUR" and c.ts in gap)]
    for _ in range(9):
        world.now += HOUR
        runner.tick()
    rows = conn.execute("SELECT payload_json FROM audit_log WHERE event = 'data_gap' ORDER BY id").fetchall()
    assert len(rows) == 2 and all(json.loads(r[0])["market"] == "ETH/EUR" for r in rows)       # Stunde 4 und 5
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'no_trade_candle'").fetchone()[0] == 3
    assert sum("Datenluecke: keine Kerze fuer ETH/EUR" in t for t in world.sent) == 1
    assert sum("Datenluecke beendet" in t for t in world.sent) == 1


def test_database_loss_raises_an_alarm_without_the_database_and_stops(new_database):
    from tests.test_runner import build

    conn, world, engine, runner = build()

    def dead():
        conn.close()                                                   # die Verbindung ist wirklich weg
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    runner.tick = dead
    with pytest.raises(psycopg.OperationalError):
        runner.run_forever(interval=0)
    assert any("Datenbank nicht erreichbar" in t for t in world.sent)
    # ein Datenbankausfall beim Kerzenholen gilt nicht als "Datenquelle weg"
    new_database()
    conn2, world2, engine2, runner2 = build()
    runner2.start()

    def dead2(*args):
        conn2.close()
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    world2.fetch_candles = dead2
    world2.now += 3_600_000
    with pytest.raises(psycopg.OperationalError):
        runner2.tick()
    assert not any("Datenquelle nicht erreichbar" in t for t in world2.sent)


def test_second_trading_process_for_the_same_account_is_refused(new_database):
    from tests.test_runner import build

    _, _, _, first = build()
    first.start()
    _, _, _, second = build()                                          # zweite Verbindung, dieselbe Datenbank
    with pytest.raises(RuntimeError, match="laeuft bereits ein Handelsprozess"):
        second.start()
    first.engine.conn.close()                                          # Prozess endet: die Sperre ist frei
    # Postgres gibt die Sperre frei, sobald der Serverprozess der Verbindung beendet ist; unter Last dauert das kurz
    import time
    deadline = time.monotonic() + 10
    while True:
        try:
            second.start()
            break
        except RuntimeError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


# --- F10: Marktphase --------------------------------------------------------

def test_market_phase_uses_a_fixed_reference_and_never_mixes_markets():
    conn, engine = setup()
    engine.add_strategy(Scripted(["BTC/EUR", "ETH/EUR"], {}), timeframe="1d", capital=CAP)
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
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=CAP)
    run(engine, {M: candles[:2]})
    order = conn.execute("SELECT id, client_order_id, state FROM osm_orders").fetchall()
    assert len(order) == 1 and order[0]["state"] == "acknowledged"

    again = reopen(conn, Scripted([M], script), limit_ttl_bars=10)     # Neustart mitten im Trade
    again.warm_up("1d", {M: candles[:2]})
    again.osm.start(quotes={"EUR"})
    replay(again, "1d", {M: candles[2:]}, clock=again.clock)
    rows = conn.execute("SELECT id, purpose, state FROM osm_orders ORDER BY id").fetchall()
    assert (rows[0]["id"], rows[0]["state"]) == (order[0]["id"], "filled")         # dieselbe Order, nie storniert
    assert [r["purpose"] for r in rows] == ["entry", "stop"]
    assert count(conn, "SELECT COUNT(*) FROM signals") == 1                          # kein doppeltes Signal
    assert conn.execute("SELECT price, ts FROM trades").fetchall() == [(D(90), candles[3].ts)]
    assert again.reconcile() == []


def test_crash_between_order_and_bookkeeping_neither_loses_nor_doubles_the_order():
    script = {0: [Signal(M, 1.0)]}
    candles = make_candles([100, 100, 100])
    conn, engine = setup()
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=CAP)
    engine.on_close("1d", candles[0].ts, {M: candles[0]})
    # Absturz, bevor "Kerze verarbeitet" gespeichert wurde
    conn.execute("DELETE FROM kv WHERE key LIKE '%last_close%'")
    conn.commit()
    again = reopen(conn, Scripted([M], script))
    again.on_close("1d", candles[0].ts, {M: candles[0]})               # dieselbe Kerze noch einmal
    assert count(conn, "SELECT COUNT(*) FROM signals") == 1
    assert states(conn) == [("entry", "created")]
    again.clock.t = candles[1].ts / 1000
    again.on_open("1d", candles[1].ts, {M: candles[1].open})           # ausgefuehrt zur naechsten Kerze, nicht spaeter
    assert conn.execute("SELECT ts FROM trades").fetchall() == [(candles[1].ts,)]


def test_the_same_candle_is_never_processed_twice():
    conn, engine = setup()
    strategy = Scripted([M], {0: [Signal(M, 1.0)]})
    engine.add_strategy(strategy, timeframe="1d", capital=CAP)
    candle = make_candles([100])[0]
    for _ in range(3):
        engine.on_close("1d", candle.ts, {M: candle})
    assert strategy.i == 1                                             # die Strategie hat die Kerze genau einmal gesehen
    assert count(conn, "SELECT COUNT(*) FROM signals") == 1
    assert count(conn, "SELECT COUNT(*) FROM osm_orders") == 1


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

def critic_llm():
    from trady.intelligence.agents.llm import NoKeyLLM
    return NoKeyLLM()


IMMUTABLE = ["audit_log", "trades", "journal", "holdout_usage", "transactions", "transaction_lots", "risk_config_versions",
             "guard_events", "datasets", "backtest_runs", "holdout_sets", "holdout_access_log", "news_source_changes", "source_files",
             "strategy_versions", "strategy_status_log", "gate_runs", "gate_results", "exam_results", "critic_reports",
             "critic_closures", "portfolio_decisions", "osm_events", "osm_fills", "stop_flags", "flatten_steps"]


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
    # Phase 1: Datensaetze, Laeufe, unberuehrter Datensatz, Quellenprotokoll
    from trady.core.costs import CostModel
    from trady.core.strategies.buy_and_hold import BuyAndHold
    from trady.intelligence.dataset import Dataset
    from trady.intelligence.holdout import HoldoutGuard
    from trady.research.engine import run_backtest
    from trady.research.runs import record_run
    data = Dataset("x", "1d", {"BTC/EUR": [Candle(i * 86_400_000, 1, 2, 1, 2, 1) for i in range(5)]}, "dev")
    strategy = BuyAndHold(["BTC/EUR"])
    record_run(conn, kind="backtest", strategy=strategy, dataset=data, costs=CostModel.free(), fx=None,
               result=run_backtest(BuyAndHold(["BTC/EUR"]), data, CostModel.free()), metrics={}, spec={}, seeds={}, ctx=None)
    guard = HoldoutGuard(conn)
    guard.pin(10 * 365 * 86_400_000)
    guard.grant("exam", "x", strategy="noch_nie_geprueft")
    conn.execute("INSERT INTO source_files (source, archive, archive_sha256, name, sha256, bytes, market, timeframe, n_rows,"
                 " usable, stored_path, imported_ts) VALUES ('kraken', 'a.zip', 'x', 'XBTEUR_60.csv', 'y', 1, 'BTC/EUR', '1h', 1,"
                 " TRUE, '/tmp/x', 1)")
    sid = conn.execute("INSERT INTO news_sources (kind, identifier, name, added_by, added_ts) VALUES ('feed', 'f', 'F', 'admin', 1)"
                       " RETURNING id").fetchone()[0]
    conn.execute("INSERT INTO news_source_changes (ts, source_id, actor, action) VALUES (1, ?, 'admin', 'hinzugefuegt')", (sid,))
    # Phase 2: Strategie-Register
    from trady.core.strategies.base import get_strategy
    from trady.research import critic, registry
    sma = get_strategy("sma_trend")(["BTC/EUR"], fast=1, slow=2)
    run_id = record_run(conn, kind="backtest", strategy=sma, dataset=data, costs=CostModel.free(), fx=None,
                        result=run_backtest(get_strategy("sma_trend")(["BTC/EUR"], fast=1, slow=2), data, CostModel.free()),
                        metrics={}, spec={}, seeds={}, ctx=None)
    version = registry.register_version(conn, run_id)
    gate_id = conn.execute("INSERT INTO gate_runs (ts, version_id, passed, conditions_json, seeds_json, git_commit, git_dirty,"
                           " summary_json) VALUES (1, ?, FALSE, '[]', '{}', 'x', TRUE, '{}') RETURNING id", (version.id,)).fetchone()[0]
    conn.execute("INSERT INTO gate_results (gate_run_id, version_id, criterion, name, passed, detail, values_json)"
                 " VALUES (?, ?, 1, 'x', FALSE, 'x', '{}')", (gate_id, version.id))
    registry.record_exam(conn, version, run_id=None, set_id=guard.current().id, divisor=1, alpha=0.05, lower_bound=0.01,
                         net_return=0.02, passed=True, detail={})
    report = critic.review(conn, version.id, {"flags": ["x"]}, critic_llm())[0]
    critic.close_objection(conn, report.report_id, 0, actor="admin", reason="Test")
    # Phase 3: Order-Weg und Notabschaltung
    conn.execute("INSERT INTO portfolio_decisions (account_id, ts, mode, strategy, market, action, approved, reason)"
                 " VALUES (1, 1, 'dev', 's', 'BTC/EUR', 'entry', TRUE, 'x')")
    oid = conn.execute("INSERT INTO osm_orders (account_id, mode, client_order_id, strategy, market, side, order_type, purpose,"
                       " state, created_ts, updated_ts) VALUES (1, 'dev', 'c1', 's', 'BTC/EUR', 'buy', 'market', 'entry',"
                       " 'created', 1, 1) RETURNING id").fetchone()[0]
    conn.execute("INSERT INTO osm_events (account_id, order_id, ts, to_state) VALUES (1, ?, 1, 'created')", (oid,))
    conn.execute("INSERT INTO osm_fills (account_id, order_id, fill_id, ts, qty, price) VALUES (1, ?, 'f1', 1, 1, 1)", (oid,))
    conn.execute("INSERT INTO stop_flags (account_id, ts, level, actor, reason) VALUES (1, 1, 'pause', 'admin', 'x')")
    run = conn.execute("INSERT INTO flatten_runs (account_id, mode, started_ts, status, actor, reason)"
                       " VALUES (1, 'dev', 1, 'running', 'admin', 'x') RETURNING id").fetchone()[0]
    conn.execute("INSERT INTO flatten_steps (account_id, run_id, ts, step, ok) VALUES (1, ?, 1, 1, TRUE)", (run,))
    conn.commit()
    count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    assert count >= 1
    for sql in (f"UPDATE {table} SET id = id + 1000", f"DELETE FROM {table}", f"TRUNCATE {table} CASCADE"):
        with pytest.raises(db.Error, match="unveraenderbar"):
            conn.execute(sql)
    assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == count


# --- Nachpruefung (REVIEW-NACHPRUEFUNG.md, N1 bis N10) -----------------------

def test_migration_0003_keeps_existing_state_so_paper_capital_is_not_booked_twice(pg_admin_url, monkeypatch):
    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS bestand WITH (FORCE)")
        admin.execute("CREATE DATABASE bestand")
    url = pg_admin_url.rsplit("/", 1)[0] + "/bestand"
    db.upgrade(url, "dev", revision="0002")
    with psycopg.connect(url) as raw:                                  # Stand eines laufenden Paper-Betriebs vor 0003
        for key, value in (("paper_funded:1", "1000.0"), ("paper:1:last_close:1d", "86400000"),
                           ("learning:last:1:paper", "5"), ("telegram_offset", "7")):
            raw.execute("INSERT INTO kv (key, value, updated_ts) VALUES (%s, %s, 0)", (key, value))
        raw.execute("INSERT INTO paper_balances (account_id, asset, amount) VALUES (1, 'EUR', 1000)")
    db.upgrade(url, "dev")
    monkeypatch.setenv("TRADY_DATABASE_URL", url)
    conn = db.connect()
    rows = dict(conn.execute("SELECT key, account_id FROM kv").fetchall())
    assert rows == {"paper_funded:1": 1, "paper:1:last_close:1d": 1, "learning:last:1:paper": 1, "telegram_offset": 0}
    engine, _ = build_paper(conn, load_config())
    assert engine.venue.balances() == {"EUR": D(1000)}                 # nicht 2000, und nicht 0 (Uebernahme in Phase 3)
    assert engine._last_processed("1d") == 86400000 and engine.reconcile() == []
    conn.close()
    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        admin.execute("DROP DATABASE bestand WITH (FORCE)")


def test_limit_buy_waits_while_the_sleeve_is_empty_like_the_backtest():
    """Ersetzt: der Fund betraf die Kasse je Strategie als Grenze der Ordergroesse (alter Weg). Auf dem neuen Weg
    bestimmt der Risk Manager die Groesse; wartende Limit-Kaeufe zaehlen beim gebundenen Kapital mit
    (test_limit_buys_never_overdraw_the_sleeve, tests/test_portfolio.py). Hier bleibt: ein Limit-Kauf, der erst nach
    einem Verkauf erreicht wird, wird gefuellt, ohne dass die Boerse ihn mangels Guthaben ablehnt."""
    two = MARKETS[:2]
    script = {0: [Signal(two[0], 1.0), limit(two[1], 1.0, 90)], 2: [Signal(two[0], 0.0)]}
    a = [bar(i, 100, 101, 99, 100) for i in range(5)]
    b = [bar(i, 100, 101, 99, 100) for i in range(4)] + [bar(4, 100, 101, 85, 95)]
    conn, engine = setup(limit_ttl_bars=10)
    engine.add_strategy(Scripted(two, script), timeframe="1d", capital=CAP)
    run(engine, {two[0]: a, two[1]: b})
    assert [p["market"] for p in engine._positions()] == [two[1]]
    assert count(conn, "SELECT COUNT(*) FROM osm_orders WHERE state = 'rejected'") == 0
    assert engine.reconcile() == []


def test_exchange_error_while_checking_a_limit_keeps_the_order_and_reports_once():
    conn, engine = setup(limit_ttl_bars=10)
    engine.add_strategy(Scripted([M], {0: [limit(M, 1.0, 90)]}), timeframe="1d", capital=CAP)
    candles = [bar(i, 100, 101, 99, 100) for i in range(5)] + [bar(5, 100, 101, 85, 95), bar(6, 95, 96, 94, 95)]
    run(engine, {M: candles[:2]})
    engine.venue.down = True                                           # zwei Kerzen lang keine Antwort der Boerse
    run(engine, {M: candles[2:4]})
    assert states(conn) == [("entry", "acknowledged")] and not engine.connection_ok
    reports = [t for k, t in engine.alerts if k == "fehler" and "Boerse" in t]
    engine.venue.down = False
    run(engine, {M: candles[4:]})
    assert states(conn) == [("entry", "filled"), ("stop", "acknowledged")]
    assert reports and engine.connection_ok and engine.reconcile() == []


def test_sell_below_minimum_size_stays_open_and_is_sold_when_possible():
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]}), timeframe="1d", capital=CAP)
    candles = make_candles([100] * 8)
    run(engine, {M: candles[:2]})
    engine.venue._info[M] = MarketInfo(M, min_notional=5000)           # ploetzlich unter dem Mindestwert der Boerse
    run(engine, {M: candles[2:6]})
    assert engine._positions() and states(conn, "exit") == []
    assert sum("Verkauf gescheitert" in t for _, t in engine.alerts) == 1
    engine.venue._info.pop(M)
    run(engine, {M: candles[6:]})
    assert engine._positions() == [] and engine.reconcile() == []


def test_exit_is_caught_up_after_release_even_across_a_restart():
    """Klarstellung zu N7 (BAUPLAN-AENDERUNGEN, 10.12.2026): ein Ausstieg, der waehrend eines Halts entschieden
    wurde, wird nach der Freigabe nachgeholt, auch ueber einen Neustart hinweg. (Eine gescheiterte Stornierung haelt
    den Handel auf dem neuen Weg nicht mehr an; die Order bleibt bekannt, naechster Versuch zur naechsten Kerze.)"""
    script = {0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]}
    candles = make_candles([100] * 8)
    conn, engine = setup()
    engine.add_strategy(Scripted([M], script), timeframe="1d", capital=CAP)
    run(engine, {M: candles[:2]})
    engine.pause("Test", actor="admin")
    run(engine, {M: candles[2:4]})                                     # Ausstieg entschieden, waehrend pausiert
    # Seit der Klarstellung vom 17.12.2026 laufen Ausstiege in jeder Pause weiter: er ist schon ausgefuehrt und muss
    # nicht mehr nachgeholt werden. Nach Neustart und Freigabe entsteht keine neue Position.
    assert engine._positions() == []
    again = reopen(conn, Scripted([M], script))                        # Neustart, dann Freigabe durch den Menschen
    again.warm_up("1d", {M: candles[:4]})
    again.osm.start(quotes={"EUR"})
    again.resume("admin")
    replay(again, "1d", {M: candles[4:]}, clock=again.clock)
    assert again._positions() == [] and again.reconcile() == []


def test_refused_entry_is_not_caught_up_after_release():
    """Klarstellung zu N7 (BAUPLAN-AENDERUNGEN, 10.12.2026; DECISIONS.md, 236): ein Einstieg, der waehrend eines Stopps abgelehnt wurde, wird nach der
    Freigabe NICHT nachgeholt (er waere so veraltet wie ein Einstieg auf alten Daten). Ein Ausstieg dagegen schon."""
    conn, engine = setup()
    engine.add_strategy(Scripted([M], {2: [Signal(M, 1.0)], 5: [Signal(M, 0.0)], 6: [Signal(M, 1.0)]}),
                        timeframe="1d", capital=CAP)
    candles = make_candles([100] * 9)
    run(engine, {M: candles[:1]})
    engine.pause("Test", actor="admin")
    run(engine, {M: candles[1:4]})                                     # das Ziel aendert sich waehrend der Pause
    assert count(conn, "SELECT COUNT(*) FROM osm_orders") == 0
    refused = conn.execute("SELECT reason FROM portfolio_decisions WHERE NOT approved").fetchall()
    assert len(refused) == 1
    engine.resume("admin")
    run(engine, {M: candles[4:6]})
    assert engine._positions() == []                                   # nicht nachgeholt
    run(engine, {M: candles[6:]})                                      # naechstes neues Signal gilt wieder
    assert len(engine._positions()) == 1


def test_restart_between_candle_close_and_execution_fills_at_the_next_open_via_the_runner(new_database):
    import tests.test_runner as R
    from trady.intelligence.store import CandleStore
    from trady.trading.runner import LiveRunner

    def restart(world):
        conn = db.connect()
        engine, notifier = R.engine_for(conn, world, **R.LOOSE)
        return conn, LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier, clock=world.clock,
                                sleep=lambda s: None)

    def go(crashes):
        new_database()
        conn, world, engine, runner = R.build()
        runner.start()
        done = 0
        for _ in range(400):
            world.now += R.HOUR
            if done < crashes:
                original = runner.engine.on_open

                def boom(timeframe, ts, prices, original=original, engine=runner.engine):
                    if engine.has_pending_market_orders(timeframe):
                        raise KeyboardInterrupt                        # Absturz genau zwischen Kerzenschluss und Ausfuehrung
                    return original(timeframe, ts, prices)

                runner.engine.on_open = boom
            try:
                runner.tick()
            except KeyboardInterrupt:
                done += 1
                conn.close()
                conn, runner = restart(world)                          # Neustart: neue Verbindung, neue Engine, Aufwaermen
                runner.start()
                runner.tick()
        return done, [tuple(r) for r in conn.execute("SELECT ts, market, side, qty, price FROM trades ORDER BY id").fetchall()]

    (_, plain), (crashed, trades) = go(0), go(3)
    assert crashed == 3 and len(plain) > 3
    assert trades == plain                                             # dieselben Ausfuehrungen, zur selben Zeit, zum selben Preis


def test_candle_missing_for_all_markets_is_reported_too():
    """Fehlt alles und kommt nichts nach, ist das ein Ausfall: gemeldet wird je Markt, gehandelt wird nicht."""
    from tests.test_runner import HOUR, build

    conn, world, engine, runner = build()
    runner.start()
    stop = world.now
    original = world.fetch_candles
    world.fetch_candles = lambda market, tf, since, limit: [c for c in original(market, tf, since, limit) if c.ts < stop]
    for _ in range(5):
        world.now += HOUR
        runner.tick()
    rows = [json.loads(r[0])["market"] for r in conn.execute("SELECT payload_json FROM audit_log WHERE event = 'data_gap'")]
    assert sorted(set(rows)) == ["BTC/EUR", "ETH/EUR"] and len(rows) >= 2
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'no_trade_candle'").fetchone()[0] == 0
    assert engine._last_processed("1h") < stop                         # nichts verarbeitet, nichts erfunden
    assert sum("Datenluecke: keine Kerze" in t for t in world.sent) == 2


def test_ordinary_database_error_does_not_stop_the_bot_only_a_lost_connection_does():
    from tests.test_runner import build

    conn, world, engine, runner = build()
    runner.start()
    calls = {"n": 0}

    def deadlock():
        calls["n"] += 1
        if calls["n"] > 2:
            raise KeyboardInterrupt
        raise psycopg.errors.DeadlockDetected("deadlock detected")

    runner.tick = deadlock
    with pytest.raises(KeyboardInterrupt):
        runner.run_forever(interval=0)                                 # lief nach dem Fehler weiter
    assert calls["n"] == 3 and not any("Datenbank nicht erreichbar" in t for t in world.sent)
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'runner_error'").fetchone()[0] == 2


def test_pending_orders_of_one_account_are_invisible_to_the_other(conn):
    conn.execute("INSERT INTO accounts (id, name, base_currency, created_ts) VALUES (2, 'zweites Konto', 'EUR', 0)")
    conn.commit()
    engines = {}
    for account in (1, 2):
        engines[account] = build(conn, account_id=account)
        engines[account].add_strategy(Scripted([M], {0: [Signal(M, 0.1)]}), timeframe="1d", capital=CAP)
    candle = make_candles([100, 100])
    engines[1].on_close("1d", candle[0].ts, {M: candle[0]})            # Konto 1 hat jetzt eine wartende Order
    assert engines[1].has_pending_market_orders("1d") and not engines[2].has_pending_market_orders("1d")
    engines[2].on_open("1d", candle[1].ts, {M: candle[1].open})        # Konto 2 fuehrt sie nicht aus
    assert count(conn, "SELECT COUNT(*) FROM trades") == 0
    assert engines[1].has_pending_market_orders("1d")


def test_walk_forward_sections_end_in_cash_with_costs(conn, store, synthetic):
    from trady.core.strategies.buy_and_hold import BuyAndHold
    from trady.research.walkforward import walk_forward

    download_history(synthetic, store, M, "1d", T0, T1)
    data = load_dataset(store, "synthetic", [M], "1d", HoldoutGuard(conn))
    wf = walk_forward(None, BuyAndHold, [M], data, COSTS, train_bars=100, test_bars=50)
    exits = [f for f in wf.result.fills if f.reason == "Abschnittsende"]
    assert len(exits) == len(wf.folds) >= 3 and len(wf.result.trades) == len(wf.folds)
    assert all(f.fee > 0 and f.price < f.expected_price for f in exits)
    assert not wf.result.open_positions or all(v == 0 for v in wf.result.open_positions.values())
