"""Belege zum unabhaengigen Pruefbericht Phase 1 (REVIEW-PHASE1.md).

Ein Test je Fund. Jeder Test beschreibt das ERWARTETE Verhalten und schlaegt fehl, solange der Fund besteht.
"""

from decimal import Decimal as D

import pytest

from trady.core.costs import CostModel, FxSeries
from trady.core.models import Candle
from trady.core.strategies.base import get_strategy
from trady.intelligence.dataset import DataQualityError, Dataset, allowed_gap_bars, load_dataset
from trady.intelligence.holdout import MAX_EXAMS, HoldoutError, HoldoutGuard
from trady.intelligence.sources import SourceError, SyntheticSource
from trady.intelligence.store import CandleStore
from trady.research.runner import evaluate_strategy, final_exam
from trady.research.runs import RunContext, rerun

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


# --- P1-F01 -------------------------------------------------------------------

def test_p1_f01_rerun_of_exam_with_changed_strategy_code_is_refused(conn, monkeypatch):
    """Eingabe: Abschlusspruefung gelaufen, danach wird der Strategie-Code geaendert, dann ``rerun`` des Pruefungslaufs.
    Erwartet: abgelehnt (das waere eine zweite Pruefung einer nachgebesserten Strategie auf demselben Datensatz).
    Tatsaechlich: der geaenderte Code rechnet auf dem unberuehrten Datensatz, die neuen Kennzahlen werden ausgegeben."""
    fill_store(conn, ["BTC/EUR"])
    guard, research = HoldoutGuard(conn), CandleStore(conn)
    load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard)
    cls = get_strategy("sma_trend")
    ev = final_exam(conn, research, guard, "bitvavo", cls, ["BTC/EUR"], {"fast": 10, "slow": 40}, "1d", COSTS, ctx=CTX)

    original = cls.on_bar

    def improved(self, ts, bars):                   # "Nachbesserung": Signale umgedreht
        return [type(s)(s.market, 1 - float(s.target_weight), s.reason) for s in original(self, ts, bars)]

    monkeypatch.setattr(cls, "on_bar", improved)
    with pytest.raises((HoldoutError, ValueError)):
        report = rerun(conn, ev.run_id, guard=guard, ctx=CTX)
        print("neues Ergebnis auf dem unberuehrten Datensatz:", report.new_metrics.get("total_return"), "statt",
              report.original_metrics.get("total_return"))


# --- P1-F02 -------------------------------------------------------------------

def test_p1_f02_grant_for_rerun_needs_an_existing_exam_run(conn):
    """Eingabe: Research-Code ruft ``guard.grant("rerun", "irgendwas")`` ohne dass es je eine Abschlusspruefung gab,
    und liest damit die gesperrten Kerzen. Erwartet: HoldoutError. Tatsaechlich: alle gesperrten Kerzen, Zaehler 0."""
    fill_store(conn, ["BTC/EUR"])
    guard, research = HoldoutGuard(conn), CandleStore(conn)
    load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard)
    h_start, h_end = guard.boundary()
    with pytest.raises(HoldoutError):
        grant = guard.grant("rerun", "irgendwas")
        locked = research.load("bitvavo", "BTC/EUR", "1d", h_start, None, grant=grant)
        assert not locked, f"{len(locked)} gesperrte Kerzen gelesen, Pruefungen bisher: {guard.exams_so_far()}"


# --- P1-F03 -------------------------------------------------------------------

def test_p1_f03_exam_that_cannot_be_evaluated_does_not_burn_the_single_attempt(conn):
    """Eingabe: Abschlusspruefung auf BTC/USDC, der Euro-Kurs USDC/EUR ist nicht geladen.
    Erwartet: Abbruch, der einmalige Versuch bleibt erhalten (so steht es auch in load_dataset).
    Tatsaechlich: ValueError 'Kein Euro-Kurs', aber Strategie und Datensatz-Zaehler sind verbraucht."""
    fill_store(conn, ["BTC/USDC"])
    guard, research = HoldoutGuard(conn), CandleStore(conn)
    load_dataset(research, "bitvavo", ["BTC/USDC"], "1d", guard)
    with pytest.raises(ValueError, match="Kein Euro-Kurs"):
        final_exam(conn, research, guard, "bitvavo", get_strategy("sma_trend"), ["BTC/USDC"], {"fast": 10, "slow": 40},
                   "1d", COSTS, fx_market="USDC/EUR", ctx=CTX)
    assert conn.execute("SELECT COUNT(*) FROM backtest_runs WHERE kind = 'holdout'").fetchone()[0] == 0   # kein Ergebnis
    assert not guard.used_by("sma_trend") and guard.exams_so_far() == 0


# --- P1-F04 -------------------------------------------------------------------

