"""Risk Manager: fester Code, keine KI. Jede Order laeuft hier durch, bevor sie ausgefuehrt wird.

Grundsaetze:

* Verkaeufe verringern das Risiko und werden nie durch Verlustgrenzen blockiert.
* Notabschaltung und Gesamtverlust-Stopp rasten ein und ueberleben Neustarts.
  Zuruecksetzen kann sie nur ein Mensch.
* Im Zweifel wird abgelehnt: veraltete Daten, Verbindungsfehler oder ungewoehnliche
  Kursspruenge fuehren zu keinem neuen Kauf.
* Jede Ablehnung und jede Kuerzung wird protokolliert.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal

from trady.core.money import DUST, ONE, ZERO, dec

from trady.core.db import Connection
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from trady.core.db import DEFAULT_ACCOUNT_ID, audit, now_ms
from trady.core.models import Side
from trady.trading.risk.limits import require_human, RiskLimitError, RiskLimits, load_limits

DAY_MS = 86_400_000
KILL = "kill_switch"
ALLOWED_DIRECTION = "long"
ALLOWED_INSTRUMENT = "spot"


@dataclass(frozen=True)
class OrderIntent:
    pot: str                 # swing | daytrading
    strategy: str
    market: str
    side: Side
    qty: Decimal
    price: Decimal             # Referenzpreis (letzter Schlusskurs)
    ts: int
    reason: str = ""
    direction: str = "long"    # long | short. In V1 ist nur long erlaubt
    instrument: str = "spot"   # spot | future. In V1 ist nur spot erlaubt

    def __post_init__(self) -> None:
        object.__setattr__(self, "qty", dec(self.qty))
        object.__setattr__(self, "price", dec(self.price))


@dataclass(frozen=True)
class RiskContext:
    """Alles, was der Risk Manager fuer eine Entscheidung wissen muss. Kommt von der Handels-Engine."""

    pot_equity: Decimal              # aktueller Wert des Topfs
    pot_equity_day_start: Decimal    # Wert des Topfs zu Tagesbeginn (UTC)
    total_equity: Decimal            # aktueller Wert aller Toepfe
    initial_capital: Decimal         # Testkapital zu Beginn
    position_value: Decimal          # bisheriger Wert der Position in diesem Markt (im Topf)
    data_age_ms: int               # Alter der letzten geschlossenen Kerze
    candle_ms: int                 # Laenge einer Kerze
    last_return: Decimal = ZERO       # Rendite der letzten Kerze in diesem Markt
    connection_ok: bool = True
    trades_today: int = 0          # Kaeufe heute in diesem Topf
    atr_rel: Decimal | None = None   # Schwankung (ATR / Kurs)

    def __post_init__(self) -> None:
        for name in ("pot_equity", "pot_equity_day_start", "total_equity", "initial_capital", "position_value", "last_return"):
            object.__setattr__(self, name, dec(getattr(self, name)))
        if self.atr_rel is not None:
            object.__setattr__(self, "atr_rel", dec(self.atr_rel))


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    qty: Decimal
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def reduced(self) -> bool:
        return self.approved and bool(self.reasons)


class RiskManager:
    def __init__(self, conn: Connection, account_id: int = DEFAULT_ACCOUNT_ID, *,
                 clock: Callable[[], float] = time.time,
                 on_alert: Callable[[str], None] | None = None) -> None:
        self.conn = conn
        self.account_id = account_id
        self._clock = clock
        self._on_alert = on_alert or (lambda msg: None)
        self._orders: deque[float] = deque()
        load_limits(conn, account_id)      # ohne Grenzen kein Risk Manager

    @property
    def limits(self) -> RiskLimits:
        """Immer frisch aus der Datenbank: eine Aenderung durch den Menschen gilt sofort."""
        return load_limits(self.conn, self.account_id)

    # -- Zustand ------------------------------------------------------------

    def _get(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM risk_state WHERE account_id = ? AND key = ?",
                                (self.account_id, key)).fetchone()
        return row[0] if row else None

    def _set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO risk_state (account_id, key, value, updated_ts) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (account_id, key) DO UPDATE SET value = excluded.value, updated_ts = excluded.updated_ts",
            (self.account_id, key, value, now_ms()),
        )
        self.conn.commit()

    def _clear(self, key: str) -> None:
        self.conn.execute("DELETE FROM risk_state WHERE account_id = ? AND key = ?", (self.account_id, key))
        self.conn.commit()

    @property
    def kill_reason(self) -> str | None:
        return self._get(KILL)

    @property
    def killed(self) -> bool:
        return self.kill_reason is not None

    def activate_kill_switch(self, reason: str, actor: str = "system") -> bool:
        """Notabschaltung. Die Handels-Engine schliesst daraufhin alle Positionen und haelt an."""
        if self.killed:
            return False
        self._set(KILL, reason)
        audit(self.conn, "kill_switch_activated", {"reason": reason}, actor=actor, account_id=self.account_id)
        self._on_alert(f"NOTABSCHALTUNG: {reason}")
        return True

    def reset_kill_switch(self, actor: str) -> None:
        """Nur ein Mensch darf die Notabschaltung aufheben."""
        require_human(actor, "die Notabschaltung aufheben")
        if self.killed:
            self._clear(KILL)
            audit(self.conn, "kill_switch_reset", {}, actor=actor, account_id=self.account_id)

    def day_stopped(self, pot: str, ts: int) -> bool:
        return self._get(f"day_stop:{pot}:{ts // DAY_MS}") is not None

    def status(self, ts: int | None = None) -> dict:
        ts = ts if ts is not None else int(self._clock() * 1000)
        return {
            "killed": self.killed,
            "kill_reason": self.kill_reason,
            "day_stops": [pot for pot in self.limits.pots if self.day_stopped(pot, ts)],
        }

    # -- Pruefung -----------------------------------------------------------

    def check(self, intent: OrderIntent, ctx: RiskContext, *, emergency: bool = False) -> RiskDecision:
        """``emergency=True`` nur fuer das Schliessen aller Positionen bei der Notabschaltung:
        Verkaeufe laufen dann auch an der Order-Sturm-Bremse vorbei. Kaeufe nie."""
        if emergency and intent.side is not Side.SELL:
            raise ValueError("emergency gilt nur fuer Verkaeufe")
        decision = self._decide(intent, ctx, emergency)
        if not decision.approved or decision.reasons:
            audit(self.conn, "risk_rejected" if not decision.approved else "risk_reduced",
                  {"strategy": intent.strategy, "market": intent.market, "side": intent.side.value,
                   "qty": intent.qty, "approved_qty": decision.qty, "reasons": list(decision.reasons)},
                  actor="risk_manager", account_id=self.account_id, ts=intent.ts)
        return decision

    def _decide(self, intent: OrderIntent, ctx: RiskContext, emergency: bool = False) -> RiskDecision:
        limits = self.limits
        # V1 handelt nur Kaeufe und Verkaeufe eigener Bestaende am Kassamarkt. Alles andere wird abgelehnt,
        # auch bei der Notabschaltung: eine Short- oder Futures-Logik gibt es nicht.
        if intent.direction != ALLOWED_DIRECTION or intent.instrument != ALLOWED_INSTRUMENT:
            return RiskDecision(False, ZERO, (f"nur {ALLOWED_DIRECTION}/{ALLOWED_INSTRUMENT} erlaubt, "
                                              f"nicht {intent.direction}/{intent.instrument}",))
        if intent.pot not in limits.pots:
            return RiskDecision(False, ZERO, (f"unbekannter Topf {intent.pot!r}",))
        if intent.qty <= 0 or intent.price <= 0:
            return RiskDecision(False, ZERO, ("Menge und Preis muessen positiv sein",))
        pot = limits.pots[intent.pot]

        # Bremse gegen Order-Stuerme gilt fuer alles, auch fuer Verkaeufe
        now = self._clock()
        while self._orders and now - self._orders[0] > 60:
            self._orders.popleft()
        if len(self._orders) >= limits.max_orders_per_minute and not emergency:
            self.activate_kill_switch(f"Order-Sturm: mehr als {limits.max_orders_per_minute} Orders pro Minute")
            return RiskDecision(False, ZERO, ("Order-Sturm: alles gestoppt",))

        # Verlustgrenzen pruefen und einrasten lassen, auch wenn gerade nur verkauft wird
        if ctx.initial_capital > 0 and ctx.total_equity <= ctx.initial_capital * (1 - limits.total_loss_pct):
            self.activate_kill_switch(
                f"Gesamtverlust {1 - ctx.total_equity / ctx.initial_capital:.1%} erreicht die Grenze von "
                f"{limits.total_loss_pct:.0%}")
        day_key = f"day_stop:{intent.pot}:{intent.ts // DAY_MS}"
        if (ctx.pot_equity_day_start > 0 and self._get(day_key) is None
                and ctx.pot_equity <= ctx.pot_equity_day_start * (1 - pot.daily_loss_pct)):
            loss = 1 - ctx.pot_equity / ctx.pot_equity_day_start
            self._set(day_key, f"{loss:.4f}")
            audit(self.conn, "day_stop", {"pot": intent.pot, "loss": loss}, actor="risk_manager",
                  account_id=self.account_id, ts=intent.ts)
            self._on_alert(f"Tagesverlust {loss:.1%} im Topf {intent.pot}: Stopp bis morgen")

        if intent.side is Side.SELL:
            self._orders.append(now)
            return RiskDecision(True, intent.qty)

        # Ab hier nur noch Kaeufe. Verkaeufe (weniger Risiko) werden auch bei gestoerter Verbindung versucht.
        if not ctx.connection_ok:
            return RiskDecision(False, ZERO, ("Verbindungsfehler: kein Kauf",))
        if self.killed:
            return RiskDecision(False, ZERO, (f"Notabschaltung aktiv: {self.kill_reason}",))
        if self._get(day_key) is not None:
            return RiskDecision(False, ZERO, (f"Tagesverlust-Limit im Topf {intent.pot} erreicht: Stopp bis morgen",))
        if ctx.data_age_ms > limits.max_data_age_candles * ctx.candle_ms:
            return RiskDecision(False, ZERO, ("Daten veraltet: kein Kauf",))
        if abs(ctx.last_return) > limits.max_price_jump:
            return RiskDecision(False, ZERO, (f"Ungewoehnlicher Kurssprung {ctx.last_return:+.1%}: kein Kauf",))
        if pot.max_trades_per_day is not None and ctx.trades_today >= pot.max_trades_per_day:
            return RiskDecision(False, ZERO, (f"Maximal {pot.max_trades_per_day} Trades pro Tag im Topf {intent.pot}",))

        reasons: list[str] = []
        qty = intent.qty
        # Positionsgroesse nach Schwankung: bei hoher Volatilitaet kleiner
        cap_pct = pot.max_position_pct
        if ctx.atr_rel and ctx.atr_rel > limits.vol_target_atr:
            cap_pct *= limits.vol_target_atr / ctx.atr_rel
            reasons.append(f"hohe Schwankung ({ctx.atr_rel:.1%}): Obergrenze auf {cap_pct:.1%} des Topfs gesenkt")
        room = cap_pct * ctx.pot_equity - ctx.position_value
        if room <= 0:
            return RiskDecision(False, ZERO, tuple(reasons) + (f"Position bereits an der Obergrenze von {cap_pct:.1%}",))
        if qty * intent.price > room:
            qty = room / intent.price
            reasons.append(f"auf {cap_pct:.1%} des Topfs gekuerzt")
        else:
            reasons = []       # Obergrenze greift nicht: nichts zu melden
        self._orders.append(now)
        return RiskDecision(True, qty, tuple(reasons))
