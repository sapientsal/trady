"""Portfolio Manager nach Bauplan V1.1 final, Abschnitt C. Fester Code, vor dem Risk Manager.

Weg einer Order: Strategie -> Portfolio Manager -> Risk Manager (Veto, Groesse) -> Order State Manager -> Boerse.

* Toepfe nach Status. Live: Approved bekommt einen kleinen festen Betrag, Champions teilen ihren Topf nach gleichem
  Risiko (gleiches Risiko je Trade). Paper: die Strategien des Paper-Betriebs handeln wie Champions.
  Anteil eines Topfs (``pot_share``): 0 heisst, der Topf handelt nicht (Day Trading seit 09.12.2026).
* Feste Rangfolge bei konkurrierenden Signalen: Einstiege werden in der Reihenfolge von ``ranking`` entschieden;
  wer zuerst kommt, bekommt den Platz in den Grenzen.
* Obergrenze je Coin und je Strategie (gebundenes Kapital, Anteil des Kapitals).
* Gegensaetzliche Signale auf denselben Coin im selben Takt heben sich auf: kein Einstieg. Der Ausstieg laeuft,
  denn Ausstiege senken das Risiko und werden nie blockiert.
* Jede Entscheidung, auch jede Ablehnung, mit Grund in ``portfolio_decisions``.
* Keine Verschiebung von Kapital nach kurzfristiger Leistung: die Zuteilung haengt nur an Status, Rangfolge und
  festen Grenzen.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Callable, Mapping

from trady.core.config import Config
from trady.core.db import DEFAULT_ACCOUNT_ID, Connection
from trady.core.money import ZERO, dec
from trady.trading.risk.config import RiskConfig
from trady.trading.risk.rules import AREAS, Book, Entry, Exposure, assess_entry, assess_exit, capital, mode

LIVE_STATUSES = ("approved", "champion")


@dataclass(frozen=True)
class PortfolioConfig:
    ranking: tuple[str, ...]
    max_per_coin: Decimal
    max_per_strategy: Decimal
    approved_amount_eur: Decimal
    pot_share: Mapping[str, Decimal]

    def __post_init__(self) -> None:
        object.__setattr__(self, "ranking", tuple(self.ranking))
        if len(set(self.ranking)) != len(self.ranking):
            raise ValueError("Rangfolge enthaelt eine Strategie doppelt")
        for name in ("max_per_coin", "max_per_strategy", "approved_amount_eur"):
            object.__setattr__(self, name, dec(getattr(self, name)))
        share = {k: dec(v) for k, v in self.pot_share.items()}
        if set(share) != set(AREAS) or any(not ZERO <= v <= 1 for v in share.values()):
            raise ValueError(f"pot_share braucht {AREAS} mit Anteilen zwischen 0 und 1")
        object.__setattr__(self, "pot_share", share)
        if not (ZERO < self.max_per_coin <= 1 and ZERO < self.max_per_strategy <= 1 and self.approved_amount_eur > 0):
            raise ValueError("Obergrenzen muessen Anteile groesser 0 sein, der feste Betrag positiv")

    @classmethod
    def from_config(cls, cfg: Config) -> "PortfolioConfig":
        p = cfg.require("portfolio")
        return cls(tuple(p["ranking"]), p["max_per_coin"], p["max_per_strategy"], p["approved_amount_eur"],
                   dict(p["pot_share"]))


@dataclass(frozen=True)
class Want:
    """Was eine Strategie will: ``enter`` (Einstieg long) oder ``exit`` (ihre Position schliessen)."""

    strategy: str
    area: str
    market: str
    action: str
    price: Decimal
    stop: Decimal | None
    cost_rate: Decimal
    reason: str
    signal_id: int | None = None
    limit: bool = False                 # Einstieg als Limit-Order zum Preis ``price``


@dataclass(frozen=True)
class Intent:
    """Auftrag an den Order State Manager. ``action``: entry, exit, close_day oder flatten (Notabschaltung)."""

    strategy: str
    market: str
    action: str
    qty: Decimal
    price: Decimal
    stop: Decimal | None
    reason: str
    decision_id: int | None


class PortfolioManager:
    def __init__(self, conn: Connection, risk_cfg: RiskConfig, cfg: PortfolioConfig, *, mode: str,
                 statuses: Mapping[str, str] | None = None, account_id: int = DEFAULT_ACCOUNT_ID,
                 min_notional: Callable[[str], Decimal] = lambda market: ZERO) -> None:
        if mode not in ("dev", "paper", "live"):
            raise ValueError(f"Unbekannter Modus {mode!r}")
        self.conn, self.risk_cfg, self.cfg, self.mode = conn, risk_cfg, cfg, mode
        self.statuses = dict(statuses or {})
        self.account_id = account_id
        self.min_notional = min_notional

    def day_pot_eur(self, book: Book) -> Decimal:
        return self.cfg.pot_share["daytrading"] * self.risk_cfg.max_committed_day * capital(book, self.risk_cfg)

    def _log(self, ts: int, strategy: str, market: str, action: str, approved: bool, qty: Decimal, reason: str,
             detail: dict | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO portfolio_decisions (account_id, ts, mode, strategy, market, action, approved, qty, reason, detail_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (self.account_id, ts, self.mode, strategy, market, action, approved, qty, reason,
             json.dumps(detail or {}, sort_keys=True, default=str)))
        return int(cur.fetchone()[0])

    def refuse(self, w: Want, reason: str, ts: int) -> int:
        """Ablehnung, die vor der Entscheidung feststeht (z. B. veraltete Daten). Steht wie jede Entscheidung im Journal."""
        did = self._log(ts, w.strategy, w.market, "entry" if w.action == "enter" else "exit", False, ZERO, reason,
                        {"signal_id": w.signal_id})
        self.conn.commit()
        return did

    def decide(self, wants: list[Want], *, positions: list[Exposure], pending: list[Exposure], book: Book,
               ts: int) -> list[Intent]:
        """Entscheidet ueber alle Wuensche eines Takts. ``positions``: offene Positionen, ``pending``: offene
        Einstiegs-Orders (beide mit Stop). Gibt die freigegebenen Auftraege zurueck; alles steht im Journal."""
        out: list[Intent] = []
        try:
            out = self._decide(wants, positions, pending, book, ts)
        except BaseException:
            self.conn.rollback()
            raise
        self.conn.commit()
        return out

    def _decide(self, wants, positions, pending, book, ts) -> list[Intent]:
        out: list[Intent] = []
        book = replace(book, exposures=tuple(positions) + tuple(pending), day_pot_eur=self.day_pot_eur(book))
        m = mode(book, self.risk_cfg)
        if m.flatten:
            did = self._log(ts, "*", "*", "flatten", True, ZERO, m.reason)
            out.append(Intent("*", "*", "flatten", ZERO, ZERO, None, m.reason, did))
        if m.close_day_positions:
            for p in positions:
                if p.area == "daytrading" and p.qty > 0:
                    did = self._log(ts, p.strategy, p.market, "close_day", True, p.qty, m.reason)
                    out.append(Intent(p.strategy, p.market, "close_day", p.qty, p.price, p.stop, m.reason, did))
        held = {(p.strategy, p.market): p for p in positions}
        busy = {(e.strategy, e.market) for e in list(positions) + list(pending)}
        exits = [w for w in wants if w.action == "exit"]
        entries = [w for w in wants if w.action == "enter"]
        unknown = [w for w in wants if w.action not in ("enter", "exit")]
        for w in unknown:
            raise ValueError(f"Unbekannte Absicht {w.action!r} von {w.strategy}")
        closing = {(i.strategy, i.market) for i in out}
        exit_coins = set()
        for w in exits:
            pos = held.get((w.strategy, w.market))
            if pos is None or pos.qty <= 0:
                self._log(ts, w.strategy, w.market, "exit", False, ZERO, f"Ausstieg: keine Position ({w.reason})")
                continue
            exit_coins.add(w.market.split("/")[0])
            if (w.strategy, w.market) in closing:
                continue
            d = assess_exit(book)
            did = self._log(ts, w.strategy, w.market, "exit", True, pos.qty, f"{d.reason} ({w.reason})",
                            {"signal_id": w.signal_id})
            out.append(Intent(w.strategy, w.market, "exit", pos.qty, w.price, pos.stop, w.reason, did))
        rank = {name: i for i, name in enumerate(self.cfg.ranking)}
        planned: list[Exposure] = []
        for w in sorted(entries, key=lambda w: rank.get(w.strategy, len(rank))):
            intent = self._entry(w, book, planned, busy, exit_coins, rank, m.entries, ts)
            if intent is not None:
                out.append(intent)
                busy.add((w.strategy, w.market))
                planned.append(Exposure(w.strategy, w.area, w.market, intent.qty, w.price, w.stop, w.cost_rate))
        return out

    def _entry(self, w: Want, book: Book, planned: list[Exposure], busy: set, exit_coins: set, rank: dict,
               entries_ok: bool, ts: int) -> Intent | None:
        def refuse(reason: str, **detail) -> None:
            self._log(ts, w.strategy, w.market, "entry", False, ZERO, reason, detail)
            return None

        coin = w.market.split("/")[0]
        if w.strategy not in rank:
            return refuse(f"{w.strategy} steht nicht in der Rangfolge [portfolio] ranking")
        if self.cfg.pot_share.get(w.area, ZERO) == 0:
            return refuse(f"{'Day-Trading-Topf' if w.area == 'daytrading' else 'Topf ' + w.area} ist 0: kein Einstieg")
        status = self.statuses.get(w.strategy)
        if self.mode == "live" and status not in LIVE_STATUSES:
            return refuse(f"Live handeln nur Approved und Champion, {w.strategy} ist {status or 'ohne Status'}")
        if (w.strategy, w.market) in busy:
            return refuse("Position oder Einstiegs-Order besteht bereits")
        if coin in exit_coins:
            return refuse(f"Gegensignal: im selben Takt verlaesst eine andere Strategie {coin}. Signale heben sich auf")
        if w.stop is None:
            return refuse("Einstieg ohne Stop")
        current = replace(book, exposures=book.exposures + tuple(planned))
        d = assess_entry(Entry(w.strategy, w.area, w.market, w.price, w.stop, w.cost_rate), current, self.risk_cfg,
                         min_notional=self.min_notional(w.market))
        if not d.approved:
            return refuse(f"Risk Manager: {d.reason}")
        base = capital(book, self.risk_cfg)
        qty, limited = d.qty, d.limited_by
        all_exp = current.exposures
        coin_room = self.cfg.max_per_coin * base - sum((e.value for e in all_exp if e.market.split("/")[0] == coin), ZERO)
        strat_cap = (self.cfg.approved_amount_eur if self.mode == "live" and status == "approved"
                     else self.cfg.max_per_strategy * base)
        strat_room = strat_cap - sum((e.value for e in all_exp if e.strategy == w.strategy), ZERO)
        for room, name in ((coin_room, f"Obergrenze je Coin ({self.cfg.max_per_coin:.0%})"),
                           (strat_room, f"Obergrenze je Strategie ({strat_cap:.2f} EUR)")):
            if room <= 0:
                return refuse(f"{name} ausgeschoepft")
            if room / w.price < qty:
                qty, limited = room / w.price, name
        if qty * w.price < self.min_notional(w.market):
            return refuse(f"Nach {limited} bleibt {qty * w.price:.2f}, unter dem Mindestwert")
        reason = d.reason if qty == d.qty else f"{d.reason}; verkleinert: {limited}"
        did = self._log(ts, w.strategy, w.market, "entry", True, qty, reason,
                        {"limited_by": limited, "risk_qty": str(d.qty), "status": status or self.mode,
                         "signal_id": w.signal_id, "limit": w.limit})
        return Intent(w.strategy, w.market, "entry", qty, w.price, w.stop, w.reason, did)
