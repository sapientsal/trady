"""Order State Manager nach Bauplan V1.1 final, H.

Einziger Weg zur Boerse. Regeln:

* Zustaende je Order: erstellt, gesendet, bestaetigt, teilweise ausgefuehrt, ausgefuehrt, storniert, abgelehnt,
  unbekannt (``created``, ``sent``, ``acknowledged``, ``partially_filled``, ``filled``, ``cancelled``, ``rejected``,
  ``unknown``). Jeder Uebergang steht unveraenderlich in ``osm_events``.
* Eine Warteschlange: gesendet wird nur unter einer Datenbanksperre, also von genau einem Prozess.
* Die eigene Order-ID (UUID, aus dem Anlass abgeleitet) wird gespeichert, BEVOR gesendet wird. Derselbe Anlass
  ergibt dieselbe ID und keine zweite Order.
* Vor dem Senden wird der Zustand ``sent`` gespeichert. Nach einem Timeout oder Absturz heisst die Order
  ``unknown``; der Bot fragt mit der eigenen ID nach und sendet nie blind neu. Kennt die Boerse die Order auch nach
  der Wartezeit nicht, ist sie nie angekommen: ``rejected``. Eine neue Entscheidung bekommt eine neue ID.
* ``unknown`` (und ``sent``) blockiert den Markt bis zur Klaerung.
* Position = Summe der bestaetigten Ausfuehrungen; jede Ausfuehrungs-ID zaehlt einmal.
* Vor jedem Senden wird das dauerhafte Stopp-Kennzeichen gelesen; nicht lesbar heisst nicht senden. Waehrend
  Pause oder Glattstellung gehen nur Stops (Schutz der Positionen) und Orders der Glattstellung raus.
* Gewichtspunkte: normale Orders lassen eine Reserve fuer Stornieren und Stops.
* Fehlerbremse (keine Risikogrenze): mehr als ``max_orders_per_minute`` gesendete Orders in 60 Sekunden heisst
  Programmfehler. Dann Pause und Meldung. Stops und Orders der Glattstellung zaehlen mit, werden aber nie blockiert.
* Hoechstens ein aktiver Stop je Position (Strategie und Markt).
* Offene Verkaufsorders uebersteigen nie die gehaltene Menge: je Strategie die eigene Position, bei der
  Glattstellung der Bestand an der Boerse. Sonst wird die Order nicht gesendet: Pause und Meldung.
* Abgleich nach jedem Neustart und regelmaessig: die Boerse ist die Wahrheit. Bei Abweichung Pause und Alarm.
"""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Iterator

from trady.core import db
from trady.core.db import DEFAULT_ACCOUNT_ID, Connection, audit
from trady.core.models import Side
from trady.core.money import ZERO, dec
from trady.trading.exchange.venue import (
    AWAITING_TRIGGER, CANCELED, EXPIRED, FILLED, NEW, PARTIAL, Venue, VenueOrder, VenueRateLimited, VenueRejected,
    VenueTimeout, VenueUnavailable)

NAMESPACE = uuid.UUID("5d4c8a52-6b0e-4f63-9a2c-7f1e3b9d2a10")      # fest: dieselbe ID fuer denselben Anlass
QUEUE_LOCK = 724_000_910
STATES = ("created", "sent", "acknowledged", "partially_filled", "filled", "cancelled", "rejected", "unknown")
OPEN = ("acknowledged", "partially_filled")
FINAL = ("filled", "cancelled", "rejected")
NEVER_ARRIVED = "nie angekommen"              # Vermerk: die Boerse hat die Order nie gesehen (keine Ablehnung)
PRIORITY = ("stop", "flatten")                    # duerfen in Pause und Glattstellung raus, nutzen die Reserve
LEVELS = ("none", "pause", "flatten")


class QueueBusy(RuntimeError):
    """Ein anderer Prozess sendet gerade. Es gibt nur eine Warteschlange."""


class OsmError(RuntimeError):
    """Unerwarteter Zustand im Order State Manager. Wird gemeldet, nie verschluckt."""


@dataclass(frozen=True)
class OrderSpec:
    """Was gesendet werden soll. ``key`` kennzeichnet den Anlass (z. B. Nummer der Entscheidung)."""

    strategy: str
    market: str
    side: Side
    order_type: str                    # market | limit | stopLoss
    purpose: str                       # entry | exit | stop | flatten
    key: str
    qty: Decimal | None = None
    amount_quote: Decimal | None = None
    limit_price: Decimal | None = None
    trigger_price: Decimal | None = None
    decision_id: int | None = None
    expected_price: Decimal | None = None      # Kurs bei der Entscheidung (Drift-Ueberwachung)
    stop_price: Decimal | None = None          # geplanter Stop eines Einstiegs


