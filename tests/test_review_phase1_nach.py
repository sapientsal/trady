"""Belege zur Nachpruefung der Korrekturen von Phase 1 (REVIEW-PHASE1-NACHPRUEFUNG.md).

Ein Test je Fund. Jeder Test beschreibt das ERWARTETE Verhalten und schlaegt fehl, solange der Fund besteht.
"""

from decimal import Decimal as D

import pytest

from trady.core.costs import CostModel, FxSeries
from trady.core.models import Candle
from trady.core.strategies.base import get_strategy
from trady.intelligence.dataset import Dataset, load_dataset
from trady.intelligence.holdout import HoldoutError, HoldoutGuard
from trady.intelligence.sources import SourceError, SyntheticSource
from trady.intelligence.store import CandleStore
from trady.research.runner import evaluate_strategy, final_exam
from trady.research.runs import RunContext
from trady.research.walkforward import walk_forward

DAY = 86_400_000
HOUR = 3_600_000
T0 = 1_600_000_000_000 // DAY * DAY
COSTS = CostModel("0.0015", "0.0025", "0.0005", "0.0003")
CTX = RunContext("bitvavo", {"swing": "EUR", "daytrading": "USDC"}, {"max_open_risk": "0.015"})


def fill_store(conn, markets, days=1200, exchange="bitvavo", seed=5):
    ingest = CandleStore(conn, full_access="ingest")
    src = SyntheticSource(start=T0, end=T0 + days * DAY, seed=seed, max_limit=5000)
    for m in markets:
        ingest.upsert(exchange, m, "1d", src.fetch_candles(m, "1d", T0, 5000))
    return src


# --- N1 (hoch, neu durch die Korrektur von P1-F13) ------------------------------

def test_n1_walkforward_charges_the_conversion_fee_once_not_once_per_section():
    """Eingabe: Walk-Forward auf BTC/USDC (Kaufen und Halten, Kostenmodell ohne Kosten, Euro-Kurs fest 1,0),
    einmal mit Tauschgebuehr 0 und einmal mit 0,10 % je Richtung. 20 Testabschnitte.
    Erwartet: das Endkapital unterscheidet sich um einen Hin- und einen Ruecktausch: Faktor 0,999^2 = 0,998001.
    Tatsaechlich: Faktor 0,960770 = 0,999^40. Jeder Testabschnitt startet mit dem Euro-Endkapital des vorigen und
    tauscht erneut hin und zurueck. Die Messlatte Kaufen und Halten zahlt die Gebuehr dagegen nur einmal."""
    src = SyntheticSource(start=T0, end=T0 + 700 * DAY, seed=5, max_limit=5000)
    data = Dataset("bitvavo", "1d", {"BTC/USDC": src.fetch_candles("BTC/USDC", "1d", T0, 5000)}, "dev")
    rate = [Candle(T0 + i * DAY, "1", "1", "1", "1", 1) for i in range(-1, 700)]
    end = {}
    for fee in ("0", "0.001"):
        wf = walk_forward(None, get_strategy("buy_and_hold"), ["BTC/USDC"], data, CostModel.free(), train_bars=100,
                          test_bars=30, fx=FxSeries(rate, "1d", fee=fee))
        end[fee], folds = wf.result.final_equity, len(wf.folds)
    factor = end["0.001"] / end["0"]
    assert abs(factor - D("0.999") ** 2) < D("1e-9"), \
        f"{folds} Abschnitte: Faktor {factor:.6f} statt 0.998001 (0,999^{2 * folds} = {D('0.999') ** (2 * folds):.6f})"


# --- N2 (mittel, P1-F02 nicht behoben, neuer Weg durch die Korrektur von P1-F03) -----

