"""Risikokonfiguration V1.1 final (B) und Datenmodell der Transaktionsdokumentation (I)."""

from dataclasses import replace
from decimal import Decimal as D

import pytest

from trady.core import db
from trady.core.config import Config, load_config
from trady.trading.risk import config as rc
from trady.trading.risk.config import RiskConfig, RiskConfigError


def test_start_values_match_the_bauplan():
    c = RiskConfig.from_config(load_config())
    assert (c.risk_per_trade_swing, c.risk_per_trade_day, c.max_open_risk) == (D("0.005"), D("0.0025"), D("0.015"))
    assert (c.max_committed, c.max_committed_swing, c.max_committed_day) == (D("0.50"), D("0.35"), D("0.15"))
    assert (c.daily_loss, c.weekly_loss, c.drawdown_pause, c.drawdown_flatten) == (D("0.015"), D("0.04"), D("0.10"), D("0.15"))
    assert c.max_cost_share_of_risk == D("0.15") and c.usdc_peg_tolerance == D("0.01")
    assert c.risk_block == ("BTC", "ETH", "XRP")


@pytest.mark.parametrize("env", ["dev", "paper", "live"])
def test_every_environment_starts_with_the_same_limits(env, monkeypatch):
    monkeypatch.setenv("TRADY_ENV", "dev")
    dev = RiskConfig.from_config(load_config())
    monkeypatch.setenv("TRADY_ENV", env)
    assert RiskConfig.from_config(load_config()) == dev


def test_incomplete_or_inconsistent_config_is_refused():
    good = RiskConfig.from_config(load_config())
    data = good.to_dict()
    with pytest.raises(RiskConfigError, match="fehlt"):
        RiskConfig.from_config(Config({}))
    with pytest.raises(RiskConfigError, match="fehlend"):
        RiskConfig.from_dict({k: v for k, v in data.items() if k != "daily_loss"})
    with pytest.raises(RiskConfigError, match="unbekannt"):
        RiskConfig.from_dict({**data, "hebel": "3"})
    for name, value in (("daily_loss", "0"), ("daily_loss", "-0.01"), ("max_committed", "1.5"), ("daily_loss", "abc"),
                        ("daily_loss", float("nan")), ("daily_loss", None), ("trading_capital_eur", "0"),
                        ("daily_loss", "0.05"),              # nicht kleiner als Wochenverlust
                        ("drawdown_pause", "0.15"),          # nicht kleiner als Glattstellen
                        ("risk_per_trade_swing", "0.02"),    # groesser als das offene Gesamtrisiko
                        ("max_committed_swing", "0.6"),      # groesser als insgesamt erlaubt
                        ("risk_block", [])):
        with pytest.raises(RiskConfigError):
            replace(good, **{name: value})


def test_seed_once_then_database_is_the_source(conn):
    cfg = load_config()
    assert rc.seed(conn, cfg) is True and rc.seed(conn, cfg) is False
    assert rc.current(conn) == RiskConfig.from_config(cfg)
    assert conn.execute("SELECT COUNT(*) FROM risk_config_versions").fetchone()[0] == 1
    with pytest.raises(RiskConfigError, match="Keine Risikokonfiguration"):
        rc.current(conn, account_id=0)                      # anderes Konto: keine Grenzen, kein Handel


@pytest.mark.parametrize("actor", ["bot", "system", "agent", "strategy", "learning", "research", "critic", "dashboard", "", "Admin", "root"])
def test_only_a_human_can_change_limits(conn, actor):
    rc.seed(conn, load_config())
    with pytest.raises(RiskConfigError, match="nur ein Mensch"):
        rc.change(conn, "daily_loss", "0.03", actor=actor, reason="mehr Luft")
    assert rc.current(conn).daily_loss == D("0.015")
    row = conn.execute("SELECT payload_json FROM audit_log WHERE event = 'risk_config_change_refused'").fetchone()
    assert row is not None                                  # auch der Versuch steht im Protokoll


