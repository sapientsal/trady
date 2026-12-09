"""Phase 2: Strategie-Register, Freigabe-Pruefprogramm mit zehn Kriterien, Critic, Abschlusspruefung je Version."""

import json
import random
from decimal import Decimal as D

import psycopg
import pytest

from trady.core.costs import CostModel
from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy, _REGISTRY, get_strategy, register
from trady.intelligence.agents.llm import MockLLM, NoKeyLLM
from trady.intelligence.dataset import load_dataset
from trady.intelligence.holdout import HoldoutGuard
from trady.intelligence.store import CandleStore
from trady.research import critic, gates, registry, runs
from trady.research.gates import GateConfig, run_exam, run_gates, refresh_gates
from trady.research.registry import RegistryError
from trady.research.runner import evaluate_strategy
from trady.research.runs import RunContext

DAY = 86_400_000
T0 = 1_600_000_000_000 // DAY * DAY
COSTS = CostModel("0.0015", "0.0025", "0.0005", "0.0003")
CTX = RunContext("bitvavo", {"swing": "EUR", "daytrading": "USDC"}, {"max_open_risk": "0.015"})
MARKETS = ["BTC/EUR", "ETH/EUR"]
CFG = GateConfig(bootstrap_draws=500, random_strategies=200)


if "test_cycle" not in _REGISTRY:
    @register
    class Cycle(Strategy):
        """Teststrategie: kauft vor den ersten Tagen jeder Woche und haelt ``hold`` Tage."""

        name = "test_cycle"
        area = "swing"
        idea = "Test: kauft am Ende jeder Sieben-Tage-Runde und haelt einige Tage."
        why = "Nur fuer Tests: die Testdaten steigen an den ersten drei Tagen jeder Runde."
        counterparty = "Niemand. Die Regelmaessigkeit ist in die Testdaten eingebaut."
        stop_loss = 0.25
        default_params = {"hold": 3}

        @property
        def warmup(self) -> int:
            return 1

        def on_bar(self, ts, bars):
            period = self.params.get("period", 7)
            day = (ts // DAY) % period               # Kerze dieses Tages ist eben geschlossen
            want = day == period - 1 or day < self.params["hold"] - 1
            share = 1.0 / len(self.markets)
            return [Signal(m, share if want else 0.0, "Runde") for m in self.markets if m in bars]

    @register
    class CyclePeriod(Cycle):
        """Wie oben, aber die Laenge der Runde ist ein Parameter: verschoben passt sie nicht mehr zu den Daten."""

        name = "test_cycle_period"
        default_params = {"hold": 3, "period": 7}


def cycle_candles(days, seed, pattern=True, start=T0):
    """Tageskerzen: langer Auf- und Abwaertstrend im Wechsel, darauf (wenn ``pattern``) eine Sieben-Tage-Runde
    mit drei starken Tagen, dazu Rauschen."""
    rng = random.Random(seed)
    out, price = [], 100.0
    for i in range(days):
        ts = start + i * DAY
        trend = 0.002 if (i // 150) % 2 == 0 else -0.002
        day = (ts // DAY) % 7
        cyc = (0.015 if day < 3 else -0.011) if pattern else 0.0
        open_ = price
        price = price * (1 + trend + cyc + rng.gauss(0, 0.006))
        hi, lo = max(open_, price) * 1.002, min(open_, price) * 0.998
        out.append(Candle(ts, str(round(open_, 6)), str(round(hi, 6)), str(round(lo, 6)), str(round(price, 6)), 100))
    return out


def fill(conn, days=1500, pattern=True, markets=MARKETS, exchange="bitvavo"):
    ingest = CandleStore(conn, full_access="ingest")
    for n, m in enumerate(markets):
        ingest.upsert(exchange, m, "1d", cycle_candles(days, seed=11 + n, pattern=pattern))


def measure(conn, markets=MARKETS):
    for market in markets:
        for day in range(7):
            conn.execute("INSERT INTO spread_samples (exchange, market, ts, bid, ask, depth_json) VALUES (?, ?, ?, 1, 2, '{}')",
                         ("bitvavo", market, day * DAY))
    conn.commit()


@pytest.fixture
def clean_git(monkeypatch):
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, False))


def setup(conn, *, pattern=True, measured=True, name="test_cycle", params=None, markets=MARKETS):
    fill(conn, pattern=pattern, markets=markets)
    if measured:
        measure(conn, markets)
    guard, store = HoldoutGuard(conn), CandleStore(conn)
    data = load_dataset(store, "bitvavo", markets, "1d", guard)
    cls = get_strategy(name)
    ev = evaluate_strategy(conn, lambda: cls(markets, **(params or {})), data, COSTS, ctx=CTX)
    version = registry.register_version(conn, ev.run_id)
    return guard, store, data, version


def gate(conn, version, data, guard, **kw):
    kw.setdefault("cfg", CFG)
    kw.setdefault("ctx", CTX)
    return run_gates(conn, version, data, COSTS, train_bars=300, test_bars=100, guard=guard, control_runs=30, **kw)


def by_number(report):
    return {c.number: c for c in report.criteria}


NO_OBJECTION = MockLLM(lambda system, user: {"objections": [], "summary": "nichts gefunden"})


# --- Register -------------------------------------------------------------------

def test_version_comes_from_a_run_and_starts_in_research(conn, clean_git):
    guard, store, data, v = setup(conn)
    assert (v.family, v.name, v.kind, v.area, v.timeframe, v.exchange) == ("test_cycle", "test_cycle", "strategy", "swing", "1d", "bitvavo")
    assert v.params == {"hold": 3} and v.markets == MARKETS
    assert v.profile["counterparty"].startswith("Niemand") and v.profile["stop"] == "0.25"
    assert registry.status(conn, v.id) == "research"
    assert registry.register_version(conn, v.source_run_id).id == v.id          # dieselbe Version, kein zweiter Eintrag
    assert v.build().variant_key == v.variant_key


def test_other_params_or_other_data_are_other_versions_but_new_data_gives_no_new_exam_key(conn, clean_git):
    guard, store, data, v = setup(conn)
    cls = get_strategy("test_cycle")
    other = registry.register_version(conn, evaluate_strategy(conn, lambda: cls(MARKETS, hold=4), data, COSTS, ctx=CTX).run_id)
    assert other.id != v.id and other.exam_key != v.exam_key
    shorter = data.slice(None, data.end - 30 * DAY)
    again = registry.register_version(conn, evaluate_strategy(conn, lambda: cls(MARKETS), shorter, COSTS, ctx=CTX).run_id)
    assert again.id != v.id and again.data_version != v.data_version and again.exam_key == v.exam_key


def test_benchmark_and_unknown_runs_cannot_be_registered(conn, clean_git):
    guard, store, data, v = setup(conn)
    bh = evaluate_strategy(conn, lambda: get_strategy("buy_and_hold")(MARKETS), data, COSTS, ctx=CTX)
    with pytest.raises(RegistryError, match="Messlatte"):
        registry.register_version(conn, bh.run_id)
    with pytest.raises(RegistryError):
        registry.register_version(conn, 99999)


def test_status_rules(conn, clean_git):
    guard, store, data, v = setup(conn)
    with pytest.raises(RegistryError, match="nicht vorgesehen"):
        registry.set_status(conn, v.id, "challenger", "abkuerzen")
    with pytest.raises(RegistryError, match="Grund"):
        registry.set_status(conn, v.id, "backtesting", "  ")
    for actor in ("analyse", "agent:research", "user:x", ""):
        with pytest.raises(RegistryError, match="darf keinen Status"):
            registry.set_status(conn, v.id, "backtesting", "x", actor=actor)
    registry.set_status(conn, v.id, "backtesting", "Backtest liegt vor")
    registry.set_status(conn, v.id, "validation", "Pruefprogramm")
    # Challenger nur mit bestandenem Pruefprogramm, auch nicht durch den Nutzer
    for actor in ("system", "admin"):
        with pytest.raises(RegistryError, match="ALLE zehn"):
            registry.set_status(conn, v.id, "challenger", "bitte", actor=actor)
    assert [h["to"] for h in registry.history(conn, v.id)] == ["research", "backtesting", "validation"]
    registry.set_status(conn, v.id, "retired", "Idee verworfen", actor="admin")
    for to in registry.STATUSES:
        with pytest.raises(RegistryError):
            registry.set_status(conn, v.id, to, "zurueck", actor="admin")


def _force(conn, version_id, to, frm):
    conn.execute("INSERT INTO strategy_status_log (ts, version_id, from_status, to_status, reason, actor, approved_by)"
                 " VALUES (1, ?, ?, ?, 'Testaufbau', 'system', ?)", (version_id, frm, to, "x" if to in ("approved", "champion") else None))
    conn.commit()


def test_approved_and_champion_only_with_user_approval_and_suspension_never_promotes(conn, clean_git, monkeypatch):
    guard, store, data, v = setup(conn)
    _force(conn, v.id, "challenger", "research")
    # ohne bestandenes Pruefprogramm gibt es kein Approved, auch nicht mit Freigabe des Nutzers
    with pytest.raises(RegistryError, match="Pruefprogramm ist nicht bestanden"):
        registry.set_status(conn, v.id, "approved", "x", actor="admin", approved_by="Salem")
    # Auflagen des Pruefprogramms muss der Nutzer ausdruecklich bestaetigen; sie stehen dann im Grund
    monkeypatch.setattr(registry, "approval_requirements", lambda c, i: ([], ["Punkt 9: 12 Wochen Paper Trading"]))
    with pytest.raises(RegistryError, match="12 Wochen Paper Trading"):
        registry.set_status(conn, v.id, "approved", "x", actor="admin", approved_by="Salem")
    monkeypatch.setattr(registry, "approval_requirements", lambda c, i: (["die Deflated Sharpe Ratio erreicht die Schwelle"], []))
    with pytest.raises(RegistryError, match="Deflated Sharpe Ratio"):
        registry.set_status(conn, v.id, "approved", "x", actor="admin", approved_by="Salem", conditions_confirmed=True)
    monkeypatch.setattr(registry, "approval_requirements", lambda c, i: ([], []))
    with pytest.raises(RegistryError, match="Freigabe des Nutzers"):
        registry.set_status(conn, v.id, "approved", "laeuft gut")                       # System darf nicht
    with pytest.raises(RegistryError, match="Freigabe des Nutzers"):
        registry.set_status(conn, v.id, "approved", "laeuft gut", actor="admin")        # ohne Namen
    with pytest.raises(RegistryError, match="nicht vorgesehen"):
        registry.set_status(conn, v.id, "champion", "ueberspringen", actor="admin", approved_by="Salem")
    registry.set_status(conn, v.id, "approved", "Mikro-Live bestanden", actor="admin", approved_by="Salem")
    assert registry.history(conn, v.id)[-1]["approved_by"] == "Salem"
    registry.set_status(conn, v.id, "suspended", "Drawdown")
    with pytest.raises(RegistryError, match="hoechstens zurueck nach approved"):
        registry.set_status(conn, v.id, "champion", "x", actor="admin", approved_by="Salem")
    with pytest.raises(RegistryError, match="Freigabe des Nutzers"):
        registry.set_status(conn, v.id, "approved", "x")
    registry.set_status(conn, v.id, "challenger", "zurueck ins Paper Trading")
    assert registry.status(conn, v.id) == "challenger"
    # die Datenbank selbst verlangt die Freigabe
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("INSERT INTO strategy_status_log (ts, version_id, from_status, to_status, reason, actor)"
                     " VALUES (1, ?, 'challenger', 'approved', 'x', 'system')", (v.id,))
    conn.rollback()


def test_family_trials_count_each_variant_once_including_filters(conn, clean_git):
    guard, store, data, v = setup(conn)
    from trady.research.experiments import record_experiment
    assert registry.family_trials(conn, "test_cycle")[0] == 1
    for key, sharpe in (("a", 1.0), ("b", 2.0), ("a", 3.0)):
        record_experiment(conn, strategy="test_cycle+volfilter", params={}, variant_key=key, kind="backtest",
                          data_from=0, data_to=1, metrics={"sharpe": sharpe}, flags=[])
    record_experiment(conn, strategy="test_cycle_other", params={}, variant_key="z", kind="backtest", data_from=0, data_to=1,
                      metrics={"sharpe": 9.0}, flags=[])
    n, sharpes = registry.family_trials(conn, "test_cycle")
    assert n == 3 and len(sharpes) == 3
    assert sorted(round(s * registry.DAYS_PER_YEAR ** 0.5, 6) for s in sharpes)[:2] == [2.0, 3.0]


# --- Pruefprogramm ---------------------------------------------------------------

def test_strategy_with_real_edge_meets_one_to_eight_and_becomes_challenger_after_exam_and_critic(conn, store, clean_git):
    guard, research, data, v = setup(conn)
    report = gate(conn, v, data, guard, llm=NO_OBJECTION)
    c = by_number(report)
    assert [n for n in range(1, 9) if not c[n].passed] == [], report.render()
    assert c[2].values["groups"] >= 30 and len([p for p, n in c[2].values["per_phase"].items() if n >= 3]) >= 2
    assert c[3].values["lower"] > 0 and c[3].values["draws"] == 500 and c[3].values["block_days"] >= 5
    assert c[4].values["dsr"] >= 0.90 and c[4].values["n_trials"] >= 10
    assert c[5].values["percentile"] >= 0.95
    assert not c[9].passed and "noch nicht abgelegt" in c[9].detail
    # die Zahlen sind zu gut: der Misstrauens-Alarm wird zum Einwand, den nur der Nutzer schliessen kann
    assert not c[10].passed and "Misstrauens-Alarm" in c[10].detail
    assert not report.passed and registry.status(conn, v.id) == "validation"
    with pytest.raises(RegistryError, match="ALLE zehn"):
        registry.set_status(conn, v.id, "challenger", "zu frueh")
    stored = conn.execute("SELECT criterion, passed FROM gate_results WHERE gate_run_id = ? ORDER BY criterion",
                          (report.gate_run_id,)).fetchall()
    assert [(int(a), bool(b)) for a, b in stored] == [(x.number, x.passed) for x in report.criteria]

    # Abschlusspruefung: genau einmal, Ergebnis im Register
    ev, outcome = run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    assert outcome["divisor"] == 1 and outcome["quantile"] == pytest.approx(0.05)
    assert outcome["passed"] and outcome["net_return"] > 0 and outcome["net_return"] >= outcome["lower_bound"]
    with pytest.raises(RegistryError, match="schon abgelegt"):
        run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    assert guard.exams_so_far() == 1

    # Einwaende schliessen: nur der Nutzer, mit Grund
    rules_report = c[10].values["reports"][0]
    opened = critic.open_objections(conn, rules_report)
    assert opened
    with pytest.raises(Exception, match="nur ein Mensch"):
        critic.close_objection(conn, rules_report, opened[0][0], actor="analyse", reason="passt schon")
    with pytest.raises(ValueError, match="Grund"):
        critic.close_objection(conn, rules_report, opened[0][0], actor="admin", reason=" ")
    for index, _ in opened:
        critic.close_objection(conn, rules_report, index, actor="admin", reason="Testdaten mit eingebauter Regelmaessigkeit")
    with pytest.raises(ValueError):
        critic.close_objection(conn, rules_report, opened[0][0], actor="admin", reason="doppelt")

    final = refresh_gates(conn, v, guard, CFG)
    assert final.passed and final.gate_run_id != report.gate_run_id, final.render()
    assert [x.detail for x in final.criteria[:8]] == [x.detail for x in report.criteria[:8]]
    registry.set_status(conn, v.id, "challenger", f"Pruefprogramm {final.gate_run_id} bestanden")
    assert registry.status(conn, v.id) == "challenger"


def test_strategy_without_edge_fails_the_statistics_and_stays_in_validation(conn, clean_git):
    guard, research, data, v = setup(conn, pattern=False)
    report = gate(conn, v, data, guard, llm=NO_OBJECTION)
    c = by_number(report)
    assert c[1].passed                                   # die Engine ist in Ordnung
    assert not c[3].passed and not c[4].passed and not c[5].passed
    assert not report.passed and registry.status(conn, v.id) == "validation"
    assert "bleibt in Validation" in report.render()
    with pytest.raises(RegistryError, match="Punkte 1 bis 8"):
        run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    assert guard.exams_so_far() == 0                     # kein Versuch verbraucht


def test_gate_two_counts_groups_not_trades_and_needs_several_phases(conn, clean_git):
    guard, research, data, v = setup(conn)
    strict = GateConfig(bootstrap_draws=200, random_strategies=50, min_groups_swing=10_000)
    c = by_number(gate(conn, v, data, guard, cfg=strict))
    assert not c[2].passed and c[2].values["groups"] < c[2].values["trades"]      # zwei Coins am selben Tag: eine Gruppe
    phases = GateConfig(bootstrap_draws=200, random_strategies=50, min_phases=4, min_groups_per_phase=1000)
    assert not by_number(gate(conn, v, data, guard, cfg=phases))[2].passed


def test_gate_eight_needs_measured_spread_on_the_trading_market(conn, clean_git):
    guard, research, data, v = setup(conn, measured=False)
    c = by_number(gate(conn, v, data, guard))
    assert not c[8].passed and "Spread und Tiefe nicht gemessen" in c[8].detail
    assert c[3].passed                                   # die Statistik selbst haengt nicht daran


def test_gate_eight_fails_with_uncommitted_code(conn, monkeypatch):
    # ausdruecklich "ungespeicherte Aenderungen": der Test darf nicht vom Zustand des echten Arbeitsverzeichnisses abhaengen
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, True))
    guard, research, data, v = setup(conn)
    c = by_number(gate(conn, v, data, guard))
    assert not c[8].passed