def discard_stale_orders(conn: Connection, account_id: int, reason: str, *, market: str | None = None,
                         purposes: tuple[str, ...] = ("flatten", "stop")) -> list[int]:
    """Verwirft wartende (nie gesendete) Orders, die ihren Anlass ueberlebt haben (P3-N02): Verkaufsorders der
    Notabschaltung und Stops, zu denen es keine Position mehr gibt. Sie wuerden sonst spaeter, nach der Freigabe, den
    naechsten Kauf in diesem Markt verkaufen. Ein wartender Stop MIT Position bleibt. Liefert die verworfenen IDs."""
    rows = conn.execute(
        "SELECT o.id, o.mode, o.strategy, o.market, o.purpose, COALESCE((SELECT SUM(CASE WHEN x.side = 'buy' THEN f.qty"
        " ELSE -f.qty END) FROM osm_fills f JOIN osm_orders x ON x.id = f.order_id WHERE x.account_id = o.account_id"
        " AND x.mode = o.mode AND x.strategy = o.strategy AND x.market = o.market), 0) AS held FROM osm_orders o"
        " WHERE o.account_id = ? AND o.state = 'created' AND o.purpose = ANY(?) AND (?::text IS NULL OR o.market = ?::text)"
        " ORDER BY o.id", (account_id, list(purposes), market, market)).fetchall()
    done = []
    now = db.now_ms()
    for row in rows:
        if row["purpose"] == "stop" and dec(row["held"]) > 0:
            continue
        conn.execute("UPDATE osm_orders SET state = 'cancelled', updated_ts = ? WHERE id = ? AND state = 'created'",
                     (now, row["id"]))
        conn.execute("INSERT INTO osm_events (account_id, order_id, ts, from_state, to_state, detail)"
                     " VALUES (?, ?, ?, 'created', 'cancelled', ?)", (account_id, row["id"], now, reason[:300]))
        done.append(int(row["id"]))
    conn.commit()
    if done:
        audit(conn, "osm_stale_order_discarded", {"orders": done, "reason": reason[:300]}, actor="osm",
              account_id=account_id)
    return done


class StopFlags:
    """Dauerhaftes Stopp-Kennzeichen der Notabschaltung. Der letzte Eintrag gilt."""

    def __init__(self, conn: Connection, account_id: int = DEFAULT_ACCOUNT_ID) -> None:
        self.conn, self.account_id = conn, account_id

    def level(self) -> str:
        row = self.conn.execute("SELECT level FROM stop_flags WHERE account_id = ? ORDER BY id DESC LIMIT 1",
                                (self.account_id,)).fetchone()
        return "none" if row is None else row[0]

    def set(self, level: str, *, actor: str, reason: str) -> None:
        if level not in LEVELS:
            raise ValueError(f"Unbekannte Stufe {level!r}")
        if level == "pause" and self.level() == "flatten":
            # Ein Kennzeichen wird nur angehoben. Eine laufende Glattstellung auf Pause zu senken hiesse, die weiteren
            # Versuche abzubrechen (Bauplan H); senken kann nur die Freigabe durch einen Menschen (P3-F08).
            audit(self.conn, "stop_flag_kept", {"kept": "flatten", "asked": level, "reason": reason}, actor=actor,
                  account_id=self.account_id)
            return
        self.conn.execute("INSERT INTO stop_flags (account_id, ts, level, actor, reason) VALUES (?, ?, ?, ?, ?)",
                          (self.account_id, db.now_ms(), level, actor, reason))
        self.conn.commit()
        if level == "none":
            # Freigabe: was die Notabschaltung an wartenden Orders hinterlassen hat, gilt nicht mehr (P3-N02)
            discard_stale_orders(self.conn, self.account_id, "Freigabe: wartende Order der Notabschaltung verworfen")
        audit(self.conn, "stop_flag", {"level": level, "reason": reason}, actor=actor, account_id=self.account_id)


def client_order_id(account_id: int, mode: str, spec: OrderSpec) -> str:
    raw = f"{account_id}|{mode}|{spec.strategy}|{spec.market}|{spec.side.value}|{spec.purpose}|{spec.key}"
    return str(uuid.uuid5(NAMESPACE, raw))


