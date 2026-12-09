"""Phase 1, Datenmodell: Richtung und Instrumentart, Nachrichtenquellen, unberuehrter Datensatz mit Sperre."""

from decimal import Decimal as D

import psycopg
import pytest

from trady.core.models import Candle, Side
from trady.intelligence.dataset import load_dataset
from trady.intelligence.holdout import MAX_EXAMS, HoldoutError, HoldoutGuard, months_before
from trady.intelligence.store import CandleStore
from trady.trading.risk.manager import OrderIntent, RiskContext, RiskManager

HOUR = 3_600_000
DAY = 24 * HOUR
T0 = 1_700_000_000_000 // DAY * DAY


# --- Richtung und Instrumentart ---------------------------------------------

@pytest.fixture(autouse=True)
def _limits(conn):
    from trady.core.config import load_config
    from trady.trading.risk.limits import seed_limits
    seed_limits(conn, load_config())


def _ctx():
    return RiskContext(pot_equity=1000, pot_equity_day_start=1000, total_equity=1000, initial_capital=1000,
                       position_value=0, data_age_ms=0, candle_ms=HOUR)


@pytest.mark.parametrize("direction, instrument, ok", [
    ("long", "spot", True), ("short", "spot", False), ("long", "future", False), ("short", "future", False),
    ("", "spot", False), ("long", "perp", False),
])
def test_risk_manager_only_allows_long_spot(conn, direction, instrument, ok):
    rm = RiskManager(conn)
    intent = OrderIntent("swing", "sma_trend", "BTC/EUR", Side.BUY, D("0.5"), 100, T0, "test",
                         direction=direction, instrument=instrument)
    decision = rm.check(intent, _ctx())
    assert decision.approved is ok
    if not ok:
        assert decision.qty == 0 and "nur long/spot erlaubt" in decision.reasons[0]
        assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'risk_rejected'").fetchone()[0] == 1


def test_short_is_rejected_even_as_emergency_sale(conn):
    rm = RiskManager(conn)
    intent = OrderIntent("swing", "sma_trend", "BTC/EUR", Side.SELL, 1, 100, T0, "Notabschaltung", direction="short")
    assert rm.check(intent, _ctx(), emergency=True).approved is False


@pytest.mark.parametrize("table", ["orders", "positions"])
def test_orders_and_positions_default_to_long_spot_and_reject_unknown_values(conn, table):
    cols = dict(conn.execute(
        "SELECT column_name, column_default FROM information_schema.columns WHERE table_name = ?"
        " AND column_name IN ('direction', 'instrument')", (table,)).fetchall())
    assert cols["direction"].startswith("'long'") and cols["instrument"].startswith("'spot'")
    if table == "positions":
        insert = ("INSERT INTO positions (account_id, strategy, market, qty, avg_price, mode, updated_ts, {col})"
                  " VALUES (1, 's', 'BTC/EUR', 1, 1, 'paper', 0, ?)")
    else:
        insert = ("INSERT INTO orders (account_id, client_order_id, ts, strategy, market, side, order_type, qty, status, mode, {col})"
                  " VALUES (1, 'x', 0, 's', 'BTC/EUR', 'buy', 'market', 1, 'new', 'paper', ?)")
    for col, bad in (("direction", "sideways"), ("instrument", "option")):
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(insert.format(col=col), (bad,))


# --- Nachrichtenquellen (nur Datenmodell) ------------------------------------

def test_news_sources_start_in_observation_and_never_confirm_by_default(conn):
    conn.execute("INSERT INTO news_sources (kind, identifier, name, added_by, added_ts) VALUES ('telegram', 'x', 'X', 'admin', 1)")
    assert conn.execute("SELECT status, confirming, role FROM news_sources").fetchone() == ("beobachtung", False, "channel")
    with pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute("INSERT INTO news_sources (kind, identifier, name, added_by, added_ts) VALUES ('telegram', 'x', 'Y', 'admin', 2)")
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO news_sources (kind, identifier, name, status, added_by, added_ts)"
                     " VALUES ('telegram', 'y', 'Y', 'vertraut', 'admin', 2)")


