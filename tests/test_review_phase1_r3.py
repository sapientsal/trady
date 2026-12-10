"""Belege zur dritten Pruefung von Phase 1 (REVIEW-PHASE1-RUNDE3.md).

Teil A: eigene Nachrechnung zur Tauschgebuehr im Walk-Forward (N1). Diese Tests muessen gruen sein.
Teil B: Versuche am unberuehrten Datensatz (N2). Jeder Test beschreibt das ERWARTETE Verhalten und schlaegt fehl,
solange der Fund besteht.
"""

from decimal import Decimal as D

import pytest

from trady.core.costs import CostModel, FxSeries
from trady.core.models import Candle
from trady.core.strategies.base import get_strategy
from trady.intelligence.dataset import Dataset, load_dataset
from trady.intelligence.holdout import HoldoutError, HoldoutGuard
from trady.intelligence.sources import SyntheticSource
from trady.intelligence.store import CandleStore
from trady.research import runs
from trady.research.engine import run_backtest
from trady.research.metrics import compute_metrics
from trady.research.runner import evaluate_strategy, final_exam
from trady.research.runs import RunContext, rerun
from trady.research.walkforward import walk_forward

DAY = 86_400_000
T0 = 1_600_000_000_000 // DAY * DAY
COSTS = CostModel("0.0015", "0.0025", "0.0005", "0.0003")
CTX = RunContext("bitvavo", {"swing": "EUR", "daytrading": "USDC"}, {"max_open_risk": "0.015"})
FEE = D("0.001")
KEEP = 1 - FEE


def fill_store(conn, markets, days=1200, exchange="bitvavo", seed=5):
    ingest = CandleStore(conn, full_access="ingest")
    src = SyntheticSource(start=T0, end=T0 + days * DAY, seed=seed, max_limit=5000)
    for m in markets:
        ingest.upsert(exchange, m, "1d", src.fetch_candles(m, "1d", T0, 5000))
    return src


def usdc_data(days=700):
    src = SyntheticSource(start=T0, end=T0 + days * DAY, seed=5, max_limit=5000)
    return Dataset("bitvavo", "1d", {"BTC/USDC": src.fetch_candles("BTC/USDC", "1d", T0, 5000)}, "dev")


def moving_rate(days=700):
    """Euro-Kurs, der sich bewegt: 0,90 bis 0,97 in einer Saegezahnlinie."""
    return [Candle(T0 + i * DAY, *[str(D("0.90") + D(i % 71) / 1000)] * 4, 1) for i in range(-1, days)]


# --- Teil A: N1, Tauschgebuehr genau einmal je Richtung ---------------------------

def test_a1_walkforward_by_hand_buy_and_hold_with_costs_and_moving_rate():
    """Kaufen und Halten BTC/USDC, 20 Abschnitte je 30 Tage, Kosten wie im Bestand, Euro-Kurs bewegt sich,
    Tauschgebuehr 0,1 %. Handrechnung: einmal hin tauschen, je Abschnitt Kauf zur Eroeffnung der zweiten Kerze und
    Verkauf zum letzten Schlusskurs (Taker, Spread, Slippage), am Ende einmal zurueck tauschen."""
    data, rate = usdc_data(), moving_rate()
    fx = FxSeries(rate, "1d", fee=FEE)
    wf = walk_forward(None, get_strategy("buy_and_hold"), ["BTC/USDC"], data, COSTS, train_bars=100, test_bars=30, fx=fx)
    candles = data.candles["BTC/USDC"]
    adj = COSTS.half_spread + COSTS.slippage
    cash = D(1000) / fx.rate_at(wf.folds[0].test_start) * KEEP          # Hintausch, einmal
    first_cash = cash
    for fold in wf.folds:
        part = [c for c in candles if fold.test_start <= c.ts < fold.test_end]
        buy = part[1].open * (1 + adj)                                  # Signal nach Kerze 1, Kauf zur Eroeffnung von Kerze 2
        qty = cash / (buy * (1 + COSTS.taker_fee))
        sell = part[-1].close * (1 - adj)
        cash = qty * sell * (1 - COSTS.taker_fee)
    by_hand = cash * fx.rate_at(wf.folds[-1].test_end) * KEEP           # Ruecktausch, einmal
    assert len(wf.folds) == 20
    assert abs(wf.result.final_equity - by_hand) < D("1e-15"), (wf.result.final_equity, by_hand)
    assert wf.result.initial_quote == first_cash
    assert abs(wf.result.return_quote - (cash / first_cash - 1)) < D("1e-20")
    assert abs(wf.metrics.total_return - float(by_hand / 1000 - 1)) < 1e-12


