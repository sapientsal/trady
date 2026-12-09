"""Transaktionsbuch (Bauplan I): aus bestaetigten Ausfuehrungen, einmal je Ausfuehrung, Zuordnung nach
Anschaffungsreihenfolge, Euro-Gegenwert mit Kursquelle."""

from decimal import Decimal as D

import pytest

from trady.trading.ledger import DAY_MS, LedgerError, book_fill, eur_rate_for

M = "BTC/EUR"


def fill(conn, side, qty, price, fee, ts, trade, mode="paper", market=M, rate=D(1), source="Euro-Markt"):
    out = book_fill(conn, mode=mode, exchange="paper", market=market, side=side, qty=D(qty), price=D(price),
                    fee=D(fee), fee_currency=market.split("/")[1], ts=ts, exchange_order_id="x1",
                    exchange_trade_id=trade, client_order_id="c1", strategy="sma_trend", eur_rate=rate,
                    eur_rate_source=source)
    conn.commit()
    return out


def lots(conn):
    return conn.execute("SELECT buy_tx_id, sell_tx_id, qty, cost_eur, proceeds_eur, holding_days FROM transaction_lots"
                        " ORDER BY id").fetchall()


def test_sale_is_matched_first_in_first_out_with_holding_days(conn):
    b1 = fill(conn, "buy", "1", "100", "0.25", 0, "f1").tx_id
    b2 = fill(conn, "buy", "1", "200", "0.5", DAY_MS, "f2").tx_id
    s = fill(conn, "sell", "1.5", "300", "1.5", 10 * DAY_MS, "f3")
    assert s.unmatched == 0
    rows = lots(conn)
    assert [(r[0], r[2], r[5]) for r in rows] == [(b1, D("1"), 10), (b2, D("0.5"), 9)]
    assert rows[0][3] == D("100.25") and rows[1][3] == D("100.25")          # Anteil Kaufwert plus Gebuehr
    assert rows[0][4] + rows[1][4] == D("448.5")                            # Erloes minus Verkaufsgebuehr
    # der Rest des zweiten Kaufs wird beim naechsten Verkauf zugeordnet
    fill(conn, "sell", "0.5", "300", "0", 11 * DAY_MS, "f4")
    assert lots(conn)[-1][0] == b2 and lots(conn)[-1][2] == D("0.5")


def test_same_fill_is_booked_once(conn):
    assert fill(conn, "buy", "1", "100", "0", 0, "f1").tx_id is not None
    assert fill(conn, "buy", "1", "100", "0", 0, "f1").tx_id is None
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1


def test_paper_and_live_are_separate_and_dev_keeps_no_book(conn):
    fill(conn, "buy", "1", "100", "0", 0, "f1", mode="paper")
    assert fill(conn, "sell", "1", "100", "0", 1, "f2", mode="live").unmatched == D("1")
    assert fill(conn, "buy", "1", "100", "0", 0, "f3", mode="dev").tx_id is None
    assert conn.execute("SELECT mode, source FROM transactions ORDER BY id").fetchall() == [
        ("paper", "paper_fill"), ("live", "exchange_fill")]


def test_unmatched_sale_is_recorded_not_hidden(conn):
    out = fill(conn, "sell", "2", "100", "0", 0, "f1")
    assert out.unmatched == D("2")
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'ledger_unmatched_sale'").fetchone()[0] == 1


def test_usdc_market_needs_a_euro_rate(conn):
    assert eur_rate_for("EUR", None) == (D(1), "Euro-Markt")
    assert eur_rate_for("USDC", D("0.92")) == (D("0.92"), "bitvavo USDC/EUR")
    with pytest.raises(LedgerError):
        eur_rate_for("USDC", None)
    out = fill(conn, "buy", "1", "100", "0.1", 0, "f1", market="BTC/USDC", rate=D("0.92"), source="bitvavo USDC/EUR")
    row = conn.execute("SELECT eur_value, fee_eur, eur_rate_source FROM transactions WHERE id = ?", (out.tx_id,)).fetchone()
    assert tuple(row) == (D("92.00"), D("0.092"), "bitvavo USDC/EUR")