class OrderStateManager:
    def __init__(self, conn: Connection, venue: Venue, *, mode: str, operator_id: int,
                 account_id: int = DEFAULT_ACCOUNT_ID, clock: Callable[[], int] | None = None,
                 max_orders_per_minute: int, grace_ms: int = 60_000, weight_reserve: int = 200,
                 alert: Callable[[str], None] | None = None) -> None:
        if not isinstance(operator_id, int) or operator_id <= 0:
            raise ValueError("operator_id muss eine positive Zahl sein (Bitvavo: Pflicht bei jeder Handelsanfrage)")
        if isinstance(max_orders_per_minute, bool) or not isinstance(max_orders_per_minute, int) or max_orders_per_minute <= 0:
            raise ValueError("max_orders_per_minute muss eine positive ganze Zahl sein")
        self.max_orders_per_minute = max_orders_per_minute
        self._brake_reported_at: int | None = None
        self._held_back: set[int] = set()
        self.conn, self.venue, self.mode, self.operator_id = conn, venue, mode, operator_id
        self.account_id = account_id
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.grace_ms, self.weight_reserve = grace_ms, weight_reserve
        self.alert = alert or (lambda text: None)
        self.flags = StopFlags(conn, account_id)

    # -- Speicher -----------------------------------------------------------------------

    def _row(self, oid: int):
        row = self.conn.execute("SELECT * FROM osm_orders WHERE id = ?", (oid,)).fetchone()
        if row is None:
            raise OsmError(f"Order {oid} gibt es nicht")
        return row

    def _orders(self, states: tuple[str, ...]) -> list:
        return self.conn.execute(
            "SELECT * FROM osm_orders WHERE account_id = ? AND mode = ? AND state = ANY(?) ORDER BY id",
            (self.account_id, self.mode, list(states))).fetchall()

    def _move(self, row, to: str, detail: str = "", *, error: str | None = None, filled: Decimal | None = None) -> None:
        if to not in STATES:
            raise OsmError(f"Unbekannter Zustand {to!r}")
        if row["state"] == to and filled is None:
            return
        now = self.clock()
        self.conn.execute("UPDATE osm_orders SET state = ?, updated_ts = ?, error = COALESCE(?, error),"
                          " filled = COALESCE(?, filled) WHERE id = ?", (to, now, error, filled, row["id"]))
        if row["state"] != to:
            self.conn.execute("INSERT INTO osm_events (account_id, order_id, ts, from_state, to_state, detail)"
                              " VALUES (?, ?, ?, ?, ?, ?)", (self.account_id, row["id"], now, row["state"], to, detail))
        self.conn.commit()

    def submit(self, spec: OrderSpec) -> int:
        """Speichert die Order mit eigener ID im Zustand ``created``. Gesendet wird erst in ``process``."""
        if spec.purpose not in ("entry", "exit", "stop", "flatten"):
            raise ValueError(f"Unbekannter Zweck {spec.purpose!r}")
        if (spec.qty is None) == (spec.amount_quote is None) and spec.order_type == "market":
            raise ValueError("Market-Order braucht genau eines: Menge oder Betrag")
        cid = client_order_id(self.account_id, self.mode, spec)
        now = self.clock()
        if spec.purpose == "stop":
            active = self.conn.execute(
                "SELECT id, client_order_id FROM osm_orders WHERE account_id = ? AND mode = ? AND strategy = ? AND market = ?"
                " AND purpose = 'stop' AND state = ANY(?) ORDER BY id LIMIT 1",
                (self.account_id, self.mode, spec.strategy, spec.market,
                 ["created", "sent", "unknown", *OPEN])).fetchone()
            if active is not None and active["client_order_id"] != cid:
                audit(self.conn, "osm_second_stop_refused", {"strategy": spec.strategy, "market": spec.market,
                                                             "active": int(active["id"])},
                      actor="osm", account_id=self.account_id)
                self.alert(f"Zweiter Stop fuer {spec.strategy} {spec.market} abgelehnt: es gibt schon einen aktiven "
                           f"(Order {active['id']}). Programmfehler, bitte pruefen.")
                return int(active["id"])
        row = self.conn.execute(
            "INSERT INTO osm_orders (account_id, mode, client_order_id, strategy, market, side, order_type, purpose, qty,"
            " amount_quote, limit_price, trigger_price, state, decision_id, created_ts, updated_ts, expected_price, stop_price)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'created', ?, ?, ?, ?, ?) ON CONFLICT (client_order_id) DO NOTHING"
            " RETURNING id",
            (self.account_id, self.mode, cid, spec.strategy, spec.market, spec.side.value, spec.order_type, spec.purpose,
             spec.qty, spec.amount_quote, spec.limit_price, spec.trigger_price, spec.decision_id, now, now,
             spec.expected_price, spec.stop_price)).fetchone()
        if row is None:                                       # derselbe Anlass: schon gespeichert
            self.conn.commit()
            return int(self.conn.execute("SELECT id FROM osm_orders WHERE client_order_id = ?", (cid,)).fetchone()[0])
        self.conn.execute("INSERT INTO osm_events (account_id, order_id, ts, from_state, to_state, detail)"
                          " VALUES (?, ?, ?, NULL, 'created', ?)", (self.account_id, row[0], now, spec.purpose))
        self.conn.commit()
        return int(row[0])

    # -- Warteschlange ---------------------------------------------------------------------

    @contextmanager
    def queue(self) -> Iterator[None]:
        key = self.account_id
        if not self.conn.execute("SELECT pg_try_advisory_lock(?, ?)", (QUEUE_LOCK, key)).fetchone()[0]:
            raise QueueBusy("Ein anderer Prozess sendet gerade Orders. Es gibt nur eine Warteschlange.")
        try:
            yield
        finally:
            if not self.conn.lost:
                self.conn.execute("SELECT pg_advisory_unlock(?, ?)", (QUEUE_LOCK, key))
                self.conn.commit()

    def blocked_markets(self) -> set[str]:
        return {r["market"] for r in self._orders(("unknown", "sent"))}

    def process(self, *, only: tuple[str, ...] | None = None) -> int:
        """Sendet wartende Orders der Reihe nach. Gibt die Zahl der gesendeten zurueck. ``only``: nur diese Zwecke
        (z. B. Stops zum Kerzenschluss; Ein- und Ausstiege warten auf die Eroeffnung der naechsten Kerze)."""
        sent = 0
        with self.queue():
            for row in self._orders(("created",)):
                if only is not None and row["purpose"] not in only:
                    continue
                try:
                    level = self.flags.level()
                except db.Error as exc:
                    self.alert(f"Stopp-Kennzeichen nicht lesbar ({exc}). Es wird nichts gesendet.")
                    return sent
                if level != "none" and row["purpose"] == "entry":
                    # Ein Einstieg, der beim Setzen eines Stopp-Kennzeichens noch wartet, wird verworfen, gleich wer
                    # das Kennzeichen gesetzt hat (Abgleich, Fehlerbremse, Glattstellung). Nach der Freigabe wird er
                    # nicht nachgeholt: er waere ein Einstieg auf alten Daten (Klarstellung zu N7; P3-F05).
                    self._move(row, "cancelled", f"Stopp-Kennzeichen {level}: wartender Einstieg verworfen")
                    audit(self.conn, "osm_entry_discarded", {"order": int(row["id"]), "level": level,
                                                             "strategy": row["strategy"], "market": row["market"]},
                          actor="osm", account_id=self.account_id)
                    continue
                # Pause: Stops, Glattstellung und Ausstiege laufen weiter (Klarstellung vom 17.12.2026: Ausstiege und
                # Stops laufen in jeder Pause). Glattstellung: nur noch Stops und die Verkaeufe der Notabschaltung.
                allowed = PRIORITY + ("exit",) if level == "pause" else PRIORITY
                if level != "none" and row["purpose"] not in allowed:
                    continue
                if row["market"] in self.blocked_markets():
                    continue
                if row["purpose"] not in PRIORITY and self.venue.weight_remaining() <= self.weight_reserve:
                    continue                        # Reserve fuer Stornieren und Stops
                if self._sent_last_minute() >= self.max_orders_per_minute:
                    self._brake()
                    if row["purpose"] not in PRIORITY:
                        continue                    # Stops und Glattstellung werden nie blockiert
                if row["side"] == Side.SELL.value and not self._sell_covered(row):
                    continue
                if self._send(row):
                    sent += 1
        return sent

    # -- Fehlerbremsen -------------------------------------------------------------------

    def _sent_last_minute(self) -> int:
        """Orders der letzten Minute, die die Boerse erreicht haben (bestaetigt, ausgefuehrt, abgelehnt oder mit
        unbekanntem Ergebnis). Ein Sendeversuch, der nie ankam und wieder wartet, zaehlt nicht: sonst loeste jeder
        Boersenausfall mit wartenden Orders die Fehlerbremse aus (P3-F07)."""
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM osm_events WHERE account_id = ? AND from_state = 'sent' AND to_state <> 'created'"
            " AND ts > ?", (self.account_id, self.clock() - 60_000)).fetchone()[0])

    def _brake(self) -> None:
        """Zu viele Orders in einer Minute: Pause und Meldung (einmal je Minute, nicht je Order)."""
        now = self.clock()
        if self._brake_reported_at is not None and now - self._brake_reported_at < 60_000:
            return
        self._brake_reported_at = now
        text = (f"Fehlerbremse: {self.max_orders_per_minute} Orders in 60 Sekunden erreicht. Vermutlich ein "
                "Programmfehler. Handel pausiert; Stops und Glattstellung laufen weiter.")
        if self.flags.level() == "none":
            self.flags.set("pause", actor="osm", reason=text[:500])
        audit(self.conn, "osm_order_brake", {"limit": self.max_orders_per_minute}, actor="osm", account_id=self.account_id)
        self.alert(text)

    def _sell_covered(self, row) -> bool:
        """Offene Verkaufsorders plus diese Order nie mehr als die gehaltene Menge. Sonst nicht senden, Pause, Meldung."""
        qty = dec(row["qty"]) if row["qty"] is not None else None
        if qty is None:                             # Verkauf nach Betrag: Menge erst nach Ausfuehrung bekannt
            return True
        if row["purpose"] == "flatten":
            held = self.venue.balances().get(row["market"].split("/")[0], ZERO)
            where, args = "", ()
        else:
            held = self.position(row["strategy"], row["market"])
            where, args = " AND strategy = ?", (row["strategy"],)
        open_rest = dec(self.conn.execute(
            "SELECT COALESCE(SUM(qty - COALESCE(filled, 0)), 0) FROM osm_orders WHERE account_id = ? AND mode = ?"
            " AND market = ? AND side = 'sell' AND state = ANY(?) AND id <> ?" + where,
            (self.account_id, self.mode, row["market"], ["sent", "unknown", *OPEN], row["id"], *args)).fetchone()[0])
        if open_rest + qty <= held:
            return True
        stopped = row["purpose"] == "exit" and held <= 0 and open_rest == 0 and self.conn.execute(
            "SELECT 1 FROM osm_orders WHERE account_id = ? AND mode = ? AND strategy = ? AND market = ? AND purpose = 'stop'"
            " AND state = 'filled' AND updated_ts >= ? LIMIT 1",
            (self.account_id, self.mode, row["strategy"], row["market"], row["created_ts"])).fetchone() is not None
        if stopped:
            # Die Position ist schon zu: ihr Stop hat ausgeloest, nachdem dieser Verkauf entschieden und bevor er
            # gesendet war (an einer echten Boerse jederzeit moeglich). Nichts lief falsch: die Order entfaellt, ohne
            # Pause (P3-F06). Ohne ausgefuehrten Stop bleibt ein Verkauf ohne Bestand ein Programmfehler.
            self._move(row, "cancelled", "Position bereits geschlossen (Stop ausgefuehrt): Verkauf entfaellt")
            audit(self.conn, "osm_exit_obsolete", {"order": int(row["id"]), "strategy": row["strategy"],
                                                   "market": row["market"]}, actor="osm", account_id=self.account_id)
            return False
        if row["id"] not in self._held_back:
            self._held_back.add(row["id"])
            text = (f"Verkauf {row['client_order_id']} ({row['strategy']} {row['market']}) nicht gesendet: offene "
                    f"Verkaeufe {open_rest} plus {qty} uebersteigen den Bestand {held}. Handel pausiert.")
            if self.flags.level() == "none":
                self.flags.set("pause", actor="osm", reason=text[:500])
            audit(self.conn, "osm_sell_exceeds_holding", {"order": int(row["id"]), "open": str(open_rest),
                                                          "qty": str(qty), "held": str(held)},
                  actor="osm", account_id=self.account_id)
            self.alert(text)
        return False

    def _send(self, row) -> bool:
        self._move(row, "sent")                              # gespeichert, bevor die Anfrage rausgeht
        row = self._row(row["id"])
        try:
            order = self.venue.place(
                row["market"], Side(row["side"]), row["order_type"], client_order_id=row["client_order_id"],
                operator_id=self.operator_id, amount=row["qty"] if row["amount_quote"] is None else None,
                amount_quote=row["amount_quote"], price=row["limit_price"], trigger_price=row["trigger_price"])
        except VenueTimeout as exc:
            self._move(row, "unknown", f"Zeitueberschreitung: {exc}")
            self.alert(f"Order {row['client_order_id']} ({row['market']}): Ergebnis unbekannt, Markt blockiert bis zur Klaerung")
            return True
        except (VenueUnavailable, VenueRateLimited) as exc:
            self._move(row, "created", f"nicht angekommen, wartet: {exc}")
            return False
        except VenueRejected as exc:
            self._move(row, "rejected", "Boerse lehnt ab", error=str(exc))
            # Jede abgelehnte Order wird protokolliert und gemeldet (Bauplan 7, Robustheit 7; P3-F03)
            audit(self.conn, "osm_order_rejected", {"order": int(row["id"]), "purpose": row["purpose"],
                                                    "strategy": row["strategy"], "market": row["market"],
                                                    "error": str(exc)[:300]}, actor="osm", account_id=self.account_id)
            self.alert(f"Boerse lehnt Order ab ({row['purpose']}, {row['strategy']} {row['market']}): {str(exc)[:300]}")
            return True
        self._apply(row, order)
        return True

    # -- Zustand von der Boerse uebernehmen ----------------------------------------------------

    def _apply(self, row, order: VenueOrder) -> None:
        for f in order.fills:
            if f.fee is None:
                continue                                    # erst abgerechnete Ausfuehrungen zaehlen (Bitvavo: settled)
            self.conn.execute(
                "INSERT INTO osm_fills (account_id, order_id, fill_id, ts, qty, price, fee, fee_currency)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (account_id, fill_id) DO NOTHING",
                (self.account_id, row["id"], f.fill_id, f.ts, f.qty, f.price, f.fee, f.fee_currency))
        self.conn.commit()
        filled = dec(self.conn.execute("SELECT COALESCE(SUM(qty), 0) FROM osm_fills WHERE order_id = ?",
                                       (row["id"],)).fetchone()[0])
        unsettled = any(f.fee is None for f in order.fills)
        if unsettled and order.status in (FILLED, CANCELED, EXPIRED):
            # Die Boerse ist fertig, aber eine Ausfuehrung ist noch nicht abgerechnet und darum noch nicht gebucht.
            # Die Order bleibt offen, damit ``refresh`` weiter nachfragt, bis alles gebucht ist (P3-F10).
            to = "partially_filled"
        elif order.status in (NEW, AWAITING_TRIGGER):
            to = "partially_filled" if filled > 0 else "acknowledged"
        elif order.status == PARTIAL:
            to = "partially_filled"
        elif order.status == FILLED:
            to = "filled"
        elif order.status in (CANCELED, EXPIRED):
            to = "cancelled"
        else:
            raise OsmError(f"Unbekannter Zustand der Boerse {order.status!r} fuer {row['client_order_id']}")
        if order.exchange_order_id and not row["exchange_order_id"]:
            self.conn.execute("UPDATE osm_orders SET exchange_order_id = ? WHERE id = ?", (order.exchange_order_id, row["id"]))
        self._move(row, to, f"Boerse: {order.status}" + (", Abrechnung steht aus" if unsettled else ""), filled=filled)

    def refresh(self) -> None:
        """Offene Orders bei der Boerse nachsehen (je Order, Gewicht 1)."""
        for row in self._orders(OPEN):
            order = self.venue.get_order(row["market"], row["client_order_id"])
            if order is None:
                self._move(row, "unknown", "Boerse kennt die bestaetigte Order nicht mehr")
                self.alert(f"Order {row['client_order_id']} ({row['market']}) ist an der Boerse verschwunden")
                continue
            self._apply(row, order)

    def resolve_unknown(self) -> None:
        """Orders mit unbekanntem Ergebnis (Timeout, Absturz nach dem Senden) mit der eigenen ID nachfragen."""
        now = self.clock()
        for row in self._orders(("unknown", "sent")):
            order = self.venue.get_order(row["market"], row["client_order_id"])
            if order is not None:
                self._apply(row, order)
            elif row["state"] == "sent":
                self._move(row, "unknown", "nach Neustart: Ergebnis des Sendens unbekannt")
            elif now - row["updated_ts"] >= self.grace_ms:
                self._move(row, "rejected", "laut Boerse nie angekommen (nach Wartezeit nachgefragt)",
                           error=NEVER_ARRIVED)

    def start(self, *, quotes: set[str] | frozenset[str] = frozenset()) -> list[str]:
        """Nach jedem Neustart: Unbekanntes klaeren, offene Orders nachsehen, abgleichen. ``quotes``: Waehrungen, die der
        Aufrufer selbst abgleicht (Euro gegen die Kassen der Strategien)."""
        self.resolve_unknown()
        self.refresh()
        return self.reconcile(quotes=quotes)

    def cancel(self, oid: int) -> None:
        """Storniert und liest danach den Zustand (die Antwort der Boerse nennt keinen)."""
        row = self._row(oid)
        if row["state"] in FINAL:
            return
        try:
            self.venue.cancel(row["market"], row["client_order_id"], operator_id=self.operator_id)
        except VenueTimeout as exc:                          # Ergebnis unbekannt: der Zustand wird gleich abgefragt
            audit(self.conn, "osm_cancel_timeout", {"order": oid, "error": str(exc)}, actor="osm",
                  account_id=self.account_id)
        except VenueRejected as exc:
            audit(self.conn, "osm_cancel_rejected", {"order": oid, "error": str(exc)}, actor="osm",
                  account_id=self.account_id)
        order = self.venue.get_order(row["market"], row["client_order_id"])
        if order is None:
            raise OsmError(f"Order {row['client_order_id']} nach dem Stornieren an der Boerse nicht auffindbar")
        self._apply(self._row(oid), order)

    # -- Positionen und Abgleich ------------------------------------------------------------

    def position(self, strategy: str, market: str) -> Decimal:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN o.side = 'buy' THEN f.qty ELSE -f.qty END), 0) FROM osm_fills f"
            " JOIN osm_orders o ON o.id = f.order_id WHERE o.account_id = ? AND o.mode = ? AND o.strategy = ? AND o.market = ?",
            (self.account_id, self.mode, strategy, market)).fetchone()
        return dec(row[0])

    def holdings(self) -> dict[str, Decimal]:
        """Bestand je Coin laut eigener Buchfuehrung (alle Strategien)."""
        rows = self.conn.execute(
            "SELECT o.market, SUM(CASE WHEN o.side = 'buy' THEN f.qty ELSE -f.qty END) FROM osm_fills f"
            " JOIN osm_orders o ON o.id = f.order_id WHERE o.account_id = ? AND o.mode = ? GROUP BY o.market",
            (self.account_id, self.mode)).fetchall()
        out: dict[str, Decimal] = {}
        for market, qty in rows:
            base = market.split("/")[0]
            out[base] = out.get(base, ZERO) + dec(qty)
        return out

    def markets(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT DISTINCT market FROM osm_orders WHERE account_id = ? AND mode = ?"
                                                " ORDER BY market", (self.account_id, self.mode))]

    def reconcile(self, tolerance: Decimal | str = "0.00000001", *, quotes: set[str] | frozenset[str] = frozenset()) -> list[str]:
        """Vergleicht Bestaende und offene Orders mit der Boerse. Abweichung: Pause und Alarm."""
        tolerance = dec(tolerance)
        self.refresh()
        diffs = []
        mine = self.holdings()
        actual = self.venue.balances()
        quotes = set(quotes) | {m.split("/")[1] for m in self.markets()}      # Euro und USDC gleicht der Handelsprozess ab
        for asset in sorted((set(mine) | set(actual)) - quotes):
            want, have = mine.get(asset, ZERO), actual.get(asset, ZERO)
            if abs(want - have) > tolerance:
                diffs.append(f"{asset}: Bot {want}, Boerse {have}")
        known = {r["client_order_id"] for r in self._orders(OPEN + ("unknown", "sent"))}
        for market in self.markets():
            for order in self.venue.open_orders(market):
                if order.client_order_id not in known:
                    diffs.append(f"{market}: offene Order {order.client_order_id} an der Boerse, im Bot unbekannt")
        if diffs:
            text = "Abgleich mit der Boerse weicht ab: " + "; ".join(diffs)
            self.flags.set("pause", actor="osm", reason=text[:500])
            self.alert(text)
        return diffs
