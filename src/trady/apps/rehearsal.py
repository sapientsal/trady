"""Generalprobe: der ganze Paper-Betrieb im Zeitraffer auf echten, vergangenen Kerzen, mit Stoerfaellen.

Laeuft durch genau die Verdrahtung des Betriebs (``build_paper``: Strategien, Portfolio Manager, Risk Manager,
Order State Manager, Paper-Boerse, Agenten im eigenen Faden), mit nachgebauter Aussenwelt: Uhr, Boerse (Kerzen und
Kurse aus einer Datenbank mit gespeicherten Kerzen), Telegram. Nichts am Order-Weg wird veraendert; die Probe
benutzt ihn nur. Unterwegs werden Stoerfaelle eingespielt (Boerse weg, verspaetete Kerze, Absturz mitten im Trade,
Datenbank weg, Sicherung und Wiederherstellung, Notabschaltung, Telegram-Befehle, Kurssturz) und danach geprueft:

- Jeder Trade gegen den Backtest auf denselben Kerzen (Ein- und Ausstiegszeit, Preise, Ergebnis in Prozent).
  Abweichungen werden einem Stoerfall oder einer Ablehnung zugeordnet; was sich nicht erklaeren laesst, ist ein Befund.
- Abgleich mit der Boerse, keine doppelten Orders, ein Stop je Position, nichts verkauft, was nicht da war.
- Waechter, Meldungen, Dashboard (alle Seiten), Agenten (Urteile, keine Wirkung).

Der unberuehrte Datensatz (Holdout) wird nie benutzt: die Probe endet vor seinem Beginn, sonst bricht sie ab.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

from trady.apps import cli
from trady.apps.dashboard import auth
from trady.apps.dashboard.app import Dashboard
from trady.apps.dashboard.pages import PAGES
from trady.core import backup, db, heartbeat
from trady.core.config import Config, load_config
from trady.core.costs import CostModel
from trady.core.models import Candle, Side, iso, timeframe_ms
from trady.core.money import dec
from trady.core.notify import Notifier
from trady.intelligence.agents.agents import REJECT, AnalyseAgent, SentimentAgent
from trady.intelligence.agents.llm import AgentUnavailable, MeteredLLM, MockLLM
from trady.intelligence.agents.service import AgentService
from trady.intelligence.agents.sources import FearGreedSource
from trady.intelligence.dataset import Dataset, allowed_gap_bars
from trady.intelligence.quality import fill_small_gaps
from trady.intelligence.sources import SourceError
from trady.research.engine import Sizing, run_backtest
from trady.trading.osm import StopFlags
from trady.trading.risk.rules import PositionCaps
from trady.trading.setup import build_paper, strategy_factories

HOUR = 3_600_000
TINY = Decimal("1e-20")     # relative Abweichung, die nur aus der Rundung auf 28 Stellen kommen kann
DAY = 86_400_000
OWN_CHAT = 4242
FOREIGN_CHAT = 666


class RehearsalError(RuntimeError):
    """Die Probe kann so nicht laufen (z. B. Zeitraum im Holdout). Nie still uebergehen."""


# --- Aussenwelt -----------------------------------------------------------------

class ReplayWorld:
    """Uhr, Boerse und Telegram. Eine Kerze ist erst nach ihrem Schluss (plus Verspaetung) abrufbar."""

    max_limit = 1440

    def __init__(self, name: str, candles: dict[tuple[str, str], list[Candle]], now: int) -> None:
        self.name = name
        self.candles = candles
        self.now = now
        self.outages: list[tuple[int, int]] = []                  # Boerse nicht erreichbar [von, bis)
        self.delays: dict[tuple[str, str, int], int] = {}         # (Markt, Zeitrahmen, Kerze) -> Verspaetung in ms
        self.sent: list[tuple[int, str]] = []
        self.updates: list[dict[str, Any]] = []
        self._uid = 0
        self.calls = 0

    def clock(self) -> float:
        return self.now / 1000

    def down(self) -> bool:
        return any(a <= self.now < b for a, b in self.outages)

    def fetch_candles(self, market: str, timeframe: str, since: int, limit: int) -> list[Candle]:
        self.calls += 1
        if self.down():
            raise SourceError("Boerse nicht erreichbar (Generalprobe)")
        step = timeframe_ms(timeframe)
        out = []
        for c in self.candles.get((market, timeframe), []):
            if c.ts < since:
                continue
            if c.ts + step + self.delays.get((market, timeframe, c.ts), 0) > self.now:
                break
            out.append(c)
            if len(out) >= limit:
                break
        return out

    def fetch_prices(self, markets: list[str]) -> dict[str, Decimal]:
        if self.down():
            raise SourceError("Boerse nicht erreichbar (Generalprobe)")
        start = (self.now // HOUR) * HOUR
        out = {}
        for m in markets:
            series = self.candles[(m, "1h")]
            current = [c for c in series if c.ts <= start]
            out[m] = current[-1].open if current and current[-1].ts == start else current[-1].close
        return out

    # Telegram
    def command(self, text: str, chat: int = OWN_CHAT) -> None:
        self._uid += 1
        self.updates.append({"update_id": self._uid, "message": {"text": text, "chat": {"id": chat}}})

    def telegram(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "sendMessage":
            self.sent.append((self.now, params["text"]))
            return {"ok": True}
        return {"ok": True, "result": [u for u in self.updates if u["update_id"] >= params.get("offset", 0)]}


# --- Daten ---------------------------------------------------------------------

def load_candles(source_url: str, exchange: str, markets: list[str], timeframes: list[str], start: int,
                 end: int) -> dict[tuple[str, str], list[Candle]]:
    """Kerzen aus einer Datenbank mit gespeicherten Kerzen, nur lesend (``default_transaction_read_only``).

    Die Quelle darf einen aelteren Schema-Stand haben (die Kerzen aus Phase 2 bleiben unveraendert), darum direkt
    und nicht ueber den Kerzenspeicher. Die Grenze ist streng: der frueheste Beginn aller Generationen des
    unberuehrten Datensatzes. Reicht der Zeitraum dorthin, bricht die Probe ab, bevor eine Kerze gelesen wird."""
    with psycopg.connect(source_url, options="-c default_transaction_read_only=on") as src:
        holdout = src.execute("SELECT MIN(ts_from) FROM holdout_sets").fetchone()[0]
        if holdout is None:
            raise RehearsalError("Die Quelle kennt keinen unberuehrten Datensatz: Grenze unbekannt, Probe abgebrochen.")
        if end > int(holdout):
            raise RehearsalError(f"Zeitraum bis {iso(end)} reicht in den unberuehrten Datensatz (ab {iso(int(holdout))}).")
        out = {}
        for market in markets:
            for tf in timeframes:
                rows = src.execute("SELECT ts, open, high, low, close, volume FROM candles WHERE exchange = %s AND market = %s"
                                   " AND timeframe = %s AND ts >= %s AND ts + %s <= %s ORDER BY ts",
                                   (exchange, market, tf, start, timeframe_ms(tf), end)).fetchall()
                if not rows:
                    raise RehearsalError(f"Keine Kerzen fuer {exchange} {market} {tf}.")
                out[(market, tf)] = [Candle(*r) for r in rows]
    return out


def crash(candles: dict[tuple[str, str], list[Candle]], market: str, at: int, drop: Decimal) -> None:
    """Kurssturz in einer Stundenkerze: das Tief faellt um ``drop`` unter die Eroeffnung, der Schluss erholt sich
    halb. Die Tageskerze bekommt dasselbe Tief. Veraendert nur die Kopie der Probe; der Backtest rechnet auf
    denselben veraenderten Kerzen."""
    series = candles[(market, "1h")]
    i = next(k for k, c in enumerate(series) if c.ts == at)
    c = series[i]
    low = c.open * (1 - drop)
    series[i] = Candle(c.ts, c.open, c.high, low, (c.open + low) / 2, c.volume)
    if i + 1 < len(series):                    # naechste Stunde oeffnet wieder beim urspruenglichen Schluss
        n = series[i + 1]
        series[i + 1] = Candle(n.ts, series[i].close, max(n.high, series[i].close), min(n.low, series[i].close), n.close, n.volume)
    days = candles[(market, "1d")]
    j = next(k for k, d in enumerate(days) if d.ts <= at < d.ts + DAY)
    d = days[j]
    days[j] = Candle(d.ts, d.open, d.high, min(d.low, low), d.close, d.volume)


# --- Agenten (nachgebaute Modelle) ---------------------------------------------------

def shadow_agents(conn, world: ReplayWorld, hang_seconds: float) -> AgentService:
    """Agenten mit nachgebautem Modell: meist "ablehnen", jedes fuenfte Mal haengt das Modell, jedes siebte Mal
    faellt es aus. Lehnen sie alles ab und haette das eine Wirkung, wiche der Handel vom Backtest ab."""
    calls = {"n": 0}

    def answer(system: str, user: str) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] % 7 == 0:
            raise AgentUnavailable("Modell ausgefallen (Generalprobe)")
        if calls["n"] % 5 == 0:
            time.sleep(hang_seconds)
        return {"verdict": REJECT, "importance": 1.0, "reasoning": "Generalprobe: lehnt alles ab"}

    fg = FearGreedSource(fetch=lambda url: b'{"data": [{"value": "90"}]}')
    llm = MeteredLLM(conn, MockLLM(answer, cost_usd="0.001"), "analyse", clock=world.clock)
    return AgentService(conn, sentiment=SentimentAgent(fg), analyse=AnalyseAgent(llm), clock=world.clock)


# --- Ablauf ---------------------------------------------------------------------

@dataclass
class Event:
    at: int
    kind: str
    detail: str


@dataclass
class Plan:
    """Zeitpunkte der Stoerfaelle, relativ zum Start in Tagen (als Bruchteile erlaubt)."""
    outage_day: float = 30            # Boerse 8 Stunden weg
    outage_hours: int = 8
    late_day: float = 60              # eine Stundenkerze kommt 20 Minuten zu spaet
    late_minutes: int = 20
    restart_day: float = 90           # Absturz mitten im Trade, Neustart nach 3 Stunden
    restart_hours: int = 3
    db_loss_day: float = 120          # Datenbankverbindung weg, Neustart nach 2 Stunden
    db_loss_hours: int = 2
    backup_day: float = 150           # Sicherung, Wiederherstellung in neue Datenbank, weiter auf der neuen
    telegram_day: float = 180         # /status, /stop aus fremdem Chat (wird ignoriert)
    pause_day: float = 200            # Notabschaltung Pause durch einen Menschen, Freigabe 3 Tage spaeter
    pause_days: int = 3
    crash_day: float = 240            # Kurssturz 30 % in einer Stunde
    crash_drop: Decimal = Decimal("0.30")
    crash_market: str = "BTC/EUR"


@dataclass
class Result:
    start: int
    end: int
    events: list[Event] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)
    trades: dict[str, dict[str, Any]] = field(default_factory=dict)
    notifications: list[tuple[int, str]] = field(default_factory=list)
    watchdog: list[tuple[int, str]] = field(default_factory=list)
    slowest_tick_s: float = 0.0
    agent_late: int = 0                 # Signale, deren Bewertung im Zeitraffer nicht rechtzeitig kam
    ticks: int = 0
    seconds: float = 0.0


class Rehearsal:
    def __init__(self, *, admin_url: str, source_url: str, start: int, end: int, plan: Plan | None = None,
                 cfg: Config | None = None, exchange: str = "bitvavo", hang_seconds: float = 2.0,
                 name: str = "trady_generalprobe", agent_wait: float = 30.0, warm_days: int = 420, tick_offset_ms: int = 30_000, strategies: list[str] | None = None,
                 log: Callable[[str], None] = print) -> None:
        self.admin_url, self.source_url = admin_url, source_url
        self.start, self.end = (start // HOUR) * HOUR, (end // HOUR) * HOUR
        self.plan = plan or Plan()
        self.cfg = cfg or load_config()
        if strategies is not None:
            # Nur diese Strategien. Mit genau einer teilt niemand Kapital und Grenzen: dann muss auch die Menge
            # jedes Trades exakt die des Backtests sein (T2-F03).
            raw = copy.deepcopy(self.cfg.raw)
            unknown = set(strategies) - set(raw["paper"]["strategies"])
            if unknown or not strategies:
                raise RehearsalError(f"Unbekannte oder keine Strategien: {sorted(unknown)}")
            raw["paper"]["strategies"] = {k: v for k, v in raw["paper"]["strategies"].items() if k in strategies}
            self.cfg = Config(raw)
        self.single = len(self.cfg.require("paper.strategies")) == 1
        self.exchange, self.hang_seconds, self.name, self.log = exchange, hang_seconds, name, log
        self.agent_wait, self.warm_days = agent_wait, warm_days
        self.tick_offset_ms = tick_offset_ms      # Durchlauf so lange nach Kerzenschluss (im Betrieb einige Sekunden)
        self.created: list[str] = []
        self.markets = [f"{c}/{self.cfg.require('paper.quote')}" for c in self.cfg.require("general.coins")]
        self.result = Result(self.start, self.end)
        self._conns: list[Any] = []
        self.broken = False
        self.windows: list[tuple[int, int, str]] = []      # Zeitraeume, in denen der Betrieb gestoert war
        self.worker = None

    # -- Datenbanken --------------------------------------------------------

    def _fresh_db(self, name: str) -> str:
        with psycopg.connect(self.admin_url, autocommit=True) as admin:
            ident = sql.Identifier(name)
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(ident))
            admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
        self.created.append(name)
        return urlunsplit(urlsplit(self.admin_url)._replace(path=f"/{name}"))

    def drop_databases(self) -> None:
        """Raeumt die Wegwerf-Datenbanken der Probe weg (nach dem Bericht)."""
        with psycopg.connect(self.admin_url, autocommit=True) as admin:
            for name in [*self.created, f"{self.name}_verify"]:
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))

    def _use(self, url: str) -> None:
        os.environ["TRADY_DATABASE_URL"] = url
        self.url = url

    # -- Bot ----------------------------------------------------------------

    def _boot(self):
        """Startet den Handelsprozess wie ``trady paper`` (eigene Verbindung, Agenten im eigenen Faden)."""
        conn = db.connect()
        agent_conn = db.connect()
        self._conns += [conn, agent_conn]
        notifier = Notifier(conn, transport=self.world.telegram, chat_id=OWN_CHAT)
        agents = shadow_agents(agent_conn, self.world, self.hang_seconds)
        engine, runner = build_paper(conn, self.cfg, source=self.world, prices=self.world, notifier=notifier,
                                     clock=self.world.clock, sleep=lambda s: None, agents=agents)
        self.worker = next(job.__self__ for job in runner.background if getattr(job, "__name__", "") == "ensure")
        runner.start()
        self.conn, self.engine, self.runner, self.agents = conn, engine, runner, agents
        self._check_dog = True             # der Waechter prueft gleich nach dem ersten Durchlauf
        return runner

    def _crash(self, how: str) -> None:
        """Absturz des Handelsprozesses: Faden der Agenten weg, Verbindung weg (Sperre wird frei)."""
        if self.worker is not None:
            self.worker.stop(timeout=self.hang_seconds + 10)
        for c in self._conns:
            try:
                c.close()
            except psycopg.Error as exc:       # Verbindung war schon weg (Stoerfall "Datenbank weg")
                self.event("info", f"Verbindung beim Absturz schon geschlossen: {type(exc).__name__}")
        self._conns = []
        self.event("absturz", how)

    def event(self, kind: str, detail: str) -> None:
        self.result.events.append(Event(self.world.now, kind, detail))
        self.log(f"{iso(self.world.now)} {kind}: {detail}")

    def finding(self, text: str) -> None:
        self.result.findings.append(text)
        self.log(f"BEFUND: {text}")

    # -- Ablauf -------------------------------------------------------------

    def _at(self, day: float) -> int:
        return self.start + int(day * DAY) // HOUR * HOUR

    def run(self) -> Result:
        began = time.monotonic()
        p = self.plan
        warm = self.warm_days * DAY
        candles = load_candles(self.source_url, self.exchange, self.markets, ["1h", "1d"], self.start - warm, self.end)
        crash_at = self._at(p.crash_day) + 13 * HOUR
        crash(candles, p.crash_market, crash_at, p.crash_drop)
        self.candles = candles
        self.world = ReplayWorld(self.exchange, candles, self.start + self.tick_offset_ms)
        self.world.outages.append((self._at(p.outage_day), self._at(p.outage_day) + p.outage_hours * HOUR))
        late_ts = self._at(p.late_day) + 10 * HOUR
        self.world.delays[(self.markets[0], "1h", late_ts)] = p.late_minutes * 60_000

        self._use(self._fresh_db(self.name))
        db.upgrade(self.url, "dev")
        self._boot()
        self.event("start", f"{len(self.engine.slots)} Strategien, Maerkte {', '.join(self.markets)}")
        # Der Waechter liest das Lebenszeichen ueber eine eigene Verbindung, wie das eigene Programm im Betrieb
        dog = heartbeat.Watchdog(self._heartbeat_age, lambda kind, text: self.result.watchdog.append((self.world.now, text)),
                                 max_age=float(self.cfg.require("monitoring.services.bot")))

        self.windows.append((self.world.outages[0][0], self.world.outages[0][1], f"Boerse {p.outage_hours} Stunden weg"))
        # Die verspaetete Kerze bekommt kein Fenster: sie verschiebt nur die Zeit innerhalb der Kerze, und das laesst
        # der Vergleich ohnehin zu. Jede andere Abweichung dort waere ein Befund.
        done = set()
        t = self.start + self.tick_offset_ms
        while t <= self.end:
            self.world.now = t
            self._scenarios(t, done, dog)
            t = self.world.now              # nach einer Ausfallzeit geht die Uhr von dort weiter, nie zurueck
            if not self._tick_or_restart(dog):
                break
            t = self.world.now
            dense = late_ts <= t < late_ts + 2 * HOUR
            t += 5 * 60_000 if dense else HOUR
        self._finish(dog)
        self.result.seconds = time.monotonic() - began
        return self.result

    def _tick_or_restart(self, dog: heartbeat.Watchdog, attempts: int = 3) -> bool:
        """Ein Durchlauf. Bricht er unerwartet ab, ist das ein Befund; die Probe startet den Bot dann neu wie Docker
        (5 Minuten spaeter) und versucht es erneut. Scheitert er ``attempts``-mal in Folge, endet die Probe
        geordnet (Neustart-Schleife) und liefert, was bis dahin gemessen wurde."""
        for attempt in range(1, attempts + 1):
            try:
                self._tick(dog)
                return True
            except Exception as exc:      # der Betrieb wuerde hier abstuerzen: festhalten, neu starten, nicht verschweigen
                first = str(exc).splitlines()[0][:300]
                self.finding(f"Durchlauf bricht ab ({type(exc).__name__}: {first}), Versuch {attempt} von {attempts}")
                self._crash(f"Abbruch des Durchlaufs, Neustart in 5 Minuten (Versuch {attempt})")
                down = (self.world.now // HOUR - 1) * HOUR       # gestoert ab der Kerze, die der Durchlauf verarbeitete
                self.world.now += 5 * 60_000
                dog.check()
                try:
                    self._boot()
                except Exception as boot_exc:
                    self.finding(f"Neustart scheitert ({type(boot_exc).__name__}: {str(boot_exc).splitlines()[0][:300]})")
                self.windows.append((down, self.world.now, "Absturz durch Fehler im Durchlauf"))
        self.broken = True
        self.event("abbruch", f"Neustart-Schleife: {attempts} Durchlaeufe in Folge abgebrochen, Probe endet hier")
        return False

    def _heartbeat_age(self) -> float | None:
        c = db.connect(self.url)
        try:
            return heartbeat.age_seconds(c, clock=self.world.clock)
        finally:
            c.close()

    def _tick(self, dog: heartbeat.Watchdog) -> None:
        started = time.monotonic()
        self.runner.tick()
        took = time.monotonic() - started
        self.result.slowest_tick_s = max(self.result.slowest_tick_s, took)
        self.result.ticks += 1
        self._await_agents()
        if self.result.ticks % 24 == 0 or self._check_dog:
            self._check_dog = False
            dog.check()
        if self.result.ticks % (24 * 30) == 0:
            self.log(f"{iso(self.world.now)} Fortschritt: {self.result.ticks} Durchlaeufe")

    def _await_agents(self) -> None:
        """Im Betrieb haben die Agenten bis zur naechsten Kerze Zeit; im Zeitraffer wartet die Probe darum, bis die
        vorgemerkten Signale bewertet sind (hoechstens ``agent_wait`` Sekunden, danach geht es ohne sie weiter)."""
        ids = [sid for sid, _ in list(self.agents._queue)]
        if not ids:
            return
        deadline = time.monotonic() + self.agent_wait
        c = db.connect(self.url)
        try:
            marks = ", ".join("?" for _ in ids)
            while time.monotonic() < deadline:
                done = c.execute(f"SELECT COUNT(DISTINCT signal_id) FROM agent_evaluations WHERE signal_id IN ({marks})",
                                 ids).fetchone()[0]
                c.rollback()
                if done >= len(ids):
                    return
                time.sleep(0.05)
            self.result.agent_late += len(ids)
        finally:
            c.close()

    def _downtime(self, hours: int, dog: heartbeat.Watchdog) -> None:
        """Zeit vergeht ohne Handelsprozess; der Waechter prueft weiter."""
        for _ in range(hours * 4):
            self.world.now += 15 * 60_000
            dog.check()

    def _scenarios(self, t: int, done: set[str], dog: heartbeat.Watchdog) -> None:
        p = self.plan

        def due(key: str, day: float) -> bool:
            if key in done or t < self._at(day):
                return False
            done.add(key)
            return True

        if due("outage", p.outage_day):
            self.event("stoerfall", f"Boerse {p.outage_hours} Stunden nicht erreichbar")
        if due("late", p.late_day):
            self.event("stoerfall", f"Stundenkerze {self.markets[0]} kommt {p.late_minutes} Minuten zu spaet")
        # Absturz mitten im Trade: am geplanten Tag, sobald eine Position offen ist (spaetestens drei Tage danach auch ohne)
        if "restart" not in done and t >= self._at(p.restart_day) and (self.engine._positions() or t >= self._at(p.restart_day + 3)):
            done.add("restart")
            open_now = self.engine._positions()
            what = f"mitten im Trade ({open_now[0]['strategy']} {open_now[0]['market']} offen)" if open_now else "ohne offene Position"
            self._crash(f"{what}, {p.restart_hours} Stunden weg")
            down = self.world.now
            self._downtime(p.restart_hours, dog)
            self.windows.append((down, self.world.now, "Absturz und Neustart"))
            self._boot()
            self.event("neustart", f"Abgleich: {self.engine.reconcile() or 'ohne Abweichung'}")
        if due("db_loss", p.db_loss_day):
            with psycopg.connect(self.admin_url, autocommit=True) as admin:
                pid = self.conn.execute("SELECT pg_backend_pid()").fetchone()[0]
                self.conn.commit()
                admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
            self.event("stoerfall", "Datenbankverbindung des Handelsprozesses getrennt")
            try:
                self.runner.tick()
                self.finding("Nach Verlust der Datenbank lief der Durchlauf weiter, statt abzubrechen.")
            except Exception as exc:          # erwartet: der Prozess bricht ab (Docker startet neu)
                self.event("abbruch", f"Durchlauf bricht ab wie vorgesehen: {type(exc).__name__}; "
                                      f"Verbindung verloren: {self.conn.lost}")
                if not self.conn.lost:
                    self.finding(f"Abbruch ohne erkannten Verbindungsverlust: {exc!r}")
            self._crash(f"Datenbank weg, {p.db_loss_hours} Stunden bis zum Neustart")
            down = self.world.now
            self._downtime(p.db_loss_hours, dog)
            self.windows.append((down, self.world.now, "Datenbank weg"))
            self._boot()
            self.event("neustart", f"Abgleich: {self.engine.reconcile() or 'ohne Abweichung'}")
        if due("backup", p.backup_day):
            self._backup_and_restore()
        if due("telegram", p.telegram_day):
            self.world.command("/status")
            self.world.command("/stop", chat=FOREIGN_CHAT)
            self.event("stoerfall", "Telegram: /status aus dem eigenen Chat, /stop aus einem fremden Chat")
        if due("pause", p.pause_day):
            code = cli.main(["kill", "pause", "--reason", "Generalprobe: Pause durch einen Menschen", "--actor", "admin"])
            self.event("notabschaltung", f"trady kill pause (Rueckgabe {code}), Stufe {StopFlags(self.conn).level()}")
            self._pause_until = self._at(p.pause_day + p.pause_days)
            self._paused_at = self.world.now
        if "resume" not in done and getattr(self, "_pause_until", None) is not None and t >= self._pause_until:
            done.add("resume")
            code = cli.main(["resume", "--actor", "admin", "--reason", "Generalprobe: Freigabe"])
            self.event("freigabe", f"trady resume (Rueckgabe {code}), Stufe {StopFlags(self.conn).level()}")
            self.windows.append((self._paused_at, self.world.now, "Pause durch einen Menschen"))
        if due("crash", p.crash_day):
            self.event("stoerfall", f"Kurssturz {p.crash_drop:.0%} in der Stundenkerze {iso(self._at(p.crash_day) + 13 * HOUR)} "
                                    f"({p.crash_market})")

    def _backup_and_restore(self) -> None:
        """Bot anhalten, sichern, in eine neue Datenbank wiederherstellen, auf der neuen weiterlaufen."""
        self._crash("geordnet angehalten fuer Sicherung und Wiederherstellung")
        key = backup.load_key({backup.KEY_ENV: backup.new_key()})
        with tempfile.TemporaryDirectory() as dest:
            verify = backup.reset_verify_db(self.admin_url, f"{self.name}_verify")
            res = backup.backup(self.url, Path(dest), "dev", key, now=datetime.now(timezone.utc), verify_url=verify,
                                keep=2)
            target = self._fresh_db(f"{self.name}_restore_verify")
            rows = backup.restore(res.file, res.manifest, target, key)
        self.event("sicherung", f"{res.size} Byte, {len(rows)} Tabellen, {sum(rows.values())} Zeilen, "
                                f"in neue Datenbank wiederhergestellt und gleich gezaehlt")
        self._use(target)
        self._boot()
        self.event("neustart", f"auf der wiederhergestellten Datenbank. Abgleich: {self.engine.reconcile() or 'ohne Abweichung'}")

    # -- Abschluss und Pruefung ----------------------------------------------

    def _finish(self, dog: heartbeat.Watchdog) -> None:
        r = self.result
        if self.broken:
            # Der Bot kommt nicht mehr hoch: ausgewertet wird mit einer Nur-Lese-Sicht wie bei ``trady status``
            self._crash("Probe endet, Auswertung mit Nur-Lese-Sicht")
            conn = db.connect()
            self._conns = [conn]
            self.engine, _ = build_paper(conn, self.cfg, read_only=True)
            self.conn, self.worker = conn, None
        conn = self.conn
        # Dashboard: alle Seiten, nur lesend
        r.checks["dashboard"] = self._dashboard()
        r.checks["windows"] = [(iso(a), iso(b), label) for a, b, label in self.windows]
        # Abgleich und Ordnung im Orderbuch, vor dem Ende (in der Neustart-Schleife nicht moeglich: er braucht den Bot)
        r.checks["reconcile_before_stop"] = ("nicht moeglich: Neustart-Schleife" if self.broken
                                             else [str(d) for d in self.engine.reconcile()])
        dup = conn.execute("SELECT COUNT(*) FROM (SELECT client_order_id FROM osm_orders GROUP BY 1 HAVING COUNT(*) > 1) d").fetchone()[0]
        r.checks["duplicate_client_order_ids"] = int(dup)
        stops = conn.execute(
            "SELECT p.strategy, p.market, (SELECT COUNT(*) FROM osm_orders o WHERE o.market = p.market AND o.strategy = p.strategy AND o.purpose = 'stop'"
            " AND o.state IN ('acknowledged', 'partially_filled')) AS n FROM positions p WHERE p.qty > 0").fetchall()
        r.checks["open_positions_before_stop"] = [(s[0], s[1], int(s[2])) for s in stops]
        for strategy, market, n in r.checks["open_positions_before_stop"]:
            if n != 1:
                self.finding(f"Offene Position {strategy} {market} hat {n} Stops an der Boerse statt genau einem")
        self._compare()
        r.notifications = list(self.world.sent)
        if self.broken:                    # in der Neustart-Schleife kommt auch /stop nicht mehr an
            r.checks["after_stop"] = "nicht moeglich: Neustart-Schleife"
            self._stats()
            if self.worker is not None:
                self.worker.stop(timeout=self.hang_seconds + 10)
            return
        # Ende: /stop aus dem eigenen Chat, alles wird verkauft
        self.world.command("/stop")
        self.world.now += HOUR
        self.runner.tick()
        left = conn.execute("SELECT COUNT(*) FROM positions WHERE qty > 0").fetchone()[0]
        balances = {k: str(v) for k, v in self.engine.venue.balances().items() if v != 0}
        r.checks["after_stop"] = {"open_positions": int(left), "balances": balances,
                                  "stop_level": StopFlags(conn).level()}
        if left or set(balances) - {self.cfg.require("paper.quote")}:
            self.finding(f"Nach /stop ist noch etwas offen: {left} Positionen, Bestaende {balances}")
        r.notifications = list(self.world.sent)
        self._stats()
        if self.worker is not None:
            self.worker.stop(timeout=self.hang_seconds + 10)

    def _dashboard(self) -> dict[str, int]:
        conn = db.connect()
        try:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", ("probe",)).fetchone() is None:   # Auswertung erneut
                auth.create_user(conn, "probe", "generalprobe-passwort", now=int(self.world.now))
            app = Dashboard(db.connect, self.cfg, clock=self.world.clock, secure_cookie=False)
            status, headers, _ = app.handle("POST", "/login", {}, b"username=probe&password=generalprobe-passwort")
            cookie = {"Cookie": headers.get("Set-Cookie", "").split(";")[0]}
            out = {}
            for path in PAGES:
                code, _, body = app.handle("GET", path, cookie)
                out[path] = code
                if code != 200:
                    self.finding(f"Dashboard {path}: Status {code}")
            return out
        finally:
            conn.close()

    def _compare(self) -> None:
        """Jeder Trade gegen den Backtest derselben Strategie auf denselben Kerzen.

        Gleich heisst: Markt, Einstiegs- und Ausstiegspreis und Ergebnis in Prozent exakt gleich (Decimal). Die Zeit
        darf nur innerhalb derselben Kerze liegen: der Bot bucht zur Fuellzeit (ein Durchlauf nach Kerzenschluss),
        der Backtest zum Kerzenbeginn; ein Stop fuellt im Betrieb innerhalb der Kerze. Die Menge muss exakt gleich
        sein, wenn nur eine Strategie laeuft; teilen sich mehrere Kapital und Grenzen, wird sie gezaehlt.

        Erklaert ist eine Abweichung nur so (T2-F03, alles andere ist ein Befund):
        * Fehlender Paper-Trade: Portfolio oder Risk Manager haben den Einstieg zu genau dieser Kerze abgelehnt
          (Grund steht dabei), oder die Ausfuehrung des Einstiegs fiel in eine Ausfallzeit.
        * Anderer Ausstieg bei gleichem Einstieg: die Ausfuehrung des Ausstiegs (Backtest oder Paper) fiel in eine
          Ausfallzeit. Ein anderer Einstiegspreis ist nur erklaert, wenn der Einstieg genau waehrend eines Ausfalls
          faellig war und danach in derselben Kerze nachgeholt wurde.
        * Trade nur im Paper: sein Einstieg fiel in eine Ausfallzeit.
        Ausfallzeit ist der gestoerte Zeitraum plus eine Kerze der Strategie. Dass ein Trade irgendwann waehrend
        seiner Laufzeit einen Stoerfall beruehrt, erklaert nichts. Am Ende offene Positionen werden ebenso verglichen."""
        r, conn = self.result, self.conn
        factories = strategy_factories(self.cfg, conn)
        costs = CostModel.from_config(self.cfg, self.cfg.require("paper.quote"))
        pm = self.engine.portfolio
        sizing = Sizing(pm.risk_cfg, PositionCaps(pm.cfg.max_per_coin, pm.cfg.max_per_strategy), self.engine.venue.market_info,
                        max_price_jump=self.engine.max_price_jump)
        cutoff = self.world.now
        for name, (timeframe, factory) in factories.items():
            strategy = factory()
            step = timeframe_ms(timeframe)
            first = conn.execute("SELECT MIN(ts) FROM equity_snapshots WHERE strategy = ? AND mode = 'paper'", (name,)).fetchone()[0]
            if first is None:
                r.trades[name] = {"note": "keine Kerze verarbeitet"}
                continue
            eval_start = int(first) - step
            gap = allowed_gap_bars(timeframe, float(self.cfg.require("data.max_no_trade_hours")))
            data = {m: fill_small_gaps([c for c in self.candles[(m, timeframe)] if c.ts + step <= cutoff], timeframe, gap)[0]
                    for m in strategy.markets}
            # Der Order-Weg rechnet die Groesse auf das ganze Kapital. Laeuft die Strategie allein, rechnet der Backtest
            # darum ebenfalls mit dem ganzen Kapital und die Menge muss stimmen; sonst mit ihrem Anteil (Menge frei).
            capital = dec(self.cfg.require("paper.capital_eur")) if self.single else self.engine._sleeve(name)["allocated"]
            bt = run_backtest(strategy, Dataset(self.exchange, timeframe, data, "paper"), costs, initial_capital=capital,
                              eval_start=eval_start, protective_stop=strategy.stop_distance(), sizing=sizing)
            back = [t for t in bt.trades if t.exit_ts + step <= cutoff]     # im Backtest abgeschlossen
            paper = conn.execute("SELECT market, entry_ts, exit_ts, entry_price, exit_price, qty, pnl_pct, exit_reason"
                                 " FROM journal WHERE strategy = ? AND mode = 'paper' AND exit_ts IS NOT NULL ORDER BY entry_ts, market",
                                 (name,)).fetchall()
            used: set[int] = set()
            same = other_qty = rounding = 0
            lag = 0
            explained, unexplained = [], []
            reasons: dict[str, int] = {}

            def sort(text: str, why: str | None) -> None:
                (explained if why else unexplained).append(f"{text} ({why or 'unerklaert'})")
                if why:
                    reasons[why] = reasons.get(why, 0) + 1

            for e in paper:
                if e["exit_ts"] + step > cutoff:      # Ausstieg in der Kerze, die zum Ende der Probe noch laeuft
                    sort(f"{e['market']} {iso(e['entry_ts'])} bis {iso(e['exit_ts'])}",
                         "Ende der Probe: im Backtest ist die Kerze noch offen")
                    continue
                k = next((i for i, t in enumerate(back) if i not in used and t.market == e["market"]
                          and 0 <= e["entry_ts"] - t.entry_ts < step), None)
                if k is None:
                    sort(f"nur Paper: {e['market']} {iso(e['entry_ts'])} bis {iso(e['exit_ts'])}",
                         self._downtime_at([e["entry_ts"]], step))
                    continue
                used.add(k)
                t = back[k]
                in_bar = 0 <= e["exit_ts"] - t.exit_ts < step
                prices = (e["entry_price"], e["exit_price"], e["pnl_pct"]) == (t.entry_price, t.exit_price, t.pnl_pct)
                if in_bar and not prices and all(abs(x - y) <= abs(y) * TINY for x, y in (
                        (e["entry_price"], t.entry_price), (e["exit_price"], t.exit_price), (e["pnl_pct"], t.pnl_pct))):
                    rounding += 1          # gleich bis auf die letzte der 28 Stellen: eigens gezaehlt, nicht als gleich
                    sort(f"{e['market']} {iso(e['entry_ts'])}, Ausstieg {e['exit_price']} gegen {t.exit_price}, "
                         f"Ergebnis {e['pnl_pct']} gegen {t.pnl_pct}", "Rundung in der letzten Stelle")
                    continue
                if prices and in_bar:
                    if e["qty"] != t.qty:
                        other_qty += 1
                        if self.single:        # allein: niemand teilt Kapital und Grenzen, die Menge muss stimmen
                            sort(f"andere Menge: {e['market']} {iso(e['entry_ts'])}, {e['qty']} gegen {t.qty}", None)
                            continue
                    same += 1
                    lag = max(lag, e["entry_ts"] - t.entry_ts, e["exit_ts"] - t.exit_ts if "stop" not in e["exit_reason"].lower() else 0)
                    continue
                # Anderer Einstiegspreis in derselben Kerze: nur erklaert, wenn der Einstieg genau waehrend eines Ausfalls
                # faellig war (er wird danach zum dann aktuellen Kurs nachgeholt; der Stop haengt am Einstand).
                # Gleicher Einstieg, anderer Ausstieg: nur erklaert, wenn die Ausfuehrung des Ausstiegs in eine
                # Ausfallzeit fiel.
                if e["entry_price"] != t.entry_price:
                    why = self._downtime_at([t.entry_ts], 0)
                    why = why and why + " (Einstieg nach dem Ausfall zum aktuellen Kurs nachgeholt)"
                else:
                    why = self._downtime_at([t.exit_ts, e["exit_ts"]], step)
                sort(f"abweichend: {e['market']} Einstieg {iso(e['entry_ts'])} zu {e['entry_price']} (Backtest {iso(t.entry_ts)} zu "
                     f"{t.entry_price}), Ausstieg {iso(e['exit_ts'])} zu {e['exit_price']} (Backtest {iso(t.exit_ts)} zu "
                     f"{t.exit_price}), Ergebnis {e['pnl_pct']:.4%} (Backtest {t.pnl_pct:.4%})", why)
            for i, t in enumerate(back):
                if i in used:
                    continue
                why = self._refused(name, t.market, t.entry_ts, step) or self._downtime_at([t.entry_ts], step)
                sort(f"nur Backtest: {t.market} {iso(t.entry_ts)} bis {iso(t.exit_ts)}, Ergebnis {t.pnl_pct:.4%}", why)

            # Am Ende offene Positionen: dieselben Maerkte auf beiden Seiten, sonst gelten dieselben Regeln
            held = {row["market"]: row for row in conn.execute(
                "SELECT market, entry_ts, qty FROM positions WHERE strategy = ? AND mode = 'paper' AND qty > 0", (name,))}
            for market in sorted(set(held) | set(bt.open_positions)):
                if market in held and market in bt.open_positions:
                    if self.single and held[market]["qty"] != bt.open_positions[market]:
                        sort(f"offene Position mit anderer Menge: {market}, {held[market]['qty']} gegen "
                             f"{bt.open_positions[market]}", None)
                    continue
                if market in held:
                    opened = int(held[market]["entry_ts"])
                    why = ("Ende der Probe: im Backtest ist die Kerze noch offen" if opened + step > cutoff
                           else self._downtime_at([opened], step))
                    sort(f"offene Position nur im Paper: {market} seit {iso(opened)}", why)
                else:
                    opened = max(f.ts for f in bt.fills if f.market == market and f.side is Side.BUY)
                    why = self._refused(name, market, opened, step) or self._downtime_at([opened], step)
                    sort(f"offene Position nur im Backtest: {market} seit {iso(opened)}", why)
            r.trades[name] = {"timeframe": timeframe, "paper": len(paper), "backtest": len(back), "exact": same,
                              "exact_other_qty": other_qty, "max_lag_s": lag // 1000, "rounding": rounding,
                              "explained": explained, "unexplained": unexplained, "reasons": reasons,
                              "qty_strict": self.single, "open_paper": sorted(held), "open_backtest": sorted(bt.open_positions)}
            for u in unexplained:
                self.finding(f"{name}: {u}")

    def _downtime_at(self, points: list[int], step: int) -> str | None:
        """Ausfallzeit, in die eine Ausfuehrung fiel: der gestoerte Zeitraum plus eine Kerze der Strategie (die erste
        Kerze nach dem Ausfall gilt als veraltet). Nur Zeitpunkte von Ausfuehrungen zaehlen, nie die Laufzeit."""
        hits = [label for a, b, label in self.windows if any(a <= p <= b + step for p in points)]
        return "Ausfallzeit: " + ", ".join(sorted(set(hits))) if hits else None

    def _refused(self, name: str, market: str, ts: int, step: int) -> str | None:
        """Ein fehlender Paper-Trade ist erklaert, wenn Portfolio oder Risk Manager den Einstieg zu genau dieser Kerze
        abgelehnt haben: die Entscheidung faellt zum Schluss der Signalkerze, das ist die Eroeffnung ``ts`` des
        Einstiegs im Backtest. Der Grund steht dabei und wird im Bericht je Strategie gezaehlt."""
        row = self.conn.execute("SELECT reason FROM portfolio_decisions WHERE strategy = ? AND market = ? AND NOT approved"
                                " AND action = 'entry' AND ts > ? AND ts <= ? ORDER BY ts DESC LIMIT 1",
                                (name, market, ts - step, ts)).fetchone()
        if row is None:
            return None
        reason = row[0]
        return "abgelehnt: " + re.sub(r"\d+(\.\d+)?% vom", "… vom", reason)

    def _stats(self) -> None:
        r, conn = self.result, self.conn
        q = lambda sql, *a: conn.execute(sql, a).fetchall()
        r.checks["refusals"] = {row[0]: int(row[1]) for row in q(
            "SELECT reason, COUNT(*) FROM portfolio_decisions WHERE NOT approved GROUP BY reason ORDER BY 2 DESC")}
        r.checks["approved_entries"] = int(q("SELECT COUNT(*) FROM portfolio_decisions WHERE approved")[0][0])
        r.checks["audit"] = {row[0]: int(row[1]) for row in q("SELECT event, COUNT(*) FROM audit_log GROUP BY event ORDER BY 2 DESC")}
        r.checks["orders_by_state"] = {f"{row[0]}/{row[1]}": int(row[2]) for row in q(
            "SELECT purpose, state, COUNT(*) FROM osm_orders GROUP BY 1, 2 ORDER BY 1, 2")}
        r.checks["agents"] = {row[0]: int(row[1]) for row in q(
            "SELECT agent || ':' || verdict, COUNT(*) FROM agent_evaluations GROUP BY 1 ORDER BY 1")}
        r.checks["agent_calls"] = {row[0]: int(row[1]) for row in q(
            "SELECT CASE WHEN error IS NULL THEN 'ok' ELSE 'fehler' END, COUNT(*) FROM agent_costs GROUP BY 1")}
        r.checks["journal_with_opinion"] = int(q("SELECT COUNT(*) FROM journal WHERE agent_opinion_json <> '{}'")[0][0])
        r.checks["journal"] = int(q("SELECT COUNT(*) FROM journal")[0][0])
        r.checks["equity_end"] = {row[0]: str(row[1]) for row in q(
            "SELECT DISTINCT ON (strategy) strategy, equity FROM equity_snapshots ORDER BY strategy, ts DESC")}
        r.checks["risk_stopped"] = [row[0] for row in q("SELECT value FROM risk_state WHERE key = 'v11:stopped'")]
        r.checks["guard_events"] = {row[0]: int(row[1]) for row in q("SELECT guard || ':' || state, COUNT(*) FROM guard_events GROUP BY 1")}
        r.checks["stop_exits"] = int(q("SELECT COUNT(*) FROM journal WHERE exit_reason ILIKE '%stop%'")[0][0])


def report_markdown(res: Result, *, title: str = "Generalprobe") -> str:
    lines = [f"# {title}", "", f"Zeitraum: {iso(res.start)} bis {iso(res.end)} (UTC), {res.ticks} Durchlaeufe, "
             f"Laufzeit {res.seconds / 60:.1f} Minuten, langsamster Durchlauf {res.slowest_tick_s:.2f} s. "
             f"Agenten-Bewertungen, die im Zeitraffer nicht rechtzeitig kamen: {res.agent_late}.", ""]
    lines += ["## Befunde", ""]
    lines += [f"- {f}" for f in res.findings] or ["- keine"]
    lines += ["", "## Ablauf", "", "| Zeit (UTC) | Art | Was |", "|---|---|---|"]
    lines += [f"| {iso(e.at)} | {e.kind} | {e.detail} |" for e in res.events]
    lines += ["", "## Trades gegen den Backtest", ""]
    for name, t in res.trades.items():
        if "note" in t:
            lines.append(f"- **{name}**: {t['note']}")
            continue
        lines.append(f"- **{name}** ({t['timeframe']}): Paper {t['paper']}, Backtest {t['backtest']} abgeschlossene Trades. "
                     f"Gleich (Preise und Ergebnis exakt, Zeit in derselben Kerze): {t['exact']}, davon mit anderer Menge "
                     f"{t['exact_other_qty']}; nur in der letzten Stelle verschieden (Rundung): {t['rounding']}; groesster "
                     f"Zeitversatz {t['max_lag_s']} s. Durch Stoerfall, Ablehnung oder Ende der Probe erklaert: "
                     f"{len(t['explained'])}, unerklaert: {len(t['unexplained'])}")
        lines.append(f"  - Menge: {'muss exakt stimmen (Strategie laeuft allein)' if t['qty_strict'] else 'frei (geteiltes Kapital)'}. "
                     f"Am Ende offen: Paper {t['open_paper'] or 'nichts'}, Backtest {t['open_backtest'] or 'nichts'}.")
        lines += [f"  - erklaert, {n} mal: {why}" for why, n in sorted(t["reasons"].items(), key=lambda kv: -kv[1])]
        lines += [f"  - UNERKLAERT: {x}" for x in t["unexplained"]]
        lines += [f"  - {x}" for x in t["explained"]]
    lines += ["", "## Waechter", ""] + ([f"- {iso(a)}: {x}" for a, x in res.watchdog] or ["- keine Meldung"])
    lines += ["", "## Meldungen (Telegram)", ""]
    lines += [f"- {iso(a)}: {x.splitlines()[0][:160]}" for a, x in res.notifications]
    lines += ["", "## Zahlen", "", "```json", json.dumps(res.checks, indent=2, ensure_ascii=False, sort_keys=True), "```", ""]
    return "\n".join(lines)
