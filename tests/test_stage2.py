import json

import pytest

from tests.conftest import T0
from trady import cli, db
from trady.agents.llm import MockLLM
from trady.backtest.costs import CostModel
from trady.config import load_config
from trady.data.dataset import Dataset
from trady.data.sources import SyntheticSource
from trady.data.store import CandleStore
from trady.learning import stage2
from trady.learning.stage2 import ADOPTED, PASSED, REJECTED, TESTING, ResearchAgent, Stage2Jobs
from trady.risk.limits import RiskLimitError
from trady.trading.setup import strategy_factories

DAY = 86_400_000
MARKETS = ["BTC/EUR", "ETH/EUR", "XRP/EUR"]
COSTS = CostModel(0.0015, 0.0025, 0.0005, 0.0003)
END = T0 + 1500 * DAY


@pytest.fixture
def world():
    conn = db.connect()
    source = SyntheticSource(start=T0, end=END, seed=11, max_limit=5000)
    store = CandleStore(conn)
    candles = {m: source.fetch_candles(m, "1d", T0, 5000) for m in MARKETS}
    for market, cs in candles.items():
        store.upsert("synthetic", market, "1d", cs)
    return conn, store, candles


def test_specs_are_limited_to_known_building_blocks():
    spec = stage2.validate_spec({"base": "sma_trend", "params": {"fast": 30.4, "slow": 150}, "filters": ["volfilter"], "timeframe": "1d"})
    assert spec["params"] == {"fast": 30, "slow": 150} and spec["filters"] == ["volfilter"]
    strategy = stage2.build_variant({**spec, "filters": ["volfilter", "phasenfilter"]}, MARKETS)
    assert strategy.name == "sma_trend+volfilter+phasenfilter"
    for bad in ({"base": "martingale"}, {"base": "buy_and_hold"}, {"base": "sma_trend", "params": {"hebel": 10}},
                {"base": "sma_trend", "params": {"fast": 5000}}, {"base": "sma_trend", "params": {"fast": "import os"}},
                {"base": "sma_trend", "filters": ["allesfilter"]}, {"base": "sma_trend", "timeframe": "1s"}):
        with pytest.raises(ValueError):
            stage2.validate_spec(bad)


def test_only_humans_decide_and_only_passed_proposals_are_adopted(world):
    conn, *_ = world
    spec = stage2.validate_spec({"base": "sma_trend", "params": {"fast": 20, "slow": 100}})
    pid = stage2.create_proposal(conn, "parameter", spec, status=TESTING, now=T0)
    with pytest.raises(RiskLimitError):
        stage2.decide(conn, pid, accept=True, actor="learning", now=T0)
    with pytest.raises(ValueError, match="nicht bestanden"):
        stage2.decide(conn, pid, accept=True, actor="admin", now=T0)
    assert stage2.active_params(conn, "sma_trend") == {}
    conn.execute("UPDATE proposals SET status = ? WHERE id = ?", (PASSED, pid))
    assert stage2.decide(conn, pid, accept=True, actor="admin", now=T0 + 1) == ADOPTED
    assert stage2.active_params(conn, "sma_trend") == {"fast": 20, "slow": 100}
    with pytest.raises(ValueError, match="schon entschieden"):
        stage2.decide(conn, pid, accept=False, actor="admin", now=T0 + 2)
    # der Paper-Betrieb baut die Strategie ab dem naechsten Start mit den uebernommenen Parametern
    _, factory = strategy_factories(load_config(), conn)["sma_trend"]
    assert factory().params["fast"] == 20 and strategy_factories(load_config())["sma_trend"][1]().params["fast"] == 50
    assert conn.execute("SELECT actor FROM audit_log WHERE event = 'proposal_decided'").fetchone()[0] == "admin"