def test_news_source_changes_are_immutable(conn):
    conn.execute("INSERT INTO news_sources (kind, identifier, name, added_by, added_ts) VALUES ('feed', 'f', 'F', 'admin', 1)")
    sid = conn.execute("SELECT id FROM news_sources").fetchone()[0]
    conn.execute("INSERT INTO news_source_changes (ts, source_id, actor, action, new_value) VALUES (1, ?, 'admin', 'hinzugefuegt', 'beobachtung')", (sid,))
    conn.commit()
    for sql in ("UPDATE news_source_changes SET actor = 'x'", "DELETE FROM news_source_changes", "TRUNCATE news_source_changes"):
        with pytest.raises(psycopg.Error, match="unveraenderbar"):
            conn.execute(sql)


# --- Unberuehrter Datensatz: Sperre, Protokoll, Zaehler ----------------------

def fill(conn, days=400, exchange="x", market="BTC/EUR"):
    store = CandleStore(conn, full_access="ingest")
    candles = [Candle(T0 + i * DAY, 100 + i, 101 + i, 99 + i, 100 + i, 5) for i in range(days)]
    store.upsert(exchange, market, "1d", candles)
    return candles


def log(conn):
    return conn.execute("SELECT purpose, allowed, detail FROM holdout_access_log ORDER BY id").fetchall()


def test_research_cannot_read_before_boundary_is_pinned(conn):
    fill(conn)
    with pytest.raises(HoldoutError, match="noch nicht festgeschrieben"):
        CandleStore(conn).load("x", "BTC/EUR", "1d", None, T0 + DAY)
    assert log(conn)[-1][:2] == ("research", False)


def test_research_store_refuses_locked_range_and_logs_the_attempt(conn):
    candles = fill(conn)
    guard = HoldoutGuard(conn)
    start, end = guard.pin(candles[-1].ts + DAY)
    assert start == months_before(end, 6)
    store = CandleStore(conn)
    assert store.load("x", "BTC/EUR", "1d", None, start)[-1].ts == start - DAY      # bis genau an die Grenze: erlaubt
    for bad_end in (start + 1, start + DAY, end, None):
        with pytest.raises(HoldoutError, match="gesperrt"):
            store.load("x", "BTC/EUR", "1d", None, bad_end)
    with pytest.raises(HoldoutError):
        store.load("x", "BTC/EUR", "1d", start, end)
    denied = [r for r in log(conn) if not r[1]]
    assert len(denied) == 5 and all(r[0] == "research" and "gesperrt ab" in r[2] for r in denied)
    # Handelsprozess und Download brauchen die juengsten Kerzen und bekommen sie
    assert CandleStore(conn, full_access="trading").load("x", "BTC/EUR", "1d")[-1].ts == candles[-1].ts
    with pytest.raises(ValueError):
        CandleStore(conn, full_access="research")


def test_dev_dataset_ends_at_boundary_and_exam_is_logged_and_counted(conn):
    candles = fill(conn)
    guard = HoldoutGuard(conn)
    store = CandleStore(conn)
    dev = load_dataset(store, "x", ["BTC/EUR"], "1d", guard)
    start, end = guard.boundary()
    assert dev.end == start and dev.segment == "dev"
    assert guard.exams_so_far() == 0 and guard.significance_divisor() == 1
    exam = load_dataset(store, "x", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="s1", variant_key="s1|a")
    assert exam.start == start and exam.end == end == candles[-1].ts + DAY
    assert log(conn)[-1][:2] == ("exam", True) and "s1 [s1|a]" in log(conn)[-1][2]
    assert guard.exams_so_far() == 1 and guard.significance_divisor() == 2
    # zweiter Versuch derselben Strategie (auch mit Filter): abgelehnt und protokolliert, nichts geladen
    for name in ("s1", "s1+vol"):
        with pytest.raises(HoldoutError, match="bereits verbraucht"):
            load_dataset(store, "x", ["BTC/EUR"], "1d", guard, segment="holdout", strategy=name, variant_key="s1|b")
        assert log(conn)[-1][:2] == ("exam", False)
    assert guard.exams_so_far() == 1