@pytest.mark.parametrize("strategy,grid", [("buy_and_hold", None),
                                           ("sma_trend", [{"fast": 5, "slow": 20}, {"fast": 10, "slow": 40}])])
def test_a2_fee_factor_is_exactly_once_per_direction_in_all_variants_and_in_the_benchmark(strategy, grid):
    """Gleiche Laeufe mit Gebuehr 0 und 0,1 %: jeder Punkt der Wertkurve (Haupt, nur Market, doppelte Kosten) und die
    Messlatte unterscheiden sich genau um 0,999^2; Kennzahlen, die nur vom Verhaeltnis abhaengen, bleiben gleich."""
    data, rate = usdc_data(), moving_rate()
    out = {}
    for fee in ("0", "0.001"):
        captured = {}
        import trady.research.walkforward as W
        original = W.compute_metrics

        def spy(res, phases=None, _c=captured):
            _c.setdefault("runs", []).append(res)
            return original(res, phases)

        W.compute_metrics, keep = spy, original
        try:
            # Zielgewicht statt Groesse nach Risiko (ohne Stop): geprueft wird nur die Tauschgebuehr. Die Abrundung auf
            # die Stellen der Boerse ist absichtlich nicht proportional und gehoert nicht in diesen Vergleich.
            wf = walk_forward(None, get_strategy(strategy), ["BTC/USDC"], data, COSTS, grid=grid, train_bars=100,
                              test_bars=30, fx=FxSeries(rate, "1d", fee=fee), protective_stop=None)
        finally:
            W.compute_metrics = keep
        # die letzten sechs Aufrufe: Haupt, nur Market, doppelte Kosten, doppelter Spread, Messlatte BTC, Mischung
        out[fee] = (wf, captured["runs"][-6:])
    (wf0, runs0), (wf1, runs1) = out["0"], out["0.001"]
    assert [f.params for f in wf0.folds] == [f.params for f in wf1.folds]
    for name, a, b in zip(("main", "worst", "stress", "spread", "bench", "mix"), runs0, runs1):
        assert len(a.equity) == len(b.equity)
        worst = max(abs(y[1] / x[1] - KEEP ** 2) for x, y in zip(a.equity, b.equity))
        assert worst < D("1e-20"), (name, worst)
        assert a.equity_quote[-1][1] * KEEP == pytest.approx(b.equity_quote[-1][1]), name
    for m0, m1 in ((wf0.metrics, wf1.metrics), (wf0.worst_case, wf1.worst_case), (wf0.stressed, wf1.stressed),
                   (wf0.spread_stress, wf1.spread_stress),
                   *zip(wf0.benchmarks.values(), wf1.benchmarks.values())):
        assert (1 + m1.total_return) / (1 + m0.total_return) == pytest.approx(float(KEEP ** 2), abs=1e-12)
        assert (m0.n_trades, m0.exposure) == (m1.n_trades, m1.exposure)
    # je Abschnitt: keine Tauschgebuehr, Rendite des Abschnitts unveraendert
    for f0, f1 in zip(wf0.folds, wf1.folds):
        assert f0.test.total_return == pytest.approx(f1.test.total_return, abs=1e-12)


def test_a3_single_backtest_still_charges_once_per_direction():
    data, rate = usdc_data(), moving_rate()
    cls = get_strategy("sma_trend")
    end = {fee: run_backtest(cls(["BTC/USDC"], fast=10, slow=40), data, COSTS, fx=FxSeries(rate, "1d", fee=fee),
                             eval_start=T0 + 40 * DAY).final_equity for fee in ("0", "0.001")}
    assert abs(end["0.001"] / end["0"] - KEEP ** 2) < D("1e-20")


def test_a4_rerun_of_a_walkforward_with_fee_gives_the_same_checksum(conn, monkeypatch):
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, False))
    data, rate = usdc_data(), moving_rate()
    fx = FxSeries(rate, "1d", exchange="bitvavo", market="USDC/EUR", fee=FEE)
    wf = walk_forward(conn, get_strategy("sma_trend"), ["BTC/USDC"], data, COSTS,
                      grid=[{"fast": 5, "slow": 20}, {"fast": 10, "slow": 40}], train_bars=100, test_bars=30, fx=fx, ctx=CTX)
    report = rerun(conn, wf.run_id, ctx=CTX)
    assert report.matches, report.render()
    assert report.new_metrics["total_return"] == pytest.approx(wf.metrics.total_return, abs=1e-15)


