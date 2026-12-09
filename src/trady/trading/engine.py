"""Handels-Engine fuer Paper Trading (und spaeter live).

Sie nutzt dieselben Strategien, dieselbe Signal-Logik und dieselben
Ausfuehrungsregeln wie der Backtest. Zwischen Signal und Order sitzt der
Risk Manager. Alles Wichtige steht in der Datenbank und ueberlebt Neustarts.

Ablauf je Kerze eines Zeitrahmens:

``on_open(timeframe, ts, preise)``
    Market-Orders aus der vorigen Kerze werden zum aktuellen Kurs ausgefuehrt,
    Verkaeufe zuerst, dann Kaeufe.

``on_close(timeframe, ts, kerzen)``
    Limit-Orders und Stops pruefen, bewerten, Strategien befragen, neue Orders
    durch den Risk Manager schicken.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal

from trady.core.money import DUST, ONE, ZERO, dec

import json
from trady.core.db import Connection, Row
import time
from dataclasses import dataclass
from typing import Any, Callable

from trady.core.regimes import UNKNOWN, RegimeClassifier
from trady.core.db import DEFAULT_ACCOUNT_ID, audit, kv_get, kv_set, now_ms
from trady.trading.exchange.base import (ExecFill, ExecOrder, ExecutionError, Executor, OrderInvalid, new_client_order_id,
                                  validate_order)
from trady.core.models import Candle, OrderType, Side, Signal, timeframe_ms
from trady.trading.risk.limits import require_human
from trady.trading.risk.manager import OrderIntent, RiskContext, RiskManager
from trady.core.strategies.base import Strategy, TargetTracker
from trady.core.strategies.indicators import Atr
from trady.trading.journal import write_journal_entry

DAY_MS = 86_400_000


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
        executor: Executor,
        risk: RiskManager,
        *,
        account_id: int = DEFAULT_ACCOUNT_ID,
        notify: Callable[[str, str], None] | None = None,
        min_rebalance: Decimal | str = "0.02",
        limit_ttl_bars: int = 1,
        limit_exit_fallback: bool = True,
        stop_pct: dict[str, Decimal] | None = None,
        clock: Callable[[], float] = time.time,
        read_only: bool = False,
    ) -> None:
        self.conn = conn
        self.executor = executor
        self.risk = risk
        self.account_id = account_id
        self.mode = executor.mode
        self._notify = notify or (lambda kind, text: None)
        self.min_rebalance = dec(min_rebalance)
        self.limit_ttl_bars = limit_ttl_bars
        self.limit_exit_fallback = limit_exit_fallback
        self.stop_pct = {pot: dec(v) for pot, v in (stop_pct or {}).items()}
        self._clock = clock
        self.read_only = read_only      # nur ansehen (Status, Research): legt nichts an, handelt nicht
        self.slots: dict[str, Slot] = {}
        self.last_close: dict[str, Decimal] = {}
        self.last_return: dict[tuple[str, str], Decimal] = {}     # je (Zeitrahmen, Markt)
        self._tf_close: dict[tuple[str, str], Decimal] = {}
        self._atr: dict[tuple[str, str], Atr] = {}
        self._regime: dict[str, RegimeClassifier] = {}
        self.phase: dict[str, str] = {}
        self.connection_ok = True      # Verbindung zur Boerse (Orders, Kontostand)
        self.data_ok = True            # Verbindung zur Datenquelle (Kerzen, Kurse)
        self.signal_hooks: list[Callable[[int, Slot, Signal, dict[str, Any]], None]] = []

    # -- Einrichtung --------------------------------------------------------

    def add_strategy(self, strategy: Strategy, *, timeframe: str, capital: Decimal, pot: str | None = None) -> None:
        """Meldet eine Strategie an. Beim ersten Mal bekommt sie ihr Kapital, danach gilt der gespeicherte Stand."""
        if strategy.name in self.slots:
            raise ValueError(f"Strategie {strategy.name!r} laeuft bereits")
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
        # Nach einem Neustart gilt das zuletzt verarbeitete Ziel je Markt weiter. Sonst wuerde die
        # Strategie ihr altes Ziel als "neu" melden, offene Orders stornieren und neu stellen.
        done = self._last_processed(timeframe)
        for row in self.conn.execute(
                "SELECT DISTINCT ON (market) market, target_weight FROM signals"
                " WHERE account_id = ? AND mode = ? AND strategy = ? AND ts <= ? ORDER BY market, ts DESC, id DESC",
                (self.account_id, self.mode, strategy.name, done)).fetchall():
            self.slots[strategy.name].tracker.targets[row["market"]] = row["target_weight"]
        for row in self._positions(strategy.name):
            if row["stop_price"]:
                self.executor.set_stop(f"{strategy.name}|{row['market']}", row["market"], row["qty"], row["stop_price"])

    def warm_up(self, timeframe: str, history: dict[str, list[Candle]]) -> int:
        """Fuettert die Strategien mit vergangenen Kerzen, ohne zu handeln. Liefert die Anzahl Kerzen."""
        by_ts: dict[int, dict[str, Candle]] = {}
        for market, candles in history.items():
            for c in candles:
                by_ts.setdefault(c.ts, {})[market] = c
        last = self._last_processed(timeframe)
        for ts in sorted(by_ts):
            self._observe(timeframe, by_ts[ts])
            for slot in self._slots(timeframe):
                slot.strategy.handle_bar(ts, {m: c for m, c in by_ts[ts].items() if m in slot.strategy.markets})
            last = max(last, ts)
        if by_ts:
            self._put(self._key("last_close", timeframe), str(last))
        return len(by_ts)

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
        return self.conn.execute(sql, args).fetchall()

    def _position(self, strategy: str, market: str) -> Row | None:
        return self.conn.execute(
            "SELECT * FROM positions WHERE account_id = ? AND mode = ? AND strategy = ? AND market = ?",
            (self.account_id, self.mode, strategy, market)).fetchone()

    def _pending(self, where: str = "", args: tuple = ()) -> list[Row]:
        return self.conn.execute(
            f"SELECT * FROM orders WHERE account_id = ? AND mode = ? AND status = 'new' {where} ORDER BY id",
            (self.account_id, self.mode, *args)).fetchall()

    def sleeve_equity(self, strategy: str) -> Decimal:
        sleeve = self._sleeve(strategy)
        value = sum(p["qty"] * self.last_close.get(p["market"], p["avg_price"]) for p in self._positions(strategy))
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
        """Angehalten nach einer Abweichung beim Abgleich. Aufheben kann das nur ein Mensch."""
        return self._get(self._key("halted")) is not None

    def _observe(self, timeframe: str, bars: dict[str, Candle]) -> None:
        for market, bar in bars.items():
            prev = self._tf_close.get((timeframe, market))
            self.last_return[(timeframe, market)] = bar.close / prev - 1 if prev else ZERO
            self._tf_close[(timeframe, market)] = bar.close
            self.last_close[market] = bar.close
            b = bar.bar()       # Indikatoren rechnen mit Gleitkomma, Geld nicht
            self._atr.setdefault((timeframe, market), Atr(14)).update(b.high, b.low, b.close)
        # Marktphase immer am selben Markt des Zeitrahmens (dem ersten, also BTC). Fehlt dessen Kerze,
        # gibt es keine neue Aussage: die Reihe wird nie mit einem anderen Markt vermischt.
        reference = self._regime_reference(timeframe, bars)
        if reference in bars:
            clf = self._regime.setdefault(timeframe, RegimeClassifier.for_timeframe(timeframe))
            self.phase[timeframe] = clf.update(bars[reference].bar().close)

    def _regime_reference(self, timeframe: str, bars: dict[str, Candle]) -> str | None:
        markets = sorted({m for slot in self._slots(timeframe) for m in slot.strategy.markets})
        return markets[0] if markets else None

    def _halt(self, reason: str, event: str = "halted") -> None:
        """Unerwarteter Zustand: Handel anhalten und melden. Aufheben kann das nur ein Mensch."""
        self._put(self._key("halted"), reason)
        audit(self.conn, event, {"reason": reason}, account_id=self.account_id)
        self._alert("fehler", f"Bot haelt an: {reason}")

    def _alert(self, kind: str, text: str) -> None:
        try:
            self._notify(kind, text)
        except Exception as exc:        # eine kaputte Benachrichtigung darf den Handel nicht stoeren
            audit(self.conn, "notify_error", {"kind": kind, "error": str(exc)}, account_id=self.account_id)

    # -- Orders -------------------------------------------------------------

    def _to_exec(self, row: Row) -> ExecOrder:
        return ExecOrder(row["client_order_id"], row["market"], Side(row["side"]), OrderType(row["order_type"]),
                         row["qty"], row["notional"], row["limit_price"], row["expected_price"] or ZERO)

    def _set_status(self, order_id: int, status: str, error: str | None = None) -> None:
        self.conn.execute("UPDATE orders SET status = ?, error = ? WHERE id = ?", (status, error, order_id))
        self.conn.commit()

    def _reject(self, row: Row, error: str) -> None:
        self._set_status(row["id"], "rejected", error)
        audit(self.conn, "order_rejected", {"client_order_id": row["client_order_id"], "error": error},
              account_id=self.account_id)
        self._alert("fehler", f"Order abgelehnt ({row['strategy']} {row['market']} {row['side']}): {error}")

    def _retry_later(self, row: Row, error: str) -> None:
        """Die Order ist an der Boerse gescheitert oder ihr Zustand ist unklar. Sie bleibt offen und wird
        mit der naechsten Kerze erneut versucht: eine Order, die Risiko abbaut, darf nicht verloren gehen.
        Gemeldet wird einmal je Fehlerbild, nicht bei jeder Kerze."""
        if row["error"] == error:
            return
        self.conn.execute("UPDATE orders SET error = ? WHERE id = ?", (error, row["id"]))
        self.conn.commit()
        audit(self.conn, "order_retry", {"client_order_id": row["client_order_id"], "error": error},
              account_id=self.account_id)
        what = "Verkauf" if row["side"] == Side.SELL.value else "Kauf"
        self._alert("fehler", f"{what} gescheitert, wird wiederholt ({row['strategy']} {row['market']}): {error}")

    def _cancel(self, row: Row, reason: str) -> bool:
        """Storniert eine offene Order, bei Limit-Orders zuerst an der Boerse. Scheitert das, ist der
        Zustand an der Boerse unklar: der Handel haelt an."""
        if row["order_type"] == OrderType.LIMIT.value:
            try:
                self.executor.cancel(self._to_exec(row))
            except ExecutionError as exc:
                self.connection_ok = False
                self._halt(f"Stornierung an der Boerse gescheitert ({row['strategy']} {row['market']}): {exc}")
                return False
        self._set_status(row["id"], "cancelled", reason)
        return True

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

    def _dust_key(self, asset: str) -> str:
        return self._key("dust", asset)

    def dust(self, asset: str) -> Decimal:
        """Reste unterhalb der Boersen-Genauigkeit, die nach geschlossenen Positionen auf dem Konto liegen."""
        return dec(self._get(self._dust_key(asset), "0"))

    def _insert_order(self, slot: Slot, market: str, side: Side, order_type: OrderType, *, ts: int, qty: Decimal,
                      notional: Decimal = ZERO, limit_price: Decimal | None = None, expected: Decimal, reason: str,
                      signal_id: int | None = None, kind: str = "signal", status: str = "new",
                      error: str | None = None, ttl: int = 1) -> int | None:
        """Schreibt eine Order. Dieselbe Order (gleicher Anlass) kann nie zweimal entstehen."""
        cid = new_client_order_id(self.account_id, self.mode, slot.strategy.name, market, ts, side, kind)
        row = self.conn.execute(
            "INSERT INTO orders (account_id, client_order_id, signal_id, ts, strategy, market, side, order_type, qty,"
            " notional, limit_price, expected_price, status, mode, pot, timeframe, ttl, reason, error)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (client_order_id) DO NOTHING RETURNING id",
            (self.account_id, cid, signal_id, ts, slot.strategy.name, market, side.value, order_type.value, qty,
             notional, limit_price, expected, status, self.mode, slot.pot, slot.timeframe, ttl, reason, error),
        ).fetchone()
        if row is None:                     # dieselbe Order gibt es schon: nichts wurde geschrieben
            audit(self.conn, "duplicate_order_blocked", {"client_order_id": cid}, account_id=self.account_id)
            return None
        self.conn.commit()
        audit(self.conn, "order_created", {"client_order_id": cid, "strategy": slot.strategy.name, "market": market,
                                           "side": side.value, "type": order_type.value, "qty": qty,
                                           "notional": notional, "status": status, "reason": reason},
              account_id=self.account_id, ts=ts)
        return int(row[0])

    def _apply_fill(self, row: Row, fill: ExecFill) -> None:
        """Verbucht eine Ausfuehrung: Trade, Cash, Position, bei Schliessung Tagebuch."""
        strategy, market, side = row["strategy"], row["market"], Side(row["side"])
        slot = self.slots.get(strategy)
        self.conn.execute(
            "INSERT INTO trades (account_id, order_id, ts, strategy, market, side, qty, price, expected_price, fee,"
            " fee_currency, mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.account_id, row["id"], fill.ts, strategy, market, side.value, fill.qty, fill.price,
             row["expected_price"] or fill.price, fill.fee, market.split("/")[1], self.mode),
        )
        self.conn.execute("UPDATE orders SET status = 'filled', exchange_order_id = ? WHERE id = ?",
                          (fill.exchange_order_id, row["id"]))
        gross = fill.qty * fill.price
        pos = self._position(strategy, market)
        key = f"{strategy}|{market}"
        if side is Side.BUY:
            self.conn.execute("UPDATE sleeves SET cash = cash - ?, updated_ts = ? WHERE account_id = ? AND strategy = ? AND mode = ?",
                              (gross + fill.fee, fill.ts, self.account_id, strategy, self.mode))
            qty = (pos["qty"] if pos else ZERO) + fill.qty
            bought = (pos["qty_bought"] if pos else ZERO) + fill.qty
            cost = (pos["cost"] if pos else ZERO) + gross + fill.fee
            pot = slot.pot if slot else row["pot"]
            stop_pct = self.stop_pct.get(pot)
            stop = cost / bought * (ONE - stop_pct) if stop_pct else None
            if pos:
                self.conn.execute("UPDATE positions SET qty = ?, qty_bought = ?, cost = ?, avg_price = ?, stop_price = ?,"
                                  " updated_ts = ? WHERE id = ?", (qty, bought, cost, cost / bought, stop, fill.ts, pos["id"]))
            else:
                self.conn.execute(
                    "INSERT INTO positions (account_id, strategy, market, qty, avg_price, mode, updated_ts, entry_ts,"
                    " qty_bought, cost, entry_reason, entry_signal_id, entry_phase, stop_price)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (self.account_id, strategy, market, qty, cost / bought, self.mode, fill.ts, fill.ts, bought, cost,
                     row["reason"], row["signal_id"], self.phase.get(row["timeframe"], UNKNOWN), stop))
            self.executor.set_stop(key, market, qty, stop)
        else:
            if pos is None:
                raise ExecutionError(f"Verkauf ohne Position: {strategy} {market}")
            self.conn.execute("UPDATE sleeves SET cash = cash + ?, updated_ts = ? WHERE account_id = ? AND strategy = ? AND mode = ?",
                              (gross - fill.fee, fill.ts, self.account_id, strategy, self.mode))
            qty = pos["qty"] - fill.qty
            sold, proceeds = pos["qty_sold"] + fill.qty, pos["proceeds"] + gross - fill.fee
            dust = max(DUST * max(ONE, pos["qty_bought"]),
                       2 * ONE.scaleb(-self.executor.market_info(market).qty_decimals))
            if qty <= dust:       # Rest unterhalb der Boersen-Genauigkeit gilt als geschlossen
                if qty > 0:       # der Rest liegt weiter auf dem Konto: er wird gebucht, nicht vergessen
                    base = market.split("/")[0]
                    self._put(self._dust_key(base), str(self.dust(base) + qty))
                    audit(self.conn, "dust_booked", {"asset": base, "qty": qty, "strategy": strategy},
                          account_id=self.account_id, ts=fill.ts)
                pnl = proceeds - pos["cost"]
                write_journal_entry(
                    self.conn, account_id=self.account_id, mode=self.mode, strategy=strategy, market=market,
                    entry_ts=pos["entry_ts"], exit_ts=fill.ts, entry_price=pos["cost"] / pos["qty_bought"],
                    exit_price=proceeds / sold, qty=pos["qty_bought"], pnl=pnl, pnl_pct=pnl / pos["cost"],
                    signal_reason=pos["entry_reason"], exit_reason=row["reason"], signal_id=pos["entry_signal_id"],
                    market_phase=pos["entry_phase"],
                )
                self.conn.execute("DELETE FROM positions WHERE id = ?", (pos["id"],))
                self.executor.set_stop(key, market, ZERO, None)
            else:
                self.conn.execute("UPDATE positions SET qty = ?, qty_sold = ?, proceeds = ?, updated_ts = ? WHERE id = ?",
                                  (qty, sold, proceeds, fill.ts, pos["id"]))
                self.executor.set_stop(key, market, qty, pos["stop_price"])
        self.conn.commit()
        drift = fill.price / row["expected_price"] - 1 if row["expected_price"] else ZERO
        self._alert("trade", f"{self.mode.upper()} {strategy}: {side.value} {fill.qty:.6f} {market} zu {fill.price:.6g} "
                             f"(erwartet {row['expected_price']:.6g}, Abweichung {drift:+.2%}) – {row['reason']}")

    # -- Ablauf -------------------------------------------------------------

    def has_pending_market_orders(self, timeframe: str) -> bool:
        return bool(self._pending("AND timeframe = ? AND order_type = 'market'", (timeframe,)))

    def on_open(self, timeframe: str, ts: int, prices: dict[str, Decimal]) -> None:
        """Fuehrt wartende Market-Orders dieses Zeitrahmens zum aktuellen Kurs aus."""
        self._writable()
        if self.halted:
            return
        orders = self._pending("AND timeframe = ? AND order_type = 'market'", (timeframe,))
        for row in sorted(orders, key=lambda r: r["side"] == "buy"):
            price = prices.get(row["market"])
            if price is None:
                continue
            if ts <= row["ts"]:
                raise AssertionError(f"Ausfuehrung {ts} nicht nach Signal {row['ts']}")
            order = self._to_exec(row)
            try:
                if order.side is Side.BUY:
                    order.notional = min(order.notional, self._sleeve(row["strategy"])["cash"])
                else:
                    pos = self._position(row["strategy"], row["market"])
                    order.qty = min(order.qty, pos["qty"] if pos else ZERO)
                    if order.qty <= 0:
                        self._set_status(row["id"], "cancelled", "keine Position mehr")
                        continue
                validate_order(order, self.executor.market_info(order.market), price)
                fill = self.executor.fill_market(order, price, ts)
            except OrderInvalid as exc:
                if order.side is Side.SELL:     # z. B. unter Mindestgroesse: bleibt offen, bis der Verkauf moeglich ist
                    self._retry_later(row, str(exc))
                else:
                    self._reject(row, str(exc))
                continue
            except ExecutionError as exc:
                self.connection_ok = False
                if order.side is Side.SELL:
                    self._retry_later(row, f"Boersenfehler: {exc}")
                else:       # ein gescheiterter Kauf wird nicht nachgeholt: im Zweifel kein neues Risiko
                    self._reject(row, f"Boersenfehler: {exc}")
                continue
            if fill is None:
                self._reject(row, "nicht ausgefuehrt")
                continue
            self.connection_ok = True
            self._apply_fill(row, fill)

    def on_close(self, timeframe: str, ts: int, bars: dict[str, Candle], now: int | None = None) -> None:
        """Verarbeitet eine geschlossene Kerze. Dieselbe Kerze wird nie zweimal verarbeitet."""
        self._writable()
        step = timeframe_ms(timeframe)
        close_time = ts + step
        now = close_time if now is None else now
        if ts <= self._last_processed(timeframe):
            return
        self._put(self._key("heartbeat"), str(int(self._clock() * 1000)))
        if self.halted:
            return

        self._check_limits(timeframe, ts, bars)
        self._check_stops(timeframe, ts, bars)
        self._observe(timeframe, bars)
        self._roll_day(close_time)
        for slot in self._slots(timeframe):
            self.conn.execute("INSERT INTO equity_snapshots (account_id, strategy, mode, ts, equity) VALUES (?, ?, ?, ?, ?)"
                              " ON CONFLICT (account_id, strategy, mode, ts) DO UPDATE SET equity = excluded.equity",
                              (self.account_id, slot.strategy.name, self.mode, close_time, self.sleeve_equity(slot.strategy.name)))
        self.conn.commit()

        if self.risk.killed:
            self.flatten(self.last_close, close_time)
        for slot in self._slots(timeframe):
            own = {m: c for m, c in bars.items() if m in slot.strategy.markets}
            wanted = slot.strategy.handle_bar(ts, own)
            if self.risk.killed:
                # Strategien laufen weiter mit, handeln aber nicht. Das gemerkte Ziel bleibt das zuletzt
                # gehandelte: aendert es sich waehrend der Notabschaltung, wird es nach der Freigabe umgesetzt.
                continue
            for sig in slot.tracker.changed(wanted):
                self._handle_signal(slot, sig, ts, step, now)
        for pot in {s.pot for s in self.slots.values()}:
            self._put(self._key("pot_equity", pot), str(self.pot_equity(pot)))
        self._put(self._key("last_close", timeframe), str(ts))

    def _check_limits(self, timeframe: str, ts: int, bars: dict[str, Candle]) -> None:
        orders = self._pending("AND timeframe = ? AND order_type = 'limit' AND ts < ?", (timeframe, ts))
        for row in sorted(orders, key=lambda r: r["side"] == "buy"):
            bar = bars.get(row["market"])
            if bar is None:
                continue
            order = self._to_exec(row)
            if order.side is Side.SELL:
                pos = self._position(row["strategy"], row["market"])
                order.qty = min(order.qty, pos["qty"] if pos else ZERO)
                if order.qty <= 0:
                    self._cancel(row, "keine Position mehr")
                    continue
            else:
                # Kein Hebel: ein Kauf kostet nie mehr, als die Strategie noch in der Kasse hat
                maker, _ = self.executor.fees(row["market"])
                affordable = self._sleeve(row["strategy"])["cash"] / (order.limit_price * (ONE + maker))
                order.qty = min(order.qty, affordable)
                if order.qty * order.limit_price <= DUST:
                    # Kasse gerade leer. Wie im Backtest: erst wenn das Limit erreicht wird, verfaellt die Order
                    # mangels Guthaben. Vorher bleibt sie stehen und laeuft normal ab.
                    if self.executor.limit_reached(order, bar):
                        if self._cancel(row, "kein Guthaben mehr"):
                            self._set_status(row["id"], "rejected", "Limit erreicht, aber kein Guthaben mehr")
                        continue
                    if not self._expire(row, order, bar, ts):
                        return
                    continue
            try:
                fill = self.executor.check_limit(order, bar, ts)
            except ExecutionError as exc:
                # Zustand der Order an der Boerse unbekannt: sie bleibt offen und wird wieder geprueft
                self.connection_ok = False
                self._retry_later(row, f"Boersenfehler: {exc}")
                continue
            if fill is not None:
                self.connection_ok = True
                self._apply_fill(row, fill)
                continue
            if not self._expire(row, order, bar, ts):
                return

    def _expire(self, row: Row, order: ExecOrder, bar: Candle, ts: int) -> bool:
        """Eine Limit-Order wurde auf dieser Kerze nicht gefuellt: Laufzeit verkuerzen oder verfallen lassen.
        Liefert False, wenn die Stornierung an der Boerse scheitert (der Handel haelt dann an)."""
        if row["ttl"] > 1:
            self.conn.execute("UPDATE orders SET ttl = ttl - 1 WHERE id = ?", (row["id"],))
            self.conn.commit()
            return True
        if not self._cancel(row, "Limit nicht gefuellt"):
            return False
        self._set_status(row["id"], "missed", "Limit nicht gefuellt")       # zaehlt als verpasster Trade
        if order.side is Side.SELL and self.limit_exit_fallback:
            slot = self.slots[row["strategy"]]
            self._insert_order(slot, row["market"], Side.SELL, OrderType.MARKET, ts=ts, qty=order.qty,
                               expected=bar.close, reason=row["reason"] + " (Limit nicht gefuellt)",
                               signal_id=row["signal_id"], kind="fallback")
        return True

    def _check_stops(self, timeframe: str, ts: int, bars: dict[str, Candle]) -> None:
        for slot in self._slots(timeframe):
            for pos in self._positions(slot.strategy.name):
                bar = bars.get(pos["market"])
                if bar is None or not pos["stop_price"]:
                    continue
                key = f"{slot.strategy.name}|{pos['market']}"
                hit = self.executor.check_stop(key, pos["market"], bar, ts)
                if hit is None:
                    continue
                price, fee_rate = hit
                for row in self._pending("AND strategy = ? AND market = ?", (slot.strategy.name, pos["market"])):
                    self._cancel(row, "Stop-Loss ausgeloest")
                order_id = self._insert_order(slot, pos["market"], Side.SELL, OrderType.STOP, ts=ts, qty=pos["qty"],
                                              limit_price=price, expected=pos["stop_price"],
                                              reason="Stop-Loss an der Boerse", kind="stop")
                if order_id is None:
                    continue
                row = self.conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
                fill = self.executor.settle_stop(self._to_exec(row), price, fee_rate, ts)
                self._apply_fill(row, fill)
                self._alert("stopp", f"Stop-Loss ausgeloest: {slot.strategy.name} {pos['market']} zu {price:.6g}")

    def _roll_day(self, close_time: int) -> None:
        """Merkt sich je Topf den Wert zu Tagesbeginn (UTC) fuer das Tagesverlust-Limit."""
        day = close_time // DAY_MS
        for pot in {s.pot for s in self.slots.values()}:
            key = self._key("day_start", pot, day)
            if self._get(key) is None:
                previous = self._get(self._key("pot_equity", pot))
                self._put(key, previous if previous is not None else str(self.pot_equity(pot)))

    def _risk_context(self, slot: Slot, market: str, close_time: int, step: int, now: int) -> RiskContext:
        day = close_time // DAY_MS
        stored = self._get(self._key("day_start", slot.pot, day))
        day_start = dec(stored) if stored is not None else self.pot_equity(slot.pot)
        pos = self._position(slot.strategy.name, market)
        trades_today = self.conn.execute(
            "SELECT COUNT(*) FROM orders WHERE account_id = ? AND mode = ? AND pot = ? AND side = 'buy'"
            " AND status IN ('new', 'filled') AND ts >= ?",
            (self.account_id, self.mode, slot.pot, day * DAY_MS - step)).fetchone()[0]
        atr = self._atr.get((slot.timeframe, market))
        return RiskContext(
            pot_equity=self.pot_equity(slot.pot), pot_equity_day_start=day_start, total_equity=self.total_equity(),
            initial_capital=self.initial_capital(),
            position_value=pos["qty"] * self.last_close[market] if pos else ZERO,
            data_age_ms=max(0, now - close_time), candle_ms=step,
            last_return=self.last_return.get((slot.timeframe, market), ZERO),
            connection_ok=self.connection_ok and self.data_ok, trades_today=trades_today, atr_rel=dec(atr.relative) if atr and atr.relative is not None else None,
        )

    def _handle_signal(self, slot: Slot, sig: Signal, ts: int, step: int, now: int) -> None:
        name = slot.strategy.name
        # Wird dieselbe Kerze nach einem Absturz noch einmal verarbeitet, gibt es das Signal schon.
        # Haengt bereits eine Order daran, ist nichts mehr zu tun: sie wird weder storniert noch verdoppelt.
        seen = self.conn.execute(
            "SELECT id FROM signals WHERE account_id = ? AND mode = ? AND strategy = ? AND market = ? AND ts = ?"
            " ORDER BY id LIMIT 1", (self.account_id, self.mode, name, sig.market, ts)).fetchone()
        if seen is not None and self.conn.execute("SELECT 1 FROM orders WHERE signal_id = ? LIMIT 1", (seen[0],)).fetchone():
            return
        # Erst die alte Order an der Boerse stornieren, dann das neue Signal festhalten. Scheitert die
        # Stornierung, haelt der Handel an und das Ziel gilt als nicht umgesetzt: nach der Freigabe durch
        # einen Menschen (auch nach einem Neustart) wird es erneut versucht.
        for row in self._pending("AND strategy = ? AND market = ?", (name, sig.market)):
            if not self._cancel(row, "neues Signal"):
                slot.tracker.targets.pop(sig.market, None)
                return
        if seen is not None:
            signal_id = int(seen[0])
        else:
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

        close = self.last_close.get(sig.market)
        if close is None:
            return
        equity = self.sleeve_equity(name)
        pos = self._position(name, sig.market)
        held = pos["qty"] if pos else ZERO
        delta = sig.target_weight * equity - held * close
        if sig.target_weight == ZERO:
            if held <= 0:
                return
            side, qty = Side.SELL, held
        elif delta > self.min_rebalance * equity:
            side, qty = Side.BUY, delta / close
        elif delta < -self.min_rebalance * equity:
            side, qty = Side.SELL, min(held, -delta / close)
        else:
            return

        intent = OrderIntent(slot.pot, name, sig.market, side, qty, close, ts, sig.reason)
        decision = self.risk.check(intent, self._risk_context(slot, sig.market, ts + step, step, now))
        use_limit = sig.order_type is OrderType.LIMIT
        common = dict(ts=ts, limit_price=sig.limit_price if use_limit else None, expected=close, reason=sig.reason,
                      signal_id=signal_id, ttl=self.limit_ttl_bars if use_limit else 1)
        order_type = OrderType.LIMIT if use_limit else OrderType.MARKET
        if not decision.approved:
            self._insert_order(slot, sig.market, side, order_type, qty=qty, status="rejected",
                               error="Risk Manager: " + "; ".join(decision.reasons), **common)
            self._alert("stopp", f"Risk Manager blockiert {name} {sig.market} {side.value}: {'; '.join(decision.reasons)}")
            return
        qty = decision.qty
        notional = ZERO
        if side is Side.BUY:
            if use_limit:
                maker, _ = self.executor.fees(sig.market)
                budget = min(qty * close, self._sleeve(name)["cash"])
                qty = budget / (sig.limit_price * (1 + maker))
            else:
                notional = qty * close
        order_id = self._insert_order(slot, sig.market, side, order_type, qty=qty, notional=notional, **common)
        if order_id is not None and use_limit:
            row = self.conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            try:
                order = validate_order(self._to_exec(row), self.executor.market_info(sig.market), close)
                self.executor.place_limit(order, ts)
            except (OrderInvalid, ExecutionError) as exc:
                self._reject(row, str(exc))

    # -- Notabschaltung und Abgleich ----------------------------------------

    def kill(self, reason: str, actor: str, prices: dict[str, Decimal] | None = None) -> None:
        """Notabschaltung: alle Positionen schliessen, Bot stoppt."""
        self.risk.activate_kill_switch(reason, actor=actor)
        self.flatten(prices or self.last_close, int(self._clock() * 1000))

    def flatten(self, prices: dict[str, Decimal], ts: int) -> int:
        """Storniert alle offenen Orders und verkauft alle Positionen sofort. Liefert die Zahl der Verkaeufe."""
        self._writable()
        for row in self._pending():
            self._cancel(row, "Notabschaltung")      # scheitert das, haelt der Handel an; verkauft wird trotzdem
        sold = 0
        for pos in self._positions():
            price = prices.get(pos["market"])
            slot = self.slots.get(pos["strategy"])
            if price is None or slot is None:
                self._alert("fehler", f"Notabschaltung: {pos['strategy']} {pos['market']} konnte nicht geschlossen werden")
                continue
            intent = OrderIntent(slot.pot, pos["strategy"], pos["market"], Side.SELL, pos["qty"], price, ts, "Notabschaltung")
            ctx = RiskContext(self.pot_equity(slot.pot), ZERO, self.total_equity(), ZERO, pos["qty"] * price, 0, 1,
                              connection_ok=self.connection_ok)
            decision = self.risk.check(intent, ctx, emergency=True)
            if not decision.approved:
                self._alert("fehler", f"Notabschaltung: Verkauf {pos['market']} abgelehnt: {'; '.join(decision.reasons)}")
                continue
            order_id = self._insert_order(slot, pos["market"], Side.SELL, OrderType.MARKET, ts=ts, qty=pos["qty"],
                                          expected=price, reason="Notabschaltung", kind="kill")
            if order_id is None:
                continue
            row = self.conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            try:
                fill = self.executor.fill_market(self._to_exec(row), price, ts)
            except ExecutionError as exc:
                # Die Position bleibt offen. Der naechste Durchlauf der Notabschaltung versucht es erneut.
                self.connection_ok = False
                self._reject(row, f"Boersenfehler: {exc}")
                continue
            if fill:
                self.connection_ok = True
                self._apply_fill(row, fill)
                sold += 1
        return sold

    def reconcile(self, tolerance: Decimal | str = "0.000001") -> list[str]:
        """Vergleicht die eigene Buchfuehrung mit den Bestaenden laut Boerse.

        Bei einer Abweichung haelt die Engine an und meldet sich.
        """
        tolerance = dec(tolerance)
        try:
            actual = self.executor.balances()
        except ExecutionError as exc:
            self.connection_ok = False
            self._alert("fehler", f"Abgleich nicht moeglich: {exc}")
            return [f"Abgleich nicht moeglich: {exc}"]
        self.connection_ok = True
        expected: dict[str, Decimal] = {}
        for pos in self._positions():
            base = pos["market"].split("/")[0]
            expected[base] = expected.get(base, ZERO) + pos["qty"]
        prefix = self._dust_key("")
        for row in self.conn.execute("SELECT key, value FROM kv WHERE account_id = ? AND starts_with(key, ?)",
                                     (self.account_id, prefix)).fetchall():
            asset = row["key"][len(prefix):]
            expected[asset] = expected.get(asset, ZERO) + dec(row["value"])
        for asset, amount in self._reserves().items():
            expected[asset] = expected.get(asset, ZERO) + amount
        quotes = self.conn.execute(
            "SELECT strategy, cash FROM sleeves WHERE account_id = ? AND mode = ?", (self.account_id, self.mode)).fetchall()
        for row in quotes:
            slot = self.slots.get(row["strategy"])
            quote = slot.strategy.markets[0].split("/")[1] if slot else None
            if quote:
                expected[quote] = expected.get(quote, ZERO) + row["cash"]
        diffs = []
        for asset in sorted(set(expected) | {a for a, v in actual.items() if abs(v) > tolerance}):
            want, have = expected.get(asset, ZERO), actual.get(asset, ZERO)
            if abs(want - have) > tolerance * max(ONE, abs(want)):
                diffs.append(f"{asset}: Bot {want:.8f}, Boerse {have:.8f}")
        if diffs:
            self._halt("Abgleich mit dem Boersenkonto weicht ab: " + "; ".join(diffs), event="reconcile_mismatch")
        return diffs

    def resume(self, actor: str) -> None:
        """Hebt den Halt nach einer Abweichung auf. Nur fuer Menschen."""
        require_human(actor, "den Halt aufheben")
        self.conn.execute("DELETE FROM kv WHERE account_id = ? AND key = ?", (self.account_id, self._key("halted")))
        self.conn.commit()
        audit(self.conn, "halt_resumed", {}, actor=actor, account_id=self.account_id)