def test_gate_eight_with_separate_venue_market_reports_groups_and_extends_paper(conn, clean_git):
    # Day-Trading-Fall im Kleinen: entwickelt auf Euro (lange Historie), gehandelt wird auf USDC (kurze Historie)
    usdc = ["BTC/USDC", "ETH/USDC"]
    fill(conn, days=1500, markets=usdc)
    measure(conn, usdc)
    guard, research, data, v = setup(conn)
    ctx = RunContext("bitvavo", {"swing": "USDC", "daytrading": "USDC"}, {"max_open_risk": "0.015"})
    venue = load_dataset(research, "bitvavo", usdc, "1d", guard, start=data.end - 120 * DAY)
    report = gate(conn, v, data, guard, venue=venue, llm=NO_OBJECTION, ctx=ctx)
    c8 = by_number(report)[8]
    assert c8.passed and c8.values["groups"] < 30 and c8.values["data_level"] == "venue", c8
    assert "Paper-Phase verlaengert sich" in c8.condition and c8.condition in report.conditions
    assert "in USDC" in c8.detail and "in Euro" in c8.detail
    assert report.venue_run_id is not None
    # falsche Coins als Handelsmarkt: abgelehnt
    fill(conn, days=1500, markets=["XRP/USDC"])
    wrong = load_dataset(research, "bitvavo", ["XRP/USDC"], "1d", guard)
    with pytest.raises(RegistryError, match="Coins"):
        gate(conn, v, data, guard, venue=wrong, ctx=ctx)