# --- Teil B: N2, unberuehrter Datensatz ------------------------------------------

def _setup(conn, markets=("BTC/EUR",)):
    fill_store(conn, list(markets))
    guard, research = HoldoutGuard(conn), CandleStore(conn)
    load_dataset(research, "bitvavo", [markets[0]], "1d", guard)
    return guard, research


def _log(conn):
    return [tuple(r) for r in conn.execute("SELECT purpose, allowed, detail FROM holdout_access_log ORDER BY id")]


# B-gruen: diese Wege sind zu (Kontrolle der Korrektur)

def test_b0_closed_paths(conn, monkeypatch):
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, False))
    guard, research = _setup(conn, ("BTC/EUR", "ETH/EUR"))
    h_start, _ = guard.boundary()
    # zwei offene Freigaben derselben Strategie, auch als Variante name+filter und umgekehrt
    # (angepasst nach der Korrektur von R3-1: Laden ohne Verbrauchen gibt es nicht mehr, die offene Freigabe
    # entsteht hier direkt am Guard)
    guard.grant("exam", "offen", strategy="s1+filter", exchange="bitvavo", markets=["BTC/EUR"])
    for name in ("s1", "s1+filter", "s1+anders"):
        with pytest.raises(HoldoutError, match="bereits eine Freigabe offen"):
            load_dataset(research, "bitvavo", ["ETH/EUR"], "1d", guard, segment="holdout", strategy=name, variant_key="b")
    # Abschlusspruefung, dann Wiederholungen
    ev = final_exam(conn, research, guard, "bitvavo", get_strategy("sma_trend"), ["BTC/EUR"], {"fast": 10, "slow": 40},
                    "1d", COSTS, ctx=CTX)
    first = rerun(conn, ev.run_id, guard=guard, ctx=CTX)
    assert first.matches
    with pytest.raises(HoldoutError):                       # Wiederholungslauf als Vorlage
        rerun(conn, first.new_run_id, guard=guard, ctx=CTX)
    grant = guard.grant("rerun", "x", run_id=ev.run_id)
    with pytest.raises(HoldoutError):                       # anderer Markt
        research.load("bitvavo", "ETH/EUR", "1d", h_start, None, grant=grant)
    with pytest.raises(HoldoutError):                       # andere Boerse
        research.load("kraken", "BTC/EUR", "1d", h_start, None, grant=grant)
    with pytest.raises(HoldoutError):                       # Freigabe aus einem Wiederholungslauf
        guard.grant("rerun", "x", run_id=first.new_run_id)
    with pytest.raises(HoldoutError):                       # Entwicklungslauf als Anlass
        dev = evaluate_strategy(conn, lambda: get_strategy("sma_trend")(["BTC/EUR"], fast=10, slow=40),
                                load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard), COSTS, ctx=CTX)
        guard.grant("rerun", "x", run_id=dev.run_id)
    # abgelegter Datensatz aus dem gesperrten Bereich mit unpassender Freigabe
    from trady.intelligence.frozen import freeze, thaw
    full = CandleStore(conn, full_access="ingest").load("bitvavo", "ETH/EUR", "1d")
    eth = freeze(conn, "bitvavo", "ETH/EUR", "1d", full, level="venue")
    for bad in (None, grant, object()):
        with pytest.raises(HoldoutError):
            thaw(conn, eth.id, grant=bad)
    # geaenderter Code: abgelehnt; geaendertes Ergebnis: zurueckgehalten
    import trady.research.runs as R
    monkeypatch.setattr(R, "strategy_version", lambda s: "anders")
    with pytest.raises(HoldoutError, match="Strategie-Code"):
        rerun(conn, ev.run_id, guard=guard, ctx=CTX)
    monkeypatch.undo()
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, False))
    monkeypatch.setattr(R, "run_backtest", lambda *a, **k: run_backtest(a[0], a[1], COSTS.stressed(2.0), **k))
    with pytest.raises(HoldoutError, match="anderes Ergebnis"):
        rerun(conn, ev.run_id, guard=guard, ctx=CTX)
    assert guard.exams_so_far() == 1


# B-rot: diese Wege sind offen

