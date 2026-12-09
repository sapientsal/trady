"""Datenbank (SQLite). Jede fachliche Tabelle traegt eine Konto-ID (Bauplan 2).

Das Protokoll (``audit_log``) und das Trade-Tagebuch sind unveraenderbar:
Trigger verhindern UPDATE und DELETE.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DEFAULT_ACCOUNT_ID = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    base_currency TEXT NOT NULL DEFAULT 'EUR',
    created_ts INTEGER NOT NULL
);

-- Marktdaten gehoeren keinem Konto, sie werden einmal zentral gehalten.
CREATE TABLE IF NOT EXISTS candles (
    exchange TEXT NOT NULL,
    market TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    ts INTEGER NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL,
    PRIMARY KEY (exchange, market, timeframe, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS data_quality_reports (
    id INTEGER PRIMARY KEY,
    exchange TEXT NOT NULL,
    market TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    created_ts INTEGER NOT NULL,
    ok INTEGER NOT NULL,
    report_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS spread_samples (
    id INTEGER PRIMARY KEY,
    exchange TEXT NOT NULL,
    market TEXT NOT NULL,
    ts INTEGER NOT NULL,
    bid REAL NOT NULL,
    ask REAL NOT NULL,
    depth_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_spread_market_ts ON spread_samples (exchange, market, ts);

-- Signale entstehen einmal zentral (ohne Konto), die Ausfuehrung laeuft pro Konto.
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    strategy TEXT NOT NULL,
    market TEXT NOT NULL,
    target_weight REAL NOT NULL,
    order_type TEXT NOT NULL,
    limit_price REAL,
    reason TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}',
    mode TEXT NOT NULL            -- backtest | paper | live
);
CREATE INDEX IF NOT EXISTS idx_signals_ts ON signals (ts);

CREATE TABLE IF NOT EXISTS capital_pots (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    name TEXT NOT NULL,           -- swing | daytrading
    capital REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'EUR',
    updated_ts INTEGER NOT NULL,
    UNIQUE (account_id, name)
);

CREATE TABLE IF NOT EXISTS risk_limits (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    pot TEXT NOT NULL,
    name TEXT NOT NULL,
    value REAL NOT NULL,
    updated_ts INTEGER NOT NULL,
    UNIQUE (account_id, pot, name)
);

-- Zustand des Risk Managers (Notabschaltung, Tages-Stopps). Ueberlebt Neustarts.
CREATE TABLE IF NOT EXISTS risk_state (
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_ts INTEGER NOT NULL,
    PRIMARY KEY (account_id, key)
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    client_order_id TEXT NOT NULL UNIQUE,   -- vom Bot vergeben, verhindert Doppel-Orders
    signal_id INTEGER REFERENCES signals(id),
    ts INTEGER NOT NULL,
    strategy TEXT NOT NULL,
    market TEXT NOT NULL,
    side TEXT NOT NULL,
    order_type TEXT NOT NULL,
    qty REAL NOT NULL,             -- Stueckzahl (bei Market-Kauf nach Betrag: Schaetzung)
    notional REAL NOT NULL DEFAULT 0,   -- Market-Kauf: Betrag in Quote-Waehrung
    limit_price REAL,
    expected_price REAL,
    status TEXT NOT NULL,          -- new | filled | partially_filled | missed | rejected | cancelled
    mode TEXT NOT NULL,            -- backtest | paper | live
    pot TEXT NOT NULL DEFAULT '',
    timeframe TEXT NOT NULL DEFAULT '',
    ttl INTEGER NOT NULL DEFAULT 1,
    reason TEXT NOT NULL DEFAULT '',
    exchange_order_id TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_account_ts ON orders (account_id, ts);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    order_id INTEGER REFERENCES orders(id),
    ts INTEGER NOT NULL,
    strategy TEXT NOT NULL,
    market TEXT NOT NULL,
    side TEXT NOT NULL,
    qty REAL NOT NULL,
    price REAL NOT NULL,
    expected_price REAL NOT NULL,  -- Drift-Ueberwachung
    fee REAL NOT NULL,
    fee_currency TEXT NOT NULL,
    mode TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trades_account_ts ON trades (account_id, ts);

CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    strategy TEXT NOT NULL,
    market TEXT NOT NULL,
    qty REAL NOT NULL,
    avg_price REAL NOT NULL,       -- Einstand je Stueck inklusive Gebuehren
    mode TEXT NOT NULL,
    updated_ts INTEGER NOT NULL,
    entry_ts INTEGER NOT NULL DEFAULT 0,
    qty_bought REAL NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    qty_sold REAL NOT NULL DEFAULT 0,
    proceeds REAL NOT NULL DEFAULT 0,
    entry_reason TEXT NOT NULL DEFAULT '',
    entry_signal_id INTEGER,
    entry_phase TEXT,
    stop_price REAL,               -- Stop-Loss, der an der Boerse liegt
    UNIQUE (account_id, strategy, market, mode)
);

-- Kapital je Strategie ("Scheibe"): eigenes Cash, eigene Positionen.
CREATE TABLE IF NOT EXISTS sleeves (
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    strategy TEXT NOT NULL,
    mode TEXT NOT NULL,            -- paper | live
    pot TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    allocated REAL NOT NULL,       -- zugeteiltes Startkapital (Quote-Waehrung)
    cash REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    updated_ts INTEGER NOT NULL,
    PRIMARY KEY (account_id, strategy, mode)
);

CREATE TABLE IF NOT EXISTS equity_snapshots (
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    strategy TEXT NOT NULL,
    mode TEXT NOT NULL,
    ts INTEGER NOT NULL,
    equity REAL NOT NULL,          -- Quote-Waehrung
    PRIMARY KEY (account_id, strategy, mode, ts)
) WITHOUT ROWID;

-- Eigenes Kontobuch der Paper-Boerse, damit der Abgleich etwas zum Abgleichen hat.
CREATE TABLE IF NOT EXISTS paper_balances (
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    asset TEXT NOT NULL,
    amount REAL NOT NULL,
    PRIMARY KEY (account_id, asset)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    kind TEXT NOT NULL,            -- trade | fehler | stopp | alarm | bericht | info
    text TEXT NOT NULL,
    delivered INTEGER NOT NULL,    -- 1 = per Telegram zugestellt
    error TEXT
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_ts INTEGER NOT NULL
);

-- Trade-Tagebuch: jeder abgeschlossene Trade mit Begruendung (Bauplan 7).
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    ts INTEGER NOT NULL,
    strategy TEXT NOT NULL,
    market TEXT NOT NULL,
    mode TEXT NOT NULL,
    entry_ts INTEGER NOT NULL,
    exit_ts INTEGER,
    entry_price REAL NOT NULL,
    exit_price REAL,
    qty REAL NOT NULL,
    pnl REAL,
    pnl_pct REAL,
    signal_reason TEXT NOT NULL DEFAULT '',
    exit_reason TEXT NOT NULL DEFAULT '',
    signal_id INTEGER,
    market_phase TEXT,
    agent_opinion_json TEXT NOT NULL DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_journal_account_ts ON journal (account_id, ts);

CREATE TABLE IF NOT EXISTS agent_evaluations (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    agent TEXT NOT NULL,
    signal_id INTEGER REFERENCES signals(id),
    verdict TEXT NOT NULL,
    importance REAL,
    reasoning TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    cost_usd REAL NOT NULL DEFAULT 0
);

-- Anmeldung am Dashboard. Rollen von Anfang an (in V1 nur admin).
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,       -- scrypt, nie das Passwort selbst
    salt TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'admin',
    created_ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,       -- nur der Hash; der Token selbst liegt allein im Browser
    user_id INTEGER NOT NULL REFERENCES users(id),
    csrf TEXT NOT NULL,
    expires_ts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS login_attempts (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    username TEXT NOT NULL,
    ok INTEGER NOT NULL
);

-- Kapitalverschiebungen zwischen Strategien (Lernkreislauf Stufe 1). Summe je Vorgang = 0.
CREATE TABLE IF NOT EXISTS capital_transfers (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    mode TEXT NOT NULL,
    ts INTEGER NOT NULL,
    strategy TEXT NOT NULL,
    amount REAL NOT NULL,              -- positiv = Zufluss
    reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_capital_transfers ON capital_transfers (account_id, mode, strategy, ts);

-- Vorschlaege des Lernkreislaufs (Stufe 2). Nichts davon wirkt ohne bestandenen Test.
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    ts INTEGER NOT NULL,
    kind TEXT NOT NULL,                -- parameter | strategie
    strategy TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,              -- offen | im_test | bestanden | verworfen | uebernommen
    result_json TEXT NOT NULL DEFAULT '{}',
    decided_by TEXT,
    decided_ts INTEGER
);

-- Jeder Aufruf eines Sprachmodells mit Kosten (Bauplan 8: API-Kosten pro Tag mitloggen).
CREATE TABLE IF NOT EXISTS agent_costs (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    agent TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_agent_costs_ts ON agent_costs (ts);

-- Gelesene Nachrichten. Jede Meldung wird nur einmal bewertet.
CREATE TABLE IF NOT EXISTS news_items (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    kind TEXT NOT NULL,                 -- 'krypto' oder 'makro'
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    hash TEXT NOT NULL UNIQUE,
    rated INTEGER NOT NULL DEFAULT 0,
    coin TEXT,
    sentiment TEXT,
    importance REAL
);
CREATE INDEX IF NOT EXISTS idx_news_items_ts ON news_items (kind, ts);

-- Ereignisse des Makro-Agenten. confirmed = von zwei unabhaengigen Quellen gemeldet.
CREATE TABLE IF NOT EXISTS macro_events (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    topic TEXT NOT NULL,
    direction TEXT NOT NULL,
    importance REAL NOT NULL,
    recommendation TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    sources_json TEXT NOT NULL DEFAULT '[]',
    confirmed INTEGER NOT NULL DEFAULT 0
);

-- Jeder Backtest-Lauf zaehlt als Versuch (Bauplan 5: Zahl der Versuche mitzaehlen).
CREATE TABLE IF NOT EXISTS experiments (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    strategy TEXT NOT NULL,
    params_json TEXT NOT NULL,
    variant_key TEXT NOT NULL,     -- Strategie + Parameter + Maerkte + Zeitrahmen
    kind TEXT NOT NULL,            -- backtest | walkforward | holdout
    data_from INTEGER,
    data_to INTEGER,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    flags_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_experiments_variant ON experiments (variant_key);

-- Der unberuehrte Datensatz darf je Strategie genau einmal benutzt werden.
CREATE TABLE IF NOT EXISTS holdout_usage (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    strategy TEXT NOT NULL UNIQUE,
    variant_key TEXT NOT NULL,
    holdout_from INTEGER NOT NULL,
    holdout_to INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);

-- Unveraenderbares Protokoll fuer Orders und Einstellungsaenderungen.
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    ts INTEGER NOT NULL,
    account_id INTEGER,
    actor TEXT NOT NULL,
    event TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log ist unveraenderbar'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log ist unveraenderbar'); END;
CREATE TRIGGER IF NOT EXISTS trades_no_update BEFORE UPDATE ON trades
BEGIN SELECT RAISE(ABORT, 'trades sind unveraenderbar'); END;
CREATE TRIGGER IF NOT EXISTS trades_no_delete BEFORE DELETE ON trades
BEGIN SELECT RAISE(ABORT, 'trades sind unveraenderbar'); END;
CREATE TRIGGER IF NOT EXISTS journal_no_update BEFORE UPDATE ON journal
BEGIN SELECT RAISE(ABORT, 'journal ist unveraenderbar'); END;
CREATE TRIGGER IF NOT EXISTS journal_no_delete BEFORE DELETE ON journal
BEGIN SELECT RAISE(ABORT, 'journal ist unveraenderbar'); END;
CREATE TRIGGER IF NOT EXISTS holdout_no_update BEFORE UPDATE ON holdout_usage
BEGIN SELECT RAISE(ABORT, 'holdout_usage ist unveraenderbar'); END;
CREATE TRIGGER IF NOT EXISTS holdout_no_delete BEFORE DELETE ON holdout_usage
BEGIN SELECT RAISE(ABORT, 'holdout_usage ist unveraenderbar'); END;
"""


def now_ms() -> int:
    return int(time.time() * 1000)


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Oeffnet die Datenbank und legt Schema und Standardkonto an."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)      # Bot und Dashboard teilen sich die Datei
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.execute(
        "INSERT OR IGNORE INTO accounts (id, name, base_currency, created_ts) VALUES (?, 'eigenes Konto', 'EUR', ?)",
        (DEFAULT_ACCOUNT_ID, now_ms()),
    )
    conn.commit()
    return conn


def kv_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO kv (key, value, updated_ts) VALUES (?, ?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_ts = excluded.updated_ts",
        (key, value, now_ms()),
    )
    conn.commit()


def audit(
    conn: sqlite3.Connection,
    event: str,
    payload: dict[str, Any] | None = None,
    *,
    actor: str = "system",
    account_id: int | None = None,
    ts: int | None = None,
) -> int:
    """Schreibt einen unveraenderbaren Protokolleintrag."""
    cur = conn.execute(
        "INSERT INTO audit_log (ts, account_id, actor, event, payload_json) VALUES (?, ?, ?, ?, ?)",
        (ts if ts is not None else now_ms(), account_id, actor, event, json.dumps(payload or {}, sort_keys=True)),
    )
    conn.commit()
    return int(cur.lastrowid)