def test_n2_holdout_cannot_be_loaded_without_consuming_the_attempt(conn):
    """Eingabe: Research-Code ruft ``load_dataset(segment="holdout", claim=False)`` (neuer Schalter) und wertet darauf
    zwei Parametersaetze derselben Strategie aus.
    Erwartet: HoldoutError, oder der Versuch ist danach verbraucht.
    Tatsaechlich: beide Auswertungen laufen auf dem unberuehrten Datensatz, Zaehler 0, Strategie nicht verbraucht."""
    fill_store(conn, ["BTC/EUR"])
    guard, research = HoldoutGuard(conn), CandleStore(conn)
    load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard)
    cls, seen = get_strategy("sma_trend"), []
    with pytest.raises(HoldoutError):
        for params in ({"fast": 10, "slow": 40}, {"fast": 5, "slow": 20}):
            data = load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy="sma_trend",
                                variant_key="egal", warmup_bars=40, claim=False)
            ev = evaluate_strategy(None, lambda: cls(["BTC/EUR"], **params), data, COSTS, lookahead_cuts=0)
            seen.append(round(ev.metrics.total_return, 4))
        assert guard.used_by("sma_trend") or guard.exams_so_far() > 0, \
            f"zwei Ergebnisse auf dem unberuehrten Datensatz {seen}, Pruefungen bisher: {guard.exams_so_far()}"


def test_n2_exam_grant_for_an_invented_strategy_name_opens_nothing(conn):
    """Eingabe: ``guard.grant("exam", "irgendwas", strategy="gibt_es_nicht")``, dann lesen ohne ``claim``.
    Erwartet: HoldoutError (die Freigabe ist an den Verbrauch gebunden). Tatsaechlich: 183 gesperrte Kerzen, Zaehler 0."""
    fill_store(conn, ["BTC/EUR"])
    guard, research = HoldoutGuard(conn), CandleStore(conn)
    load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard)
    h_start, _ = guard.boundary()
    with pytest.raises(HoldoutError):
        grant = guard.grant("exam", "irgendwas", strategy="gibt_es_nicht")
        locked = research.load("bitvavo", "BTC/EUR", "1d", h_start, None, grant=grant)
        assert not locked, f"{len(locked)} gesperrte Kerzen gelesen, Pruefungen bisher: {guard.exams_so_far()}"


def test_n2_rerun_grant_is_bound_to_the_data_of_its_run(conn):
    """Eingabe: Abschlusspruefung auf BTC/EUR. Danach ``guard.grant("rerun", ..., run_id=<dieser Lauf>)`` und damit
    ETH/EUR lesen. Erwartet: HoldoutError. Tatsaechlich: 183 gesperrte ETH-Kerzen, beliebig oft."""
    fill_store(conn, ["BTC/EUR", "ETH/EUR"])
    guard, research = HoldoutGuard(conn), CandleStore(conn)
    load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard)
    ev = final_exam(conn, research, guard, "bitvavo", get_strategy("sma_trend"), ["BTC/EUR"], {"fast": 10, "slow": 40},
                    "1d", COSTS, ctx=CTX)
    h_start, _ = guard.boundary()
    with pytest.raises(HoldoutError):
        grant = guard.grant("rerun", "x", run_id=ev.run_id)
        locked = research.load("bitvavo", "ETH/EUR", "1d", h_start, None, grant=grant)
        assert not locked, f"{len(locked)} gesperrte ETH-Kerzen mit der Freigabe fuer einen BTC-Lauf"


# --- N3 (mittel, P1-F05 nur teilweise behoben) -----------------------------------

