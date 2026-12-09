"""Tests zu den niedrigen Punkten der Liste (docs/OFFENE-PUNKTE.md), die in Phase 2 abgearbeitet wurden."""

import dataclasses
from datetime import datetime, timezone
import subprocess
import tomllib
from decimal import Decimal as D
from pathlib import Path

import pytest

from trady.apps import cli
from trady.core.config import load_config
from trady.core.costs import CostModel
from trady.core.models import from_ms, to_ms
from trady.core.strategies.base import get_strategy
from trady.intelligence.dataset import DEFAULT_NO_TRADE_HOURS, DataQualityError, load_dataset
from trady.intelligence.holdout import MAX_EXAMS, HoldoutGuard, months_before
from trady.intelligence.sources import SyntheticSource
from trady.intelligence.store import CandleStore
from trady.research import runs
from trady.research.runner import evaluate_strategy, final_exam
from trady.research.runs import RunContext, result_checksum

DAY = 86_400_000
T0 = 1_600_000_000_000 // DAY * DAY
COSTS = CostModel("0.0015", "0.0025", "0.0005", "0.0003")
CTX = RunContext("bitvavo", {"swing": "EUR", "daytrading": "USDC"}, {"max_open_risk": "0.015"})
ROOT = Path(__file__).resolve().parents[1]


def fill_store(conn, markets, days=1200, skip=()):
    ingest = CandleStore(conn, full_access="ingest")
    src = SyntheticSource(start=T0, end=T0 + days * DAY, seed=5, max_limit=5000)
    for m in markets:
        candles = [c for i, c in enumerate(src.fetch_candles(m, "1d", T0, 5000)) if i not in skip]
        ingest.upsert("bitvavo", m, "1d", candles)


# --- Punkt 18: Mutationen, die bisher kein Test bemerkte ------------------------------

def test_dataset_is_spent_after_exactly_five_exams():
    assert MAX_EXAMS == 5      # Bauplan F: nach 5 Pruefungen ist der Datensatz verbraucht (Zahl ausgeschrieben)


def test_git_status_output_marks_the_run_as_dirty(monkeypatch):
    def fake(cmd, **kw):
        out = "a" * 40 + "\n" if "rev-parse" in cmd else " M src/trady/x.py\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
    monkeypatch.setattr(runs.subprocess, "run", fake)
    assert runs._git() == ("a" * 40, True)
    monkeypatch.setattr(runs.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="a" * 40 + "\n" if "rev-parse" in cmd else "", stderr=""))
    assert runs._git() == ("a" * 40, False)


def test_result_checksum_covers_fills_and_quote_equity(conn):
    fill_store(conn, ["BTC/EUR"])
    data = load_dataset(CandleStore(conn), "bitvavo", ["BTC/EUR"], "1d", HoldoutGuard(conn))
    ev = evaluate_strategy(conn, lambda: get_strategy("sma_trend")(["BTC/EUR"], fast=10, slow=40), data, COSTS, ctx=CTX)
    res, base = ev.result, result_checksum(ev.result)
    assert res.fills and res.equity_quote
    fills = [dataclasses.replace(res.fills[0], price=res.fills[0].price + D("0.01")), *res.fills[1:]]
    assert result_checksum(dataclasses.replace(res, fills=fills)) != base
    ts, value = res.equity_quote[-1]
    assert result_checksum(dataclasses.replace(res, equity_quote=[*res.equity_quote[:-1], (ts, value + D("0.01"))])) != base


# --- Punkt 20: months_before ----------------------------------------------------------

@pytest.mark.parametrize("day, months, expected", [
    ("2024-08-31", 6, "2024-02-29"), ("2023-08-31", 6, "2023-02-28"), ("2024-12-31", 6, "2024-06-30"),
    ("2024-07-15", 6, "2024-01-15"), ("2024-03-31", 1, "2024-02-29"), ("2024-01-31", 2, "2023-11-30"),
])
def test_months_before_never_gives_more_than_the_asked_months(day, months, expected):
    ts = to_ms(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc))
    assert from_ms(months_before(ts, months)).strftime("%Y-%m-%d") == expected


# --- Punkt 24: Standardwert der erlaubten Handelspause --------------------------------

def test_default_gap_rule_equals_the_configured_one():
    with open(ROOT / "config" / "default.toml", "rb") as fh:
        assert tomllib.load(fh)["data"]["max_no_trade_hours"] == DEFAULT_NO_TRADE_HOURS


def test_load_dataset_without_gap_argument_refuses_a_missing_daily_candle(conn):
    """Eingabe: Tageskerzen mit einer fehlenden Kerze, ``load_dataset`` ohne ``max_gap_bars``.
    Erwartet: abgelehnt (bei Tageskerzen ist schon eine fehlende Kerze zu viel). Frueher: bis zu 3 wurden aufgefuellt."""
    fill_store(conn, ["BTC/EUR"], skip={400})
    with pytest.raises(DataQualityError):
        load_dataset(CandleStore(conn), "bitvavo", ["BTC/EUR"], "1d", HoldoutGuard(conn))


# --- Punkt 32: Euro-Kurs wird vor den Kerzen geprueft ---------------------------------

