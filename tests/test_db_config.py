import sqlite3

import pytest

from trady.core import db
from trady.core.config import load_config
from trady.core.models import OrderType, Signal, timeframe_ms

ACCOUNT_TABLES = ["orders", "trades", "positions", "journal", "risk_limits", "capital_pots"]


def test_schema_creates_default_account():
    conn = db.connect()
    rows = conn.execute("SELECT id, base_currency FROM accounts").fetchall()
    assert [(r["id"], r["base_currency"]) for r in rows] == [(1, "EUR")]


@pytest.mark.parametrize("table", ACCOUNT_TABLES)
def test_every_account_table_has_account_id(table):
    conn = db.connect()
    cols = {r["name"]: r for r in conn.execute(f"PRAGMA table_info({table})")}
    assert "account_id" in cols and cols["account_id"]["notnull"] == 1


def test_connect_is_idempotent(tmp_path):
    path = tmp_path / "sub" / "t.sqlite"
    db.connect(path).close()
    conn = db.connect(path)
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1


def test_audit_log_is_append_only():
    conn = db.connect()
    row_id = db.audit(conn, "setting_changed", {"key": "x", "old": 1, "new": 2}, actor="admin")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE audit_log SET event = 'x' WHERE id = ?", (row_id,))
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM audit_log WHERE id = ?", (row_id,))
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 1


def test_client_order_id_is_unique():
    conn = db.connect()
    sql = (
        "INSERT INTO orders (account_id, client_order_id, ts, strategy, market, side, order_type, qty, status, mode)"
        " VALUES (1, 'abc', 0, 's', 'BTC/EUR', 'buy', 'market', 1, 'new', 'paper')"
    )
    conn.execute(sql)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(sql)


def test_default_config_values():
    cfg = load_config()
    assert cfg.get("general.coins") == ["BTC", "ETH", "XRP"]
    assert cfg.get("fees.USDC.taker") == 0.0005
    assert cfg.get("fees.EUR.taker") == 0.0025
    assert cfg.get("data.holdout_months") == 6
    assert cfg.get("gibt.es.nicht", "x") == "x"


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


def test_no_secrets_in_repo_config():
    text = open(load_config.__globals__["DEFAULT_CONFIG"]).read().lower()
    assert "secret" not in text and "api_key" not in text