def _restart(monkeypatch, pause_hours, ticks):
    """Laesst den Bot ``ticks`` Stunden laufen (ETH/EUR ohne Handel in ``pause_hours``) und startet ihn dann neu.
    Liefert die Stunden der Pause, fuer die die Strategie eine ETH-Kerze gesehen hat: vor und nach dem Neustart."""
    import tests.test_runner as R
    from trady.core import db
    from trady.core.notify import Notifier
    from trady.core.strategies.sma_trend import SmaTrend
    from trady.trading.engine import TradingEngine
    from trady.trading.exchange.paper import PaperExecutor
    from trady.trading.risk.manager import RiskManager
    from trady.trading.runner import LiveRunner

    seen: list[tuple[int, str]] = []
    original = SmaTrend.on_bar

    def spy(self, ts, bars):
        seen.extend((ts, m) for m in bars)
        return original(self, ts, bars)

    monkeypatch.setattr(SmaTrend, "on_bar", spy)
    conn, world, engine, runner = R.build()
    runner.start()
    start = world.now
    pause = {start + h * HOUR for h in pause_hours}
    fetch = world.fetch_candles
    world.fetch_candles = lambda m, tf, since, limit: [c for c in fetch(m, tf, since, limit)
                                                       if not (m == "ETH/EUR" and c.ts in pause)]
    for k in range(1, ticks + 1):
        world.now = start + k * HOUR + 61_000
        runner.tick()
    before = sorted((ts - start) // HOUR for ts, m in seen if m == "ETH/EUR" and ts in pause)
    conn.close()

    seen.clear()
    conn = db.connect()
    notifier = Notifier(conn, transport=world.telegram, chat_id=7)
    engine = TradingEngine(conn, PaperExecutor(conn, R.COSTS), RiskManager(conn, clock=world.clock), notify=notifier,
                           clock=world.clock)
    engine.add_strategy(SmaTrend(R.MARKETS, fast=5, slow=20), timeframe="1h", capital=1000.0)
    runner = LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier, clock=world.clock,
                        sleep=lambda s: None)
    runner.start()
    after = sorted((ts - start) // HOUR for ts, m in seen if m == "ETH/EUR" and ts in pause)
    conn.close()
    return before, after


def test_n3_restart_during_a_pause_longer_than_the_limit_gives_strategies_the_same_candles(monkeypatch):
    """Eingabe: ETH/EUR ohne Handel in den Stunden 3 bis 14 (12 Stunden, Grenze 8). Der Bot verarbeitet 13 Stunden
    und startet neu, waehrend die Pause noch laeuft.
    Erwartet: die Strategie sieht beim Aufwaermen dieselben ETH-Kerzen wie vor dem Neustart.
    Tatsaechlich: vor dem Neustart 8 flache Kerzen (Stunden 3 bis 10), danach keine einzige."""
    before, after = _restart(monkeypatch, range(3, 15), 13)
    assert before == after, f"vor dem Neustart ETH-Kerzen fuer die Stunden {before}, danach {after}"


# --- N4 (mittel, P1-F06 nur teilweise behoben) -----------------------------------

def test_n4_download_sends_nothing_more_after_a_429_ban(monkeypatch):
    """Eingabe: ``trady download`` (Zeitrahmen 1h und 1d laut Konfiguration), Bitvavo antwortet auf die erste Anfrage
    mit 429 (IP 15 Minuten gesperrt).
    Erwartet: genau eine Anfrage an die Boerse. Tatsaechlich: zwei. Die Sperre steht nur im Client-Objekt, und der
    Download baut je Zeitrahmen ein neues (ebenso jeder andere Prozess und jeder Neustart)."""
    from trady.apps import cli
    from trady.intelligence.bitvavo_public import BitvavoPublic

    calls = []

    def http(url):
        calls.append(url)
        return 429, {}, b'{"errorCode":105,"error":"Rate limit exceeded"}'

    monkeypatch.setattr(cli, "BitvavoPublic", lambda: BitvavoPublic(http=http, sleep=lambda s: None))
    cli.main(["download"])
    assert len(calls) == 1, f"{len(calls)} Anfragen trotz Sperre: {[u.split('/v2/')[1][:40] for u in calls]}"


# --- N5 (mittel, P1-F09 nur teilweise behoben) -----------------------------------

@pytest.mark.parametrize("mutation", ["limit_gilt_immer_als_gefuellt", "stop_zum_stop_preis_trotz_tieferer_eroeffnung"])
def test_n5_hand_calculation_control_catches_wrong_limit_and_stop_fills(mutation, monkeypatch):
    """Eingabe: (a) jede Limit-Order gilt als gefuellt, auch wenn der Kurs das Limit nie erreicht; (b) ein Stop wird
    zum Stop-Preis ausgefuehrt, obwohl die Kerze darunter eroeffnet. Beide standen schon in P1-F09.
    Erwartet: die neue Kontrolle "Handrechnung je Orderart" schlaegt an. Tatsaechlich: bestanden. Die Kontrollkerzen
    enthalten keine Limit-Order, die NICHT gefuellt werden darf, und keine Eroeffnung unter dem Stop."""
    import trady.core.costs as costs
    import trady.research.engine as engine
    from trady.research.controls import control_hand_calculation

    if mutation.startswith("limit"):
        monkeypatch.setattr(engine, "limit_is_filled", lambda limit, bar, buy, c: True)
    else:
        monkeypatch.setattr(engine, "stop_fill_price",
                            lambda stop, bar, c: None if bar.low > stop else costs.market_fill_price(stop, False, c))
    check = control_hand_calculation(COSTS)
    assert not check.ok, check.detail


# --- N6 (mittel, P1-F11 nur teilweise behoben) -----------------------------------

def test_n6_run_with_assumed_spread_is_not_stored_as_venue_validation(conn):
    """Eingabe: Backtest sma_trend auf BTC/EUR (Bitvavo), fuer den Markt gibt es keine einzige Spread-Messung.
    Erwartet: der gespeicherte Lauf ist nicht "Handelsplatzdaten", oder er zaehlt mit Grund "Spread nicht gemessen" nicht.
    Tatsaechlich: nur eine Zeile in der Bildschirmausgabe. Gespeichert wird Datenebene "venue", kein Grund zum Spread."""
    fill_store(conn, ["BTC/EUR"])
    guard, research = HoldoutGuard(conn), CandleStore(conn)
    data = load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard)
    cls = get_strategy("sma_trend")
    ev = evaluate_strategy(conn, lambda: cls(["BTC/EUR"], fast=10, slow=40), data, COSTS, ctx=CTX)
    level, reason = conn.execute("SELECT data_level, ineligible_reason FROM backtest_runs WHERE id = ?", (ev.run_id,)).fetchone()
    assert level != "venue" or "Spread" in reason, f"gespeichert: Datenebene {level!r}, Gruende {reason!r}"