class Spy(CandleStore):
    """Liest mit, welche Maerkte mit einer Pruefungs-Freigabe geladen wurden."""

    def __init__(self, conn):
        super().__init__(conn)
        self.seen: list[tuple[str, int]] = []

    def load(self, exchange, market, timeframe, start=None, end=None, **kw):
        out = super().load(exchange, market, timeframe, start, end, **kw)
        if kw.get("grant") is not None:
            self.seen.append((market, len(out)))
        return out


@pytest.mark.parametrize("fx_days", [0, 1100])
def test_unusable_fx_rate_stops_the_exam_before_any_locked_candle_is_read(conn, fx_days):
    """Eingabe: Abschlusspruefung auf BTC/USDC; der Euro-Kurs fehlt ganz (0) oder endet vor dem Datensatz (1100 Tage).
    Erwartet: Abbruch, Versuch bleibt erhalten, und die gesperrten Kerzen von BTC/USDC wurden gar nicht erst geladen.
    Frueher: erst die Kerzen, dann die Pruefung des Euro-Kurses."""
    fill_store(conn, ["BTC/USDC"])
    if fx_days:
        fill_store(conn, ["USDC/EUR"], days=fx_days)
    guard = HoldoutGuard(conn)
    load_dataset(CandleStore(conn), "bitvavo", ["BTC/USDC"], "1d", guard)
    spy = Spy(conn)
    with pytest.raises(ValueError, match="Euro-Kurs"):
        final_exam(conn, spy, guard, "bitvavo", get_strategy("sma_trend"), ["BTC/USDC"], {"fast": 10, "slow": 40},
                   "1d", COSTS, fx_market="USDC/EUR", ctx=CTX)
    assert [m for m, _ in spy.seen] == ["USDC/EUR"]
    assert not guard.used_by("sma_trend") and guard.exams_so_far() == 0


# --- Punkt 23: Euro-Kurs im Backtest vorab pruefen ------------------------------------

def test_backtest_checks_fx_coverage_before_the_run(conn):
    fill_store(conn, ["BTC/USDC"])
    fill_store(conn, ["USDC/EUR"], skip=set(range(300, 320)))
    cfg, store = load_config(), CandleStore(conn)
    data = load_dataset(store, "bitvavo", ["BTC/USDC"], "1d", HoldoutGuard(conn))
    with pytest.raises(SystemExit, match="Euro-Kurs deckt den Zeitraum nicht"):
        cli._fx(cfg, store, "bitvavo", "USDC", "1d", data.end, data.start)
    late = data.slice(start=T0 + 330 * DAY)
    assert cli._fx(cfg, store, "bitvavo", "USDC", "1d", late.end, late.start) is not None


# --- Hilfetexte -----------------------------------------------------------------------

def test_help_texts_render_for_the_tool_and_every_command(capsys):
    """``trady --help`` stuerzte ab, weil ein Hilfetext ein einzelnes Prozentzeichen enthielt."""
    parser = cli.build_parser()
    parser.format_help()
    sub = next(a for a in parser._actions if a.choices and isinstance(a.choices, dict))
    assert "cost-check" in sub.choices
    for command in sub.choices.values():
        command.format_help()


# --- Forschungsdaten per Befehl -------------------------------------------------------

def test_backtest_on_research_exchange_is_marked_and_never_counts_as_venue(conn, capsys, monkeypatch):
    """``trady backtest --exchange kraken`` rechnet auf Forschungsdaten. Der Lauf traegt die Datenebene 'research'."""
    monkeypatch.setenv("TRADY_ENV", "dev")
    ingest = CandleStore(conn, full_access="ingest")
    src = SyntheticSource(start=T0, end=T0 + 1200 * DAY, seed=5, max_limit=5000)
    for m in ("BTC/EUR", "ETH/EUR", "XRP/EUR"):
        ingest.upsert("kraken", m, "1d", src.fetch_candles(m, "1d", T0, 5000))
    conn.commit()
    assert cli.main(["backtest", "breakout", "--exchange", "kraken"]) == 0
    out = capsys.readouterr().out
    assert "Forschungsdaten von kraken" in out and "auf kraken" in out
    row = conn.execute("SELECT exchange, data_level, eligible FROM backtest_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert (row[0], row[1]) == ("kraken", "research")


def test_validate_with_too_little_data_is_refused_with_a_clear_message(conn, capsys, monkeypatch):
    """Eingabe: Pruefprogramm mit Abschnitten, die laenger sind als die Historie. Erwartet: 'ABGELEHNT' mit Zahlen
    und Hinweis, Rueckgabe 4. Frueher: Programmabbruch mit Fehlerprotokoll."""
    monkeypatch.setenv("TRADY_ENV", "dev")
    assert cli.main(["--synthetic", "download", "--timeframes", "1d", "--quotes", "EUR", "--years", "2"]) == 0
    assert cli.main(["--synthetic", "backtest", "breakout"]) == 0
    from trady.core import db
    c = db.connect()
    run_id = c.execute("SELECT MAX(id) FROM backtest_runs").fetchone()[0]
    assert cli.main(["--synthetic", "register", str(run_id)]) == 0
    capsys.readouterr()
    assert cli.main(["--synthetic", "validate", "1", "--train-days", "2000", "--test-days", "400"]) == 4
    err = capsys.readouterr().err
    assert "ABGELEHNT: Zu wenig Daten" in err and "--train-days" in err
