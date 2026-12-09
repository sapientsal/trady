"""Belegtests des unabhaengigen Pruefers zu Phase 2 (siehe REVIEW-PHASE2.md).

Je Fund der Stufe hoch oder mittel ein Test, der mit dem Stand der Pruefung FEHLSCHLAEGT.
Jeder Docstring nennt Eingabe, erwartetes und tatsaechliches Ergebnis.
"""

import random

import pytest

from trady.core.costs import CostModel
from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy, _REGISTRY, get_strategy, register
from trady.intelligence.agents.llm import MockLLM
from trady.intelligence.dataset import load_dataset
from trady.intelligence.holdout import MAX_EXAMS, HoldoutGuard
from trady.intelligence.store import CandleStore
from trady.research import critic, gates, registry, runs
from trady.research.gates import GateConfig, refresh_gates, run_exam, run_gates
from trady.research.registry import RegistryError
from trady.research.runner import evaluate_strategy
from trady.research.runs import RunContext

DAY = 86_400_000
T0 = 1_600_000_000_000 // DAY * DAY
COSTS = CostModel("0.0015", "0.0025", "0.0005", "0.0003")
CTX = RunContext("bitvavo", {"swing": "EUR", "daytrading": "USDC"}, {"max_open_risk": "0.015"})
MARKETS = ["BTC/EUR", "ETH/EUR"]
CFG = GateConfig(bootstrap_draws=500, random_strategies=200)
NO_OBJECTION = MockLLM(lambda system, user: {"objections": [], "summary": "nichts gefunden"})


