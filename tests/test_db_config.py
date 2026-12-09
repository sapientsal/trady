from trady.core.db import IntegrityError

import pytest

from trady.core import db
from trady.core.config import ConfigError, load_config
from trady.core.models import OrderType, Signal, timeframe_ms

ACCOUNT_TABLES = ["orders", "trades", "positions", "journal", "risk_limits", "capital_pots"]


def test_schema_creates_default_account():
    conn = db.connect()
    rows = conn.execute("SELECT id, base_currency FROM accounts").fetchall()
    assert sorted((r["id"], r["base_currency"]) for r in rows) == [(0, "EUR"), (1, "EUR")]   # 0 = Systemkonto


def columns(conn):
    rows = conn.execute("SELECT table_name, column_name, data_type, is_nullable, column_default FROM information_schema.columns"
                        " WHERE table_schema = 'public' AND table_name <> 'alembic_version'").fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["table_name"], {})[r["column_name"]] = r
    return out


def test_every_table_has_a_mandatory_account_id():
    """V1.1, A: Konto-ID in jeder Tabelle. Kontotabellen haben keinen Standardwert: wer das Konto vergisst, scheitert."""
    tables = columns(db.connect())
    assert len(tables) > 25
    for table, cols in tables.items():
        if table == "accounts":
            continue
        assert "account_id" in cols and cols["account_id"]["is_nullable"] == "NO", table
    for table in ACCOUNT_TABLES + ["sleeves", "equity_snapshots", "paper_balances", "risk_state", "users", "proposals"]:
        assert tables[table]["account_id"]["column_default"] is None, table
    conn = db.connect()
    with pytest.raises(db.IntegrityError):
        conn.execute("INSERT INTO paper_balances (asset, amount) VALUES ('EUR', 1)")
    with pytest.raises(db.IntegrityError):
        conn.execute("INSERT INTO paper_balances (account_id, asset, amount) VALUES (999, 'EUR', 1)")   # Konto gibt es nicht


def test_money_is_numeric_and_time_is_utc_milliseconds():
    """Kein Geldbetrag, Preis oder Stueckzahl in einer Gleitkomma-Spalte. Zeiten als ganze UTC-Millisekunden."""
    conn = db.connect()
    for table, cols in columns(conn).items():
        for name, col in cols.items():
            assert col["data_type"] not in ("real", "double precision"), f"{table}.{name}"
            assert not col["data_type"].startswith("timestamp"), f"{table}.{name}"
            if name == "ts" or name.endswith("_ts"):
                assert col["data_type"] == "bigint", f"{table}.{name}"
    assert conn.execute("SHOW timezone").fetchone()[0] == "UTC"


def test_schema_head_matches_latest_migration():
    from alembic.config import Config as AlembicConfig
    from alembic.script import ScriptDirectory

    cfg = AlembicConfig()
    cfg.set_main_option("script_location", str(db.MIGRATIONS))
    assert ScriptDirectory.from_config(cfg).get_current_head() == db.SCHEMA_HEAD
    assert db.connect().execute("SELECT version_num FROM alembic_version").fetchone()[0] == db.SCHEMA_HEAD


def test_upgrade_is_idempotent_and_keeps_data(database):
    conn = db.connect()
    db.audit(conn, "x")
    db.upgrade()
    db.upgrade()
    assert db.connect().execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 1


def test_each_environment_has_its_own_database(database, monkeypatch):
    """Eine Datenbank gehoert zu genau einer Umgebung. Die falsche Umgebung bekommt keine Verbindung."""
    assert db.connect().environment == "dev"
    for env in ("paper", "live"):
        monkeypatch.setenv("TRADY_ENV", env)
        with pytest.raises(db.DatabaseError, match="gehoert zur Umgebung 'dev'"):
            db.connect()
        with pytest.raises(db.DatabaseError, match="gehoert zur Umgebung 'dev'"):
            db.upgrade()
    monkeypatch.setenv("TRADY_ENV", "prod")
    with pytest.raises(db.DatabaseError):
        db.connect()
    monkeypatch.delenv("TRADY_ENV")
    with pytest.raises(db.DatabaseError):
        db.connect()


def test_missing_url_or_schema_stops_instead_of_guessing(pg_admin_url, monkeypatch):
    import psycopg

    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS leer")
        admin.execute("CREATE DATABASE leer")
    with pytest.raises(db.DatabaseError, match="trady db upgrade"):
        db.connect(pg_admin_url.rsplit("/", 1)[0] + "/leer")
    monkeypatch.delenv("TRADY_DATABASE_URL")
    with pytest.raises(db.DatabaseError, match="TRADY_DATABASE_URL"):
        db.connect()
    monkeypatch.setenv("TRADY_DATABASE_URL", "sqlite:///x.db")
    with pytest.raises(db.DatabaseError, match="postgresql://"):
        db.connect()


def test_failed_statement_rolls_back_and_leaves_the_connection_usable():
    conn = db.connect()
    conn.execute("INSERT INTO kv (key, value, updated_ts) VALUES ('halb', '1', 0)")          # noch nicht bestaetigt
    with pytest.raises(db.Error):
        conn.execute("INSERT INTO gibt_es_nicht VALUES (1)")
    assert conn.execute("SELECT COUNT(*) FROM kv WHERE key = 'halb'").fetchone()[0] == 0     # nichts Halbes bleibt
    assert db.kv_get(conn, "halb") is None


def test_queries_are_parameterised():
    conn = db.connect()
    evil = "x'; DROP TABLE kv; --"
    db.kv_set(conn, evil, "100% ?")
    assert db.kv_get(conn, evil) == "100% ?"
    assert conn.execute("SELECT COUNT(*) FROM kv WHERE key LIKE '%DROP%'").fetchone()[0] == 1