def test_b1_exam_grant_for_invented_names_opens_the_locked_candles_without_consuming(conn):
    """Eingabe: ``guard.grant("exam", ..., strategy=<erfundener Name>, exchange="bitvavo", markets=["BTC/EUR"])`` fuer
    drei erfundene Namen, mit jeder Freigabe die gesperrten Kerzen lesen (der Belegtest der Runde 2 liess Boerse und
    Maerkte weg und ist nur deshalb gruen).
    Erwartet: HoldoutError, oder die Pruefung zaehlt. Tatsaechlich: je 183 gesperrte Kerzen, Zaehler 0."""
    guard, research = _setup(conn)
    h_start, _ = guard.boundary()
    got = []
    with pytest.raises(HoldoutError):
        for name in ("gibt_es_nicht", "auch_nicht", "noch_einer"):
            grant = guard.grant("exam", "irgendwas", strategy=name, exchange="bitvavo", markets=["BTC/EUR"])
            got.append(len(research.load("bitvavo", "BTC/EUR", "1d", h_start, None, grant=grant)))
        assert guard.exams_so_far() >= len(got), f"gesperrte Kerzen gelesen: {got}, Pruefungen bisher: {guard.exams_so_far()}"


def test_b2_release_lets_the_same_strategy_see_the_holdout_again_and_again(conn):
    """Eingabe: ``load_dataset(segment="holdout", claim=False)``, auswerten, ``guard.release(grant, "...")``; das fuenfmal
    mit fuenf Parametersaetzen von sma_trend.
    Erwartet: spaetestens der zweite Durchgang wird abgelehnt (eine zurueckgegebene Freigabe, mit der Kerzen gelesen
    wurden, ist ein verbrauchter Versuch), oder ``release`` nimmt nur Freigaben zurueck, mit denen nichts gelesen wurde.
    Tatsaechlich: fuenf Ergebnisse auf dem unberuehrten Datensatz, Zaehler 0, Strategie nicht verbraucht."""
    guard, research = _setup(conn)
    cls, seen = get_strategy("sma_trend"), []
    with pytest.raises(HoldoutError):
        for fast, slow in ((10, 40), (5, 20), (8, 30), (12, 50), (15, 60)):
            data = load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="sma_trend",
                                variant_key=f"{fast}/{slow}", warmup_bars=slow, claim=False)
            ev = evaluate_strategy(None, lambda: cls(["BTC/EUR"], fast=fast, slow=slow), data, COSTS, lookahead_cuts=0)
            seen.append(round(ev.metrics.total_return, 4))
            guard.release(data.grant, "doch nicht")
        assert guard.used_by("sma_trend") or guard.exams_so_far() > 0, \
            f"{len(seen)} Ergebnisse auf dem unberuehrten Datensatz {seen}, Pruefungen bisher: {guard.exams_so_far()}"


def test_b3_a_released_grant_no_longer_opens_anything_and_cannot_be_released_twice(conn):
    """Eingabe: Freigabe holen, zurueckgeben, danach (a) mit derselben Freigabe weiter lesen, (b) sie noch zweimal
    zurueckgeben und dann drei Freigaben derselben Strategie gleichzeitig offen halten.
    Erwartet: (a) HoldoutError, (b) hoechstens eine offene Freigabe. Tatsaechlich: (a) 183 Kerzen, (b) drei offen."""
    guard, research = _setup(conn)
    h_start, _ = guard.boundary()
    grant = guard.grant("exam", "erste", strategy="s1", exchange="bitvavo", markets=["BTC/EUR"])
    guard.release(grant, "zurueck")
    problems = []
    try:
        n = len(research.load("bitvavo", "BTC/EUR", "1d", h_start, None, grant=grant))
        problems.append(f"zurueckgegebene Freigabe liest weiter {n} gesperrte Kerzen")
    except HoldoutError:
        pass
    open_grants = 0
    try:
        guard.release(grant, "nochmal")
        guard.release(grant, "und nochmal")
        for _ in range(5):
            guard.grant("exam", "weitere", strategy="s1", exchange="bitvavo", markets=["BTC/EUR"])
            open_grants += 1
    except (HoldoutError, ValueError):
        pass
    if open_grants > 1:
        problems.append(f"{open_grants} Freigaben derselben Strategie gleichzeitig offen")
    assert not problems, "; ".join(problems)


