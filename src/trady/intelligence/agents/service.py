"""Bindet die Agenten an den Handel an, ohne ihn zu beruehren (Schattenmodus).

Die Engine meldet jedes Signal ueber einen Haken. Der Haken merkt es nur vor.
Bewertet wird danach, ausserhalb der Handelslogik. Faellt ein Agent aus, wird
``kein_urteil`` gespeichert und der Handel laeuft unveraendert weiter.
"""

from __future__ import annotations

from trady.core.money import jsonable

import json
import logging
import os
import threading
from trady.core.db import Connection
import time
from collections import deque
from typing import Any, Callable

from trady.intelligence.agents.agents import NONE, AnalyseAgent, MacroAgent, NewsAgent, Opinion, SentimentAgent
from trady.intelligence.agents.llm import AnthropicLLM, LLM, MeteredLLM, NoKeyLLM
from trady.intelligence.agents.sources import FearGreedSource, RssSource
from trady.core.config import Config
from trady.core.db import audit


class AgentService:
    def __init__(self, conn: Connection, *, news: NewsAgent | None = None, sentiment: SentimentAgent | None = None,
                 macro: MacroAgent | None = None, analyse: AnalyseAgent | None = None, refresh_every: float = 1800.0,
                 clock: Callable[[], float] = time.time, notify: Callable[[str, str], object] | None = None) -> None:
        self.conn, self.news, self.sentiment, self.macro, self.analyse = conn, news, sentiment, macro, analyse
        self.refresh_every = refresh_every
        self._clock, self._notify = clock, notify
        self._last_refresh: float | None = None
        self._queue: deque[tuple[int, dict[str, Any]]] = deque()

    # -- Haken fuer die Engine ----------------------------------------------

    def attach(self, engine) -> None:
        """Haengt sich als Zuhoerer an die Signale. Die Agenten behalten keinen Zugriff auf die Engine:
        sie bekommen je Signal nur eine Kopie der noetigen Angaben."""
        engine.signal_hooks.append(self.hook)

    def hook(self, signal_id: int, slot, sig, context: dict[str, Any]) -> None:
        """Merkt ein Kaufsignal zur Bewertung vor. Tut sonst nichts."""
        held = bool(context.get("held"))
        if sig.target_weight <= 0 or held:
            return      # bewertet werden nur Einstiege: nur dort koennte ein Filter spaeter etwas blockieren
        self._queue.append((signal_id, {
            "strategie": slot.strategy.name, "idee": slot.strategy.idea, "markt": sig.market, "bereich": slot.pot,
            "zeitrahmen": slot.timeframe, "zielgewicht": sig.target_weight, "grund": sig.reason,
            "marktphase": context.get("phase"), "kurs": context.get("price"), "letzte_rendite": context.get("last_return")}))

    # -- Arbeit ausserhalb der Handelslogik ---------------------------------

    def _safe(self, agent: str, fn: Callable[[], Any], default: Any = None) -> Any:
        try:
            return fn()
        except Exception as exc:
            audit(self.conn, "agent_error", {"agent": agent, "error": str(exc)})
            return default

    def refresh(self, now: int) -> None:
        for agent in (self.news, self.sentiment):
            if agent:
                self._safe(agent.name, lambda a=agent: a.refresh(now))
        if self.macro:
            before = {w["id"] for w in self.macro.warnings(now)}
            self._safe(self.macro.name, lambda: self.macro.refresh(now))
            for w in self.macro.warnings(now):
                if w["id"] not in before and self._notify:
                    self._notify("agent", f"Makro-Agent (Schattenmodus, ohne Wirkung): {w['topic']}, Empfehlung "
                                          f"{w['recommendation']}. {w['summary']}")

    def _store(self, signal_id: int, ts: int, op: Opinion) -> None:
        self.conn.execute(
            "INSERT INTO agent_evaluations (ts, agent, signal_id, verdict, importance, reasoning, payload_json, cost_usd)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, op.agent, signal_id, op.verdict, op.importance, op.reasoning, json.dumps(op.payload, ensure_ascii=False, default=jsonable), op.cost_usd))

    def evaluate(self, signal_id: int, context: dict[str, Any], now: int) -> list[Opinion]:
        market, pot = context["markt"], context.get("bereich", "swing")
        opinions: list[Opinion] = []

        def run(name: str, fn: Callable[[], Opinion]) -> None:
            try:
                opinions.append(fn())
            except Exception as exc:
                audit(self.conn, "agent_error", {"agent": name, "signal_id": signal_id, "error": str(exc)})
                opinions.append(Opinion(name, NONE, reasoning=str(exc)[:300]))

        if self.news:
            run("news", lambda: self.news.opinion(market, now))
        if self.sentiment:
            run("sentiment", lambda: self.sentiment.opinion(market, now))
        if self.macro:
            run("makro", lambda: self.macro.opinion(market, now, pot))
        if self.analyse:
            others = {o.agent: {"urteil": o.verdict, "grund": o.reasoning} for o in opinions}
            run("analyse", lambda: self.analyse.opinion({**context, "andere_agenten": others}))
        for op in opinions:
            self._store(signal_id, now, op)
        self.conn.commit()
        return opinions

    def process(self) -> int:
        """Ein Durchlauf: Quellen auffrischen (im eingestellten Abstand), vorgemerkte Signale bewerten."""
        now_s = self._clock()
        now = int(now_s * 1000)
        if self._last_refresh is None or now_s - self._last_refresh >= self.refresh_every:
            self._last_refresh = now_s
            self.refresh(now)
        done = 0
        while self._queue:
            signal_id, context = self._queue.popleft()
            self.evaluate(signal_id, context, now)
            done += 1
        return done


class AgentWorker:
    """Eigener Faden fuer die Agenten. Der Handelsprozess legt Signale nur in die Warteschlange (``hook``); Quellen
    abrufen und Modelle fragen geschieht hier. Ein langsamer Feed oder ein haengender Modellaufruf haelt so weder
    Kerzen noch Lebenszeichen des Bots auf (Schattenmodus: auch keine Wirkung auf die Zeit).

    Der Dienst braucht eine EIGENE Datenbankverbindung: eine Verbindung darf nicht von zwei Faeden benutzt werden.
    ``ensure`` ruft der Handelsprozess bei jedem Durchlauf auf; er startet den Faden und startet ihn nach einem
    Absturz neu (mit Eintrag im Protokoll)."""

    def __init__(self, service: AgentService, *, interval: float = 5.0, name: str = "trady-agenten") -> None:
        self.service, self.interval, self.name = service, interval, name
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.restarts = 0

    def ensure(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        if self._thread is not None:
            self.restarts += 1
            audit(self.service.conn, "agent_worker_restarted", {"restarts": self.restarts})
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=self.name, daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        log = logging.getLogger("trady.agents")
        while not self._stop.is_set():
            try:
                self.service.process()
            except Exception as exc:        # ein Fehler der Agenten beendet nur diesen Durchlauf, nie den Handel
                log.exception("Agenten-Durchlauf fehlgeschlagen")
                try:
                    audit(self.service.conn, "agent_error", {"agent": "worker", "error": repr(exc)})
                except Exception:
                    # Auch die Datenbank der Agenten ist weg: Faden beenden; ensure() startet ihn neu und
                    # protokolliert das. Der Fehler steht bereits im Log (oben).
                    log.exception("Agenten-Fehler nicht protokollierbar, Faden endet")
                    return
            self._stop.wait(self.interval)


def build_agents(conn: Connection, cfg: Config, *, llm: LLM | None = None, env: dict[str, str] | None = None,
                 clock: Callable[[], float] = time.time, notify: Callable[[str, str], object] | None = None) -> AgentService:
    """Baut die Agenten aus der Konfiguration. Ohne Schluessel gibt es von den Modell-Agenten ``kein_urteil``."""
    env = os.environ if env is None else env
    if llm is None:
        llm = anthropic_from_config(cfg) if env.get("ANTHROPIC_API_KEY") else NoKeyLLM()

    def metered(name: str) -> MeteredLLM:
        return metered_from_config(conn, cfg, llm, name, clock=clock)

    def feeds(key: str) -> list[RssSource]:
        return [RssSource(name, url, clock=clock) for name, url in cfg.require(f"agents.{key}").items()]

    active = {str(k): v for k, v in cfg.require("agents.active").items()}
    if set(active) != {"news", "sentiment", "makro", "analyse"} or not all(isinstance(v, bool) for v in active.values()):
        raise ValueError("[agents.active] braucht news, sentiment, makro und analyse, jeweils true oder false")
    return AgentService(
        conn, news=NewsAgent(conn, metered("news"), feeds("news_feeds")) if active["news"] else None,
        sentiment=SentimentAgent(FearGreedSource()) if active["sentiment"] else None,
        macro=MacroAgent(conn, metered("makro"), feeds("macro_feeds")) if active["makro"] else None,
        analyse=AnalyseAgent(metered("analyse")) if active["analyse"] else None,
        refresh_every=float(cfg.require("agents.refresh_minutes")) * 60, clock=clock, notify=notify)


def anthropic_from_config(cfg: Config, section: str = "agents") -> AnthropicLLM:
    """Modell und Preise aus ``[agents]`` (die vier Agenten) oder ``[critic]``. Zeitgrenze und Wiederholungen gelten
    fuer beide. Eine zweite Preisstufe fuer lange Prompts ist Pflicht, sobald einer ihrer drei Werte gesetzt ist."""
    if section not in ("agents", "critic"):
        raise ValueError(f"Unbekannter Abschnitt {section!r}")
    prices = cfg.require(f"{section}.prices")
    long_keys = ("long_prompt_tokens", "long_input_per_mtok", "long_output_per_mtok")
    unknown = set(prices) - {"input_per_mtok", "output_per_mtok", *long_keys}
    if unknown:
        raise ValueError(f"[{section}.prices]: unbekannte Eintraege {sorted(unknown)}")
    return AnthropicLLM(cfg.require(f"{section}.model"), effort=cfg.require(f"{section}.effort"),
                        input_price=prices["input_per_mtok"], output_price=prices["output_per_mtok"],
                        long_prompt_tokens=prices.get("long_prompt_tokens"),
                        long_input_price=prices.get("long_input_per_mtok"),
                        long_output_price=prices.get("long_output_per_mtok"),
                        timeout=cfg.require("agents.timeout_seconds"), max_retries=cfg.require("agents.max_retries"))


def metered_from_config(conn: Connection, cfg: Config, llm: LLM, name: str, *,
                        clock: Callable[[], float] = time.time) -> MeteredLLM:
    """Tages- und Monatsbudget aus der Konfiguration (Bauplan V1.1 K: KI-Limit technisch erzwungen)."""
    return MeteredLLM(conn, llm, name, max_cost_per_day=cfg.require("agents.max_cost_usd_per_day"),
                      max_cost_per_month=cfg.require("agents.max_cost_usd_per_month"), clock=clock)