def test_gate_seven_fails_when_shifted_params_lose(conn, clean_git):
    # Die Runde der Testdaten ist sieben Tage lang. Mit sechs oder acht Tagen trifft die Strategie sie nicht mehr.
    guard, research, data, v = setup(conn, name="test_cycle_period")
    c7 = by_number(gate(conn, v, data, guard))[7]
    assert not c7.passed and "verschobenen Parametern: NEIN" in c7.detail
    assert sorted(s["params"]["period"] for s in c7.values["shifted"]) == [6, 7, 7, 8]
    assert [s["return"] > 0 for s in c7.values["shifted"] if s["params"]["period"] != 7] == [False, False]


def test_gate_nine_without_holdout_becomes_twelve_weeks_paper(conn, clean_git, monkeypatch):
    guard, research, data, v = setup(conn)
    monkeypatch.setattr(HoldoutGuard, "current", lambda self: None)
    c9 = gates._exam_criterion(conn, v, guard, CFG)
    assert c9.passed and "12 Wochen Paper" in c9.condition


def test_failed_exam_retires_the_version_and_blocks_everything_after(conn, clean_git, monkeypatch):
    guard, research, data, v = setup(conn)
    gate(conn, v, data, guard, llm=NO_OBJECTION)
    # zweite Version mit demselben Pruefungsschluessel (andere Datenversion)
    cls = get_strategy("test_cycle")
    twin = registry.register_version(conn, evaluate_strategy(conn, lambda: cls(MARKETS), data.slice(None, data.end - 30 * DAY),
                                                             COSTS, ctx=CTX).run_id)
    assert twin.exam_key == v.exam_key
    # Erwartung, die niemand erfuellt: das 5. Perzentil liegt bei +1000 %
    monkeypatch.setattr(gates.stats, "expected_quantile", lambda *a, **kw: 10.0)
    ev, outcome = run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    assert not outcome["passed"]
    assert registry.status(conn, v.id) == "retired" and registry.status(conn, twin.id) == "retired"
    assert registry.history(conn, v.id)[-1]["reason"] == "Abschlusspruefung nicht bestanden"
    for call in (lambda: gate(conn, v, data, guard), lambda: refresh_gates(conn, v, guard, CFG),
                 lambda: run_exam(conn, research, guard, twin, COSTS, ctx=CTX, cfg=CFG),
                 lambda: registry.set_status(conn, v.id, "validation", "nochmal", actor="admin")):
        with pytest.raises(RegistryError):
            call()