def test_human_change_is_validated_versioned_and_logged(conn):
    rc.seed(conn, load_config())
    with pytest.raises(RiskConfigError, match="Grund"):
        rc.change(conn, "daily_loss", "0.01", actor="admin", reason=" ")
    with pytest.raises(RiskConfigError):
        rc.change(conn, "daily_loss", "0.09", actor="admin", reason="zu hoch")        # ueber dem Wochenverlust
    with pytest.raises(RiskConfigError, match="Unbekannte"):
        rc.change(conn, "hebel", "2", actor="admin", reason="nein")
    new = rc.change(conn, "daily_loss", "0.01", actor="admin", reason="vorsichtiger")
    assert new.daily_loss == D("0.01") == rc.current(conn).daily_loss
    rows = conn.execute("SELECT actor, reason FROM risk_config_versions ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("setup", "Startwerte aus der Konfigurationsdatei"), ("admin", "vorsichtiger")]
    log = conn.execute("SELECT actor, payload_json FROM audit_log WHERE event = 'risk_config_changed'").fetchone()
    assert log[0] == "admin" and '"old": "0.015"' in log[1] and '"new": "0.01"' in log[1]


def test_versions_cannot_be_edited_and_a_damaged_row_stops_trading(conn, database):
    import psycopg

    rc.seed(conn, load_config())
    with pytest.raises(db.Error, match="unveraenderbar"):
        conn.execute("UPDATE risk_config_versions SET config_json = '{}'")
    with pytest.raises(db.Error, match="unveraenderbar"):
        conn.execute("DELETE FROM risk_config_versions")
    # jemand umgeht den Trigger (z. B. Datenbank-Administrator): die Pruefsumme faellt auf
    with psycopg.connect(database, autocommit=True) as raw:
        raw.execute("ALTER TABLE risk_config_versions DISABLE TRIGGER USER")
        raw.execute("UPDATE risk_config_versions SET config_json = replace(config_json, '0.015', '0.9')")
    with pytest.raises(RiskConfigError, match="Pruefsumme"):
        rc.current(db.connect())


# --- Transaktionsdokumentation: Datenmodell ------------------------------------

BUY = ("INSERT INTO transactions (account_id, mode, ts, kind, market, asset, qty, price, quote_asset, fee, fee_asset, exchange,"
       " exchange_order_id, exchange_trade_id, strategy, eur_value, eur_rate, eur_rate_source, fee_eur, source, recorded_ts)"
       " VALUES (1, ?, 1000, ?, 'BTC/USDC', 'BTC', ?, 50000, 'USDC', 0.5, 'USDC', 'bitvavo', 'o1', ?, 'sma_trend', 920, 0.92,"
       " 'bitvavo USDC/EUR', 0.46, ?, 1001) RETURNING id")


def test_transactions_hold_everything_the_documentation_needs(conn):
    tid = conn.execute(BUY, ("live", "buy", "0.02", "t1", "exchange_fill")).fetchone()[0]
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tid,)).fetchone()
    assert (row["qty"], row["eur_value"], row["eur_rate"], row["fee_eur"]) == (D("0.02"), D("920"), D("0.92"), D("0.46"))
    assert row["eur_rate_source"] == "bitvavo USDC/EUR" and row["exchange_trade_id"] == "t1" and row["mode"] == "live"
    conn.commit()
    # dieselbe Ausfuehrung der Boerse laesst sich nicht zweimal verbuchen
    with pytest.raises(db.IntegrityError):
        conn.execute(BUY, ("live", "buy", "0.02", "t1", "exchange_fill"))
    conn.execute(BUY, ("paper", "buy", "0.02", "t1", "paper_fill"))               # Paper ist getrennt
    conn.commit()
    for mode, kind, qty, trade, source in (("live", "buy", "0", "t2", "exchange_fill"),       # Menge 0
                                           ("live", "geschenk", "1", "t3", "exchange_fill"),   # unbekannter Vorgang
                                           ("live", "buy", "1", "t4", "paper_fill"),           # Paper-Quelle im Live-Buch
                                           ("demo", "buy", "1", "t5", "exchange_fill")):
        with pytest.raises(db.IntegrityError):
            conn.execute(BUY, (mode, kind, qty, trade, source))
    with pytest.raises(db.IntegrityError):                                         # Kauf ohne Markt und Preis
        conn.execute("INSERT INTO transactions (account_id, mode, ts, kind, asset, qty, exchange, eur_value, eur_rate,"
                     " eur_rate_source, source, recorded_ts) VALUES (1, 'live', 1, 'buy', 'BTC', 1, 'bitvavo', 1, 1, 'x', 'manual', 1)")
    conn.execute("INSERT INTO transactions (account_id, mode, ts, kind, asset, qty, exchange, eur_value, eur_rate,"
                 " eur_rate_source, source, recorded_ts) VALUES (1, 'live', 1, 'deposit', 'EUR', 500, 'bitvavo', 500, 1, 'Euro', 'manual', 1)")
    conn.commit()
    for sql in ("UPDATE transactions SET qty = 1", "DELETE FROM transactions", "TRUNCATE transactions CASCADE"):
        with pytest.raises(db.Error, match="unveraenderbar"):
            conn.execute(sql)


def test_lots_link_sales_to_purchases_and_are_immutable(conn):
    buy = conn.execute(BUY, ("live", "buy", "0.02", "b1", "exchange_fill")).fetchone()[0]
    sell = conn.execute(BUY, ("live", "sell", "0.02", "s1", "exchange_fill")).fetchone()[0]
    lot = ("INSERT INTO transaction_lots (account_id, mode, asset, buy_tx_id, sell_tx_id, qty, cost_eur, proceeds_eur,"
           " acquired_ts, disposed_ts, holding_days) VALUES (1, 'live', 'BTC', ?, ?, ?, 920, 950, ?, ?, 3)")
    conn.execute(lot, (buy, sell, "0.02", 1000, 1000 + 3 * 86_400_000))
    conn.commit()
    with pytest.raises(db.IntegrityError):
        conn.execute(lot, (buy, sell, "0.02", 2000, 1000))                         # verkauft vor gekauft
    with pytest.raises(db.IntegrityError):
        conn.execute(lot, (buy, 999_999, "0.02", 1000, 2000))                      # Verkauf gibt es nicht
    with pytest.raises(db.Error, match="unveraenderbar"):
        conn.execute("UPDATE transaction_lots SET cost_eur = 0")
    assert conn.execute("SELECT COUNT(*) FROM transaction_lots").fetchone()[0] == 1