if "test_review_p2_cycle" not in _REGISTRY:
    @register
    class ReviewCycle(Strategy):
        """Teststrategie: kauft am Ende jeder ``period``-Tage-Runde und haelt ``hold`` Tage, mit dem Anteil ``share``."""

        name = "test_review_p2_cycle"
        area = "swing"
        idea = "Pruefer-Test: kauft am Ende jeder Runde und haelt einige Tage."
        why = "Nur fuer Tests: die Testdaten steigen an den ersten drei Tagen jeder Sieben-Tage-Runde."
        counterparty = "Niemand. Die Regelmaessigkeit ist in die Testdaten eingebaut."
        stop_loss = 0.25
        default_params = {"hold": 3, "share": 1.0}

        @property
        def warmup(self) -> int:
            return 1

        def on_bar(self, ts, bars):
            period = self.params.get("period", 7)
            day = (ts // DAY) % period
            want = day == period - 1 or day < self.params["hold"] - 1
            share = self.params.get("share", 1.0) / len(self.markets)
            return [Signal(m, share if want else 0.0, "Runde") for m in self.markets if m in bars]

    @register
    class ReviewCyclePeriod(ReviewCycle):
        """Wie oben, aber die Laenge der Runde ist ein Parameter. Nur mit 7 Tagen passt sie zu den Testdaten."""

        name = "test_review_p2_cycle_period"
        default_params = {"hold": 3, "period": 7}

    @register
    class ReviewAlwaysLong(Strategy):
        """Teststrategie ohne jede Regel: immer voll investiert (ein einziger Trade ueber die ganze Historie)."""

        name = "test_review_p2_always_long"
        area = "swing"
        idea = "Pruefer-Test: immer investiert."
        why = "Nur fuer Tests."
        counterparty = "Niemand."
        stop_loss = 0.99
        default_params = {"n": 1}

        @property
        def warmup(self) -> int:
            return 1

        def on_bar(self, ts, bars):
            return [Signal(m, 1.0 / len(self.markets), "immer") for m in self.markets if m in bars]


def cycle_candles(days, seed, pattern=True, drift=None):
    """Tageskerzen: langer Auf- und Abwaertstrend im Wechsel (oder fester ``drift``), darauf (wenn ``pattern``)
    eine Sieben-Tage-Runde mit drei starken Tagen, dazu Rauschen."""
    rng = random.Random(seed)
    out, price = [], 100.0
    for i in range(days):
        ts = T0 + i * DAY
        trend = drift if drift is not None else (0.002 if (i // 150) % 2 == 0 else -0.002)
        cyc = (0.015 if (ts // DAY) % 7 < 3 else -0.011) if pattern else 0.0
        open_ = price
        price = price * (1 + trend + cyc + rng.gauss(0, 0.006))
        hi, lo = max(open_, price) * 1.002, min(open_, price) * 0.998
        out.append(Candle(ts, str(round(open_, 6)), str(round(hi, 6)), str(round(lo, 6)), str(round(price, 6)), 100))
    return out


@pytest.fixture
def clean_git(monkeypatch):
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, False))


def setup_version(conn, *, name="test_review_p2_cycle", params=None, pattern=True, drift=None, days=1500):
    ingest = CandleStore(conn, full_access="ingest")
    for n, m in enumerate(MARKETS):
        ingest.upsert("bitvavo", m, "1d", cycle_candles(days, seed=11 + n, pattern=pattern, drift=drift))
        for day in range(7):                                   # Spread gilt als gemessen
            conn.execute("INSERT INTO spread_samples (exchange, market, ts, bid, ask, depth_json) VALUES (?, ?, ?, 1, 2, '{}')",
                         ("bitvavo", m, day * DAY))
    conn.commit()
    guard, store = HoldoutGuard(conn), CandleStore(conn)
    data = load_dataset(store, "bitvavo", MARKETS, "1d", guard)
    cls = get_strategy(name)
    ev = evaluate_strategy(conn, lambda: cls(MARKETS, **(params or {})), data, COSTS, ctx=CTX)
    return guard, store, data, registry.register_version(conn, ev.run_id)


def gate(conn, version, data, guard, **kw):
    kw.setdefault("cfg", CFG)
    kw.setdefault("ctx", CTX)
    return run_gates(conn, version, data, COSTS, train_bars=300, test_bars=100, guard=guard, control_runs=30, **kw)


def by_number(report):
    return {c.number: c for c in report.criteria}


# --- P2-F01 -------------------------------------------------------------------------

def test_p2_f01_gate_six_uses_average_invested_share_not_share_of_time(conn, clean_git):
    """Eingabe: Strategie, die in 3 bis 4 von 7 Tagen investiert ist, aber immer nur mit 10 % des Kapitals
    (``share=0.1``). Ihre durchschnittliche Exposition liegt damit unter 10 %.
    Erwartet: Punkt 6 vergleicht mit Kaufen und Halten bei GLEICHER durchschnittlicher Exposition (Bauplan F6),
    also mit weniger als 10 % (hier grosszuegig: hoechstens 15 %).
    Tatsaechlich: als Exposition gilt der Anteil der Kerzen mit irgendeiner Position (rund 50 %). Die Messlatte
    traegt damit ein Mehrfaches an Risiko; ihr Drawdown ist der Massstab fuer "aehnliches Risiko"."""
    guard, store, data, v = setup_version(conn, params={"share": 0.1})
    c6 = by_number(gate(conn, v, data, guard, llm=NO_OBJECTION))[6]
    assert c6.values["exposure"] <= 0.15, c6.detail


# --- P2-F02 -------------------------------------------------------------------------

def test_p2_f02_approved_needs_the_stricter_deflated_sharpe_level(conn, clean_git):
    """Eingabe: Version durchlaeuft das Pruefprogramm regulaer bis Challenger. Die Schwelle fuer Approved ist so
    gesetzt, dass diese Version sie nicht erreicht (``approved_level`` im gespeicherten Punkt 4 ist False).
    Dann: ``set_status(approved)`` durch den Nutzer mit Freigabe.
    Erwartet: abgelehnt, weil der Bauplan fuer Approved eine Deflated Sharpe Ratio >= 0,95 verlangt (F4).
    Tatsaechlich: der Wechsel geht durch; ``approved_level`` wird gespeichert, aber nirgends geprueft."""
    cfg = GateConfig(bootstrap_draws=500, random_strategies=200, dsr_approved=1.01)
    guard, store, data, v = setup_version(conn)
    report = gate(conn, v, data, guard, llm=NO_OBJECTION, cfg=cfg)
    c = by_number(report)
    assert [n for n in range(1, 9) if not c[n].passed] == [], report.render()
    assert c[4].values["approved_level"] is False
    run_exam(conn, store, guard, v, COSTS, ctx=CTX, cfg=cfg)
    for report_id in c[10].values["reports"]:
        for index, _ in critic.open_objections(conn, report_id):
            critic.close_objection(conn, report_id, index, actor="admin", reason="Testdaten")
    assert refresh_gates(conn, v, guard, cfg).passed
    registry.set_status(conn, v.id, "challenger", "Pruefprogramm bestanden")
    with pytest.raises(RegistryError):
        registry.set_status(conn, v.id, "approved", "Freigabe", actor="admin", approved_by="Pruefer")


# --- P2-F03 -------------------------------------------------------------------------

def test_p2_f03_open_critic_objection_survives_a_second_gate_run(conn, clean_git):
    """Eingabe: erstes Pruefprogramm, der Critic (Sprachmodell) nennt einen Einwand der Schwere hoch. Niemand
    schliesst ihn. Dann laeuft das Pruefprogramm fuer dieselbe Version noch einmal; diesmal nennt das Modell keinen.
    Erwartet: Punkt 10 bleibt wegen des offenen Einwands aus dem ersten Bericht nicht erfuellt (schliessen kann
    einen Einwand nur der Nutzer).
    Tatsaechlich: gewertet werden nur die Berichte des letzten Laufs. Der offene Einwand ist ohne Zutun des Nutzers
    aus der Bewertung verschwunden; wer das Programm wiederholt, wuerfelt den Critic neu."""
    guard, store, data, v = setup_version(conn)
    objection = {"objections": [{"text": "Gewinn haengt an einer Regelmaessigkeit der Daten.", "severity": "hoch"}], "summary": "x"}
    first = by_number(gate(conn, v, data, guard, llm=MockLLM(lambda s, u: objection)))[10]
    assert not first.passed and "Regelmaessigkeit der Daten" in first.detail
    second = by_number(gate(conn, v, data, guard, llm=NO_OBJECTION))[10]
    llm_report = first.values["reports"][1]
    assert critic.open_objections(conn, llm_report), "der Einwand ist in der Datenbank weiter offen"
    assert "Regelmaessigkeit der Daten" in second.detail, second.detail


# --- P2-F04 -------------------------------------------------------------------------

def test_p2_f04_interrupted_exam_is_not_lost_and_never_turns_into_a_pass(conn, clean_git, monkeypatch):
    """Eingabe: Abschlusspruefung einer Version; nach dem Verbrauch des Versuchs bricht der Lauf ab (Strg+C,
    Prozess beendet: ``KeyboardInterrupt`` mitten in der Auswertung). Danach verbrauchen vier andere Pruefungen den
    Datensatz, und Punkt 9 wird neu bewertet.
    Erwartet: der verbrauchte Versuch steht als nicht bestanden im Register (wie bei jedem anderen Fehler nach dem
    Verbrauch), die Version ist Retired, Punkt 9 ist nie erfuellt.
    Tatsaechlich: kein Eintrag im Register, Status unveraendert, eine Wiederholung ist gesperrt ("bereits
    verbraucht"), und sobald der Datensatz verbraucht ist, gilt Punkt 9 als erfuellt ("kein unberuehrter Datensatz
    verfuegbar", 12 Wochen Paper)."""
    guard, store, data, v = setup_version(conn)
    gate(conn, v, data, guard, llm=NO_OBJECTION)

    def interrupt(*a, **k):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr("trady.research.runner.evaluate_strategy", interrupt)
        with pytest.raises(KeyboardInterrupt):
            run_exam(conn, store, guard, v, COSTS, ctx=CTX, cfg=CFG)
    assert guard.exams_so_far() == 1                                   # der Versuch ist verbraucht
    with pytest.raises(Exception, match="verbraucht"):                 # und laesst sich nicht wiederholen
        run_exam(conn, store, guard, v, COSTS, ctx=CTX, cfg=CFG)
    for n in range(MAX_EXAMS - 1):                                     # vier fremde Pruefungen
        guard.claim(f"andere_{n}", "x")
    assert guard.current().consumed
    c9 = gates._exam_criterion(conn, v, guard, CFG)
    assert not c9.passed, f"Punkt 9 gilt als erfuellt: {c9.detail} / {c9.condition}"
    assert registry.exam_of(conn, v.exam_key) is not None, "verbrauchter Versuch steht nicht im Register"
    assert registry.status(conn, v.id) == "retired"


# --- P2-F05 -------------------------------------------------------------------------

def test_p2_f05_gates_measure_the_registered_parameters_not_a_foreign_grid(conn, clean_git):
    """Eingabe: Version mit ``period=6`` (passt nicht zur Sieben-Tage-Runde der Testdaten; fuer sich allein faellt
    sie in den Punkten 3 bis 7 durch). Das Pruefprogramm bekommt ein Raster, das den Parametersatz der Version gar
    nicht enthaelt: ``grid=[{"hold": 3, "period": 7}]`` (entspricht ``trady validate <Version> -g period=7``).
    Erwartet: abgelehnt, oder die Punkte 3, 5 und 6 bleiben fuer diese Version nicht erfuellt: geprueft und
    freigegeben wird die Version mit IHREM Parametersatz.
    Tatsaechlich: der Walk-Forward rechnet nur mit dem fremden Parametersatz; die Punkte 2, 3, 5, 6 und 8 werden
    der Version als erfuellt gutgeschrieben."""
    guard, store, data, v = setup_version(conn, name="test_review_p2_cycle_period", params={"period": 6})
    own = by_number(gate(conn, v, data, guard, llm=NO_OBJECTION))
    assert not own[3].passed and not own[5].passed and not own[6].passed          # die Version selbst ist wertlos
    try:
        foreign = by_number(gate(conn, v, data, guard, llm=NO_OBJECTION, grid=[{"hold": 3, "period": 7}]))
    except RegistryError:
        return
    assert [n for n in (3, 5, 6) if foreign[n].passed] == [], "\n".join(f"{n}: {foreign[n].detail}" for n in (3, 5, 6))


# --- P2-F06 -------------------------------------------------------------------------

def test_p2_f06_gates_refuse_a_version_whose_code_has_changed_since_registration(conn, clean_git, monkeypatch):
    """Eingabe: Version ist angemeldet (``code_version`` = Pruefsumme des Strategie-Codes bei der Anmeldung). Danach
    aendert sich der Code der Strategie, ohne dass ``revision`` hochgezaehlt wird (hier nachgestellt: die Pruefsumme
    des Codes ergibt einen anderen Wert). Dann laeuft das Pruefprogramm fuer die alte Version.
    Erwartet: abgelehnt. Eine Version ist Code-Stand + Parametersatz + Datenversion (Bauplan D); ``trady rerun``
    prueft genau das und lehnt ab.
    Tatsaechlich: das Pruefprogramm (und ebenso die Abschlusspruefung) vergleicht nur Name, Parameter und Maerkte.
    Die Ergebnisse des geaenderten Codes werden der alten Version gutgeschrieben; nachbessern und unter derselben
    Version neu pruefen faellt nicht auf."""
    guard, store, data, v = setup_version(conn)
    monkeypatch.setattr(runs, "strategy_version", lambda strategy: "f" * 64)       # der Code auf der Platte ist ein anderer
    try:
        report = gate(conn, v, data, guard, llm=NO_OBJECTION)
    except RegistryError:
        return
    ran = conn.execute("SELECT strategy_version FROM backtest_runs WHERE id = ?", (report.research_run_id,)).fetchone()[0]
    assert ran == v.code_version, (f"Pruefprogramm {report.gate_run_id} haengt an Version {v.id} (Code {v.code_version[:12]}), "
                                   f"gerechnet wurde aber Code {ran[:12]}")