def test_reoptimize_only_creates_a_proposal(world):
    conn, store, candles = world
    dataset = Dataset("synthetic", "1d", candles, "dev")
    grid = [{"fast": 10, "slow": 40}, {"fast": 20, "slow": 80}]
    pid = stage2.reoptimize(conn, "sma_trend", MARKETS, dataset, COSTS, grid, train_bars=500, test_bars=120, now=END)
    row = conn.execute("SELECT * FROM proposals WHERE id = ?", (pid,)).fetchone()
    spec, result = json.loads(row["payload_json"]), json.loads(row["result_json"])
    assert row["kind"] == "parameter" and row["status"] in (TESTING, REJECTED)
    assert spec["params"] in grid and "walkforward" in result and (row["status"] == TESTING) == ("grund" not in result)
    assert stage2.active_params(conn, "sma_trend") == {}                      # nichts wird von selbst uebernommen
    assert stage2.reoptimize(conn, "sma_trend", MARKETS, dataset, COSTS, grid, train_bars=500, test_bars=120, now=END) is None
    # ergibt die Auswahl die laufenden Parameter, entsteht kein Vorschlag
    assert stage2.reoptimize(conn, "sma_trend", MARKETS, dataset, COSTS, [{"fast": 50, "slow": 200}],
                             train_bars=500, test_bars=120, now=END) is None


def test_forward_test_compares_on_unseen_candles_and_needs_time(world):
    conn, store, candles = world
    start = T0 + 1200 * DAY
    spec = stage2.validate_spec({"base": "sma_trend", "params": {"fast": 10, "slow": 40}}, bounded=False)
    pid = stage2.create_proposal(conn, "parameter", spec, status=TESTING, now=start)
    assert stage2.forward_test(conn, pid, store, "synthetic", MARKETS, COSTS, start + 10 * DAY) == TESTING      # zu frueh
    assert json.loads(conn.execute("SELECT result_json FROM proposals").fetchone()[0]) == {}

    now = start + 100 * DAY
    new = stage2._forward(stage2.build_variant(spec, MARKETS), store, "synthetic", "1d", start, now, COSTS)
    old = stage2._forward(stage2.build_variant({"base": "sma_trend"}, MARKETS), store, "synthetic", "1d", start, now, COSTS)
    better = new["rendite"] > old["rendite"] + 0.005 and new["drawdown"] <= old["drawdown"] + 0.02
    status = stage2.forward_test(conn, pid, store, "synthetic", MARKETS, COSTS, now)
    assert status == (PASSED if better else REJECTED)
    result = json.loads(conn.execute("SELECT result_json FROM proposals").fetchone()[0])["vorwaertstest"]
    assert result["neu"]["rendite"] == pytest.approx(new["rendite"]) and result["alt"]["rendite"] == pytest.approx(old["rendite"])

    # Gegenprobe: die umgekehrte Richtung kann nicht ebenfalls bestehen
    conn.execute("UPDATE proposals SET status = ?, decided_by = 'admin', decided_ts = ? WHERE id = ?", (ADOPTED, start, pid))
    back = stage2.create_proposal(conn, "parameter", stage2.validate_spec({"base": "sma_trend", "params": {"fast": 50, "slow": 200}}),
                                  status=TESTING, now=start)
    reverse = stage2.forward_test(conn, back, store, "synthetic", MARKETS, COSTS, now)
    assert not (status == PASSED and reverse == PASSED)


