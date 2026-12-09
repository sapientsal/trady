"""Zugang zum Sprachmodell. Jeder Aufruf wird mit Kosten protokolliert.

Der Schluessel kommt nur aus der Umgebung (``ANTHROPIC_API_KEY``). Ohne
Schluessel gibt es kein Urteil; es wird nichts erfunden.
"""

from __future__ import annotations

import json
from trady.core.db import Connection
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from trady.core.db import now_ms


class AgentUnavailable(RuntimeError):
    """Kein Urteil moeglich (kein Schluessel, Budget erreicht, Modell lehnt ab, Netzfehler)."""


@dataclass(frozen=True)
class LLMResult:
    data: dict[str, Any]
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class LLM(Protocol):
    def ask(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        """Liefert eine Antwort, die dem Schema entspricht."""
        ...


class NoKeyLLM:
    def ask(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        raise AgentUnavailable("kein API-Schluessel hinterlegt")


class MockLLM:
    """Nachgebautes Modell fuer Tests. ``answer(system, user)`` liefert die Antwort."""

    def __init__(self, answer: Callable[[str, str], dict[str, Any]], cost_usd: float = 0.001) -> None:
        self._answer, self._cost = answer, cost_usd
        self.calls: list[tuple[str, str]] = []

    def ask(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        self.calls.append((system, user))
        return LLMResult(self._answer(system, user), "mock", 100, 20, self._cost)


class AnthropicLLM:
    """Claude ueber das offizielle SDK (``pip install trady[agents]``)."""

    def __init__(self, model: str = "claude-opus-5-5", *, effort: str = "low", input_price: float = 4.0,
                 output_price: float = 20.0, client: Any = None) -> None:
        if client is None:
            import anthropic  # spaet importiert: nur noetig, wenn die Agenten wirklich laufen

            client = anthropic.Anthropic()      # liest den Schluessel aus der Umgebung
        self._client = client
        self.model, self.effort = model, effort
        self._in, self._out = input_price, output_price    # USD je Million Token

    def ask(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        try:
            response = self._client.beta.messages.create(
                model=self.model,
                max_tokens=4000,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",            # lehnt das Modell ab, uebernimmt ein Ersatzmodell
            )
        except Exception as exc:                # SDK-Fehler aller Art: kein Urteil, der Handel laeuft weiter
            raise AgentUnavailable(f"Modell nicht erreichbar: {type(exc).__name__}: {exc}") from exc
        usage = response.usage
        tokens_in = int(getattr(usage, "input_tokens", 0) or 0) + int(getattr(usage, "cache_read_input_tokens", 0) or 0) \
            + int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        tokens_out = int(getattr(usage, "output_tokens", 0) or 0)
        cost = (tokens_in * self._in + tokens_out * self._out) / 1_000_000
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


def spent_today(conn: Connection, ts: int) -> float:
    day = (ts // 86_400_000) * 86_400_000
    return float(conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM agent_costs WHERE ts >= ? AND ts < ?",
                              (day, day + 86_400_000)).fetchone()[0])


def daily_costs(conn: Connection, days: int = 30) -> list[tuple[str, float, int]]:
    """(Tag, Kosten in USD, Aufrufe), neuester Tag zuerst."""
    rows = conn.execute(
        "SELECT to_char(to_timestamp(ts / 1000) AT TIME ZONE 'UTC', 'YYYY-MM-DD') AS d, SUM(cost_usd), COUNT(*) FROM agent_costs GROUP BY d ORDER BY d DESC LIMIT ?",
        (days,)).fetchall()
    return [(r[0], float(r[1]), int(r[2])) for r in rows]


class MeteredLLM:
    """Huelle um ein Modell: schreibt jeden Aufruf mit Kosten mit und haelt das Tagesbudget ein."""

    def __init__(self, conn: Connection, inner: LLM, agent: str, *, max_cost_per_day: float | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.conn, self.inner, self.agent = conn, inner, agent
        self.max_cost_per_day = max_cost_per_day
        self._clock = clock

    def _log(self, ts: int, r: LLMResult) -> None:
        self.conn.execute(
            "INSERT INTO agent_costs (ts, agent, model, input_tokens, output_tokens, cost_usd) VALUES (?, ?, ?, ?, ?, ?)",
            (ts, self.agent, r.model, r.input_tokens, r.output_tokens, r.cost_usd))
        self.conn.commit()

    def ask(self, system: str, user: str, schema: dict[str, Any]) -> LLMResult:
        ts = int(self._clock() * 1000) if self._clock else now_ms()
        if self.max_cost_per_day is not None and spent_today(self.conn, ts) >= self.max_cost_per_day:
            raise AgentUnavailable(f"Tagesbudget von {self.max_cost_per_day:.2f} USD erreicht")
        try:
            result = self.inner.ask(system, user, schema)
        except _Costly as exc:
            self._log(ts, exc.result)
            raise
        self._log(ts, result)
        return result