def test_only_exam_and_rerun_get_a_grant(conn):
    fill(conn)
    guard = HoldoutGuard(conn)
    guard.pin(T0 + 400 * DAY)
    with pytest.raises(HoldoutError, match="keinen Zugriff"):
        guard.grant("research", "neugierig")
    assert log(conn)[-1][:2] == ("research", False)
    with pytest.raises(HoldoutError, match="gespeicherten Pruefungslauf"):      # Freigabe ohne Anlass gibt es nicht
        guard.grant("rerun", "Lauf 7")
    with pytest.raises(HoldoutError, match="gespeicherten Pruefungslauf"):
        guard.grant("rerun", "Lauf 7", run_id=7)
    with pytest.raises(HoldoutError, match="braucht die Strategie"):
        guard.grant("exam", "ohne Strategie")
    grant = guard.grant("exam", "Pruefung", strategy="sma_trend", exchange="x", markets=["BTC/EUR"])
    with pytest.raises(HoldoutError, match="nur ueber load_dataset"):           # direkt lesen geht auch mit Freigabe nicht
        CandleStore(conn).load("x", "BTC/EUR", "1d", grant=grant)
    assert log(conn)[-1][:2] == ("exam", False)
    assert CandleStore(conn).load("x", "BTC/EUR", "1d", grant=grant, _exam_internal=True)[-1].ts == T0 + 399 * DAY
    # eine nachgemachte Freigabe (kein HoldoutGrant) zaehlt nicht
    with pytest.raises(HoldoutError):
        CandleStore(conn).load("x", "BTC/EUR", "1d", grant=("exam", 1))


def test_set_is_consumed_after_five_exams_and_successor_needs_new_data(conn):
    candles = fill(conn)
    guard = HoldoutGuard(conn)
    store = CandleStore(conn)
    start, end = guard.pin(candles[-1].ts + DAY)
    for i in range(MAX_EXAMS):
        assert guard.significance_divisor() == i + 1
        load_dataset(store, "x", ["BTC/EUR"], "1d", guard, segment="holdout", strategy=f"s{i}", variant_key=f"s{i}|a")
    assert guard.current().consumed
    with pytest.raises(HoldoutError, match="verbraucht"):
        load_dataset(store, "x", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="s9", variant_key="s9|a")
    assert conn.execute("SELECT COUNT(*) FROM holdout_usage").fetchone()[0] == MAX_EXAMS
    # Der verbrauchte Datensatz geht in die Forschungsdaten ueber ...
    assert store.load("x", "BTC/EUR", "1d", None, end)[-1].ts == end - DAY
    assert load_dataset(store, "x", ["BTC/EUR"], "1d", guard).end == end
    # ... aber neue Daten danach bleiben gesperrt: aus ihnen wird der Nachfolger
    store_in = CandleStore(conn, full_access="ingest")
    more = [Candle(end + i * DAY, 500, 501, 499, 500, 5) for i in range(200)]
    store_in.upsert("x", "BTC/EUR", "1d", more)
    with pytest.raises(HoldoutError, match="gesperrt"):
        store.load("x", "BTC/EUR", "1d", None, end + DAY)
    assert guard.rotate(end + 100 * DAY) is None                 # noch keine 6 Monate neue Daten
    assert guard.current().generation == 1
    new = guard.rotate(end + 200 * DAY)
    assert (new.generation, new.start, new.end, new.exams) == (2, end, end + 200 * DAY, 0)
    assert guard.rotate(end + 400 * DAY) is None                 # der neue ist nicht verbraucht
    assert load_dataset(store, "x", ["BTC/EUR"], "1d", guard).end == end
    exam = load_dataset(store, "x", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="s9", variant_key="s9|a")
    assert exam.start == end and guard.significance_divisor() == 2