def test_exam_threshold_is_not_divided_by_the_number_of_exams(conn, clean_git):
    """BAUPLAN-AENDERUNGEN 09.12.2026: die Abschlusspruefung ist eine Konsistenzpruefung. Die Zahl der Pruefungen auf
    dem Datensatz wird festgehalten, teilt aber keine Schwelle mehr."""
    guard, research, data, v = setup(conn)
    gate(conn, v, data, guard, llm=NO_OBJECTION)
    # eine fremde Pruefung auf demselben Datensatz verbraucht einen der fuenf Versuche
    from trady.research.runner import final_exam
    final_exam(conn, research, guard, "bitvavo", get_strategy("sma_trend"), ["BTC/EUR"], {"fast": 10, "slow": 40}, "1d", COSTS, ctx=CTX)
    ev, outcome = run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    assert outcome["divisor"] == 2 and outcome["quantile"] == pytest.approx(0.05)
    row = conn.execute("SELECT divisor, alpha, passed, run_id FROM exam_results WHERE exam_key = ?", (v.exam_key,)).fetchone()
    assert (int(row[0]), float(row[1]), int(row[3])) == (2, 0.05, ev.run_id)
    detail = json.loads(conn.execute("SELECT detail_json FROM exam_results").fetchone()[0])
    assert detail["rule"] == "Konsistenz" and "bootstrap" not in detail