def test_research_agent_ideas_run_the_full_check_chain(world):
    conn, store, candles = world

    def answer(system, user):
        context = json.loads(user)
        assert {b["name"] for b in context["bausteine"]} >= {"sma_trend", "breakout"} and "buy_and_hold" not in user
        return {"ideas": [
            {"base": "breakout", "params": [{"name": "entry_lookback", "value": 30}], "filters": ["volfilter"], "timeframe": "1d", "idea": "ruhiger"},
            {"base": "martingale", "params": [], "filters": [], "timeframe": "1d", "idea": "verdoppeln"},
            {"base": "sma_trend", "params": [{"name": "fast", "value": 99999}], "filters": [], "timeframe": "1d", "idea": "zu weit"},
            {"base": "sma_trend", "params": [], "filters": [], "timeframe": "4h", "idea": "keine Daten"}]}
    agent = ResearchAgent(MockLLM(answer))
    dataset = Dataset("synthetic", "1d", candles, "dev")
    before = conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0]
    ids = stage2.run_research(conn, agent, MARKETS, lambda tf: dataset if tf == "1d" else None, COSTS, END, max_ideas=4,
                              train_days=500, test_days=120)
    rows = conn.execute("SELECT * FROM proposals ORDER BY id").fetchall()
    assert len(ids) == len(rows) == 2                                         # die zwei Ideen ausserhalb der Bausteine laufen gar nicht
    assert rows[0]["strategy"] == "breakout" and rows[0]["status"] in (TESTING, REJECTED)
    assert "walkforward" in json.loads(rows[0]["result_json"])
    assert rows[1]["status"] == REJECTED and "keine Daten" in json.loads(rows[1]["result_json"])["grund"]
    assert conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0] > before   # jeder Versuch wird gezaehlt
    # dieselbe Idee wird kein zweites Mal geprueft
    assert stage2.run_research(conn, agent, MARKETS, lambda tf: dataset if tf == "1d" else None, COSTS, END, max_ideas=4) == []


def test_stage2_jobs_follow_the_schedule_and_survive_errors(world):
    conn, store, candles = world
    clock = {"t": (T0 + 1200 * DAY) / 1000}
    dataset = Dataset("synthetic", "1d", candles, "dev")

    def broken(system, user):
        raise RuntimeError("Modell kaputt")
    jobs = Stage2Jobs(conn, store, "synthetic", MARKETS, COSTS, dataset_for=lambda tf: dataset if tf == "1d" else None,
                      timeframes={"sma_trend": "1d", "rsi_reversion": "1h"},
                      grids={"sma_trend": [{"fast": 10, "slow": 40}], "rsi_reversion": [{"entry": 25}]},
                      research=ResearchAgent(MockLLM(broken)), clock=lambda: clock["t"])
    jobs.tick()
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0  # erster Start: der Monat beginnt
    clock["t"] += 31 * 86_400
    jobs.tick()
    assert conn.execute("SELECT COUNT(*) FROM proposals WHERE strategy = 'sma_trend'").fetchone()[0] == 1
    errors = [json.loads(r[0])["what"] for r in conn.execute("SELECT payload_json FROM audit_log WHERE event = 'stage2_error'")]
    assert errors == ["neu-optimierung rsi_reversion", "research"]            # Fehler werden protokolliert, der Rest laeuft
    jobs.tick()
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 1


def test_cli_reoptimize_and_proposals(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TRADY_DB_PATH", str(tmp_path / "trady.sqlite"))
    assert cli.main(["--synthetic", "download", "--timeframes", "1d", "--quotes", "EUR", "--years", "4"]) == 0
    assert cli.main(["--synthetic", "reoptimize", "sma_trend", "-g", "fast=10,20", "-g", "slow=40,80"]) == 0
    out = capsys.readouterr().out
    assert "Vorschlag 1:" in out
    assert cli.main(["--synthetic", "proposals"]) == 0
    assert "sma_trend" in capsys.readouterr().out
    assert cli.main(["--synthetic", "proposals", "accept", "1", "--actor", "bot"]) == 2
    code = cli.main(["--synthetic", "proposals", "accept", "1", "--actor", "admin"])
    assert code == 2 and "nicht bestanden" in capsys.readouterr().out          # erst der Vorwaertstest
    status = db.connect(tmp_path / "synthetic.sqlite").execute("SELECT status FROM proposals").fetchone()[0]
    # ein Vorschlag im Test laesst sich verwerfen; ein schon im Walk-Forward verworfener ist bereits entschieden
    assert cli.main(["--synthetic", "proposals", "reject", "1", "--actor", "admin"]) == (0 if status == TESTING else 2)
