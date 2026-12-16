"""Zugang zum Sprachmodell. Jeder Aufruf wird mit Kosten protokolliert.

Der Schluessel kommt nur aus der Umgebung (``ANTHROPIC_API_KEY``). Ohne
Schluessel gibt es kein Urteil; es wird nichts erfunden.
"""

from __future__ import annotations

import hashlib
import json
from trady.core.db import Connection
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from decimal import Decimal

from trady.core.db import now_ms
from trady.core.money import ZERO, dec


class AgentUnavailable(RuntimeError):
    """Kein Urteil moeglich (kein Schluessel, Budget erreicht, Modell lehnt ab, Netzfehler)."""


@dataclass(frozen=True)
class LLMResult:
    data: dict[str, Any]
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = ZERO            # Geld: Decimal, nie float

    def __post_init__(self) -> None:
        object.__setattr__(self, "cost_usd", dec(self.cost_usd))


class LLM(Protocol):
    def ask(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        """Liefert eine Antwort, die dem Schema entspricht."""
        ...


class NoKeyLLM:
    def ask(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        raise AgentUnavailable("kein API-Schluessel hinterlegt")


class MockLLM:
    """Nachgebautes Modell fuer Tests. ``answer(system, user)`` liefert die Antwort."""

    def __init__(self, answer: Callable[[str, str], dict[str, Any]], cost_usd: Decimal | str = "0.001") -> None:
        self._answer, self._cost = answer, dec(cost_usd)
        self.calls: list[tuple[str, str]] = []

    def ask(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        self.calls.append((system, user))
        return LLMResult(self._answer(system, user), "mock", 100, 20, self._cost)


class AnthropicLLM:
    """Claude ueber das offizielle SDK (``pip install trady[agents]``)."""

    def __init__(self, model: str, *, effort: str, input_price: Decimal | str, output_price: Decimal | str,
                 timeout: int, max_retries: int, client: Any = None, long_prompt_tokens: int | None = None,
                 long_input_price: Decimal | str | None = None, long_output_price: Decimal | str | None = None) -> None:
        if (long_prompt_tokens is None) != (long_input_price is None) or (long_input_price is None) != (long_output_price is None):
            raise ValueError("Preisstufe fuer lange Prompts: Schwelle und beide Preise angeben oder keines davon")
        if client is None:
            import anthropic  # spaet importiert: nur noetig, wenn die Agenten wirklich laufen

            # liest den Schluessel aus der Umgebung. Zeitgrenze und Wiederholungen fest: ohne sie wartet das SDK
            # bis zu zehn Minuten je Versuch
            client = anthropic.Anthropic(timeout=timeout, max_retries=int(max_retries))
        self._client = client
        self.model, self.effort = model, effort
        self._in, self._out = dec(input_price), dec(output_price)    # USD je Million Token
        # Zweite Preisstufe (Haiku 5.5): ueber der Schwelle zahlt der ganze Aufruf die hoeheren Preise
        self._long = None if long_prompt_tokens is None else (int(long_prompt_tokens), dec(long_input_price), dec(long_output_price))

    def ask(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        try:
            response = self._client.beta.messages.create(
                model=self.model,
                max_tokens=4000,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
            )       # bewusst kein Ersatzmodell: es gilt genau die eingestellte Modellversion, sonst kein Urteil
        except Exception as exc:                # SDK-Fehler aller Art: kein Urteil, der Handel laeuft weiter
            raise AgentUnavailable(f"Modell nicht erreichbar: {type(exc).__name__}: {exc}") from exc
        usage = response.usage
        tokens_in = int(getattr(usage, "input_tokens", 0) or 0) + int(getattr(usage, "cache_read_input_tokens", 0) or 0) \
            + int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        tokens_out = int(getattr(usage, "output_tokens", 0) or 0)
        price_in, price_out = self._in, self._out
        if self._long is not None and tokens_in > self._long[0]:     # Prompt-Laenge zaehlt alle Eingabe-Token, auch Cache
            price_in, price_out = self._long[1], self._long[2]
        cost = (tokens_in * price_in + tokens_out * price_out) / 1_000_000
        answered = getattr(response, "model", self.model)
        if answered != self.model:
            raise _Costly(f"Antwort kam von {answered!r} statt {self.model!r}", LLMResult({}, answered, tokens_in, tokens_out, cost))
        result = LLMResult({}, getattr(response, "model", self.model), tokens_in, tokens_out, cost)
        if response.stop_reason != "end_turn":
            raise _Costly(f"Modell hat nicht regulaer geantwortet ({response.stop_reason})", result)
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise _Costly("Antwort war kein gueltiges JSON", result) from exc
        return LLMResult(data, result.model, tokens_in, tokens_out, cost)


class _Costly(AgentUnavailable):
    """Kein Urteil, aber der Aufruf hat trotzdem Geld gekostet."""

    def __init__(self, message: str, result: LLMResult) -> None:
        super().__init__(message)
        self.result = result


def spent_today(conn: Connection, ts: int) -> Decimal:
    day = (ts // 86_400_000) * 86_400_000
    return dec(conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM agent_costs WHERE ts >= ? AND ts < ?",
                            (day, day + 86_400_000)).fetchone()[0])


def spent_month(conn: Connection, ts: int) -> Decimal:
    """Alle KI-Kosten (alle Agenten und der Critic) im laufenden Kalendermonat (UTC)."""
    return dec(conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0) FROM agent_costs WHERE date_trunc('month', to_timestamp(ts / 1000) AT TIME ZONE 'UTC')"
        " = date_trunc('month', to_timestamp(? / 1000.0) AT TIME ZONE 'UTC')", (ts,)).fetchone()[0])


def prompt_version(system: str) -> str:
    """Version der Anweisung: Pruefsumme des System-Prompts. Aendert sich der Text, aendert sich die Version."""
    return hashlib.sha256(system.encode()).hexdigest()[:12]


INPUT_LIMIT = 4000


def daily_costs(conn: Connection, days: int = 30) -> list[tuple[str, Decimal, int]]:
    """(Tag, Kosten in USD, Aufrufe), neuester Tag zuerst."""
    rows = conn.execute(
        "SELECT to_char(to_timestamp(ts / 1000) AT TIME ZONE 'UTC', 'YYYY-MM-DD') AS d, SUM(cost_usd), COUNT(*) FROM agent_costs GROUP BY d ORDER BY d DESC LIMIT ?",
        (days,)).fetchall()
    return [(r[0], dec(r[1]), int(r[2])) for r in rows]


class MeteredLLM:
    """Huelle um ein Modell: protokolliert jeden Aufruf (Eingabe, Prompt-Version, Modell, Antwort, Antwortzeit,
    Kosten, Fehler) und haelt Tages- und Monatsbudget ein. Das Monatsbudget gilt fuer alle KI-Kosten zusammen."""

    def __init__(self, conn: Connection, inner: LLM, agent: str, *, max_cost_per_day: Decimal | str | None = None,
                 max_cost_per_month: Decimal | str | None = None, clock: Callable[[], float] = time.time,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self.conn, self.inner, self.agent = conn, inner, agent
        self.max_cost_per_day = None if max_cost_per_day is None else dec(max_cost_per_day)
        self.max_cost_per_month = None if max_cost_per_month is None else dec(max_cost_per_month)
        self._clock, self._monotonic = clock, monotonic

    def _log(self, ts: int, system: str, user: str, r: LLMResult, latency_ms: int, error: str | None) -> None:
        self.conn.execute(
            "INSERT INTO agent_costs (ts, agent, model, input_tokens, output_tokens, cost_usd, prompt_version, input_text,"
            " response_json, latency_ms, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, self.agent, r.model, r.input_tokens, r.output_tokens, r.cost_usd, prompt_version(system),
             user[:INPUT_LIMIT], None if error else json.dumps(r.data, ensure_ascii=False, sort_keys=True), latency_ms,
             error))
        self.conn.commit()

    def ask(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        ts = int(self._clock() * 1000) if self._clock else now_ms()
        if isinstance(self.inner, NoKeyLLM):        # kein Aufruf, also nichts zu protokollieren
            return self.inner.ask(system, user, schema)
        if self.max_cost_per_day is not None and spent_today(self.conn, ts) >= self.max_cost_per_day:
            raise AgentUnavailable(f"Tagesbudget von {self.max_cost_per_day:.2f} USD erreicht")
        if self.max_cost_per_month is not None and spent_month(self.conn, ts) >= self.max_cost_per_month:
            raise AgentUnavailable(f"Monatsbudget von {self.max_cost_per_month:.2f} USD erreicht")
        started = self._monotonic()
        latency = lambda: int((self._monotonic() - started) * 1000)
        try:
            result = self.inner.ask(system, user, schema)
        except _Costly as exc:
            self._log(ts, system, user, exc.result, latency(), str(exc))
            raise
        except AgentUnavailable as exc:             # z. B. Netz oder Zeitgrenze: ohne Kosten, aber protokolliert
            self._log(ts, system, user, LLMResult({}, getattr(self.inner, "model", "")), latency(), str(exc))
            raise
        self._log(ts, system, user, result, latency(), None)
        return result