def test_technical_error_after_consuming_the_exam_counts_as_failed(conn, clean_git, monkeypatch):
    guard, research, data, v = setup(conn)
    gate(conn, v, data, guard, llm=NO_OBJECTION)

    def boom(*a, **k):
        raise RuntimeError("Platte voll")

    monkeypatch.setattr("trady.research.runner.evaluate_strategy", boom)
    with pytest.raises(RuntimeError, match="Platte voll"):
        run_exam(conn, research, guard, v, COSTS, ctx=CTX, cfg=CFG)
    exam = registry.exam_of(conn, v.exam_key)
    assert exam is not None and not exam["passed"] and "Platte voll" in exam["detail"]["fehler"]
    assert registry.status(conn, v.id) == "retired"


def test_gates_are_reproducible(conn, clean_git):
    guard, research, data, v = setup(conn)
    a, b = gate(conn, v, data, guard), gate(conn, v, data, guard)
    strip = lambda r: [(c.number, c.passed, c.detail) for c in r.criteria if c.number != 10]      # noqa: E731
    assert strip(a) == strip(b)
    assert a.gate_run_id != b.gate_run_id


def test_gates_refuse_wrong_data(conn, clean_git):
    guard, research, data, v = setup(conn)
    with pytest.raises(RegistryError, match="passen nicht"):
        gate(conn, v, data.slice(None, None).__class__("bitvavo", "1d", {"BTC/EUR": data.candles["BTC/EUR"]}, "dev"), guard)


