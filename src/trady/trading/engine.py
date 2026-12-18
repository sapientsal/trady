"""Handels-Engine (Paper und spaeter live) auf dem Order-Weg nach Bauplan V1.1 final, A:

    Strategie -> Portfolio Manager -> Risk Manager (Veto, Groesse) -> Order State Manager -> Boerse

Die Strategien sind dieselben wie im Backtest. Sie melden ein Zielgewicht; die Engine macht daraus einen Wunsch
(Einstieg oder Ausstieg), der Portfolio Manager entscheidet mit dem Risk Manager ueber Freigabe und Groesse, der Order
State Manager sendet. Die Buchfuehrung (Positionen, Kasse je Strategie, Trades, Tagebuch, Transaktionsbuch) entsteht
nur aus bestaetigten Ausfuehrungen der Boerse.

Ablauf je Kerze eines Zeitrahmens:

``on_close(timeframe, ts, kerzen)``
    Liegende Stops und Limits pruefen (Paper-Boerse: mit der ganzen Kerze), Ausfuehrungen buchen, Strategien
    befragen (immer, auch in Pause und Halt: so stimmen die Indikatoren, offener Punkt 7), Wuensche an den
    Portfolio Manager, freigegebene Auftraege in die Warteschlange.

``on_open(timeframe, ts, preise)``
    Wartende Auftraege senden (Verkaeufe zuerst, ihr Stop wird unmittelbar vorher storniert), Ausfuehrungen buchen,
    fehlende Stops an die Boerse legen.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Callable

from trady.core.costs import CostModel
from trady.core.db import DEFAULT_ACCOUNT_ID, Connection, Row, audit, kv_get, kv_set, now_ms
from trady.core.models import Candle, OrderType, Side, Signal, timeframe_ms
from trady.core.money import ONE, ZERO, dec
from trady.core.sizing import entry_cost_rate, floor_qty, price_jump_refusal, sell_cost_rate
from trady.core.regimes import UNKNOWN, RegimeClassifier
from trady.core.strategies.base import Strategy, TargetTracker
from trady.trading.exchange.venue import ExecutionError, VenueStatus
from trady.trading.journal import write_journal_entry
from trady.trading.killswitch import KillSwitch
from trady.trading.ledger import LedgerError, book_fill, eur_rate_for
from trady.trading.osm import NEVER_ARRIVED, OPEN, OrderSpec, OrderStateManager
from trady.trading.portfolio import Intent, PortfolioManager, Want
from trady.trading.risk.limits import require_human
from trady.trading.risk.rules import DAY_MS, Book, Exposure, RiskState, guards, loss_states

DAY_MS = 86_400_000
IN_FLIGHT = ("sent", "acknowledged", "partially_filled", "unknown")


@dataclass
class Slot:
    strategy: Strategy
    pot: str
    timeframe: str
    tracker: TargetTracker


def reserves(conn: Connection, mode: str, account_id: int) -> dict[str, Decimal]:
    """Nicht zugeteiltes Guthaben je Waehrung (siehe ``TradingEngine.set_reserve``)."""
    prefix = f"{mode}:{account_id}:reserve:"
    rows = conn.execute("SELECT key, value FROM kv WHERE account_id = ? AND starts_with(key, ?)", (account_id, prefix)).fetchall()
    return {row["key"][len(prefix):]: dec(row["value"]) for row in rows}


class TradingEngine:
    def __init__(
        self,
        conn: Connection,
        osm: OrderStateManager,
        portfolio: PortfolioManager,
        risk: RiskState,
        *,
        costs: CostModel,
        quote: str,
        exchange: str = "paper",
        account_id: int = DEFAULT_ACCOUNT_ID,
        notify: Callable[[str, str], None] | None = None,
        limit_ttl_bars: int = 1,
        max_data_age_candles: Decimal | str = "2",
        max_price_jump: Decimal | str,        # Kurssprung-Schutz, Pflicht: [risk] max_price_jump
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        read_only: bool = False,
    ) -> None:
        self.conn, self.osm, self.portfolio, self.risk = conn, osm, portfolio, risk
        self.venue = osm.venue
        self.costs, self.quote, self.exchange = costs, quote, exchange
        self.account_id = account_id
        self.mode = osm.mode
        self._notify = notify or (lambda kind, text: None)
        self.limit_ttl_bars = limit_ttl_bars
        self.max_data_age_candles = dec(max_data_age_candles)
        self.max_price_jump = dec(max_price_jump)
        if self.max_price_jump <= 0:
            raise ValueError("max_price_jump muss groesser als 0 sein")
        self._clock = clock
        self.read_only = read_only      # nur ansehen (Status, Research): legt nichts an, handelt nicht
        self.slots: dict[str, Slot] = {}
        self.last_close: dict[str, Decimal] = {}
        self.last_return: dict[tuple[str, str], Decimal] = {}     # je (Zeitrahmen, Markt)
        self._tf_close: dict[tuple[str, str], Decimal] = {}
        self._regime: dict[str, RegimeClassifier] = {}
        self.phase: dict[str, str] = {}
        self.connection_ok = True      # Verbindung zur Boerse
        self.data_ok = True            # Verbindung zur Datenquelle (Kerzen, Kurse)
        self.signal_hooks: list[Callable[[int, Slot, Signal, dict[str, Any]], None]] = []
        self.killswitch = KillSwitch(osm, quote=quote, actor="risk", alert=lambda t: self._alert("stopp", t),
                                     price=getattr(self.venue, "price", None), sleep=sleep)
        self._guards: dict[str, bool] = {}

    # -- Einrichtung --------------------------------------------------------

    def add_strategy(self, strategy: Strategy, *, timeframe: str, capital: Decimal, pot: str | None = None) -> None:
        """Meldet eine Strategie an. Beim ersten Mal bekommt sie ihren Anteil (Anzeige und Ergebnis je Strategie),
        danach gilt der gespeicherte Stand. Die Groesse eines Trades bestimmt der Risk Manager, nicht dieser Anteil."""
        if strategy.name in self.slots:
            raise ValueError(f"Strategie {strategy.name!r} laeuft bereits")
        if strategy.stop_distance() is None:
            raise ValueError(f"Strategie {strategy.name!r} hat keinen Stop-Abstand und darf nicht handeln")
        if getattr(strategy, "order_type", OrderType.MARKET) is OrderType.LIMIT:
            # Sperre, bis der offene Punkt "Limit-Ausstieg" entschieden ist (docs/OFFENE-PUNKTE.md): der Order-Weg
            # verkauft einen Limit-Ausstieg sofort als Market-Order, der Backtest wartet auf das Limit. Eine
            # Limit-Strategie handelte im Betrieb anders als in ihrer Validation.
            if not self.read_only:
                audit(self.conn, "limit_strategy_refused", {"strategy": strategy.name}, account_id=self.account_id)
            raise ValueError(f"Strategie {strategy.name!r} handelt mit Limit-Orders. Der Order-Weg nimmt bis zur "
                             "Entscheidung zum Limit-Ausstieg nur Strategien mit Market-Orders an "
                             "(docs/OFFENE-PUNKTE.md).")
        pot = pot or strategy.area
        if self.read_only:
            if self._sleeve(strategy.name) is not None:     # nur Strategien zeigen, die der Handelsprozess angelegt hat
                self.slots[strategy.name] = Slot(strategy, pot, timeframe, TargetTracker())
            return
        self.slots[strategy.name] = Slot(strategy, pot, timeframe, TargetTracker())
        self.conn.execute(
            "INSERT INTO sleeves (account_id, strategy, mode, pot, timeframe, allocated, cash, updated_ts)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (account_id, strategy, mode) DO NOTHING",
            (self.account_id, strategy.name, self.mode, pot, timeframe, capital, capital, now_ms()),
        )
        self.conn.commit()
        # Nach einem Neustart gilt das zuletzt verarbeitete Ziel je Markt weiter. Sonst meldete die Strategie ihr
        # altes Ziel als "neu".
        done = self._last_processed(timeframe)
        for row in self.conn.execute(
                "SELECT DISTINCT ON (market) market, target_weight FROM signals"
                " WHERE account_id = ? AND mode = ? AND strategy = ? AND ts <= ? ORDER BY market, ts DESC, id DESC",
                (self.account_id, self.mode, strategy.name, done)).fetchall():
            self.slots[strategy.name].tracker.targets[row["market"]] = row["target_weight"]

    def warm_anchor(self, strategy: str, proposed: int) -> int:
        """Ab welcher Kerze diese Strategie aufgewaermt wird. Beim ersten Start gilt ``proposed`` und wird gespeichert;
        bei jedem Neustart gilt derselbe Punkt wieder. So rechnet die Strategie nach einem Neustart dieselbe Folge
        wie ohne (P3-F11): Indikatoren mit langem Gedaechtnis (RSI) und Zaehler (Haltedauer) haengen vom Startpunkt ab.
        Andere Parameter oder Maerkte sind eine andere Rechnung und bekommen einen neuen Startpunkt."""
        slot = self.slots[strategy]
        mark = json.dumps({"params": slot.strategy.params, "markets": slot.strategy.markets, "timeframe": slot.timeframe},
                          sort_keys=True, default=str)
        key = self._key("warm_anchor", strategy)
        stored = self._get(key)
        if stored is not None:
            saved = json.loads(stored)
            if saved["mark"] == mark:
                return int(saved["ts"])
        self._put(key, json.dumps({"ts": int(proposed), "mark": mark}, sort_keys=True))
        audit(self.conn, "warm_anchor_set", {"strategy": strategy, "ts": int(proposed), "replaced": stored is not None},
              account_id=self.account_id)
        return int(proposed)

    def warm_up(self, timeframe: str, history: dict[str, list[Candle]], since: dict[str, int] | None = None) -> int:
        """Fuettert die Strategien mit vergangenen Kerzen, ohne zu handeln. Liefert die Anzahl Kerzen.
        ``since``: je Strategie die erste Kerze ihres Aufwaermens (``warm_anchor``); ohne Angabe alle Kerzen."""
        by_ts: dict[int, dict[str, Candle]] = {}
        for market, candles in history.items():
            for c in candles:
                by_ts.setdefault(c.ts, {})[market] = c
        last = self._last_processed(timeframe)
        for ts in sorted(by_ts):
            self._observe(timeframe, by_ts[ts])
            for slot in self._slots(timeframe):
                if since is not None and ts < since[slot.strategy.name]:
                    continue
                slot.strategy.handle_bar(ts, {m: c for m, c in by_ts[ts].items() if m in slot.strategy.markets})
            last = max(last, ts)
        if by_ts:
            self._put(self._key("last_close", timeframe), str(last))
        return len(by_ts)

    def mark_start(self) -> int:
        """Haelt den Beginn des neuen Order-Wegs fest (offener Punkt 11: ab hier zaehlt die Frist fuer Paper Trading).
        Einmal gesetzt, bleibt das Datum."""
        key = self._key("orderpath_v11_start")
        stored = self._get(key)
        if stored is None:
            stored = str(int(self._clock() * 1000))
            self._put(key, stored)
            audit(self.conn, "orderpath_v11_start", {"ts": int(stored), "mode": self.mode}, account_id=self.account_id)
        return int(stored)

    # -- kleine Helfer ------------------------------------------------------

    def _key(self, *parts: Any) -> str:
        return ":".join(str(p) for p in (self.mode, self.account_id, *parts))

    def _writable(self) -> None:
        if self.read_only:
            raise RuntimeError("Diese Engine ist nur zum Ansehen geoeffnet und handelt nicht.")

    def _get(self, key: str, default: str | None = None) -> str | None:
        return kv_get(self.conn, key, default, account_id=self.account_id)

    def _put(self, key: str, value: str) -> None:
        kv_set(self.conn, key, value, account_id=self.account_id)

    def _slots(self, timeframe: str) -> list[Slot]:
        return [s for s in self.slots.values() if s.timeframe == timeframe]

    def _last_processed(self, timeframe: str) -> int:
        return int(self._get(self._key("last_close", timeframe), "-1"))

    def _sleeve(self, strategy: str) -> Row:
        return self.conn.execute("SELECT * FROM sleeves WHERE account_id = ? AND strategy = ? AND mode = ?",
                                 (self.account_id, strategy, self.mode)).fetchone()

    def _positions(self, strategy: str | None = None) -> list[Row]:
        sql = "SELECT * FROM positions WHERE account_id = ? AND mode = ?"
        args: list[Any] = [self.account_id, self.mode]
        if strategy:
            sql += " AND strategy = ?"
            args.append(strategy)
        return self.conn.execute(sql + " ORDER BY id", args).fetchall()

    def _position(self, strategy: str, market: str) -> Row | None:
        return self.conn.execute(
            "SELECT * FROM positions WHERE account_id = ? AND mode = ? AND strategy = ? AND market = ?",
            (self.account_id, self.mode, strategy, market)).fetchone()

    def _orders(self, states: tuple[str, ...], where: str = "", args: tuple = ()) -> list[Row]:
        return self.conn.execute(
            f"SELECT * FROM osm_orders WHERE account_id = ? AND mode = ? AND state = ANY(?) {where} ORDER BY id",
            (self.account_id, self.mode, list(states), *args)).fetchall()

    def sleeve_equity(self, strategy: str) -> Decimal:
        sleeve = self._sleeve(strategy)
        value = sum((p["qty"] * self.last_close.get(p["market"], p["avg_price"]) for p in self._positions(strategy)), ZERO)
        return sleeve["cash"] + value

    def pot_equity(self, pot: str) -> Decimal:
        rows = self.conn.execute("SELECT strategy FROM sleeves WHERE account_id = ? AND mode = ? AND pot = ?",
                                 (self.account_id, self.mode, pot)).fetchall()
        return sum((self.sleeve_equity(r["strategy"]) for r in rows), ZERO)

    def total_equity(self) -> Decimal:
        rows = self.conn.execute("SELECT strategy FROM sleeves WHERE account_id = ? AND mode = ?",
                                 (self.account_id, self.mode)).fetchall()
        return sum((self.sleeve_equity(r["strategy"]) for r in rows), ZERO) + sum(self._reserves().values(), ZERO)

    def initial_capital(self) -> Decimal:
        row = self.conn.execute("SELECT COALESCE(SUM(allocated), 0) FROM sleeves WHERE account_id = ? AND mode = ?",
                                (self.account_id, self.mode)).fetchone()
        return dec(row[0]) + sum(self._reserves().values(), ZERO)

    @property
    def halted(self) -> bool:
        """Angehalten: Stopp-Kennzeichen gesetzt (Abgleich, Notabschaltung) oder Stopp nach 15 % Drawdown."""
        return self.osm.flags.level() != "none" or bool(self.risk.stopped)

    def halt_reason(self) -> str:
        row = self.conn.execute("SELECT level, reason FROM stop_flags WHERE account_id = ? ORDER BY id DESC LIMIT 1",
                                (self.account_id,)).fetchone()
        parts = []
        if row is not None and row["level"] != "none":
            parts.append(f"{row['level']}: {row['reason']}")
        if self.risk.stopped:
            parts.append(f"Risk Manager: {self.risk.stopped}")
        return "; ".join(parts)

    def _observe(self, timeframe: str, bars: dict[str, Candle]) -> None:
        for market, bar in bars.items():
            prev = self._tf_close.get((timeframe, market))
            self.last_return[(timeframe, market)] = bar.close / prev - 1 if prev else ZERO
            self._tf_close[(timeframe, market)] = bar.close
            self.last_close[market] = bar.close
        # Marktphase immer am selben Markt des Zeitrahmens (dem ersten, also BTC)
        markets = sorted({m for slot in self._slots(timeframe) for m in slot.strategy.markets})
        if markets and markets[0] in bars:
            clf = self._regime.setdefault(timeframe, RegimeClassifier.for_timeframe(timeframe))
            self.phase[timeframe] = clf.update(bars[markets[0]].bar().close)

    def _alert(self, kind: str, text: str) -> None:
        try:
            self._notify(kind, text)
        except Exception as exc:        # eine kaputte Benachrichtigung darf den Handel nicht stoeren
            audit(self.conn, "notify_error", {"kind": kind, "error": str(exc)}, account_id=self.account_id)

    def _reserve_key(self, asset: str) -> str:
        return self._key("reserve", asset)

    def reserve(self, asset: str) -> Decimal:
        """Guthaben auf dem Konto, das keiner Strategie zugeteilt ist (z. B. Topf mit Kapitalanteil 0)."""
        return dec(self._get(self._reserve_key(asset), "0"))

    def set_reserve(self, asset: str, amount: Decimal) -> None:
        """Haelt fest, wie viel vom eingezahlten Guthaben keiner Strategie gehoert. Nur beim Einrichten."""
        self._writable()
        amount = dec(amount)
        if amount < 0:
            raise ValueError(f"Den Strategien ist mehr Kapital zugeteilt als eingezahlt ({asset}: {amount})")
        if amount != self.reserve(asset):
            self._put(self._reserve_key(asset), str(amount))
            audit(self.conn, "reserve_set", {"asset": asset, "amount": amount}, actor="setup", account_id=self.account_id)

    def _reserves(self) -> dict[str, Decimal]:
        return reserves(self.conn, self.mode, self.account_id)

    def _sell_cost_rate(self) -> Decimal:
        return sell_cost_rate(self.costs)

    def _floor_qty(self, market: str, qty: Decimal) -> Decimal:
        return floor_qty(qty, self.venue.market_info(market).qty_decimals)

    def _sellable(self, market: str, qty: Decimal, price: Decimal | None) -> bool:
        info = self.venue.market_info(market)
        qty = self._floor_qty(market, qty)
        return qty > 0 and qty >= info.min_qty and (price is None or qty * price >= info.min_notional)

    # -- Buchung bestaetigter Ausfuehrungen -----------------------------------

    def _sync(self) -> int:
        """Bucht jede bestaetigte Ausfuehrung genau einmal: Trade, Kasse, Position, Tagebuch, Transaktionsbuch."""
        rows = self.conn.execute(
            "SELECT f.fill_id, f.ts, f.qty, f.price, f.fee, f.fee_currency, o.id AS order_id, o.strategy, o.market,"
            " o.side, o.purpose, o.expected_price, o.stop_price, o.decision_id, o.client_order_id, o.exchange_order_id"
            " FROM osm_fills f JOIN osm_orders o ON o.id = f.order_id WHERE o.account_id = ? AND o.mode = ?"
            " AND NOT EXISTS (SELECT 1 FROM trades t WHERE t.account_id = o.account_id AND t.mode = o.mode"
            " AND t.fill_id = f.fill_id) ORDER BY f.id", (self.account_id, self.mode)).fetchall()
        blocked: set[tuple[str, str]] = set()
        booked = 0
        for row in rows:
            key = (row["strategy"], row["market"])
            if key in blocked:          # Reihenfolge je Position bleibt: nach einer nicht buchbaren wird nichts vorgezogen
                continue
            try:
                self._book(row)
                booked += 1
            except Exception as exc:
                self.conn.rollback()
                if self.conn.lost or isinstance(exc, ExecutionError):
                    raise               # Datenbank oder Boerse weg: das behandelt der Aufrufer, nichts ist verloren
                blocked.add(key)
                self._booking_failed(row, exc)
            except BaseException:
                self.conn.rollback()
                raise
        return booked

    def _booking_failed(self, row: Row, exc: Exception) -> None:
        """Eine bestaetigte Ausfuehrung laesst sich nicht buchen (z. B. Gebuehr in fremder Waehrung, kein Euro-Kurs,
        Pruefregel der Datenbank). Das darf den Bot nicht ohne Kennzeichen lahmlegen (P3-F01): Handel pausieren,
        einmal melden, die uebrigen Positionen weiter buchen. Die Ausfuehrung bleibt offen und wird bei jedem
        Durchlauf erneut versucht; Start, Abgleich und Notabschaltung scheitern daran nicht."""
        key = self._key("booking_failed", row["fill_id"])
        if self._get(key) is not None:
            return
        reason = str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__
        self._put(key, reason)
        self.conn.commit()
        audit(self.conn, "booking_failed", {"fill_id": row["fill_id"], "strategy": row["strategy"], "market": row["market"],
                                            "purpose": row["purpose"], "error": f"{type(exc).__name__}: {reason}"},
              account_id=self.account_id)
        if self.osm.flags.level() == "none":       # eine laufende Pause oder Glattstellung bleibt, wie sie ist
            self.osm.flags.set("pause", actor="engine", reason=f"Ausfuehrung {row['fill_id']} nicht buchbar: {reason}"[:500])
        self._alert("fehler", f"Ausfuehrung nicht buchbar ({row['strategy']} {row['market']}, {row['purpose']}): {reason}. "
                              "Handel pausiert, Position im Buch stimmt nicht mit der Boerse ueberein. Bitte pruefen.")

    def _book(self, f: Row) -> None:
        strategy, market, side = f["strategy"], f["market"], Side(f["side"])
        qty, price, fee = dec(f["qty"]), dec(f["price"]), dec(f["fee"])
        expected = dec(f["expected_price"]) if f["expected_price"] is not None else price
        self.conn.execute(
            "INSERT INTO trades (account_id, ts, strategy, market, side, qty, price, expected_price, fee, fee_currency,"
            " mode, osm_order_id, fill_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.account_id, f["ts"], strategy, market, side.value, qty, price, expected, fee, f["fee_currency"],
             self.mode, f["order_id"], f["fill_id"]))
        gross = qty * price
        pos = self._position(strategy, market)
        sleeve = self._sleeve(strategy)
        if sleeve is None:              # z. B. Glattstellung von Coins, die keiner Strategie gehoeren
            self.conn.execute(
                "INSERT INTO sleeves (account_id, strategy, mode, pot, timeframe, allocated, cash, updated_ts)"
                " VALUES (?, ?, ?, 'none', '-', 0, 0, ?)", (self.account_id, strategy, self.mode, f["ts"]))
        reason = "Stop-Loss an der Boerse" if f["purpose"] == "stop" else (
            "Notabschaltung" if f["purpose"] == "flatten" else self._reason(f["decision_id"]))
        if side is Side.BUY:
            self.conn.execute("UPDATE sleeves SET cash = cash - ?, updated_ts = ? WHERE account_id = ? AND strategy = ?"
                              " AND mode = ?", (gross + fee, f["ts"], self.account_id, strategy, self.mode))
            bought = (pos["qty_bought"] if pos else ZERO) + qty
            cost = (pos["cost"] if pos else ZERO) + gross + fee
            new_qty = (pos["qty"] if pos else ZERO) + qty
            slot = self.slots.get(strategy)
            dist = slot.strategy.stop_distance() if slot else None
            if dist is not None:
                stop = cost / bought * (ONE - dist)          # wie im Backtest: Stop-Abstand unter dem Einstand
            else:
                stop = dec(f["stop_price"]) if f["stop_price"] is not None else (pos["stop_price"] if pos else None)
            if pos:
                self.conn.execute("UPDATE positions SET qty = ?, qty_bought = ?, cost = ?, avg_price = ?, stop_price = ?,"
                                  " updated_ts = ? WHERE id = ?", (new_qty, bought, cost, cost / bought, stop, f["ts"], pos["id"]))
            else:
                signal_id = self._signal_of(f["decision_id"])
                tf = slot.timeframe if slot else ""
                self.conn.execute(
                    "INSERT INTO positions (account_id, strategy, market, qty, avg_price, mode, updated_ts, entry_ts,"
                    " qty_bought, cost, entry_reason, entry_signal_id, entry_phase, stop_price)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (self.account_id, strategy, market, new_qty, cost / bought, self.mode, f["ts"], f["ts"], bought, cost,
                     reason, signal_id, self.phase.get(tf, UNKNOWN), stop))
        elif pos is None and f["purpose"] == "flatten":
            # Die Glattstellung verkauft den Bestand der Boerse (die Wahrheit), auch Coins, die keiner Strategie
            # gehoeren. Der Erloes geht auf die Kasse "flatten"; gemeldet wird es als Abweichung.
            self.conn.execute("UPDATE sleeves SET cash = cash + ?, updated_ts = ? WHERE account_id = ? AND strategy = ?"
                              " AND mode = ?", (gross - fee, f["ts"], self.account_id, strategy, self.mode))
        else:
            if pos is None:
                raise ExecutionError(f"Verkauf ohne Position im Buch: {strategy} {market} ({f['fill_id']})")
            self.conn.execute("UPDATE sleeves SET cash = cash + ?, updated_ts = ? WHERE account_id = ? AND strategy = ?"
                              " AND mode = ?", (gross - fee, f["ts"], self.account_id, strategy, self.mode))
            left = pos["qty"] - qty
            sold, proceeds = pos["qty_sold"] + qty, pos["proceeds"] + gross - fee
            if left < 0:
                raise ExecutionError(f"Verkauf groesser als Position: {strategy} {market} ({f['fill_id']})")
            if not self._sellable(market, left, price):    # Rest unter der Mindestgroesse: Position geschlossen
                pnl = proceeds - pos["cost"]
                write_journal_entry(
                    self.conn, account_id=self.account_id, mode=self.mode, strategy=strategy, market=market,
                    entry_ts=pos["entry_ts"], exit_ts=f["ts"], entry_price=pos["cost"] / pos["qty_bought"],
                    exit_price=proceeds / sold, qty=pos["qty_bought"], pnl=pnl, pnl_pct=pnl / pos["cost"],
                    signal_reason=pos["entry_reason"], exit_reason=reason, signal_id=pos["entry_signal_id"],
                    market_phase=pos["entry_phase"])
                self.conn.execute("DELETE FROM positions WHERE id = ?", (pos["id"],))
            else:
                self.conn.execute("UPDATE positions SET qty = ?, qty_sold = ?, proceeds = ?, updated_ts = ? WHERE id = ?",
                                  (left, sold, proceeds, f["ts"], pos["id"]))
        if self.mode in ("paper", "live"):
            rate, source = eur_rate_for(market.split("/")[1], self._usdc_eur())
            out = book_fill(self.conn, mode=self.mode, exchange=self.exchange, market=market, side=side.value, qty=qty,
                            price=price, fee=fee, fee_currency=f["fee_currency"], ts=f["ts"],
                            exchange_order_id=f["exchange_order_id"], exchange_trade_id=f["fill_id"],
                            client_order_id=f["client_order_id"], strategy=strategy, eur_rate=rate,
                            eur_rate_source=source, account_id=self.account_id)
            if out.unmatched > 0:
                self._alert("fehler", f"Transaktionsbuch: Verkauf {market} ohne passenden Kauf ({out.unmatched})")
        self.conn.commit()
        if side is Side.SELL and pos is None:        # nur die Glattstellung kommt hier an (siehe oben)
            audit(self.conn, "flatten_sold_unbooked", {"market": market, "qty": str(qty), "fill": f["fill_id"]},
                  account_id=self.account_id)
            self._alert("fehler", f"Glattstellung verkaufte {qty} {market}, die keiner Strategie gehoerten")
        drift = price / expected - 1 if expected else ZERO
        self._alert("trade", f"{self.mode.upper()} {strategy}: {side.value} {qty:.6f} {market} zu {price:.6g} "
                             f"(erwartet {expected:.6g}, Abweichung {drift:+.2%}) - {reason}")
        if f["purpose"] == "stop":
            self._alert("stopp", f"Stop-Loss ausgeloest: {strategy} {market} zu {price:.6g}")

    def _usdc_eur(self) -> Decimal | None:
        return self.last_close.get("USDC/EUR")

    def _reason(self, decision_id: int | None) -> str:
        """Begruendung eines Trades: der Grund der Strategie (Signal), sonst der Grund der Entscheidung."""
        if decision_id is None:
            return ""
        signal_id = self._signal_of(decision_id)
        if signal_id is not None:
            row = self.conn.execute("SELECT reason FROM signals WHERE id = ?", (signal_id,)).fetchone()
            if row is not None and row[0]:
                return row[0]
        row = self.conn.execute("SELECT reason FROM portfolio_decisions WHERE id = ?", (decision_id,)).fetchone()
        return row[0] if row else ""

    def _signal_of(self, decision_id: int | None) -> int | None:
        if decision_id is None:
            return None
        row = self.conn.execute("SELECT detail_json FROM portfolio_decisions WHERE id = ?", (decision_id,)).fetchone()
        return json.loads(row[0]).get("signal_id") if row else None

    # -- Stops an der Boerse -----------------------------------------------------

    def _ensure_stops(self, ts: int) -> None:
        """Jede Position hat ihren Stop an der Boerse, ausser waehrend ein Verkauf unterwegs ist. Das gilt nach einem
        Einstieg, nach einem gescheiterten Verkauf und nach jedem Neustart."""
        for pos in self._positions():
            if not pos["stop_price"] or not self._sellable(pos["market"], pos["qty"], None):
                continue
            mine = self._orders(OPEN + ("created", "sent", "unknown"), "AND strategy = ? AND market = ?",
                                (pos["strategy"], pos["market"]))
            selling = any(o["purpose"] in ("exit", "flatten") and o["state"] in IN_FLIGHT for o in mine)
            active = [o for o in mine if o["purpose"] == "stop"]
            if active:
                # Der Stop deckt immer die ganze Position: waechst sie (Limit-Einstieg in Teilen) oder aendert sich
                # der Stop-Kurs, wird der Stop ersetzt. Erst stornieren, dann neu setzen: nie zwei aktive Stops (P3-F04).
                stop = active[0]
                want_qty, want_trigger = self._floor_qty(pos["market"], pos["qty"]), dec(pos["stop_price"])
                same = dec(stop["qty"]) == want_qty and dec(stop["trigger_price"]) == want_trigger
                if same or selling or stop["state"] not in OPEN:
                    continue
                self.osm.cancel(int(stop["id"]))
                if self.osm._row(int(stop["id"]))["state"] != "cancelled":
                    continue                          # inzwischen ausgeloest oder unklar: der naechste Durchlauf sieht es
            if selling:
                continue
            last = self.conn.execute("SELECT id, state, error FROM osm_orders WHERE account_id = ? AND mode = ? AND strategy = ?"
                                     " AND market = ? AND purpose = 'stop' AND created_ts >= ? ORDER BY id DESC LIMIT 1",
                                     (self.account_id, self.mode, pos["strategy"], pos["market"], pos["entry_ts"])).fetchone()
            if last is not None and last["state"] == "rejected":
                # "Nie angekommen" (Zeitueberschreitung, die Boerse hat den Stop nie gesehen) ist keine Ablehnung:
                # einmal neu setzen. Erst wenn auch der zweite Versuch nicht ankommt, gilt wie bei einer echten
                # Ablehnung: keine Position ohne Stop (P3-N01).
                lost = self._lost_stops(pos)
                if lost == 1:
                    audit(self.conn, "stop_resent", {"strategy": pos["strategy"], "market": pos["market"],
                                                     "after": int(last["id"])}, account_id=self.account_id)
                else:
                    self._stop_rejected(pos, last, ts, lost=lost)   # kein neuer Versuch mit Stop
                    continue
            n = self.conn.execute("SELECT COUNT(*) FROM osm_orders WHERE account_id = ? AND mode = ? AND strategy = ?"
                                  " AND market = ? AND purpose = 'stop'",
                                  (self.account_id, self.mode, pos["strategy"], pos["market"])).fetchone()[0]
            self.osm.submit(OrderSpec(pos["strategy"], pos["market"], Side.SELL, "stopLoss", "stop",
                                      f"{pos['entry_ts']}-{n}", qty=self._floor_qty(pos["market"], pos["qty"]),
                                      trigger_price=dec(pos["stop_price"]), expected_price=dec(pos["stop_price"])))

    def _lost_stops(self, pos: Row) -> int:
        """Wie viele Stop-Orders dieser Position zuletzt in Folge nie bei der Boerse angekommen sind."""
        rows = self.conn.execute("SELECT state, error FROM osm_orders WHERE account_id = ? AND mode = ? AND strategy = ?"
                                 " AND market = ? AND purpose = 'stop' AND created_ts >= ? ORDER BY id DESC",
                                 (self.account_id, self.mode, pos["strategy"], pos["market"], pos["entry_ts"])).fetchall()
        lost = 0
        for row in rows:
            if row["state"] != "rejected" or row["error"] != NEVER_ARRIVED:
                break
            lost += 1
        return lost

    def _stop_rejected(self, pos: Row, stop: Row, ts: int, *, lost: int = 0) -> None:
        """Die Boerse hat den Stop einer Position abgelehnt (P3-F03). Eine Position ohne Stop gibt es nicht
        (Betriebssicherung 1): Alarm, keine neuen Einstiege (Pause), und die Position wird sofort zum Markt verkauft.
        Der Verkauf laeuft als ``flatten`` und geht auch in der Pause raus. Gemeldet wird je Position einmal. Scheitert
        auch der Schutzverkauf, wird er je Kerze einmal wiederholt und das eigens gemeldet."""
        slot = self.slots.get(pos["strategy"])
        step = timeframe_ms(slot.timeframe) if slot is not None else 3_600_000
        sales = self.conn.execute(
            "SELECT state FROM osm_orders WHERE account_id = ? AND mode = ? AND strategy = ? AND market = ?"
            " AND purpose = 'flatten' AND created_ts >= ? ORDER BY id", (self.account_id, self.mode, pos["strategy"],
                                                                         pos["market"], pos["entry_ts"])).fetchall()
        if any(r["state"] not in ("rejected", "cancelled") for r in sales):
            return                                # ein Schutzverkauf wartet oder laeuft: nichts weiter
        key = self._key("stop_rejected", pos["strategy"], pos["market"], pos["entry_ts"])
        reason = (stop["error"] or "ohne Angabe")[:300]
        text = (f"Stop fuer {pos['strategy']} {pos['market']} ist zweimal nicht angekommen (Zeitueberschreitung)" if lost
                else f"Stop fuer {pos['strategy']} {pos['market']} von der Boerse abgelehnt: {reason}")
        if self._get(key) is None:
            self._put(key, reason)
            self.conn.commit()
            audit(self.conn, "stop_rejected", {"strategy": pos["strategy"], "market": pos["market"],
                                               "order": int(stop["id"]), "error": reason}, account_id=self.account_id)
            if self.osm.flags.level() == "none":
                self.osm.flags.set("pause", actor="engine", reason=text[:500])
            self._alert("stopp", text + ". Keine Position ohne Stop: sie wird jetzt zum Markt verkauft, neue Einstiege "
                                 "sind pausiert. Freigabe mit trady resume.")
        elif any(r["state"] == "rejected" for r in sales) and self._get(key + ":sale") is None:
            # nur ein von der Boerse abgelehnter Schutzverkauf ist gescheitert; ein verworfener (Freigabe) nicht
            self._put(key + ":sale", "gescheitert")
            self.conn.commit()
            audit(self.conn, "protective_sale_failed", {"strategy": pos["strategy"], "market": pos["market"]},
                  account_id=self.account_id)
            self._alert("stopp", f"Schutzverkauf gescheitert: {pos['strategy']} {pos['market']} ist ohne Stop an der "
                                 "Boerse. Er wird zu jeder Kerze wiederholt. Bitte pruefen und notfalls von Hand "
                                 "verkaufen (docs/NOTFALL.md).")
        qty = self._floor_qty(pos["market"], pos["qty"])
        self.osm.submit(OrderSpec(pos["strategy"], pos["market"], Side.SELL, "market", "flatten",
                                  f"nostop-{pos['entry_ts']}-{(ts // step) * step}", qty=qty))

    def _expire_entries(self) -> None:
        """Ein genehmigter Einstieg, der nicht gesendet werden konnte (Boerse nicht erreichbar, Anfragesperre), verfaellt
        nach derselben Frist, nach der Daten als veraltet gelten. Sonst ginge er Tage spaeter ohne neue Pruefung durch
        Portfolio und Risk Manager raus (P3-F05). Die Ablehnung steht wie jede Entscheidung im Journal."""
        now = int(self._clock() * 1000)
        for row in self._orders(("created",), "AND purpose = 'entry'"):
            slot = self.slots.get(row["strategy"])
            if slot is None:
                continue
            limit = self.max_data_age_candles * timeframe_ms(slot.timeframe)
            # Alter der Entscheidung: der Kerzenschluss, zu dem Portfolio und Risk Manager geprueft haben
            decided = self.conn.execute("SELECT ts FROM portfolio_decisions WHERE id = ?", (row["decision_id"],)).fetchone() \
                if row["decision_id"] is not None else None
            since = int(decided[0]) if decided is not None else int(row["created_ts"])
            if now - since <= limit:
                continue
            reason = "Einstieg verfallen: nicht rechtzeitig gesendet, kein Einstieg auf alten Daten"
            self.osm._move(row, "cancelled", reason)
            price = dec(row["expected_price"] or row["limit_price"] or ZERO)
            self.portfolio.refuse(Want(row["strategy"], slot.pot, row["market"], "enter", price,
                                       dec(row["stop_price"]) if row["stop_price"] is not None else None, ZERO, reason,
                                       signal_id=self._signal_of(row["decision_id"])), reason, now)
            audit(self.conn, "entry_expired", {"order": int(row["id"]), "strategy": row["strategy"], "market": row["market"],
                                               "age_ms": now - since}, account_id=self.account_id)

    def _cancel_stops_for_exits(self) -> None:
        """Ein Verkauf braucht die Coins, die der Stop an der Boerse bindet: den Stop unmittelbar vorher stornieren.
        Nur, wenn der Verkauf jetzt auch gesendet wird (Markt nicht blockiert). In der Pause laufen Ausstiege weiter
        (Klarstellung vom 17.12.2026); in der Glattstellung verkauft die Notabschaltung selbst."""
        if self.osm.flags.level() == "flatten":
            return
        blocked = self.osm.blocked_markets()
        for ex in self._orders(("created",), "AND purpose = 'exit'"):
            if ex["market"] in blocked:
                continue
            for stop in self._orders(OPEN, "AND purpose = 'stop' AND strategy = ? AND market = ?",
                                     (ex["strategy"], ex["market"])):
                self.osm.cancel(int(stop["id"]))

    def _execute(self, ts: int) -> None:
        try:
            self.osm.resolve_unknown()             # Unbekanntes in jedem Durchlauf klaeren, nicht erst beim Neustart (P3-F02)
            self._sync()
            self._expire_entries()
            self._cancel_stops_for_exits()
            self.osm.process()
            self._sync()
            self._ensure_stops(ts)
            self.osm.process()
            self._sync()
            self.connection_ok = True
        except ExecutionError as exc:
            self.connection_ok = False
            audit(self.conn, "venue_error", {"error": str(exc)}, account_id=self.account_id)
            self._alert("fehler", f"Boersenfehler: {exc}. Stops an der Boerse bleiben; naechster Versuch folgt.")

    # -- Ablauf -------------------------------------------------------------

    def has_pending_market_orders(self, timeframe: str) -> bool:
        return bool(self._orders(("created",)))

    def _finest(self, market: str) -> str | None:
        tfs = [s.timeframe for s in self.slots.values() if market in s.strategy.markets]
        return min(tfs, key=timeframe_ms) if tfs else None

    def on_open(self, timeframe: str, ts: int, prices: dict[str, Decimal]) -> None:
        """Neue Kerze beginnt: aktueller Kurs an die (Paper-)Boerse, wartende Auftraege senden, buchen."""
        self._writable()
        setter = getattr(self.venue, "set_price", None)
        if setter is not None:
            for market, price in prices.items():
                setter(market, price)
        self._execute(ts)

    def on_close(self, timeframe: str, ts: int, bars: dict[str, Candle], now: int | None = None) -> None:
        """Verarbeitet eine geschlossene Kerze. Dieselbe Kerze wird nie zweimal verarbeitet."""
        self._writable()
        step = timeframe_ms(timeframe)
        close_time = ts + step
        now = close_time if now is None else now
        if ts <= self._last_processed(timeframe):
            return
        self._put(self._key("heartbeat"), str(int(self._clock() * 1000)))

        apply = getattr(self.venue, "apply_bar", None)
        try:
            if apply is not None:
                for market, bar in bars.items():
                    if self._finest(market) == timeframe:
                        apply(market, bar)
            self.osm.resolve_unknown()
            self.osm.refresh()
            self._sync()
            self._ensure_stops(close_time)
            # Ein- und Ausstiege gehen erst zur naechsten Eroeffnung raus; der Schutzverkauf nach abgelehntem Stop sofort
            self.osm.process(only=("stop", "flatten"))
            self._sync()
        except ExecutionError as exc:
            self.connection_ok = False
            audit(self.conn, "venue_error", {"error": str(exc)}, account_id=self.account_id)
            self._alert("fehler", f"Boersenfehler: {exc}")
        self._observe(timeframe, bars)
        for slot in self._slots(timeframe):
            self.conn.execute("INSERT INTO equity_snapshots (account_id, strategy, mode, ts, equity) VALUES (?, ?, ?, ?, ?)"
                              " ON CONFLICT (account_id, strategy, mode, ts) DO UPDATE SET equity = excluded.equity",
                              (self.account_id, slot.strategy.name, self.mode, close_time, self.sleeve_equity(slot.strategy.name)))
        self.conn.commit()
        self._expire_limits(close_time, step)

        wants: list[Want] = []
        stale = max(0, now - close_time) > self.max_data_age_candles * step
        for slot in self._slots(timeframe):
            own = {m: c for m, c in bars.items() if m in slot.strategy.markets}
            wanted = slot.strategy.handle_bar(ts, own)        # immer, auch angehalten (offener Punkt 7)
            for sig in slot.tracker.changed(wanted):
                want = self._want(slot, sig, ts)
                if want is None:
                    continue
                # Kurssprung-Schutz (Bauplan 7): dieselbe Funktion wie im Backtest, nur fuer Einstiege
                jump = price_jump_refusal(self.last_return.get((timeframe, sig.market)), self.max_price_jump) \
                    if want.action == "enter" else None
                if jump is not None:
                    self.portfolio.refuse(want, jump, close_time)
                    continue
                wants.append(want)
            wants.extend(self._retry_exits(slot, wants))
        refused = []
        flag = self.osm.flags.level()
        if wants and (stale or not self.data_ok or not self.connection_ok or flag != "none"):
            why = (f"Stopp-Kennzeichen {flag}" if flag != "none" else "Daten veraltet" if stale
                   else "Datenquelle gestoert" if not self.data_ok else "Boerse gestoert")
            refused = [w for w in wants if w.action == "enter"]
            wants = [w for w in wants if w.action != "enter"]
            for w in refused:
                self.portfolio.refuse(w, f"{why}: kein Einstieg", close_time)
        book = self._book_state(close_time)
        intents = self.portfolio.decide(wants, positions=self._exposures(), pending=self._pending_exposures(),
                                        book=book, ts=close_time)
        for intent in intents:
            self._submit(intent, ts)
        for pot in {s.pot for s in self.slots.values()}:
            self._put(self._key("pot_equity", pot), str(self.pot_equity(pot)))
        self._put(self._key("last_close", timeframe), str(ts))

    def _want(self, slot: Slot, sig: Signal, ts: int) -> Want | None:
        name = slot.strategy.name
        signal_id = self._record_signal(slot, sig, ts)
        close = self.last_close.get(sig.market)
        if close is None:
            return None
        pos = self._position(name, sig.market)
        pending = self._orders(OPEN + ("created", "sent", "unknown"), "AND purpose = 'entry' AND strategy = ? AND market = ?",
                               (name, sig.market))
        if sig.target_weight == ZERO:
            for row in pending:                       # Einstieg noch nicht ausgefuehrt: zuruecknehmen
                if row["state"] == "created":
                    self.osm._move(row, "cancelled", "Ziel ist wieder 0")
                elif row["state"] in OPEN:
                    self.osm.cancel(int(row["id"]))
            if pos is None:
                return None
            return Want(name, slot.pot, sig.market, "exit", close, None, ZERO, sig.reason or f"Signal {signal_id}")
        if pos is not None or pending:
            return None                               # schon investiert: Gewichtsaenderung ohne neuen Trade
        dist = slot.strategy.stop_distance()
        price = sig.limit_price if sig.order_type is OrderType.LIMIT and sig.limit_price else close
        return Want(name, slot.pot, sig.market, "enter", price, price * (ONE - dist), entry_cost_rate(self.costs),
                    sig.reason or f"Signal {signal_id}", signal_id=signal_id,
                    limit=sig.order_type is OrderType.LIMIT)

    def _retry_exits(self, slot: Slot, wants: list[Want]) -> list[Want]:
        """Ziel 0, Position noch offen, kein Verkauf unterwegs: der letzte Verkauf ist gescheitert (abgelehnt, storniert).
        Erneut verkaufen, bis die Position zu ist. Der neue Auftrag hat eine neue Kennung (Kerzenzeit)."""
        out = []
        name = slot.strategy.name
        planned = {(w.strategy, w.market) for w in wants}
        for pos in self._positions(name):
            market = pos["market"]
            if (name, market) in planned or slot.tracker.targets.get(market) != ZERO:
                continue                              # Ziel unbekannt oder ueber 0: kein Ausstieg gewollt
            busy = self._orders(OPEN + ("created", "sent", "unknown"),
                                "AND purpose IN ('exit', 'flatten') AND strategy = ? AND market = ?", (name, market))
            close = self.last_close.get(market)
            if busy or close is None:
                continue
            last = self.conn.execute("SELECT state FROM osm_orders WHERE account_id = ? AND mode = ? AND strategy = ?"
                                     " AND market = ? AND purpose = 'exit' AND created_ts >= ? ORDER BY id DESC LIMIT 1",
                                     (self.account_id, self.mode, name, market, pos["entry_ts"])).fetchone()
            why = last["state"] if last is not None else "nicht gesendet"
            self._report_failed_sale(name, market, pos, why)
            out.append(Want(name, slot.pot, market, "exit", close, None, ZERO, "Verkauf wiederholt"))
        return out

    def _report_failed_sale(self, name: str, market: str, pos: Row, why: str) -> None:
        """Je Position einmal protokolliert und gemeldet, nicht bei jeder Kerze."""
        key = self._key("exit_retry", name, market, pos["entry_ts"])
        if self._get(key) is not None:
            return
        self._put(key, why)
        audit(self.conn, "order_retry", {"strategy": name, "market": market, "why": why}, account_id=self.account_id)
        self._alert("fehler", f"Verkauf gescheitert, wird wiederholt: {name} {market} ({why})")

    def _record_signal(self, slot: Slot, sig: Signal, ts: int) -> int:
        name = slot.strategy.name
        seen = self.conn.execute(
            "SELECT id FROM signals WHERE account_id = ? AND mode = ? AND strategy = ? AND market = ? AND ts = ?"
            " ORDER BY id LIMIT 1", (self.account_id, self.mode, name, sig.market, ts)).fetchone()
        if seen is not None:
            return int(seen[0])
        cur = self.conn.execute(
            "INSERT INTO signals (account_id, ts, strategy, market, target_weight, order_type, limit_price, reason,"
            " meta_json, mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (self.account_id, ts, name, sig.market, sig.target_weight, sig.order_type.value, sig.limit_price,
             sig.reason, json.dumps(sig.meta, default=str), self.mode))
        signal_id = int(cur.fetchone()[0])
        self.conn.commit()
        context = {"phase": self.phase.get(slot.timeframe, UNKNOWN), "price": self.last_close.get(sig.market),
                   "last_return": self.last_return.get((slot.timeframe, sig.market), ZERO), "pot": slot.pot,
                   "timeframe": slot.timeframe, "held": self._position(name, sig.market) is not None}
        for hook in self.signal_hooks:
            try:
                hook(signal_id, slot, sig, context)
            except Exception as exc:    # Agenten duerfen den Handel nie stoeren (Schattenmodus)
                audit(self.conn, "signal_hook_error", {"signal_id": signal_id, "error": repr(exc)},
                      account_id=self.account_id)
        return signal_id

    def _expire_limits(self, close_time: int, step: int) -> None:
        for row in self._orders(OPEN, "AND purpose = 'entry' AND order_type = 'limit'"):
            if close_time - int(row["created_ts"]) >= self.limit_ttl_bars * step:
                try:
                    self.osm.cancel(int(row["id"]))
                except ExecutionError as exc:
                    self.connection_ok = False
                    self._alert("fehler", f"Limit-Order {row['market']} nicht storniert: {exc}")

    def _book_state(self, ts: int) -> Book:
        book = self.risk.update(self.total_equity(), ts)
        try:
            status = self.venue.status()
        except ExecutionError as exc:
            self.connection_ok = False
            status = VenueStatus(False, False, f"nicht erreichbar: {exc}")
        book = replace(book, venue=status, on_exchange_eur=self.total_equity(), usdc_eur=self._usdc_eur())
        for g in guards(book, self.risk.cfg):
            was = self._guards.get(g.guard, False)
            if g.triggered != was:
                self._guards[g.guard] = g.triggered
                self.conn.execute("INSERT INTO guard_events (account_id, ts, guard, state, detail_json)"
                                  " VALUES (?, ?, ?, ?, ?)", (self.account_id, ts, g.guard,
                                                              "ausgeloest" if g.triggered else "ok",
                                                              json.dumps(g.detail, sort_keys=True)))
                self.conn.commit()
                # Guthaben ueber dem Boersenlimit ist kein Alarm (Entscheidung vom 17.12.2026, Befund 4): dafuer gibt
                # es unten einmal taeglich eine Info mit dem Betrag zum Abheben
                if g.triggered and g.guard != "exchange_limit":
                    self._alert("stopp", f"Waechter {g.guard} ausgeloest: {g.detail}")
        self._announce_surplus(book, ts)
        self._announce_pauses(book, ts)
        return book

    def _announce_surplus(self, book: Book, ts: int) -> None:
        """Liegt auf der Boerse mehr als das Boersenlimit (Bauplan B: Ueberschuss anzeigen), kommt einmal je UTC-Tag
        eine Info mit dem Betrag zum Abheben. Keine Pause, kein Alarm; gehandelt wird weiter mit hoechstens dem
        Limit, das Limit selbst bleibt."""
        limit = self.risk.cfg.trading_capital_eur
        if book.on_exchange_eur is None or book.on_exchange_eur <= limit:
            return
        key, today = self._key("surplus_note"), str(ts // DAY_MS)
        if self._get(key) == today:
            return
        self._put(key, today)
        self.conn.commit()
        over = book.on_exchange_eur - limit
        self._alert("info", f"Boersenlimit: Auf der Boerse liegen {book.on_exchange_eur:.2f} EUR, das Limit ist "
                            f"{limit:.2f} EUR. Du kannst {over:.2f} EUR abheben. Der Handel laeuft unveraendert weiter.")

    PAUSE_NOTES = {
        "drawdown_pause": ("Risk Manager: Pause. {reason}. Keine neuen Einstiege; Ausstiege und Stops laufen weiter. "
                           "Ende nur durch dich mit trady resume.",
                           "Risk Manager: Drawdown-Pause aufgehoben. Einstiege sind wieder erlaubt."),
        "daily": ("Risk Manager: {reason}. Keine neuen Einstiege bis zum naechsten UTC-Tag; Ausstiege und Stops "
                  "laufen weiter.",
                  "Risk Manager: Tagesverlustgrenze beendet (neuer UTC-Tag). Einstiege sind wieder erlaubt."),
        "weekly": ("Risk Manager: {reason}. Keine neuen Einstiege bis zum naechsten Wochenbeginn (Montag 00:00 UTC); "
                   "Ausstiege und Stops laufen weiter.",
                   "Risk Manager: Wochenverlustgrenze beendet (neue Woche). Einstiege sind wieder erlaubt."),
    }

    def _announce_pauses(self, book: Book, ts: int) -> None:
        """Jede Pause des Risk Managers wird gemeldet, mit Grund und Stand: einmal beim Beginn, einmal beim Ende.
        Solange die Drawdown-Pause gilt, kommt einmal je UTC-Tag eine Erinnerung (Klarstellung vom 17.12.2026). Der
        Stand der Meldungen ist gespeichert und ueberlebt einen Neustart."""
        today = str(ts // DAY_MS)
        for name, reason in loss_states(book, self.risk.cfg).items():
            key = self._key("pause_note", name)
            noted = self._get(key) or ""
            begin, end = self.PAUSE_NOTES[name]
            if reason and not noted:
                self._put(key, today)
                self.conn.commit()
                audit(self.conn, "risk_pause_begin", {"pause": name, "reason": reason}, account_id=self.account_id)
                self._alert("stopp", begin.format(reason=reason))
            elif not reason and noted:
                self._put(key, "")
                self.conn.commit()
                audit(self.conn, "risk_pause_end", {"pause": name}, account_id=self.account_id)
                self._alert("info", end)
            elif reason and name == "drawdown_pause" and noted != today:
                self._put(key, today)
                self.conn.commit()
                self._alert("stopp", f"Erinnerung: Die Drawdown-Pause gilt weiter ({reason}); aktueller Stand "
                                     f"{book.equity:.2f}. Keine neuen Einstiege. Ende nur durch dich mit trady resume.")

    def _exposures(self) -> list[Exposure]:
        out = []
        for p in self._positions():
            slot = self.slots.get(p["strategy"])
            price = self.last_close.get(p["market"], p["avg_price"])
            stop = p["stop_price"] if p["stop_price"] else ZERO
            out.append(Exposure(p["strategy"], slot.pot if slot else "swing", p["market"], p["qty"], price,
                                min(stop, price), self._sell_cost_rate()))
        return out

    def _pending_exposures(self) -> list[Exposure]:
        out = []
        for o in self._orders(OPEN + ("created", "sent", "unknown"), "AND purpose = 'entry'"):
            slot = self.slots.get(o["strategy"])
            price = dec(o["expected_price"] or o["limit_price"] or self.last_close.get(o["market"], ZERO))
            qty = dec(o["qty"]) - dec(o["filled"] or 0)
            if qty <= 0 or price <= 0:
                continue
            stop = dec(o["stop_price"]) if o["stop_price"] is not None else ZERO
            out.append(Exposure(o["strategy"], slot.pot if slot else "swing", o["market"], qty, price, min(stop, price),
                                self._sell_cost_rate()))
        return out

    def _submit(self, intent: Intent, ts: int) -> None:
        if intent.action == "flatten":
            # einmal glattstellen; danach nur, solange noch etwas offen ist (der Stopp bleibt bis zu deiner Freigabe)
            if self.osm.flags.level() != "flatten" or self._positions():
                self.flatten(intent.reason)
            return
        if intent.action == "entry":
            qty = self._floor_qty(intent.market, intent.qty)
            limit = self.conn.execute("SELECT detail_json FROM portfolio_decisions WHERE id = ?",
                                      (intent.decision_id,)).fetchone()
            use_limit = bool(json.loads(limit[0]).get("limit")) if limit else False
            if qty <= 0:
                self._alert("fehler", f"{intent.strategy} {intent.market}: Menge nach Rundung 0, kein Einstieg")
                return
            self.osm.submit(OrderSpec(intent.strategy, intent.market, Side.BUY, "limit" if use_limit else "market",
                                      "entry", str(ts), qty=qty, limit_price=intent.price if use_limit else None,
                                      decision_id=intent.decision_id, expected_price=intent.price,
                                      stop_price=intent.stop))
            return
        # exit und close_day: die ganze Position, so viel die Boerse annimmt
        pos = self._position(intent.strategy, intent.market)
        if pos is None:
            return
        qty = self._floor_qty(intent.market, pos["qty"])
        if not self._sellable(intent.market, qty, intent.price):
            self._report_failed_sale(intent.strategy, intent.market, pos,
                                     f"Menge {pos['qty']} unter der Mindestgroesse der Boerse")
            return
        self.osm.submit(OrderSpec(intent.strategy, intent.market, Side.SELL, "market", "exit", f"{ts}-{intent.action}",
                                  qty=qty, decision_id=intent.decision_id, expected_price=intent.price))

    # -- Notabschaltung und Abgleich ----------------------------------------

    def kill(self, reason: str, actor: str) -> None:
        """Notabschaltung Stufe Glattstellen. Stoppt den Handel bis ein Mensch ihn wieder freigibt."""
        self.flatten(reason, actor=actor)

    def flatten(self, reason: str, actor: str = "risk") -> str:
        self._writable()
        self.killswitch.actor = actor
        result = self.killswitch.flatten(reason)
        self._sync()
        return result.status

    def pause(self, reason: str, actor: str) -> None:
        self._writable()
        self.killswitch.actor = actor
        self.killswitch.pause(reason)

    def reconcile(self, tolerance: Decimal | str = "0.00000001") -> list[str]:
        """Vergleicht Bestaende und offene Orders mit der Boerse (die Boerse ist die Wahrheit). Abweichung:
        Stopp-Kennzeichen Pause und Alarm. Aufheben kann das nur ein Mensch."""
        tolerance = dec(tolerance)
        try:
            # Bauplan H: "Unbekannt blockiert den Markt bis zum Abgleich. Abgleich regelmaessig." Erst mit der eigenen
            # ID nachfragen, dann buchen; eine Position, deren Verkauf nie ankam, bekommt sofort wieder ihren Stop.
            self.osm.resolve_unknown()
            self.osm.refresh()
            self._sync()
            if not self.read_only:
                self._ensure_stops(int(self._clock() * 1000))
                # Stops, und der Schutzverkauf nach einem verlorenen Stop. Waehrend einer Glattstellung sendet nur
                # die Notabschaltung selbst ihre Verkaeufe (sie bestaetigt und meldet das Ergebnis).
                self.osm.process(only=("stop",) if self.osm.flags.level() == "flatten" else ("stop", "flatten"))
                self._sync()
            diffs = self.osm.reconcile(tolerance, quotes={self.quote})
            actual = self.venue.balances()
        except ExecutionError as exc:
            self.connection_ok = False
            self._alert("fehler", f"Abgleich nicht moeglich: {exc}")
            return [f"Abgleich nicht moeglich: {exc}"]
        self.connection_ok = True
        cash = dec(self.conn.execute("SELECT COALESCE(SUM(cash), 0) FROM sleeves WHERE account_id = ? AND mode = ?",
                                     (self.account_id, self.mode)).fetchone()[0])
        want = cash + self.reserve(self.quote)
        have = actual.get(self.quote, ZERO)
        if abs(want - have) > tolerance * max(ONE, abs(want)):
            text = f"{self.quote}: Bot {want:.8f}, Boerse {have:.8f}"
            diffs.append(text)
            self.osm.flags.set("pause", actor="reconcile", reason=f"Abgleich mit der Boerse weicht ab: {text}"[:500])
            self._alert("fehler", f"Abgleich mit der Boerse weicht ab: {text}. Handel pausiert.")
        if diffs:
            audit(self.conn, "reconcile_mismatch", {"diffs": diffs}, account_id=self.account_id)
        return diffs

    def resume(self, actor: str, reason: str = "Freigabe nach Pruefung") -> None:
        """Hebt Pause oder Glattstellung auf. Nur fuer Menschen."""
        require_human(actor, "den Halt aufheben")
        self.osm.flags.set("none", actor=actor, reason=reason)
        if self.risk.paused:                 # die Drawdown-Pause endet nur so (Klarstellung vom 17.12.2026)
            self.risk.release_pause(actor=actor, reason=reason)
        audit(self.conn, "halt_resumed", {"reason": reason}, actor=actor, account_id=self.account_id)
