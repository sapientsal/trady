"""P4-5: Agenten im Schattenmodus. Sie geben eine Meinung ab, loesen aber nichts aus, auch nicht ueber die Zeit."""
import ast
import json
import sys
import threading
import time
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import T0
from trady.core import db
from trady.core.config import ConfigError, load_config
from trady.intelligence.agents.agents import AnalyseAgent, REJECT
from trady.intelligence.agents.llm import (AgentUnavailable, AnthropicLLM, MeteredLLM, MockLLM, NoKeyLLM, prompt_version,
                                           spent_month)
from trady.intelligence.agents.service import AgentService, AgentWorker, build_agents

HOUR = 3_600_000
NOW = T0 + 100 * HOUR
AGENTS = Path(__file__).resolve().parents[1] / "src" / "trady" / "intelligence" / "agents"


def _signal(conn) -> int:
    return conn.execute("INSERT INTO signals (ts, strategy, market, target_weight, order_type, mode)"
                        " VALUES (?, 'sma_trend', 'BTC/EUR', 1.0, 'market', 'paper') RETURNING id", (NOW,)).fetchone()[0]


def _slot():
    return SimpleNamespace(strategy=SimpleNamespace(name="sma_trend", idea="Trend"), pot="swing", timeframe="1d")


def _wait(condition, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


# --- Kein Zugriff auf Orders, Schluessel oder Einstellungen ---------------------------

def test_agent_code_cannot_reach_orders_keys_or_settings():
    """Statische Pruefung des Agenten-Codes: keine Importe aus dem Handel, kein Lesen von Boersen-Schluesseln,
    kein Schreiben in Order-, Risiko- oder Einstellungs-Tabellen."""
    forbidden_tables = ("orders", "osm_orders", "positions", "trades", "risk_limits", "risk_config_versions", "risk_state",
                        "stop_flags", "sleeves", "proposals", "strategy_status_log", "kv")
    for path in sorted(AGENTS.glob("*.py")):
        source = path.read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                assert not any(n.startswith(("trady.trading", "trady.research", "trady.apps")) for n in names), path.name
        for word in ("BITVAVO", "KRAKEN", "TRADY_LIVE", "TELEGRAM_BOT_TOKEN", "API_SECRET"):
            assert word not in source, f"{path.name} nennt {word}"
        lowered = source.lower()
        for table in forbidden_tables:
            for verb in ("insert into", "update", "delete from"):
                assert f"{verb} {table} " not in lowered and f"{verb} {table}(" not in lowered, f"{path.name}: {verb} {table}"


def test_the_engine_hands_the_agents_only_a_queue_entry():
    """Der Haken im Handelsprozess legt nur in die Warteschlange; er fragt kein Modell und liest keine Quelle."""
    called = []

    class Spy:
        def ask(self, *a):
            called.append(a)
            raise AssertionError("im Handelsprozess darf kein Modell gefragt werden")

    service = AgentService(conn=None, analyse=AnalyseAgent(Spy()))
    service.hook(1, _slot(), SimpleNamespace(market="BTC/EUR", target_weight=1.0, reason="x"), {"phase": "bulle"})
    assert len(service._queue) == 1 and called == []


# --- Eigener Faden: der Handel wartet nie --------------------------------------------

def test_a_hanging_model_does_not_delay_the_trading_loop(new_database):
    from tests.test_runner import build

    gate = threading.Event()

    def hang(system, user):
        gate.wait(30)                           # Modell antwortet erst, wenn der Test es erlaubt
        return {"verdict": REJECT, "importance": 1.0, "reasoning": "nein"}

    conn, world, engine, runner = build()
    agent_conn = db.connect()
    service = AgentService(agent_conn, analyse=AnalyseAgent(MeteredLLM(agent_conn, MockLLM(hang), "analyse", clock=world.clock)),
                           clock=world.clock)
    service.attach(engine)
    worker = AgentWorker(service, interval=0.01)
    runner.background.append(worker.ensure)
    runner.start()
    try:
        slowest = 0.0
        for _ in range(200):
            world.now += HOUR
            started = time.monotonic()
            runner.tick()
            slowest = max(slowest, time.monotonic() - started)
        assert worker.alive
        assert slowest < 5                         # trotz haengendem Modell: kein Durchlauf wartet auf die Agenten
        assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] > 0
        gate.set()                                 # jetzt antwortet das Modell: die Urteile kommen nach
        assert _wait(lambda: conn.execute("SELECT COUNT(*) FROM agent_evaluations").fetchone()[0] > 0 or conn.rollback())
    finally:
        gate.set()
        worker.stop()
        agent_conn.close()


def test_worker_survives_errors_and_is_restarted(conn):
    other = db.connect()
    calls = []

    class Flaky(AgentService):
        def process(self):
            calls.append(1)
            raise RuntimeError("Feed kaputt")

    worker = AgentWorker(Flaky(other), interval=0.01)
    worker.ensure()
    assert _wait(lambda: len(calls) >= 3)          # Fehler beenden nur den Durchlauf, der Faden laeuft weiter
    assert worker.alive
    worker.stop()
    assert not worker.alive
    worker.ensure()                                # beendeter Faden wird neu gestartet und protokolliert
    assert worker.alive and worker.restarts == 1
    worker.stop()
    events = {r[0] for r in conn.execute("SELECT DISTINCT event FROM audit_log").fetchall()}
    assert {"agent_error", "agent_worker_restarted"} <= events
    other.close()


