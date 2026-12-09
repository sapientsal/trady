"""Einfache Research-Funktion (Bauplan V1.1 final, K)."""

import inspect

import pytest

from trady.core.costs import CostModel
from trady.intelligence.dataset import load_dataset
from trady.intelligence.holdout import HoldoutGuard
from trady.intelligence.sources import SyntheticSource
from trady.intelligence.store import CandleStore
from trady.research import explore as ex
from trady.research import registry, runs
from trady.research.experiments import count_variants
from trady.research.runs import RunContext

DAY = 86_400_000
T0 = 1_600_000_000_000 // DAY * DAY
COSTS = CostModel("0.0015", "0.0025", "0.0005", "0.0003")
CTX = RunContext("bitvavo", {"swing": "EUR", "daytrading": "USDC"}, {"max_open_risk": "0.015"})
MARKETS = ["BTC/EUR", "ETH/EUR"]
BLOCKS = {"sma_trend": {"fast": [5, 10], "slow": [30, 60]}, "breakout": {"entry_lookback": [20, 30]}}
NOW = 1_796_000_000_000


@pytest.fixture
def data(conn, monkeypatch):
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, False))
    ingest = CandleStore(conn, full_access="ingest")
    src = SyntheticSource(start=T0, end=T0 + 1500 * DAY, seed=3, max_limit=5000)
    for m in MARKETS:
        ingest.upsert("bitvavo", m, "1d", src.fetch_candles(m, "1d", T0, 5000))
    return load_dataset(CandleStore(conn), "bitvavo", MARKETS, "1d", HoldoutGuard(conn))


def run(conn, data, **kw):
    args = dict(train_bars=300, test_bars=90, ctx=CTX, now=NOW)
    args.update(kw)
    return ex.explore(conn, data, COSTS, args.pop("blocks", BLOCKS), **args)


def test_candidates_are_only_combinations_of_known_blocks_in_a_fixed_order():
    cands = ex.candidates(BLOCKS, ["volfilter"])
    assert len(cands) == (4 + 2) * 2 and cands == ex.candidates(BLOCKS, ["volfilter"])
    assert [c.strategy for c in cands[:4]] == ["breakout", "sma_trend", "breakout", "sma_trend"]      # reihum
    assert {c.addon for c in cands} == {"", "volfilter"}
    with pytest.raises(ex.ExploreError, match="Unbekannte Strategie"):
        ex.candidates({"gibt_es_nicht": {"x": [1]}})
    with pytest.raises(ex.ExploreError, match="unbekannte Parameter"):
        ex.candidates({"sma_trend": {"erfunden": [1]}})
    with pytest.raises(ex.ExploreError, match="Messlatte"):
        ex.candidates({"buy_and_hold": {}})
    with pytest.raises(ex.ExploreError, match="Unbekannter Zusatz"):
        ex.candidates(BLOCKS, ["eigener_code"])
    with pytest.raises(ex.ExploreError, match="Liste"):
        ex.candidates({"sma_trend": {"fast": 5}})


def test_each_variant_is_computed_registered_and_counted(conn, data):
    before = count_variants(conn)
    out = run(conn, data, max_new=2)
    assert [o.status for o in out] == ["gerechnet", "gerechnet"]
    assert count_variants(conn) >= before + 2                                 # zaehlt im Versuchszaehler
    assert ex.used_this_month(conn, NOW) == 2
    for o in out:
        v = registry.get_version(conn, o.version_id)
        assert registry.status(conn, v.id) == "research" and v.variant_key == o.variant_key
        row = conn.execute("SELECT kind, segment FROM backtest_runs WHERE id = ?", (o.run_id,)).fetchone()
        assert tuple(row) == ("walkforward", "dev")
        assert "Version" in o.render()
    # zweiter Aufruf: schon getestete Varianten werden nicht noch einmal gerechnet und nicht noch einmal gezaehlt
    again = run(conn, data, max_new=2)
    assert {o.variant_key for o in again}.isdisjoint({o.variant_key for o in out})
    assert ex.used_this_month(conn, NOW) == 4