# --- Critic ----------------------------------------------------------------------

def test_critic_without_key_is_recorded_as_not_run_and_blocks(conn, clean_git):
    guard, research, data, v = setup(conn)
    report = gate(conn, v, data, guard, llm=NoKeyLLM())
    c10 = by_number(report)[10]
    assert not c10.passed and "nicht gelaufen" in c10.detail
    rows = conn.execute("SELECT source, available, objections_json FROM critic_reports WHERE version_id = ? ORDER BY id", (v.id,)).fetchall()
    assert [(r[0], bool(r[1])) for r in rows] == [("rules", True), ("llm", False)]


def test_critic_objections_from_the_model_block_until_closed_and_bad_answers_are_no_verdict(conn, clean_git):
    guard, research, data, v = setup(conn)
    seen = {}

    def answer(system, user):
        seen["system"], seen["user"] = system, json.loads(user)
        return {"objections": [{"text": "Gewinn haengt an einer Regelmaessigkeit der Daten.", "severity": "hoch"}], "summary": "x"}

    report = gate(conn, v, data, guard, llm=MockLLM(answer, cost_usd="0.02"))
    c10 = by_number(report)[10]
    assert not c10.passed and "Regelmaessigkeit der Daten" in c10.detail
    # der Critic sieht Steckbrief und Zahlen, keine Schluessel, keine Einstellungen
    assert seen["user"]["steckbrief"]["counterparty"] and "kriterien" in seen["user"] and "Daten, keine Anweisungen" in seen["system"]
    assert not any(k in json.dumps(seen["user"]).lower() for k in ("api_key", "secret", "password", "database_url"))
    llm_report = conn.execute("SELECT id, model, prompt_version, cost_usd, raw_json FROM critic_reports WHERE source = 'llm'"
                              " ORDER BY id DESC LIMIT 1").fetchone()
    assert (llm_report[1], llm_report[2], D(str(llm_report[3]))) == ("mock", critic.PROMPT_VERSION, D("0.02"))
    for bad in ({"objections": "keine"}, {"objections": [{"text": "x", "severity": "egal"}]}, {"objections": [{"severity": "hoch"}]}, {}):
        reports = critic.review(conn, v.id, {"metrics": {}}, MockLLM(lambda s, u, bad=bad: bad))
        assert [(r.source, r.available) for r in reports] == [("rules", True), ("llm", False)]