def test_b4_rerun_grant_is_only_usable_for_the_rerun_itself(conn, monkeypatch):
    """Eingabe: Abschlusspruefung sma_trend(10/40) auf BTC/EUR (verbraucht). Danach viermal
    ``guard.grant("rerun", ..., run_id=<Pruefungslauf>)``, mit der Freigabe die gesperrten BTC-Kerzen direkt laden und
    darauf andere Parametersaetze derselben, bereits verbrauchten Strategie auswerten.
    Erwartet: HoldoutError (die Freigabe dient nur dem Vergleich in ``rerun``; neue Kennzahlen gibt es damit nicht).
    Tatsaechlich: vier neue Ergebnisse auf dem unberuehrten Datensatz, Zaehler bleibt 1."""
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, False))
    guard, research = _setup(conn)
    cls = get_strategy("sma_trend")
    ev = final_exam(conn, research, guard, "bitvavo", cls, ["BTC/EUR"], {"fast": 10, "slow": 40}, "1d", COSTS, ctx=CTX)
    h_start, h_end = guard.boundary()
    seen = []
    with pytest.raises(HoldoutError):
        for fast, slow in ((5, 20), (8, 30), (12, 50), (15, 60)):
            grant = guard.grant("rerun", "x", run_id=ev.run_id)
            candles = research.load("bitvavo", "BTC/EUR", "1d", h_start - slow * DAY, h_end, grant=grant)
            data = Dataset("bitvavo", "1d", {"BTC/EUR": candles}, "dev")
            again = evaluate_strategy(None, lambda: cls(["BTC/EUR"], fast=fast, slow=slow), data, COSTS, lookahead_cuts=0)
            seen.append(round(again.metrics.total_return, 4))
        assert guard.exams_so_far() > 1, \
            f"{len(seen)} weitere Ergebnisse von sma_trend auf dem unberuehrten Datensatz {seen}, Pruefungen bisher: {guard.exams_so_far()}"


# --- Teil C: Bestaetigung der Korrektur von R3-1 (Commit 10e3817). Diese Tests muessen gruen sein. ----------

def _fx_candles(days, skip=()):
    return [Candle(T0 + i * DAY, *[str(D("0.90") + D(i % 71) / 1000)] * 4, 1) for i in range(days) if i not in skip]


def test_c1_exam_with_missing_or_gapped_rate_keeps_the_attempt_and_then_works_exactly_once(conn, monkeypatch):
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, False))
    guard, research = _setup(conn, ("BTC/USDC",))
    ingest = CandleStore(conn, full_access="ingest")
    cls, args = get_strategy("sma_trend"), (["BTC/USDC"], {"fast": 10, "slow": 40}, "1d", COSTS)
    exam = lambda: final_exam(conn, research, guard, "bitvavo", cls, *args, fx_market="USDC/EUR", fx_fee=FEE, ctx=CTX)  # noqa: E731
    with pytest.raises(ValueError, match="Kein Euro-Kurs"):                 # Kurs fehlt ganz
        exam()
    ingest.upsert("bitvavo", "USDC/EUR", "1d", _fx_candles(1150))
    with pytest.raises(ValueError, match="veraltet"):                       # Kurs endet 50 Tage zu frueh
        exam()
    ingest.upsert("bitvavo", "USDC/EUR", "1d", _fx_candles(1200, skip=range(1150, 1160)))
    with pytest.raises(ValueError, match="Luecke"):                         # Luecke von 10 Tagen im gesperrten Bereich
        exam()
    assert guard.exams_so_far() == 0 and not guard.used_by("sma_trend")
    log = [r[:2] for r in _log(conn) if r[0].startswith("exam")]
    assert log == [("exam", True), ("exam_released", True)] * 3
    ingest.upsert("bitvavo", "USDC/EUR", "1d", _fx_candles(1200))
    ev = exam()
    assert guard.exams_so_far() == 1 and guard.used_by("sma_trend")
    for params in ({"fast": 10, "slow": 40}, {"fast": 5, "slow": 20}):
        with pytest.raises(HoldoutError):
            final_exam(conn, research, guard, "bitvavo", cls, ["BTC/USDC"], params, "1d", COSTS, fx_market="USDC/EUR",
                       fx_fee=FEE, ctx=CTX)
    assert guard.exams_so_far() == 1

    # Ergebnis der Pruefung gegen eine eigene Rechnung auf denselben Kerzen (mit vollem Zugriff geladen)
    h_start, h_end = guard.boundary()
    btc = ingest.load("bitvavo", "BTC/USDC", "1d", h_start - 40 * DAY, h_end)
    fx = FxSeries(ingest.load("bitvavo", "USDC/EUR", "1d", None, h_end), "1d", fee=FEE)
    stop = cls(["BTC/USDC"], fast=10, slow=40).stop_distance()
    own = run_backtest(cls(["BTC/USDC"], fast=10, slow=40), Dataset("bitvavo", "1d", {"BTC/USDC": btc}, "holdout"),
                       COSTS, fx=fx, eval_start=h_start, protective_stop=stop)
    assert ev.result.final_equity == own.final_equity
    # Tauschgebuehr genau einmal je Richtung: nach Zielgewicht gerechnet, denn die Abrundung der Groesse nach Risiko
    # auf die Stellen der Boerse ist absichtlich nicht proportional
    weight = {fee: run_backtest(cls(["BTC/USDC"], fast=10, slow=40), Dataset("bitvavo", "1d", {"BTC/USDC": btc}, "holdout"),
                                COSTS, fx=f, eval_start=h_start)
              for fee, f in (("fee", fx), ("free", fx.without_fee()))}
    assert abs(weight["fee"].final_equity / weight["free"].final_equity - KEEP ** 2) < D("1e-20")

    # Wiederholung mit Euro-Kurs: identisch, jede protokolliert, Zaehler bleibt
    for _ in range(2):
        assert rerun(conn, ev.run_id, guard=guard, ctx=CTX).matches
    assert guard.exams_so_far() == 1

    # die Freigaben danach: nichts geht mehr direkt
    with pytest.raises(HoldoutError):
        research.load("bitvavo", "BTC/USDC", "1d", h_start, None, grant=ev.result and guard.grant("rerun", "x", run_id=ev.run_id))
    again = guard.grant("rerun", "x", run_id=ev.run_id)
    from trady.intelligence.frozen import freeze, thaw
    other = freeze(conn, "bitvavo", "BTC/USDC", "1d", ingest.load("bitvavo", "BTC/USDC", "1d", h_start - 7 * DAY, h_end),
                   level="venue")                                           # gleicher Markt, aber nicht Datensatz des Laufs
    with pytest.raises(HoldoutError):
        thaw(conn, other.id, grant=again)