@pytest.mark.parametrize("table", ["audit_log", "trades", "journal", "holdout_usage"])
def test_immutable_tables_reject_update_delete_and_truncate(table):
    conn = db.connect()
    for sql in (f"UPDATE {table} SET ts = 1", f"DELETE FROM {table}", f"TRUNCATE {table}"):
        if sql.startswith("TRUNCATE"):
            with pytest.raises(db.Error, match="unveraenderbar"):
                conn.execute(sql)
    db.audit(conn, "x")
    conn.execute("INSERT INTO holdout_usage (ts, strategy, variant_key, holdout_from, holdout_to) VALUES (1, 's', 'v', 1, 2)")
    conn.execute("INSERT INTO trades (account_id, ts, strategy, market, side, qty, price, expected_price, fee, fee_currency, mode)"
                 " VALUES (1, 1, 's', 'BTC/EUR', 'buy', 1, 1, 1, 0, 'EUR', 'paper')")
    conn.execute("INSERT INTO journal (account_id, ts, strategy, market, mode, entry_ts, entry_price, qty) VALUES (1, 1, 's', 'BTC/EUR', 'paper', 1, 1, 1)")
    conn.commit()
    for sql in (f"UPDATE {table} SET ts = 2", f"DELETE FROM {table}"):
        with pytest.raises(db.Error, match="unveraenderbar"):
            conn.execute(sql)
    assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1


def test_audit_log_is_append_only():
    conn = db.connect()
    row_id = db.audit(conn, "setting_changed", {"key": "x", "old": 1, "new": 2}, actor="admin")
    with pytest.raises(db.Error):
        conn.execute("UPDATE audit_log SET event = 'x' WHERE id = ?", (row_id,))
    with pytest.raises(db.Error):
        conn.execute("DELETE FROM audit_log WHERE id = ?", (row_id,))
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 1


def test_client_order_id_is_unique():
    conn = db.connect()
    sql = (
        "INSERT INTO orders (account_id, client_order_id, ts, strategy, market, side, order_type, qty, status, mode)"
        " VALUES (1, 'abc', 0, 's', 'BTC/EUR', 'buy', 'market', 1, 'new', 'paper')"
    )
    conn.execute(sql)
    with pytest.raises(IntegrityError):
        conn.execute(sql)


def test_default_config_values():
    cfg = load_config()
    assert cfg.get("general.coins") == ["BTC", "ETH", "XRP"]
    assert cfg.get("fees.USDC.taker") == 0.0005
    assert cfg.get("fees.EUR.taker") == 0.0025
    assert cfg.get("data.holdout_months") == 6
    assert cfg.get("gibt.es.nicht") is None
    with pytest.raises(ConfigError, match="gibt.es.nicht"):      # kein stiller Standardwert
        cfg.require("gibt.es.nicht")
    with pytest.raises(TypeError):
        cfg.get("gibt.es.nicht", "x")                             # einen Ersatzwert kann man gar nicht mehr angeben


def test_local_config_overrides(tmp_path):
    a = tmp_path / "a.toml"
    b = tmp_path / "b.toml"
    a.write_text("[costs]\nslippage = 0.001\nhalf_spread = 0.002\n")
    b.write_text("[costs]\nslippage = 0.005\n")
    cfg = load_config(a, b)
    assert cfg.get("costs.slippage") == 0.005
    assert cfg.get("costs.half_spread") == 0.002


def test_signal_is_long_only_without_leverage():
    with pytest.raises(ValueError):
        Signal("BTC/EUR", -0.1)
    with pytest.raises(ValueError):
        Signal("BTC/EUR", 1.5)
    with pytest.raises(ValueError):
        Signal("BTC/EUR", 1.0, order_type=OrderType.LIMIT)
    assert Signal("BTC/EUR", 1.0, order_type=OrderType.LIMIT, limit_price=10.0).limit_price == 10.0


def test_timeframe_ms():
    assert timeframe_ms("1h") == 3_600_000
    with pytest.raises(ValueError):
        timeframe_ms("7q")


def test_three_environments_with_own_config(monkeypatch, tmp_path):
    for env in ("dev", "paper", "live"):
        monkeypatch.setenv("TRADY_ENV", env)
        cfg = load_config()
        assert cfg.get("general.environment") == env and cfg.get("live.enabled") is False
    monkeypatch.setenv("TRADY_ENV", "prod")
    with pytest.raises(ConfigError):
        load_config()
    monkeypatch.delenv("TRADY_ENV")
    with pytest.raises(ConfigError):                     # kein stiller Standardwert
        load_config()
    # fehlende oder falsch beschriftete Datei: stoppen statt mit leeren Werten weiterlaufen
    monkeypatch.setenv("TRADY_ENV", "paper")
    monkeypatch.setenv("TRADY_CONFIG_DIR", str(tmp_path))
    with pytest.raises(ConfigError, match="fehlt"):
        load_config()
    (tmp_path / "default.toml").write_text("[general]\ncoins = []\n")
    (tmp_path / "paper.toml").write_text('[general]\nenvironment = "live"\n')
    with pytest.raises(ConfigError, match="erwartet 'paper'"):
        load_config()
    with pytest.raises(ConfigError, match="fehlt"):
        load_config(tmp_path / "gibt_es_nicht.toml")


def test_no_secrets_in_repo_config():
    from trady.core.config import config_dir

    files = sorted(config_dir().glob("*.toml"))
    assert {f.name for f in files} == {"default.toml", "dev.toml", "paper.toml", "live.toml"}
    for f in files:
        text = f.read_text().lower()
        assert "secret" not in text and "api_key" not in text and "postgresql://" not in text