def test_monthly_limit_is_enforced_and_cannot_be_raised_above_twenty(conn, data):
    out = run(conn, data, max_new=5, max_per_month=2)
    assert [o.status for o in out] == ["gerechnet", "gerechnet", "abgelehnt"] and "Monatsgrenze von 2" in out[-1].detail
    assert ex.used_this_month(conn, NOW) == 2
    runs_before = conn.execute("SELECT COUNT(*) FROM backtest_runs").fetchone()[0]
    assert [o.status for o in run(conn, data, max_new=5, max_per_month=2)] == ["abgelehnt"]
    assert conn.execute("SELECT COUNT(*) FROM backtest_runs").fetchone()[0] == runs_before     # nichts gerechnet
    # naechster Monat: wieder frei
    next_month = ex.month_bounds(NOW)[1] + DAY
    assert [o.status for o in run(conn, data, max_new=1, max_per_month=2, now=next_month)] == ["gerechnet"]
    # die feste Obergrenze gilt auch gegen eine hoehere Konfiguration: 20 Buchungen im Monat sperren
    from trady.core.db import audit
    third = ex.month_bounds(next_month)[1] + DAY
    for i in range(20):
        audit(conn, ex.EVENT, {"variant_key": f"x{i}"}, actor="research", ts=third)
    assert [o.status for o in run(conn, data, max_new=1, max_per_month=500, now=third)] == ["abgelehnt"]


def test_month_bounds_are_calendar_months_in_utc():
    start, end, name = ex.month_bounds(NOW)
    assert name == "2026-11" and (end - start) == 30 * DAY and start <= NOW < end
    assert ex.month_bounds(end)[2] == "2026-12" and ex.month_bounds(start - 1)[2] == "2026-10"


def test_invalid_combination_is_skipped_without_using_the_budget(conn, data):
    out = run(conn, data, blocks={"sma_trend": {"fast": [60], "slow": [30]}}, max_new=3)
    assert [o.status for o in out] == ["uebersprungen"] and ex.used_this_month(conn, NOW) == 0


def test_too_little_data_counts_and_is_logged(conn, data):
    out = run(conn, data, max_new=1, train_bars=5000)
    assert out[0].status == "fehler" and "Zu wenig Daten" in out[0].detail
    assert ex.used_this_month(conn, NOW) == 1          # vor dem Rechnen gebucht, ein Abbruch gibt nichts zurueck
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'research_variant_failed'").fetchone()[0] == 1


def test_area_filter_and_addon(conn, data):
    assert run(conn, data, max_new=3, area="daytrading") == []
    out = run(conn, data, blocks={"breakout": {"entry_lookback": [20]}}, addons=["volfilter"], max_new=2)
    assert [o.candidate.addon for o in out] == ["", "volfilter"]
    v = registry.get_version(conn, out[1].version_id)
    assert v.name == "breakout+volfilter" and v.family == "breakout"


def test_research_function_has_no_way_to_the_untouched_dataset(conn, data):
    source = inspect.getsource(ex)
    for word in ("final_exam", "run_exam", "holdout", "grant", "CandleStore", "load_dataset", "full_access"):
        assert word not in source.replace("unberuehrten Datensatz", ""), word
    exam = data.slice()
    exam.segment = "holdout"
    with pytest.raises(ex.ExploreError, match="nur auf den Entwicklungsdaten"):
        run(conn, exam, max_new=1)
    assert ex.used_this_month(conn, NOW) == 0


# --- Befehlszeile und Research-Prozess ------------------------------------------------

def test_research_command_and_process(conn, capsys, monkeypatch):
    """``trady research`` rechnet neue Varianten und zeigt den Monatsstand; der Research-Prozess rechnet hoechstens
    einmal am Tag, zuletzt, und sendet dabei keine Order."""
    from trady.apps import cli
    from trady.core.config import load_config
    from trady.research.jobs import ResearchJobs

    monkeypatch.setenv("TRADY_ENV", "dev")
    assert cli.main(["--synthetic", "download", "--timeframes", "1d", "--quotes", "EUR", "--years", "5"]) == 0
    capsys.readouterr()
    assert cli.main(["--synthetic", "research", "--max", "2"]) == 0
    out = capsys.readouterr().out
    assert out.count("-> Version") == 2 and "2 von 20 Varianten" in out
    assert cli.main(["--synthetic", "research", "--max", "0"]) == 0
    assert "2 von 20 Varianten" in capsys.readouterr().out
    assert cli.main(["versions"]) == 0
    assert capsys.readouterr().out.count("research") >= 2

    clock = {"t": 1_900_000_000.0}
    jobs = ResearchJobs(conn, load_config(), "synthetic", clock=lambda: clock["t"])
    jobs.compare = lambda: []
    month_before = ex.used_this_month(conn, int(clock["t"] * 1000))
    jobs.tick()
    jobs.tick()                                                           # derselbe Tag: nicht noch einmal
    assert ex.used_this_month(conn, int(clock["t"] * 1000)) == month_before + 1
    clock["t"] += 86_400
    jobs.tick()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = ?", (ex.EVENT,)).fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'stage2_error'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM holdout_usage").fetchone()[0] == 0     # unberuehrter Datensatz bleibt unberuehrt