def test_p1_f04_after_five_exams_and_enough_new_data_a_new_exam_is_possible(conn):
    """Eingabe: 5 Pruefungen verbraucht, danach kommen 400 Tage neue Kerzen dazu, dann die Abschlusspruefung einer
    sechsten Strategie ueber den normalen Weg (final_exam, wie ``trady final-exam``).
    Erwartet (Bauplan F): neuer Datensatz aus den neu angefallenen Daten, Pruefung laeuft.
    Tatsaechlich: HoldoutError 'verbraucht' - ``HoldoutGuard.rotate`` wird von keinem Programmteil aufgerufen."""
    src = fill_store(conn, ["BTC/EUR"], days=1200)
    guard, research = HoldoutGuard(conn), CandleStore(conn)
    load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard)
    for i in range(MAX_EXAMS):
        load_dataset(research, "bitvavo", ["BTC/EUR"], "1d", guard, segment="holdout", strategy=f"s{i}", variant_key=f"s{i}|a")
    more = SyntheticSource(start=T0, end=T0 + 1600 * DAY, seed=5, max_limit=5000)
    CandleStore(conn, full_access="ingest").upsert("bitvavo", "BTC/EUR", "1d", more.fetch_candles("BTC/EUR", "1d", T0, 5000))
    ev = final_exam(conn, research, guard, "bitvavo", get_strategy("sma_trend"), ["BTC/EUR"], {"fast": 10, "slow": 40},
                    "1d", COSTS, ctx=CTX)
    assert guard.current().generation == 2 and ev.segment == "holdout"


# --- P1-F05 -------------------------------------------------------------------