def test_failed_quality_check_does_not_consume_the_exam(conn):
    candles = fill(conn)
    guard = HoldoutGuard(conn)
    start, end = guard.pin(candles[-1].ts + DAY)
    conn.execute("DELETE FROM candles WHERE ts >= ? AND ts < ?", (start + 10 * DAY, start + 30 * DAY))
    conn.commit()
    from trady.intelligence.dataset import DataQualityError
    with pytest.raises(DataQualityError):
        load_dataset(CandleStore(conn), "x", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="s1", variant_key="s1|a")
    assert guard.exams_so_far() == 0 and not guard.used_by("s1")
    # der Zugriff steht im Protokoll, und die Freigabe wurde mit Grund zurueckgegeben
    assert [r[:2] for r in log(conn)[-2:]] == [("exam", True), ("exam_released", True)]
    assert "Datenpruefung" in log(conn)[-1][2]
    with pytest.raises(DataQualityError):                        # darum ist ein neuer Versuch moeglich (und scheitert gleich)
        load_dataset(CandleStore(conn), "x", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="s1", variant_key="s1|a")


def test_only_one_open_exam_grant_per_strategy(conn):
    """Wer die gesperrten Daten laedt und weder verbraucht noch zurueckgibt, bekommt keine zweite Freigabe."""
    fill(conn)
    guard = HoldoutGuard(conn)
    guard.pin(T0 + 400 * DAY)
    grant = guard.grant("exam", "erste", strategy="s1+filter", exchange="x", markets=["BTC/EUR"])
    assert grant.covers("x", "BTC/EUR") and not grant.covers("x", "ETH/EUR") and not grant.covers("y", "BTC/EUR")
    with pytest.raises(HoldoutError, match="bereits eine Freigabe offen"):
        guard.grant("exam", "zweite", strategy="s1", exchange="x", markets=["BTC/EUR"])
    guard.grant("exam", "andere Strategie", strategy="s2", exchange="x", markets=["BTC/EUR"])
    guard.release(grant, "Test")
    again = guard.grant("exam", "dritte", strategy="s1", exchange="x", markets=["BTC/EUR"])
    with pytest.raises(HoldoutError, match="gilt nicht"):
        CandleStore(conn).load("x", "ETH/EUR", "1d", grant=again)
    with pytest.raises(HoldoutError, match="nur ueber load_dataset"):         # auch der eigene Markt: nicht direkt
        CandleStore(conn).load("x", "BTC/EUR", "1d", grant=again)
    guard.release(again, "zurueck")
    with pytest.raises(ValueError, match="bereits zurueckgegeben"):
        guard.release(again, "nochmal")


def test_holdout_tables_are_append_only(conn):
    guard = HoldoutGuard(conn)
    guard.pin(T0 + 400 * DAY)
    guard.grant("exam", "x", strategy="s")
    for table in ("holdout_sets", "holdout_access_log"):
        for sql in (f"UPDATE {table} SET account_id = 0", f"DELETE FROM {table}", f"TRUNCATE {table}"):
            with pytest.raises(psycopg.Error, match="unveraenderbar|cannot truncate a table referenced"):
                conn.execute(sql)


def test_migration_0004_turns_old_boundary_into_generation_one(pg_admin_url, monkeypatch):
    from trady.core import db
    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS vor_phase1 WITH (FORCE)")
        admin.execute("CREATE DATABASE vor_phase1")
    url = pg_admin_url.rsplit("/", 1)[0] + "/vor_phase1"
    db.upgrade(url, "dev", revision="0003")
    with psycopg.connect(url) as raw:
        raw.execute("INSERT INTO meta (key, value) VALUES ('holdout_start', '1000'), ('holdout_end', '5000')")
        raw.execute("INSERT INTO holdout_usage (ts, strategy, variant_key, holdout_from, holdout_to) VALUES (1, 's', 's|a', 1000, 5000)")
    db.upgrade(url, "dev")
    monkeypatch.setenv("TRADY_DATABASE_URL", url)
    conn = db.connect()
    try:
        guard = HoldoutGuard(conn)
        assert guard.boundary() == (1000, 5000) and guard.exams_so_far() == 1 and guard.used_by("s")
        assert conn.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'holdout%'").fetchone()[0] == 0
        with pytest.raises(psycopg.Error, match="unveraenderbar"):      # Trigger ist nach der Migration wieder aktiv
            conn.execute("UPDATE holdout_usage SET strategy = 'x'")
    finally:
        conn.close()
        with psycopg.connect(pg_admin_url, autocommit=True) as admin:
            admin.execute("DROP DATABASE vor_phase1 WITH (FORCE)")