def test_c2_grant_of_a_finished_exam_opens_nothing_and_cannot_be_returned(conn):
    guard, research = _setup(conn)
    h_start, _ = guard.boundary()
    data = load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="sma_trend",
                        variant_key="a", warmup_bars=40)
    assert guard.exams_so_far() == 1
    with pytest.raises(HoldoutError):
        research.load("bitvavo", "BTC/EUR", "1d", h_start, None, grant=data.grant)
    with pytest.raises(HoldoutError):
        guard.release(data.grant, "doch nicht")
    with pytest.raises(HoldoutError):
        load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="sma_trend+filter",
                     variant_key="b")
    with pytest.raises(HoldoutError):
        load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="neu", variant_key="c",
                     claim=False)
    assert guard.exams_so_far() == 1 and not guard.used_by("neu")
    # eine offene Freigabe ohne Laden: zurueckgeben geht einmal, danach ist die Pruefung normal moeglich
    grant = guard.grant("exam", "offen", strategy="neu", exchange="bitvavo", markets=["BTC/EUR"])
    with pytest.raises(HoldoutError):
        research.load("bitvavo", "BTC/EUR", "1d", h_start, None, grant=grant)
    guard.release(grant, "zurueck")
    with pytest.raises(ValueError):
        guard.release(grant, "nochmal")
    load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="neu", variant_key="c")
    assert guard.exams_so_far() == 2


def test_c3_rotation_after_five_exams_still_works(conn):
    guard, research = _setup(conn)
    old_start, old_end = guard.boundary()
    for i in range(5):
        load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy=f"s{i}", variant_key="v")
    with pytest.raises(HoldoutError):
        load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="s5", variant_key="v")
    dev = load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard)            # alter Datensatz gehoert jetzt zur Forschung
    assert dev.end == old_end
    src = SyntheticSource(start=T0, end=T0 + 1500 * DAY, seed=5, max_limit=5000)
    CandleStore(conn, full_access="ingest").upsert("bitvavo", "BTC/EUR", "1d", src.fetch_candles("BTC/EUR", "1d", T0, 5000))
    load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard)
    new_start, new_end = guard.boundary()
    assert (new_start, new_end) == (old_end, T0 + 1500 * DAY) and guard.exams_so_far() == 0
    with pytest.raises(HoldoutError):
        research.load("bitvavo", "BTC/EUR", "1d", None, new_end)
    data = load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="s5", variant_key="v")
    assert (data.start, data.end) == (new_start, new_end) and guard.exams_so_far() == 1
    with pytest.raises(HoldoutError):                                             # alte Strategie: kein zweiter Versuch
        load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="s0", variant_key="v")