def test_p1_f05_restart_during_a_no_trade_pause_gives_strategies_the_same_candles(monkeypatch):
    """Eingabe: ETH/EUR hat 3 Stunden keinen Handel; der Bot hat die drei flachen Kerzen verarbeitet und startet neu,
    bevor wieder eine echte ETH-Kerze kommt.
    Erwartet: beim Aufwaermen sieht die Strategie fuer diese Stunden wieder die flachen ETH-Kerzen (wie ohne Neustart).
    Tatsaechlich: die drei ETH-Kerzen fehlen der Strategie (Pause am Ende der Historie wird nicht aufgefuellt)."""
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
    pause = {start + h * HOUR for h in (3, 4, 5)}
    fetch = world.fetch_candles
    world.fetch_candles = lambda m, tf, since, limit: [c for c in fetch(m, tf, since, limit)
                                                       if not (m == "ETH/EUR" and c.ts in pause)]
    for k in range(1, 7):                              # verarbeitet die Kerzen der Stunden 0 bis 5
        world.now = start + k * HOUR + 61_000
        runner.tick()
    assert {(ts, "ETH/EUR") for ts in pause} <= set(seen)          # ohne Neustart: flache Kerzen gesehen
    conn.close()

    seen.clear()                                       # Neustart: neue Verbindung, neue Engine, Aufwaermen
    conn = db.connect()
    notifier = Notifier(conn, transport=world.telegram, chat_id=7)
    engine = TradingEngine(conn, PaperExecutor(conn, R.COSTS), RiskManager(conn, clock=world.clock), notify=notifier,
                           clock=world.clock)
    engine.add_strategy(SmaTrend(R.MARKETS, fast=5, slow=20), timeframe="1h", capital=1000.0)
    runner = LiveRunner(engine, world, world, CandleStore(conn, full_access="trading"), notifier, clock=world.clock,
                        sleep=lambda s: None)
    runner.start()
    world.now = start + 7 * HOUR + 61_000
    runner.tick()
    conn.close()
    missing = sorted((ts - start) // HOUR for ts in pause if (ts, "ETH/EUR") not in seen)
    assert missing == [], f"nach dem Neustart fehlen der Strategie die ETH-Kerzen der Stunden {missing}"


# --- P1-F06 -------------------------------------------------------------------

def test_p1_f06_client_remembers_a_429_ban_and_sends_nothing_until_it_is_over():
    """Eingabe: Bitvavo antwortet 429 (IP 15 Minuten gesperrt). Eine Sekunde spaeter fragt der naechste Aufrufer
    (naechster Markt in ``trady download``, naechste Messung in ``record-spread --forever``).
    Erwartet: keine weitere Anfrage an die Boerse, solange die Sperre laeuft. Tatsaechlich: die Anfrage geht raus."""
    from tests.test_bitvavo_public import T0 as B0, client

    src, fake, clock = client()
    fake.fail = [(429, b'{"errorCode":105,"error":"Rate limit exceeded"}')]
    with pytest.raises(SourceError, match="gesperrt"):
        src.fetch_candles("BTC/EUR", "1h", B0, 10)
    assert len(fake.calls) == 1
    clock.t += 1
    try:
        src.fetch_candles("ETH/EUR", "1h", B0, 10)
    except SourceError:
        pass
    assert len(fake.calls) == 1, "trotz Sperre wurde erneut bei der Boerse angefragt"


# --- P1-F07 -------------------------------------------------------------------

def test_p1_f07_euro_result_needs_a_euro_rate_for_the_whole_period():
    """Eingabe: BTC/USDC ueber 400 Tage, der Euro-Kurs USDC/EUR liegt nur fuer die ersten 10 Tage vor (z. B. Download
    des Kurses abgebrochen). Erwartet: Fehler, kein Euro-Ausweis. Tatsaechlich: es wird still mit dem 390 Tage alten
    Kurs weitergerechnet; liegt der Kurs erst spaeter vor, wird rueckwirkend der erste (kuenftige) Kurs benutzt."""
    from trady.research.engine import run_backtest

    src = SyntheticSource(start=T0, end=T0 + 400 * DAY, seed=5, max_limit=5000)
    data = Dataset("bitvavo", "1d", {"BTC/USDC": src.fetch_candles("BTC/USDC", "1d", T0, 5000)}, "dev")
    stale = FxSeries([Candle(T0 + i * DAY, "0.9", "0.9", "0.9", "0.9", 1) for i in range(10)], "1d")
    with pytest.raises(ValueError):
        run_backtest(get_strategy("buy_and_hold")(["BTC/USDC"]), data, COSTS, fx=stale)
    late = FxSeries([Candle(T0 + i * DAY, "0.9", "0.9", "0.9", "0.9", 1) for i in range(390, 400)], "1d")
    with pytest.raises(ValueError):
        run_backtest(get_strategy("buy_and_hold")(["BTC/USDC"]), data, COSTS, fx=late)


# --- P1-F08 -------------------------------------------------------------------

def test_p1_f08_three_missing_daily_candles_are_not_a_no_trade_pause_of_eight_hours(conn):
    """Eingabe: Tageskerzen, 3 Tage fehlen (72 Stunden), erlaubte Handelspause laut Konfiguration: 8 Stunden.
    Erwartet: DataQualityError (laenger als 8 Stunden: kein Backtest). Tatsaechlich: 3 flache Kerzen, Backtest laeuft."""
    ingest = CandleStore(conn, full_access="ingest")
    src = SyntheticSource(start=T0, end=T0 + 1200 * DAY, seed=5, max_limit=5000)
    gone = {T0 + i * DAY for i in (500, 501, 502)}
    ingest.upsert("bitvavo", "BTC/EUR", "1d", [c for c in src.fetch_candles("BTC/EUR", "1d", T0, 5000) if c.ts not in gone])
    with pytest.raises(DataQualityError):
        data = load_dataset(CandleStore(conn), "bitvavo", ["BTC/EUR"], "1d", HoldoutGuard(conn),
                            max_gap_bars=allowed_gap_bars("1d", 8))
        print("aufgefuellt:", data.filled)


# --- P1-F09 -------------------------------------------------------------------

def test_p1_f09_engine_controls_catch_a_sell_price_that_is_too_good(monkeypatch):
    """Eingabe: die Engine fuehrt jeden Verkauf 0,05 % ueber dem richtigen Preis aus (erfundenes Geld bei jedem Ausstieg).
    Erwartet: ``trady engine-check`` schlaegt an. Tatsaechlich: alle drei Kontrollen bestehen. Kaufen und Halten
    verkauft nie, und die exakte Gleichung der Zufallskontrolle vergleicht zwei Laeufe mit demselben Fehler."""
    import trady.research.engine as engine
    from trady.research.controls import run_engine_controls

    original = engine.market_fill_price
    monkeypatch.setattr(engine, "market_fill_price",
                        lambda ref, buy, costs: original(ref, buy, costs) * (1 if buy else D("1.0005")))
    report = run_engine_controls(COSTS, runs=200)
    assert not report.ok, report.render()


# --- P1-F10 -------------------------------------------------------------------

def test_p1_f10_paper_process_reads_bitvavo_through_the_own_client(conn, monkeypatch):
    """Eingabe: ``trady paper`` mit Boerse bitvavo. Erwartet: die Kerzen kommen ueber ``BitvavoPublic`` (Decimal,
    Ratenlimit-Zaehler mit Reserve, kein neuer Versuch bei 429; DECISIONS 182). Tatsaechlich: ``CcxtSource``
    (float-Kurse, eigener Zaehler fehlt, 429 wird viermal wiederholt)."""
    from trady.apps import cli
    from trady.intelligence.bitvavo_public import BitvavoPublic

    seen = {}

    class Stop(Exception):
        pass

    def capture(conn, cfg, *, source=None, **kw):
        seen["source"] = source
        raise Stop

    monkeypatch.setattr(cli, "build_paper", capture)
    with pytest.raises(Stop):
        cli.main(["paper", "--ticks", "0"])
    assert isinstance(seen["source"], BitvavoPublic), f"Handelsprozess liest ueber {type(seen['source']).__name__}"
