"""Transaktionsdokumentation nach Bauplan V1.1 final, I. Nur Dokumentation, keine steuerliche Bewertung.

* Quelle sind bestaetigte Ausfuehrungen der Boerse (``osm_fills``). Jede Ausfuehrung steht genau einmal im Buch
  (eindeutig je Ausfuehrungs-ID), Eintraege sind unveraenderlich (Datenbank-Trigger).
* Je Vorgang: Zeit UTC, Markt, Richtung, Menge, Preis, Gebuehr mit Waehrung, Order- und Ausfuehrungs-ID, Strategie,
  Konto, Euro-Gegenwert mit Kurs und Kursquelle.
* Verkaeufe werden Kaeufen nach Anschaffungsreihenfolge (zuerst gekauft, zuerst verkauft) zugeordnet, mit Datum und
  Haltedauer. Anschaffungskosten eines Teils = sein Anteil am Kaufwert plus Kaufgebuehr; Erloes = sein Anteil am
  Verkaufswert minus Verkaufsgebuehr (beides in Euro).
* Paper-Trades stehen getrennt (``mode``). Die Umgebung ``dev`` fuehrt kein Buch.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from trady.core.db import DEFAULT_ACCOUNT_ID, Connection, audit, now_ms
from trady.core.money import ONE, ZERO, dec

DAY_MS = 86_400_000


class LedgerError(RuntimeError):
    pass


@dataclass(frozen=True)
class Booked:
    tx_id: int | None            # None: Ausfuehrung stand schon im Buch
    unmatched: Decimal = ZERO    # Verkaufsmenge ohne Kauf im Buch (z. B. Coins, die nicht der Bot gekauft hat)


def eur_rate_for(quote: str, usdc_eur: Decimal | None) -> tuple[Decimal, str]:
    """Kurs Quote-Waehrung -> Euro und seine Quelle. Ohne Kurs kein Eintrag: lieber anhalten als raten."""
    if quote == "EUR":
        return ONE, "Euro-Markt"
    if quote == "USDC":
        if usdc_eur is None or usdc_eur <= 0:
            raise LedgerError("Kein USDC/EUR-Kurs fuer den Euro-Gegenwert bekannt")
        return dec(usdc_eur), "bitvavo USDC/EUR"
    raise LedgerError(f"Keine Euro-Umrechnung fuer {quote}")


def book_fill(conn: Connection, *, mode: str, exchange: str, market: str, side: str, qty: Decimal, price: Decimal,
              fee: Decimal, fee_currency: str, ts: int, exchange_order_id: str | None, exchange_trade_id: str,
              client_order_id: str, strategy: str, eur_rate: Decimal, eur_rate_source: str,
              account_id: int = DEFAULT_ACCOUNT_ID) -> Booked:
    """Bucht eine bestaetigte Ausfuehrung. Schreibt nichts in ``dev``. Committet nicht selbst."""
    if mode == "dev":
        return Booked(None)
    if mode not in ("paper", "live"):
        raise LedgerError(f"Unbekannter Modus {mode!r}")
    if side not in ("buy", "sell"):
        raise LedgerError(f"Unbekannte Richtung {side!r}")
    base, quote = market.split("/")
    qty, price, fee, eur_rate = dec(qty), dec(price), dec(fee), dec(eur_rate)
    if fee_currency != quote:
        raise LedgerError(f"Gebuehr in {fee_currency}, erwartet {quote}: Umrechnung nicht vorgesehen")
    row = conn.execute(
        "INSERT INTO transactions (account_id, mode, ts, kind, market, asset, qty, price, quote_asset, fee, fee_asset,"
        " exchange, exchange_order_id, exchange_trade_id, client_order_id, strategy, eur_value, eur_rate,"
        " eur_rate_source, fee_eur, source, recorded_ts)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (account_id, mode, exchange, exchange_trade_id) WHERE exchange_trade_id IS NOT NULL DO NOTHING"
        " RETURNING id",
        (account_id, mode, ts, side, market, base, qty, price, quote, fee, fee_currency, exchange, exchange_order_id,
         exchange_trade_id, client_order_id, strategy, qty * price * eur_rate, eur_rate, eur_rate_source,
         fee * eur_rate, "paper_fill" if mode == "paper" else "exchange_fill", now_ms())).fetchone()
    if row is None:
        return Booked(None)
    tx_id = int(row[0])
    if side == "buy":
        return Booked(tx_id)
    return Booked(tx_id, _match(conn, account_id, mode, base, tx_id, qty, ts, (qty * price - fee) * eur_rate))


def _match(conn: Connection, account_id: int, mode: str, asset: str, sell_id: int, qty: Decimal, ts: int,
           proceeds_eur: Decimal) -> Decimal:
    left = qty
    buys = conn.execute(
        "SELECT t.id, t.ts, t.qty, t.eur_value, t.fee_eur, COALESCE((SELECT SUM(l.qty) FROM transaction_lots l"
        " WHERE l.buy_tx_id = t.id), 0) AS used FROM transactions t WHERE t.account_id = ? AND t.mode = ?"
        " AND t.kind = 'buy' AND t.asset = ? ORDER BY t.ts, t.id", (account_id, mode, asset)).fetchall()
    for b in buys:
        if left <= 0:
            break
        free = dec(b["qty"]) - dec(b["used"])
        if free <= 0:
            continue
        part = min(free, left)
        cost = (dec(b["eur_value"]) + dec(b["fee_eur"])) * part / dec(b["qty"])
        conn.execute(
            "INSERT INTO transaction_lots (account_id, mode, asset, buy_tx_id, sell_tx_id, qty, cost_eur, proceeds_eur,"
            " acquired_ts, disposed_ts, holding_days) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (account_id, mode, asset, b["id"], sell_id, part, cost, max(ZERO, proceeds_eur * part / qty), b["ts"], ts,
             (ts - int(b["ts"])) // DAY_MS))
        left -= part
    if left > 0:
        audit(conn, "ledger_unmatched_sale", {"asset": asset, "qty": left, "sell_tx": sell_id}, actor="ledger",
              account_id=account_id)
    return left
