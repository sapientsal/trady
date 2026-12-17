"""Notabschaltung nach Bauplan V1.1 final, H. Laeuft als eigenes Programm (``trady killswitch``), unabhaengig vom Bot.

Stufe Pause: keine neuen Orders, Einstiegs-Orders stornieren, Positionen und Stops bleiben.

Stufe Glattstellen, feste Reihenfolge (jeder Schritt steht in ``flatten_steps``):

1. Dauerhaftes Stopp-Kennzeichen setzen. Die Warteschlange prueft es vor jedem Senden; nicht lesbar = nicht senden.
2. Handelsprozess bestaetigt den Stopp oder ist beendet: die Notabschaltung uebernimmt die einzige
   Order-Warteschlange (Datenbanksperre). Solange sie sie haelt, schickt kein anderer Prozess Orders.
   Bekommt sie die Warteschlange nicht in der Zeit, geht es nicht weiter.
3. Je Markt offene Orders (ausser Stops) stornieren, erneut abfragen, wiederholen, bis einige Sekunden lang keine
   offene Order mehr erscheint.
4. Bestand von der Boerse lesen, nicht aus der Datenbank.
5. Je Markt zum Markt verkaufen. Den Stop des Marktes erst unmittelbar vorher stornieren; scheitert der Verkauf,
   den Stop sofort wieder setzen.
6. Erneut abgleichen. "Glattstellung bestaetigt" erst, wenn alle Bestaende unter der Mindestordergroesse liegen.

Boerse nicht erreichbar: nichts stornieren, Stops bleiben, Meldung, Wiederholung mit wachsendem Abstand,
wiederholter Alarm. Verkauf gescheitert oder teilweise: "Glattstellung unvollstaendig" mit Markt und Restmenge,
weitere Versuche, Alarm bis zur Bestaetigung durch dich.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal
from typing import Callable

from trady.core.db import audit
from trady.core.models import Side
from trady.core.money import ONE, ZERO, dec
from trady.trading.exchange.venue import STOP_LOSS, VenueRateLimited, VenueRejected, VenueTimeout, VenueUnavailable
from trady.trading.osm import OPEN, OrderSpec, OrderStateManager, QueueBusy, discard_stale_orders

UNREACHABLE = (VenueUnavailable, VenueTimeout, VenueRateLimited)


@dataclass
class FlattenResult:
    run_id: int
    status: str                                       # confirmed | incomplete | waiting_exchange
    remaining: dict[str, Decimal] = field(default_factory=dict)   # Markt -> Restmenge
    detail: str = ""


class KillSwitch:
    def __init__(self, osm: OrderStateManager, *, quote: str, actor: str, alert: Callable[[str], None],
                 clock: Callable[[], int] | None = None, sleep: Callable[[float], None] | None = None,
                 quiet_ms: int = 3_000, poll_ms: int = 1_000, takeover_ms: int = 30_000,
                 price: Callable[[str], Decimal] | None = None, cancel_rounds: int = 20) -> None:
        if cancel_rounds < 1:
            raise ValueError("cancel_rounds muss mindestens 1 sein")
        self.cancel_rounds = cancel_rounds                  # so oft wird das Stornieren offener Orders versucht
        self.osm, self.conn, self.venue = osm, osm.conn, osm.venue
        self.account_id = osm.account_id
        self.quote, self.actor, self.alert = quote, actor, alert
        self.clock = clock or osm.clock
        self.sleep = sleep or time.sleep
        self.quiet_ms, self.poll_ms, self.takeover_ms = quiet_ms, poll_ms, takeover_ms
        self.price = price                                  # aktueller Kurs je Markt, fuer den Mindest-Orderwert

    # -- Stufe Pause ---------------------------------------------------------------------

    def pause(self, reason: str) -> list[int]:
        """Keine neuen Orders, Einstiegs-Orders stornieren. Positionen und Stops bleiben. Gibt die stornierten zurueck."""
        self.osm.flags.set("pause", actor=self.actor, reason=reason)
        done = []
        for row in self.osm._orders(OPEN + ("created",)):
            if row["purpose"] != "entry":
                continue
            if row["state"] == "created":
                self.osm._move(row, "cancelled", "Pause: nie gesendet")
            else:
                self.osm.cancel(row["id"])
            done.append(int(row["id"]))
        self.alert(f"Notabschaltung Stufe Pause: {reason}. {len(done)} Einstiegs-Orders storniert, Stops bleiben.")
        return done

    # -- Stufe Glattstellen ----------------------------------------------------------------

    def _step(self, run_id: int, step: int, ok: bool, detail: str, market: str = "") -> None:
        self.conn.execute("INSERT INTO flatten_steps (account_id, run_id, ts, step, market, ok, detail)"
                          " VALUES (?, ?, ?, ?, ?, ?, ?)", (self.account_id, run_id, self.clock(), step, market, ok, detail))
        self.conn.commit()

    def _finish(self, run_id: int, status: str) -> None:
        self.conn.execute("UPDATE flatten_runs SET status = ?, finished_ts = ? WHERE id = ?", (status, self.clock(), run_id))
        self.conn.commit()

    def flatten(self, reason: str) -> FlattenResult:
        run_id = int(self.conn.execute(
            "INSERT INTO flatten_runs (account_id, mode, started_ts, status, actor, reason) VALUES (?, ?, ?, 'running', ?, ?)"
            " RETURNING id", (self.account_id, self.osm.mode, self.clock(), self.actor, reason)).fetchone()[0])
        self.conn.commit()
        audit(self.conn, "flatten_started", {"run": run_id, "reason": reason}, actor=self.actor, account_id=self.account_id)
        # 1. Kennzeichen
        self.osm.flags.set("flatten", actor=self.actor, reason=reason)
        self._step(run_id, 1, True, "Stopp-Kennzeichen gesetzt")
        # 2. Warteschlange uebernehmen
        tries = max(1, -(-self.takeover_ms // self.poll_ms))       # so viele Versuche im Abstand poll_ms
        while True:
            try:
                with self.osm.queue():
                    self._step(run_id, 2, True, "Handelsprozess gestoppt, Warteschlange uebernommen")
                    return self._flatten_locked(run_id)
            except QueueBusy:
                tries -= 1
                if tries <= 0:
                    text = ("Glattstellung angehalten: der Handelsprozess gibt die Warteschlange nicht frei. "
                            "Handelsprozess beenden, dann erneut starten.")
                    self._step(run_id, 2, False, text)
                    self._finish(run_id, "incomplete")
                    self.alert(text)
                    return FlattenResult(run_id, "incomplete", {}, text)
                self.sleep(self.poll_ms / 1000)

    def _markets(self, holdings: dict[str, Decimal]) -> list[str]:
        known = set(self.osm.markets())
        by_base = {m.split("/")[0]: m for m in known}
        for base in holdings:
            if base != self.quote and base not in by_base:
                known.add(f"{base}/{self.quote}")
        return sorted(known)

    def _flatten_locked(self, run_id: int) -> FlattenResult:
        try:
            self.venue.status()                         # erreichbar? Sonst nichts stornieren, Stops bleiben
            # 3. offene Orders (ausser Stops) stornieren, bis Ruhe
            stuck = self._cancel_until_quiet(run_id)
            # 4. Bestand von der Boerse
            balances = self.venue.balances()
        except UNREACHABLE as exc:
            return self._unreachable(run_id, exc)
        self._step(run_id, 4, True, "Bestand laut Boerse: " + ", ".join(f"{k} {v}" for k, v in sorted(balances.items())))
        remaining: dict[str, Decimal] = {}
        # 5. je Markt: Stop unmittelbar vorher stornieren, verkaufen, bei Fehler Stop sofort wieder setzen
        for market in self._markets(balances):
            base = market.split("/")[0]
            qty = self._sellable(market, balances.get(base, ZERO))
            if qty <= 0:
                continue
            try:
                left = self._sell_market(run_id, market, qty)
            except UNREACHABLE as exc:
                return self._unreachable(run_id, exc)
            if left > 0:
                remaining[market] = left
        # 6. erneut abgleichen
        try:
            after = self.venue.balances()
        except UNREACHABLE as exc:
            return self._unreachable(run_id, exc)
        for market in self._markets(after):
            left = self._sellable(market, after.get(market.split("/")[0], ZERO))
            if left > 0:
                remaining[market] = left
        if remaining or stuck:
            parts = [f"{m} Rest {q}" for m, q in sorted(remaining.items())]
            parts += [f"{m}: Order {cid} nicht storniert" for m, cid in stuck]
            text = "Glattstellung unvollstaendig: " + ", ".join(parts)
            self._step(run_id, 6, False, text)
            self._finish(run_id, "incomplete")
            self.alert(text + ". Weitere Versuche; Alarm bis zu deiner Bestaetigung.")
            return FlattenResult(run_id, "incomplete", remaining, text)
        # Alles ist verkauft: wartende Verkaufsorders und Stops ohne Position haben keinen Anlass mehr (P3-N02)
        stale = discard_stale_orders(self.conn, self.account_id, f"Glattstellung Lauf {run_id} bestaetigt: nichts mehr zu verkaufen")
        self._step(run_id, 6, True, "Glattstellung bestaetigt: alle Bestaende unter der Mindestordergroesse"
                                    + (f"; {len(stale)} wartende Order(s) verworfen" if stale else ""))
        self._finish(run_id, "confirmed")
        self.alert("Glattstellung bestaetigt.")
        return FlattenResult(run_id, "confirmed", {}, "bestaetigt")

    def _unreachable(self, run_id: int, exc: Exception) -> FlattenResult:
        text = f"Boerse nicht erreichbar ({exc}). Nichts weiter storniert, Stops bleiben. Neuer Versuch folgt."
        self._step(run_id, 3, False, text)
        self._finish(run_id, "waiting_exchange")
        self.alert(text)
        return FlattenResult(run_id, "waiting_exchange", {}, text)

    def _cancel_until_quiet(self, run_id: int) -> list[tuple[str, str]]:
        """Storniert offene Orders (ausser Stops), bis an der Boerse Ruhe ist. Laesst sich eine Order nach
        ``cancel_rounds`` Runden nicht stornieren, wird das gemeldet und die Glattstellung geht trotzdem weiter zum
        Verkauf der Bestaende (P3-F09); das Ergebnis ist dann 'unvollstaendig'. Liefert die nicht stornierten Orders
        als (Markt, eigene ID). Ein Schritt gilt nur als gelungen, wenn die Order wirklich nicht mehr offen ist."""
        need = max(1, -(-self.quiet_ms // self.poll_ms))           # so viele leere Abfragen hintereinander = Ruhe
        empty = 0
        rounds = 0
        while True:
            open_now = []
            for market in self._markets({}):
                open_now += [o for o in self.venue.open_orders(market) if o.order_type != STOP_LOSS]
            if not open_now:
                empty += 1
                if empty > need:
                    self._step(run_id, 3, True, f"keine offene Order mehr (nach {rounds} Runden)")
                    return []
            elif rounds >= self.cancel_rounds:
                stuck = sorted((o.market, o.client_order_id) for o in open_now)
                text = (f"Glattstellung: {len(stuck)} Order(s) nach {rounds} Versuchen nicht storniert ("
                        + ", ".join(f"{m} {cid}" for m, cid in stuck) + "). Die Bestaende werden trotzdem verkauft. "
                        "Bitte die Order an der Boerse von Hand stornieren.")
                self._step(run_id, 3, False, text)
                self.alert(text)
                return stuck
            else:
                empty = 0
                rounds += 1
                for o in open_now:
                    row = self.conn.execute("SELECT id FROM osm_orders WHERE client_order_id = ?",
                                            (o.client_order_id,)).fetchone()
                    try:
                        if row is not None:
                            self.osm.cancel(int(row[0]))
                        else:                              # an der Boerse, aber nicht vom Bot: trotzdem stornieren
                            self.venue.cancel(o.market, o.client_order_id, operator_id=self.osm.operator_id)
                    except VenueRejected as exc:
                        self._step(run_id, 3, False, f"Stornierung abgelehnt: {o.client_order_id}: {str(exc)[:200]}", o.market)
                        continue
                    after = self.venue.get_order(o.market, o.client_order_id)
                    gone = after is None or not after.open
                    self._step(run_id, 3, gone, f"{'storniert' if gone else 'noch offen nach Stornierung'}: "
                                                f"{o.client_order_id}", o.market)
            self.sleep(self.poll_ms / 1000)

    def _sellable(self, market: str, qty: Decimal) -> Decimal:
        """Menge, die sich verkaufen laesst; Reste unter der Mindestordergroesse zaehlen als erledigt."""
        info = self.venue.market_info(market)
        qty = dec(qty).quantize(ONE.scaleb(-info.qty_decimals), rounding=ROUND_DOWN)
        if qty <= 0 or qty < info.min_qty:
            return ZERO
        if self.price is not None and qty * dec(self.price(market)) < info.min_notional:
            return ZERO
        return qty

    def _sell_market(self, run_id: int, market: str, qty: Decimal) -> Decimal:
        stops = [r for r in self.osm._orders(OPEN) if r["market"] == market and r["purpose"] == "stop"]
        for s in stops:
            self.osm.cancel(int(s["id"]))
            self._step(run_id, 5, True, f"Stop {s['client_order_id']} unmittelbar vor dem Verkauf storniert", market)
        # Menge auf die Strategien verteilen, die laut Buch Bestand haben; der Rest laeuft unter "flatten"
        parts, left = [], qty
        for strategy in self._strategies(market):
            own = min(self.osm.position(strategy, market), left)
            if own > 0:
                parts.append((strategy, own))
                left -= own
        if left > 0:
            parts.append(("flatten", left))
        # Je Markt hoechstens eine wartende Verkaufsorder der Glattstellung: was ein frueherer Lauf nicht senden konnte
        # (Markt blockiert), wird durch die Order dieses Laufs ersetzt, nicht daneben liegen gelassen (P3-N02).
        discard_stale_orders(self.conn, self.account_id, f"Glattstellung Lauf {run_id}: aeltere wartende Order ersetzt",
                             market=market, purposes=("flatten",))
        for strategy, part in parts:
            oid = self.osm.submit(OrderSpec(strategy, market, Side.SELL, "market", "flatten",
                                            f"run{run_id}-{strategy}", qty=part))
            self.osm.process()
            state = self.conn.execute("SELECT state, error FROM osm_orders WHERE id = ?", (oid,)).fetchone()
            if state[0] in ("unknown", "created"):
                self.osm.resolve_unknown()
        balance = self.venue.balances().get(market.split("/")[0], ZERO)
        rest = self._sellable(market, balance)
        if rest > 0:
            self._step(run_id, 5, False, f"Verkauf unvollstaendig, Rest {rest}", market)
            for s in stops:                                 # Stop sofort wieder setzen
                trigger = s["trigger_price"]
                oid = self.osm.submit(OrderSpec(s["strategy"], market, Side.SELL, "stopLoss", "stop",
                                                f"run{run_id}-restop-{s['id']}", qty=min(rest, s["qty"]),
                                                trigger_price=trigger))
                self.osm.process()
                self._step(run_id, 5, True, f"Stop bei {trigger} wieder gesetzt (Order {oid})", market)
            if not stops:
                self.alert(f"{market}: Verkauf gescheitert, kein Stop vorhanden, Rest {rest}")
        else:
            self._step(run_id, 5, True, "verkauft", market)
        return rest

    def _strategies(self, market: str) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT DISTINCT strategy FROM osm_orders WHERE account_id = ? AND mode = ? AND market = ? ORDER BY strategy",
            (self.account_id, self.osm.mode, market))]

    def flatten_until_done(self, reason: str, *, max_attempts: int = 8, first_delay_s: float = 5.0) -> FlattenResult:
        """Wiederholt die Glattstellung mit wachsendem Abstand, solange die Boerse nicht erreichbar ist oder ein Rest
        bleibt. Jeder Fehlversuch alarmiert erneut."""
        delay = first_delay_s
        result = self.flatten(reason)
        for _ in range(max_attempts - 1):
            if result.status == "confirmed":
                return result
            self.sleep(delay)
            delay *= 2
            result = self.flatten(f"{reason} (Wiederholung nach {result.status})")
        if result.status != "confirmed":
            self.alert(f"Glattstellung nach {max_attempts} Versuchen nicht bestaetigt: {result.detail}. Bitte eingreifen "
                       "(docs/NOTFALL.md).")
        return result