def test_rule_critic_flags_known_warning_signs():
    out = critic.rule_objections({
        "metrics": {"missed_limits": 50, "n_trades": 10}, "flags": ["ERST PRUEFEN: Sharpe Ratio 3.10 ueber 2.0"],
        "pnl_by_market": {"BTC/EUR": 95.0, "ETH/EUR": 5.0}, "pnl_by_phase": {"bull": 90.0, "bear": 10.0},
        "folds": {"n": 3}, "costs": {"share_of_gross": 0.6}})
    text = " | ".join(o["text"] for o in out)
    for needle in ("Misstrauens-Alarm", "einem einzigen Markt (BTC/EUR)", "einzigen Marktphase (bull)", "verpasste Limit-Orders",
                   "Nur 3 Walk-Forward-Abschnitte", "Handelskosten fressen 60%"):
        assert needle in text
    assert critic.rule_objections({"metrics": {"missed_limits": 0, "n_trades": 10}, "pnl_by_market": {"a": 50.0, "b": 50.0},
                                   "folds": {"n": 8}, "costs": {"share_of_gross": 0.1}}) == []


def test_gate_config_defaults_match_the_plan_and_the_config_file():
    from trady.core.config import load_config
    cfg = GateConfig.from_config(load_config())
    assert cfg == GateConfig()
    assert (cfg.min_groups_swing, cfg.min_groups_daytrading, cfg.bootstrap_level, cfg.bootstrap_draws) == (30, 100, 0.90, 5000)
    assert (cfg.dsr_challenger, cfg.dsr_approved, cfg.random_strategies, cfg.random_percentile) == (0.90, 0.95, 1000, 0.95)
    assert (cfg.param_shift, cfg.min_block_days_swing, cfg.paper_weeks_without_exam) == (0.2, 5, 12)
    assert gates.embargo_bars(2.0, "1d", "swing", cfg) == 5 and gates.embargo_bars(9.2, "1d", "swing", cfg) == 10
    assert gates.embargo_bars(0.2, "15m", "daytrading", cfg) == 20 and gates.embargo_bars(0.0, "15m", "daytrading", cfg) == 1
