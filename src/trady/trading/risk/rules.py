"""Risk Manager nach Bauplan V1.1 final, Abschnitt B.

Fester Code, ohne Zugriff fuer Agenten. Er entscheidet ueber jeden Einstieg (Veto und Groesse); Ausstiege
blockiert er nie. Die Grenzen kommen aus der Risikokonfiguration (``risk/config.py``).

* ``assess_entry``: Groesse und Freigabe eines Einstiegs.
* ``mode``: was der Zustand des Kontos gerade erlaubt (Tages- und Wochenverlust, Drawdown).
* ``guards``: die vier Waechter ausserhalb der Kapitalbindung.
* ``RiskState``: Hoechststand, Stand zu Tages- und Wochenbeginn (UTC) und der Stopp nach 15 % Drawdown,
  der nur durch einen Menschen aufgehoben wird.

Begriffe:
* Kapital = Gesamtwert des Kontos in Euro, hoechstens ``trading_capital_eur`` (Boersenlimit).
* Risiko eines Einstiegs = Verlust am Stop einschliesslich der Kosten von Kauf und Verkauf.
* Risiko einer offenen Position (oder Einstiegs-Order) = Verlust bis zum Stop plus Kosten des Verkaufs.
  BTC, ETH und XRP sind ein Risikoblock: ihre Risiken werden ohne Abschlag addiert.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from trady.core.db import DEFAULT_ACCOUNT_ID, Connection, audit, now_ms
from trady.core.money import ONE, ZERO, dec
from trady.trading.exchange.venue import VenueStatus
from trady.trading.risk.config import HUMAN_ACTORS, RiskConfig

DAY_MS = 86_400_000
WEEK_MS = 7 * DAY_MS
MONDAY_OFFSET_MS = 4 * DAY_MS          # 01.01.1970 war ein Donnerstag: Wochen beginnen Montag 00:00 UTC
AREAS = ("swing", "daytrading")


@dataclass(frozen=True)
class Entry:
    """Gewuenschter Einstieg (long). ``cost_rate``: erwartete Kosten von Kauf und Verkauf als Anteil des Werts."""

    strategy: str
    area: str
    market: str
    price: Decimal
    stop: Decimal
    cost_rate: Decimal

    def __post_init__(self) -> None:
        if self.area not in AREAS:
            raise ValueError(f"Unbekannter Bereich {self.area!r}")
        for name in ("price", "stop", "cost_rate"):
            object.__setattr__(self, name, dec(getattr(self, name)))

    @property
    def quote(self) -> str:
        return self.market.split("/")[1]


@dataclass(frozen=True)
class Exposure:
    """Offene Position oder offene Einstiegs-Order. ``cost_rate``: Kosten des Verkaufs als Anteil des Werts."""

    strategy: str
    area: str
    market: str
    qty: Decimal
    price: Decimal
    stop: Decimal
    cost_rate: Decimal = ZERO

    def __post_init__(self) -> None:
        for name in ("qty", "price", "stop", "cost_rate"):
            object.__setattr__(self, name, dec(getattr(self, name)))

    @property
    def value(self) -> Decimal:
        return self.qty * self.price

    @property
    def risk(self) -> Decimal:
        return max(ZERO, self.qty * (self.price - self.stop)) + self.value * self.cost_rate


@dataclass(frozen=True)
class Book:
    """Stand des Kontos, auf dem entschieden wird. Betraege in Euro."""

    equity: Decimal
    peak: Decimal
    day_start: Decimal
    week_start: Decimal
    exposures: tuple[Exposure, ...] = ()
    usdc_eur: Decimal | None = None          # Kurs USDC in Euro; None = unbekannt
    venue: VenueStatus | None = None         # Boersenstatus; None = (noch) nicht abgefragt, gilt als in Ordnung
    on_exchange_eur: Decimal | None = None   # Gesamtwert auf der Boerse (Boersenlimit)
    usdc_idle_eur: Decimal = ZERO            # ungenutztes USDC in Euro
    day_pot_eur: Decimal | None = None       # Day-Trading-Topf laut Portfolio Manager
    stopped: str = ""                        # Grund, wenn nach 15 % Drawdown gestoppt (nur ein Mensch hebt auf)

    def __post_init__(self) -> None:
        for name in ("equity", "peak", "day_start", "week_start", "usdc_idle_eur"):
            object.__setattr__(self, name, dec(getattr(self, name)))
        object.__setattr__(self, "exposures", tuple(self.exposures))


@dataclass(frozen=True)
class Decision:
    approved: bool
    qty: Decimal
    reason: str
    risk: Decimal = ZERO
    limited_by: str = ""                     # welche Grenze die Groesse verkleinert hat


@dataclass(frozen=True)
class Mode:
    entries: bool
    pause: bool
    flatten: bool
    close_day_positions: bool
    reason: str


@dataclass(frozen=True)
class GuardState:
    guard: str                               # exchange_limit | usdc_idle | stablecoin | exchange_status
    triggered: bool
    detail: dict[str, Any] = field(default_factory=dict)


def capital(book: Book, cfg: RiskConfig) -> Decimal:
    """Kapital, mit dem gerechnet wird: hoechstens das Boersenlimit."""
    return min(book.equity, cfg.trading_capital_eur)


def _loss(start: Decimal, now: Decimal) -> Decimal:
    return (start - now) / start if start > 0 else ZERO


def mode(book: Book, cfg: RiskConfig) -> Mode:
    reasons = []
    day, week, dd = _loss(book.day_start, book.equity), _loss(book.week_start, book.equity), _loss(book.peak, book.equity)
    flatten = bool(book.stopped) or dd >= cfg.drawdown_flatten
    pause = flatten or dd >= cfg.drawdown_pause
    if book.stopped:
        reasons.append(f"Gestoppt: {book.stopped}. Neustart nur durch dich")
    elif dd >= cfg.drawdown_flatten:
        reasons.append(f"Drawdown {dd:.1%} vom Hoechststand erreicht die Grenze {cfg.drawdown_flatten:.0%}: glattstellen, Stopp")
    elif dd >= cfg.drawdown_pause:
        reasons.append(f"Drawdown {dd:.1%} vom Hoechststand: Pause, nur Stops aktiv")
    weekly = week >= cfg.weekly_loss
    if weekly:
        reasons.append(f"Wochenverlust {week:.1%}: keine Einstiege bis zur naechsten Woche")
    daily = day >= cfg.daily_loss
    if daily:
        reasons.append(f"Tagesverlust {day:.1%}: keine Einstiege bis zum naechsten UTC-Tag, Day-Positionen schliessen")
    entries = not (pause or weekly or daily)
    return Mode(entries, pause, flatten, daily, "; ".join(reasons) or "keine Verlustgrenze erreicht")


def guards(book: Book, cfg: RiskConfig) -> list[GuardState]:
    out = []
    limit = cfg.trading_capital_eur
    over = None if book.on_exchange_eur is None else book.on_exchange_eur - limit
    out.append(GuardState("exchange_limit", over is not None and over > 0,
                          {"on_exchange_eur": None if book.on_exchange_eur is None else str(book.on_exchange_eur),
                           "limit_eur": str(limit), "amount_over_eur": str(max(over, ZERO)) if over is not None else None}))
    pot = book.day_pot_eur if book.day_pot_eur is not None else cfg.max_committed_day * capital(book, cfg)
    out.append(GuardState("usdc_idle", book.usdc_idle_eur > pot,
                          {"idle_eur": str(book.usdc_idle_eur), "day_pot_eur": str(pot)}))
    peg = None if book.usdc_eur is None else abs(book.usdc_eur - ONE)
    out.append(GuardState("stablecoin", peg is not None and peg > cfg.usdc_peg_tolerance,
                          {"usdc_eur": None if book.usdc_eur is None else str(book.usdc_eur),
                           "tolerance": str(cfg.usdc_peg_tolerance)}))
    venue_bad = book.venue is not None and not (book.venue.trading and book.venue.withdrawals)
    out.append(GuardState("exchange_status", venue_bad,
                          {} if book.venue is None else {"trading": book.venue.trading, "withdrawals": book.venue.withdrawals,
                                                        "detail": book.venue.detail}))
    return out


def _refuse(reason: str) -> Decision:
    return Decision(False, ZERO, reason)


def assess_exit(book: Book) -> Decision:
    """Ausstiege senken das Risiko. Sie werden nie blockiert, auch nicht im Stopp."""
    return Decision(True, ZERO, "Ausstieg: immer erlaubt")


def assess_entry(entry: Entry, book: Book, cfg: RiskConfig, *, min_notional: Decimal | str | int = 0) -> Decision:
    m = mode(book, cfg)
    if not m.entries:
        return _refuse(m.reason)
    if book.venue is not None and not book.venue.trading:
        return _refuse(f"Boersen-Waechter: Handel gestoert ({book.venue.detail or 'kein Handel'}). Keine Einstiege")
    if book.venue is not None and not book.venue.withdrawals:
        return _refuse(f"Boersen-Waechter: Auszahlungen gesperrt ({book.venue.detail or '-'}). Keine Einstiege")
    if entry.quote == "USDC":
        if book.usdc_eur is None:
            return _refuse("Stablecoin-Waechter: USDC-Kurs unbekannt. Keine Einstiege auf USDC-Maerkten")
        if abs(book.usdc_eur - ONE) > cfg.usdc_peg_tolerance:
            return _refuse(f"Stablecoin-Waechter: USDC bei {book.usdc_eur} EUR, mehr als {cfg.usdc_peg_tolerance:.0%} "
                           "vom Sollwert. Keine Einstiege auf USDC-Maerkten")
    if not ZERO < entry.stop < entry.price:
        return _refuse(f"Stop {entry.stop} muss ueber 0 und unter dem Einstieg {entry.price} liegen")
    base = capital(book, cfg)
    per_trade = cfg.risk_per_trade_swing if entry.area == "swing" else cfg.risk_per_trade_day
    budget = per_trade * base
    cost = entry.price * entry.cost_rate
    per_unit = entry.price - entry.stop + cost
    if cost > cfg.max_cost_share_of_risk * per_unit:
        return _refuse(f"Kostenregel: erwartete Kosten {cost / per_unit:.1%} des Trade-Risikos, erlaubt "
                       f"{cfg.max_cost_share_of_risk:.0%}")
    qty = budget / per_unit
    limited = ""
    # Offenes Gesamtrisiko (BTC, ETH, XRP ein Block: Risiken werden addiert)
    room = cfg.max_open_risk * base - sum((e.risk for e in book.exposures), ZERO)
    if room <= 0:
        return _refuse(f"offenes Gesamtrisiko erreicht ({cfg.max_open_risk:.1%} des Kapitals, Risikoblock "
                       f"{', '.join(cfg.risk_block)})")
    if room / per_unit < qty:
        qty, limited = room / per_unit, f"offenes Gesamtrisiko ({cfg.max_open_risk:.1%}, Risikoblock {', '.join(cfg.risk_block)})"
    # Gebundenes Kapital: je Topf und insgesamt
    pot_limit, pot_name = ((cfg.max_committed_swing, "Swing") if entry.area == "swing" else
                           (cfg.max_committed_day, "Day Trading"))
    in_pot = sum((e.value for e in book.exposures if e.area == entry.area), ZERO)
    total = sum((e.value for e in book.exposures), ZERO)
    for room_value, name in ((pot_limit * base - in_pot, f"gebundenes Kapital {pot_name} ({pot_limit:.0%})"),
                             (cfg.max_committed * base - total, f"gebundenes Kapital insgesamt ({cfg.max_committed:.0%})")):
        if room_value <= 0:
            return _refuse(f"{name} ausgeschoepft")
        if room_value / entry.price < qty:
            qty, limited = room_value / entry.price, name
    if qty * entry.price < dec(min_notional):
        return _refuse(f"Nach den Grenzen ({limited or 'Risiko je Trade'}) bleibt ein Wert von {qty * entry.price:.2f}, "
                       f"unter dem Mindestwert {dec(min_notional)}")
    why = f"Risiko {qty * per_unit:.2f} EUR ({per_trade:.2%} von {base:.2f})" + (f", verkleinert: {limited}" if limited else "")
    return Decision(True, qty, why, qty * per_unit, limited)


class RiskState:
    """Hoechststand, Tages- und Wochenbeginn (UTC) und der Stopp nach 15 % Drawdown. Ueberlebt Neustarts."""

    PREFIX = "v11:"

    def __init__(self, conn: Connection, cfg: RiskConfig, account_id: int = DEFAULT_ACCOUNT_ID) -> None:
        self.conn, self.cfg, self.account_id = conn, cfg, account_id

    def _get(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM risk_state WHERE account_id = ? AND key = ?",
                                (self.account_id, self.PREFIX + key)).fetchone()
        return None if row is None else row[0]

    def _set(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO risk_state (account_id, key, value, updated_ts) VALUES (?, ?, ?, ?)"
                          " ON CONFLICT (account_id, key) DO UPDATE SET value = excluded.value, updated_ts = excluded.updated_ts",
                          (self.account_id, self.PREFIX + key, value, now_ms()))

    @property
    def stopped(self) -> str:
        return self._get("stopped") or ""

    def update(self, equity: Decimal | str | int, ts: int) -> Book:
        """Neuer Kontostand zum Zeitpunkt ``ts`` (UTC, ms). Gibt den Stand fuer ``mode`` und ``assess_entry`` zurueck."""
        equity = dec(equity)
        day, week = str(ts // DAY_MS), str((ts - MONDAY_OFFSET_MS) // WEEK_MS)
        peak = max(dec(self._get("peak") or equity), equity)
        self._set("peak", str(peak))
        if self._get("day") != day:
            self._set("day", day)
            self._set("day_start", str(equity))
        if self._get("week") != week:
            self._set("week", week)
            self._set("week_start", str(equity))
        dd = _loss(peak, equity)
        if dd >= self.cfg.drawdown_flatten and not self.stopped:
            reason = f"Drawdown {dd:.1%} vom Hoechststand {peak:.2f} am {ts}"
            self._set("stopped", reason)
            self.conn.commit()
            audit(self.conn, "risk_stopped", {"drawdown": str(dd), "peak": str(peak), "equity": str(equity)},
                  actor="risk", account_id=self.account_id)
        self.conn.commit()
        return Book(equity, peak, dec(self._get("day_start")), dec(self._get("week_start")), stopped=self.stopped)

    def reset(self, *, actor: str, reason: str) -> None:
        """Hebt den Stopp auf. Nur ein Mensch. Der Hoechststand beginnt neu beim aktuellen Stand."""
        if actor not in HUMAN_ACTORS:
            audit(self.conn, "risk_reset_refused", {"actor": actor}, actor="risk", account_id=self.account_id)
            raise PermissionError(f"{actor!r} darf den Stopp nicht aufheben. Das entscheidet nur ein Mensch.")
        if not reason.strip():
            raise ValueError("Aufheben des Stopps braucht einen Grund")
        self.conn.execute("DELETE FROM risk_state WHERE account_id = ? AND key IN (?, ?)",
                          (self.account_id, self.PREFIX + "stopped", self.PREFIX + "peak"))
        self.conn.commit()
        audit(self.conn, "risk_reset", {"reason": reason}, actor=actor, account_id=self.account_id)