def test_n6_two_spread_samples_are_not_a_week_of_measurement(conn):
    """Eingabe: zwei Spread-Messungen fuer BTC/EUR im Abstand von 8 Tagen, dazwischen nichts.
    Erwartet: gilt nicht als "eine Woche gemessen". Tatsaechlich: ``measured_days`` liefert 8.0 (nur Abstand erste/letzte)."""
    from trady.intelligence.spread import MIN_MEASURED_DAYS, measured_days

    cols = [r[0] for r in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'spread_samples'"
                                       " AND column_name <> 'id' ORDER BY ordinal_position")]
    for ts in (T0, T0 + 8 * DAY):
        values = {"ts": ts, "exchange": "bitvavo", "market": "BTC/EUR"}
        row = [values.get(c, 1) for c in cols]
        conn.execute(f"INSERT INTO spread_samples ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})", row)
    conn.commit()
    assert measured_days(conn, "bitvavo", "BTC/EUR") < MIN_MEASURED_DAYS


# --- N7 (niedrig, neu durch die Korrektur von P1-F05) ----------------------------

def test_n7_first_start_does_not_replace_a_late_candle_by_a_flat_one():
    """Eingabe: allererster Start 5 Sekunden nach Kerzenschluss, die eben geschlossene Kerze liefert die Boerse erst
    nach 30 Sekunden (im Durchlauf gibt es dafuer 60 Sekunden Frist).
    Erwartet: die echte Kerze wird im naechsten Durchlauf geholt und verarbeitet.
    Tatsaechlich: das Aufwaermen fuellt sie flach auf (``until=end``), merkt sie als verarbeitet, die echte Kerze
    wird nie geholt."""
    import tests.test_runner as R

    conn, world, engine, runner = R.build()
    end = (world.now // HOUR) * HOUR
    fetch, late = world.fetch_candles, [True]
    world.fetch_candles = lambda m, tf, since, limit: [c for c in fetch(m, tf, since, limit)
                                                       if not (late[0] and c.ts == end - HOUR)]
    world.now = end + 5_000
    runner.start()
    late[0] = False
    world.now = end + 70_000
    runner.tick()
    stored = conn.execute("SELECT COUNT(*) FROM candles WHERE ts = ?", (end - HOUR,)).fetchone()[0]
    conn.close()
    assert stored == 2, f"{stored} von 2 echten Kerzen der Stunde vor dem Start geholt"