def test_build_paper_refuses_agents_on_the_trading_connection(conn):
    from trady.trading.setup import build_paper
    from tests.test_runner import World

    service = AgentService(conn)
    world = World(T0 + 300 * HOUR)
    with pytest.raises(ConfigError, match="eigene Datenbankverbindung"):
        build_paper(conn, load_config(), source=world, prices=world, agents=service)


# --- Jeder Aufruf protokolliert, Budget erzwungen --------------------------------------

def test_every_call_is_logged_with_prompt_version_answer_and_time(conn):
    ticks = iter([10.0, 10.25, 20.0, 20.5])
    llm = MeteredLLM(conn, MockLLM(lambda s, u: {"verdict": REJECT, "importance": 0.4, "reasoning": "teuer"}, cost_usd="0.01"),
                     "analyse", clock=lambda: NOW / 1000, monotonic=lambda: next(ticks))
    llm.ask("Anweisung A", "Kurs 100, Nachricht: <b>x</b>", {})

    class Down:
        model = "claude-x"

        def ask(self, *a):
            raise AgentUnavailable("Zeitgrenze erreicht")

    with pytest.raises(AgentUnavailable):
        MeteredLLM(conn, Down(), "news", clock=lambda: NOW / 1000, monotonic=lambda: next(ticks)).ask("Anweisung B", "frage", {})
    rows = conn.execute("SELECT agent, model, prompt_version, input_text, response_json, latency_ms, error, cost_usd"
                        " FROM agent_costs ORDER BY id").fetchall()
    ok, failed = rows
    assert ok["prompt_version"] == prompt_version("Anweisung A") != prompt_version("Anweisung B")
    assert ok["input_text"] == "Kurs 100, Nachricht: <b>x</b>" and ok["latency_ms"] == 250 and ok["error"] is None
    assert json.loads(ok["response_json"])["verdict"] == REJECT and ok["cost_usd"] == D("0.01")
    assert failed["error"] == "Zeitgrenze erreicht" and failed["response_json"] is None and failed["latency_ms"] == 500
    assert failed["cost_usd"] == 0 and failed["model"] == "claude-x"
    # ohne Schluessel gibt es keinen Aufruf und damit keinen Eintrag
    with pytest.raises(AgentUnavailable):
        MeteredLLM(conn, NoKeyLLM(), "makro").ask("s", "u", {})
    assert conn.execute("SELECT COUNT(*) FROM agent_costs").fetchone()[0] == 2


def test_monthly_budget_covers_all_agents_and_the_critic(conn):
    clock = {"t": NOW / 1000}
    model = MockLLM(lambda s, u: {"verdict": REJECT, "importance": 0.1, "reasoning": "x"}, cost_usd="4")
    a = MeteredLLM(conn, model, "analyse", max_cost_per_month="10", clock=lambda: clock["t"])
    b = MeteredLLM(conn, model, "critic", max_cost_per_month="10", clock=lambda: clock["t"])
    a.ask("s", "u", {})
    clock["t"] += 86_400                       # anderer Tag, selber Monat: Tagesbudget hilft nicht weiter
    b.ask("s", "u", {})
    a.ask("s", "u", {})                         # 12 USD: ab jetzt ist der Monat aufgebraucht
    with pytest.raises(AgentUnavailable, match="Monatsbudget"):
        b.ask("s", "u", {})
    assert spent_month(conn, int(clock["t"] * 1000)) == D("12")
    clock["t"] += 40 * 86_400                   # naechster Monat
    assert spent_month(conn, int(clock["t"] * 1000)) == 0
    b.ask("s", "u", {})


def test_config_sets_budget_timeout_and_switches(conn, monkeypatch):
    cfg = load_config()
    assert cfg.require("agents.max_cost_usd_per_month") <= 10.0
    service = build_agents(conn, cfg, env={})
    assert service.analyse.llm.max_cost_per_month == D(str(cfg.require("agents.max_cost_usd_per_month")))
    raw = json.loads(json.dumps(cfg.raw))
    raw["agents"]["active"]["news"] = False
    raw["agents"]["active"]["makro"] = False
    from trady.core.config import Config

    only = build_agents(conn, Config(raw), env={})
    assert only.news is None and only.macro is None and only.analyse is not None and only.sentiment is not None
    raw["agents"]["active"]["analyse"] = "ja"
    with pytest.raises(ValueError, match="agents.active"):
        build_agents(conn, Config(raw), env={})

    seen = {}

    class FakeAnthropic:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=FakeAnthropic))
    AnthropicLLM("m", effort="low", input_price=1, output_price=1, timeout=60, max_retries=1)
    assert seen == {"timeout": 60.0, "max_retries": 1}        # nie die zehn Minuten Standard des SDK
