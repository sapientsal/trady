"""Phase 1: unveraenderliche Datensaetze, Datenebenen, reproduzierbare Laeufe, ``trady rerun``."""

import json
from decimal import Decimal as D

import psycopg
import pytest

from trady.apps import cli
from trady.core.costs import ConstantFx, CostModel, FxSeries
from trady.core.models import Candle
from trady.core.strategies.base import build_from_recipe, get_strategy
from trady.core.strategies.vol_filter import VolatilityFilter
from trady.intelligence.dataset import Dataset, load_dataset
from trady.intelligence.frozen import canonical, checksum, freeze, source_level, thaw
from trady.intelligence.holdout import HoldoutError, HoldoutGuard
from trady.intelligence.sources import SyntheticSource
from trady.intelligence.store import CandleStore
from trady.research import runs
from trady.research.engine import run_backtest
from trady.research.runner import evaluate_strategy, final_exam
from trady.research.runs import RunContext, record_run, rerun, result_checksum
from trady.research.walkforward import walk_forward

DAY = 86_400_000
T0 = 1_600_000_000_000 // DAY * DAY
COSTS = CostModel("0.0015", "0.0025", "0.0005", "0.0003")
CTX = RunContext("bitvavo", {"swing": "EUR", "daytrading": "USDC"}, {"max_open_risk": "0.015"})
MARKETS = ["BTC/EUR", "ETH/EUR"]


def synthetic(days=900, markets=MARKETS, exchange="synthetic", seed=5):
    src = SyntheticSource(start=T0, end=T0 + days * DAY, seed=seed, max_limit=5000)
    return Dataset(exchange, "1d", {m: src.fetch_candles(m, "1d", T0, 5000) for m in markets}, "dev")


def factory(markets=MARKETS, **params):
    return lambda: get_strategy("sma_trend")(markets, **({"fast": 10, "slow": 40} | params))


@pytest.fixture
def clean_git(monkeypatch):
    monkeypatch.setattr(runs, "_git", lambda: ("a" * 40, False))


def measure(conn, markets=None):
    """Eine Woche Spread-Messung je Markt: Voraussetzung dafuer, dass ein Lauf auf Handelsplatzdaten zaehlt."""
    for market in markets or MARKETS:
        for day in range(7):
            conn.execute("INSERT INTO spread_samples (exchange, market, ts, bid, ask, depth_json) VALUES (?, ?, ?, 1, 2, '{}')",
                         ("bitvavo", market, day * 86_400_000))
    conn.commit()


def run_row(conn, run_id):
    cur = conn.execute("SELECT * FROM backtest_runs WHERE id = ?", (run_id,))
    return dict(zip([d.name for d in cur.description], cur.fetchone()))


# --- Datensaetze --------------------------------------------------------------

def test_freeze_is_content_addressed_and_thaw_returns_identical_candles(conn):
    data = synthetic(50)
    candles = data.candles["BTC/EUR"]
    a = freeze(conn, "bitvavo", "BTC/EUR", "1d", candles, level="venue", n_no_trade=2)
    b = freeze(conn, "bitvavo", "BTC/EUR", "1d", list(candles), level="venue")
    assert a.id == b.id and a.checksum == b.checksum == checksum(canonical("bitvavo", "BTC/EUR", "1d", candles))
    assert conn.execute("SELECT COUNT(*) FROM datasets").fetchone()[0] == 1
    meta, back = thaw(conn, a.id)
    assert back == candles and (meta.start, meta.end, meta.n_candles, meta.n_no_trade) == (T0, T0 + 50 * DAY, 50, 2)
    # jede Aenderung am Inhalt ist ein anderer Datensatz
    changed = candles[:-1] + [Candle(candles[-1].ts, candles[-1].open, candles[-1].high, candles[-1].low,
                                     candles[-1].close + D("0.00000001"), candles[-1].volume)]
    assert freeze(conn, "bitvavo", "BTC/EUR", "1d", changed, level="venue").id != a.id
    assert freeze(conn, "kraken", "BTC/EUR", "1d", candles, level="research").id != a.id


def test_checksum_ignores_number_formatting_but_not_values():
    one = [Candle(T0, "1.50", "2", "1", "1.5", "0")]
    two = [Candle(T0, "1.5", "2.000", "1.0", "1.50", "0.0")]
    assert canonical("x", "m", "1d", one) == canonical("x", "m", "1d", two)
    assert canonical("x", "m", "1d", one) != canonical("x", "m", "1d", [Candle(T0, "1.5", "2", "1", "1.51", "0")])


def test_datasets_are_immutable_and_damage_is_detected(conn):
    frozen = freeze(conn, "x", "BTC/EUR", "1d", synthetic(20).candles["BTC/EUR"], level="research")
    for sql in ("UPDATE datasets SET checksum = 'x'", "DELETE FROM datasets", "TRUNCATE datasets CASCADE"):
        with pytest.raises(psycopg.Error, match="unveraenderbar"):
            conn.execute(sql)
    # beschaedigte Ablage (hier: Trigger kurz aus, wie es nur ein Datenbank-Admin koennte) faellt beim Lesen auf
    import zlib
    conn.execute("ALTER TABLE datasets DISABLE TRIGGER datasets_immutable")
    conn.execute("UPDATE datasets SET payload = ? WHERE id = ?", (zlib.compress(b"x|BTC/EUR|1d\n1,1,1,1,1,1\n"), frozen.id))
    conn.execute("ALTER TABLE datasets ENABLE TRIGGER datasets_immutable")
    conn.commit()
    with pytest.raises(RuntimeError, match="passt nicht zur Pruefsumme"):
        thaw(conn, frozen.id)


def test_frozen_dataset_in_locked_range_needs_a_grant(conn):
    data = synthetic(400)
    guard = HoldoutGuard(conn)
    start, end = guard.pin(T0 + 400 * DAY)
    inside = freeze(conn, "x", "BTC/EUR", "1d", data.candles["BTC/EUR"], level="research")
    before = freeze(conn, "x", "BTC/EUR", "1d", [c for c in data.candles["BTC/EUR"] if c.ts < start], level="research")
    assert thaw(conn, before.id)[0].end == start
    with pytest.raises(HoldoutError, match="gesperrt"):
        thaw(conn, inside.id)
    assert conn.execute("SELECT allowed FROM holdout_access_log ORDER BY id DESC LIMIT 1").fetchone()[0] is False
    with pytest.raises(HoldoutError, match="nur ueber load_dataset"):       # die Freigabe einer Pruefung oeffnet keine Ablage
        thaw(conn, inside.id, grant=guard.grant("exam", "test", strategy="s", exchange="x", markets=["BTC/EUR"]))


# --- Datenebenen --------------------------------------------------------------

@pytest.mark.parametrize("exchange, markets, area, level", [
    ("bitvavo", ["BTC/EUR"], "swing", "venue"),
    ("bitvavo", ["BTC/USDC", "ETH/USDC"], "daytrading", "venue"),
    ("bitvavo", ["BTC/EUR"], "daytrading", "research"),        # Day Trading handelt USDC: Euro-Ergebnis ist nur Forschung
    ("bitvavo", ["BTC/USDC", "ETH/EUR"], "daytrading", "research"),
    ("kraken", ["BTC/EUR"], "swing", "research"),
    ("synthetic", ["BTC/EUR"], "swing", "synthetic"),
    ("bitvavo", ["BTC/EUR"], "unbekannt", "research"),
])
def test_result_level_is_venue_only_on_the_market_that_will_be_traded(exchange, markets, area, level):
    assert CTX.level(exchange, markets, area) == level


def test_source_level():
    assert [source_level(e, "bitvavo") for e in ("bitvavo", "kraken", "synthetic")] == ["venue", "research", "synthetic"]


# --- Laeufe -------------------------------------------------------------------

def test_every_evaluation_stores_a_complete_run(conn, clean_git):
    measure(conn)
    data = synthetic(exchange="bitvavo")
    ev = evaluate_strategy(conn, factory(), data, COSTS, ctx=CTX)
    row = run_row(conn, ev.run_id)
    env = runs.environment()
    assert row["git_commit"] == "a" * 40 and row["git_dirty"] is False
    assert row["python_version"] == env["python_version"] and len(row["lockfile_checksum"]) == 64
    assert row["docker_image"].startswith("kein Image")
    assert (row["kind"], row["strategy"], row["exchange"], row["timeframe"], row["segment"]) == ("backtest", "sma_trend", "bitvavo", "1d", "dev")
    assert json.loads(row["markets_json"]) == MARKETS and json.loads(row["params_json"]) == {"fast": 10, "slow": 40}
    assert (row["ts_from"], row["ts_to"]) == (ev.start, ev.end)
    assert row["data_level"] == "venue" == ev.data_level
    assert json.loads(row["cost_model_json"])["taker_fee"] == "0.0025" and len(row["cost_model_checksum"]) == 64
    assert json.loads(row["risk_config_json"]) == {"max_open_risk": "0.015"} and len(row["risk_config_checksum"]) == 64
    assert json.loads(row["seeds_json"]) == {"lookahead": [1, 2, 3]}
    assert row["result_checksum"] == result_checksum(ev.result) and len(row["strategy_version"]) == 64
    assert row["eligible"] is True and row["ineligible_reason"] == "" and ev.eligible
    ids = json.loads(row["dataset_ids_json"])
    assert len(ids) == 2 and all(thaw(conn, i)[1] == data.candles[thaw(conn, i)[0].market] for i in ids)
    text = ev.render()
    assert "Datenebene: Handelsplatzdaten, Markt: BTC/EUR, ETH/EUR auf bitvavo" in text
    assert f"Lauf {ev.run_id} gespeichert, zaehlt fuer Freigaben. Wiederholen: trady rerun {ev.run_id}" in text


@pytest.mark.parametrize("case, reason", [
    ("dirty", "ungespeicherte Aenderungen"), ("unknown", "Commit unbekannt"), ("synthetic", "Testdaten"),
    ("no_ctx", "ohne Laufkontext"), ("no_recipe", "nicht wiederholbar"),
])
def test_runs_that_do_not_count_for_approvals_say_why(conn, monkeypatch, case, reason):
    git = {"dirty": ("b" * 40, True), "unknown": (runs.UNKNOWN, True)}.get(case, ("a" * 40, False))
    monkeypatch.setattr(runs, "_git", lambda: git)
    data = synthetic(exchange="synthetic" if case == "synthetic" else "bitvavo")
    make = factory()
    if case == "no_recipe":
        class Fremd(get_strategy("sma_trend")):      # nicht angemeldete Strategie: laesst sich nicht nachbauen
            pass
        make = lambda: Fremd(MARKETS, fast=10, slow=40)     # noqa: E731
    ev = evaluate_strategy(conn, make, data, COSTS, ctx=None if case == "no_ctx" else CTX)
    assert not ev.eligible and reason in ev.ineligible_reason
    assert f"zaehlt NICHT fuer Freigaben ({ev.ineligible_reason})" in ev.render()
    assert run_row(conn, ev.run_id)["eligible"] is False


def test_same_run_twice_gives_identical_result_checksum(conn, clean_git):
    data = synthetic(exchange="bitvavo")
    one = evaluate_strategy(conn, factory(), data, COSTS, ctx=CTX)
    two = evaluate_strategy(conn, factory(), data, COSTS, ctx=CTX)
    a, b = run_row(conn, one.run_id), run_row(conn, two.run_id)
    assert a["result_checksum"] == b["result_checksum"] and a["data_checksum"] == b["data_checksum"]
    assert a["dataset_ids_json"] == b["dataset_ids_json"] and a["strategy_version"] == b["strategy_version"]
    other = evaluate_strategy(conn, factory(fast=11), data, COSTS, ctx=CTX)
    c = run_row(conn, other.run_id)
    assert c["result_checksum"] != a["result_checksum"] and c["strategy_version"] != a["strategy_version"]
    assert c["data_checksum"] == a["data_checksum"]


def test_result_checksum_reacts_to_every_part_of_the_result():
    data = synthetic(300)
    base = run_backtest(factory()(), data, COSTS)
    ref = result_checksum(base)
    assert result_checksum(run_backtest(factory()(), data, COSTS)) == ref
    assert result_checksum(run_backtest(factory()(), data, COSTS.stressed(2))) != ref
    for field, change in (("equity", lambda r: r.equity.__setitem__(5, (r.equity[5][0], r.equity[5][1] + D("0.01")))),
                          ("fees", lambda r: setattr(r, "fees", r.fees + D("0.0001"))),
                          ("rejected", lambda r: setattr(r, "rejected", r.rejected + 1)),
                          ("signals", lambda r: r.signals.pop()),
                          ("trades", lambda r: r.trades.pop())):
        again = run_backtest(factory()(), data, COSTS)
        change(again)
        assert result_checksum(again) != ref, field


def test_rerun_reproduces_a_run_from_stored_data_even_after_candles_changed(conn, clean_git):
    store = CandleStore(conn, full_access="ingest")
    src = SyntheticSource(start=T0, end=T0 + 1200 * DAY, seed=5, max_limit=5000)
    for m in MARKETS + ["USDC/EUR"]:
        store.upsert("bitvavo", m, "1d", src.fetch_candles(m, "1d", T0, 5000))
    guard = HoldoutGuard(conn)
    research = CandleStore(conn)
    data = load_dataset(research, "bitvavo", MARKETS, "1d", guard)
    fx = FxSeries(research.load("bitvavo", "USDC/EUR", "1d", None, data.end), "1d", exchange="bitvavo", market="USDC/EUR")
    ev = evaluate_strategy(conn, lambda: VolatilityFilter(factory()()), data, COSTS, fx=fx, ctx=CTX)
    # Die Kerzentabelle wird nachtraeglich berichtigt: der gespeicherte Lauf bleibt trotzdem wiederholbar
    conn.execute("UPDATE candles SET close = close * 2, high = high * 2 WHERE market = 'BTC/EUR'")
    conn.commit()
    report = rerun(conn, ev.run_id, guard=guard, ctx=CTX)
    assert report.matches and report.new_checksum == report.original_checksum and report.environment_changes == []
    assert "ERGEBNIS IDENTISCH" in report.render()
    new = run_row(conn, report.new_run_id)
    assert (new["rerun_of"], new["matches"], new["eligible"]) == (ev.run_id, True, False)
    assert "Wiederholungslauf" in new["ineligible_reason"]
    assert new["dataset_ids_json"] == run_row(conn, ev.run_id)["dataset_ids_json"]
    # Ein frischer Lauf auf den geaenderten Kerzen ist ein anderer Datenstand und ein anderes Ergebnis
    fresh = evaluate_strategy(conn, lambda: VolatilityFilter(factory()()), load_dataset(research, "bitvavo", MARKETS, "1d", guard),
                              COSTS, fx=fx, ctx=CTX, lookahead_cuts=0)
    assert run_row(conn, fresh.run_id)["data_checksum"] != new["data_checksum"]
    assert run_row(conn, fresh.run_id)["result_checksum"] != new["result_checksum"]


def test_rerun_reports_a_changed_result_and_a_changed_environment(conn, monkeypatch, clean_git):
    data = synthetic(exchange="bitvavo")
    ev = evaluate_strategy(conn, factory(), data, COSTS, ctx=CTX)
    # Der Code der Engine aendert sich (hier: andere Ausfuehrungspreise) und der Commit auch
    import trady.research.engine as engine
    original = engine.market_fill_price
    monkeypatch.setattr(engine, "market_fill_price", lambda ref, buy, costs: original(ref, buy, costs) * D("1.001"))
    monkeypatch.setattr(runs, "_git", lambda: ("c" * 40, True))
    monkeypatch.setenv("TRADY_IMAGE", "trady:test")
    report = rerun(conn, ev.run_id, ctx=CTX)
    assert not report.matches and report.new_checksum != report.original_checksum
    text = report.render()
    assert "ERGEBNIS WEICHT AB" in text and "git_commit: damals " + "a" * 40 in text and "docker_image" in text
    assert run_row(conn, report.new_run_id)["matches"] is False
    audit_row = conn.execute("SELECT payload_json FROM audit_log WHERE event = 'backtest_rerun'").fetchone()
    assert json.loads(audit_row[0])["matches"] is False


def test_rerun_of_walkforward_reproduces_the_chained_result(conn, clean_git):
    measure(conn)
    data = synthetic(1100, exchange="bitvavo")
    grid = [{"fast": 10, "slow": 40}, {"fast": 20, "slow": 60}]
    wf = walk_forward(conn, get_strategy("sma_trend"), MARKETS, data, COSTS, grid=grid, train_bars=400, test_bars=150,
                      wrap=lambda s: VolatilityFilter(s), ctx=CTX)
    row = run_row(conn, wf.run_id)
    assert row["kind"] == "walkforward" and row["eligible"] is True and row["data_level"] == "venue"
    assert json.loads(row["spec_json"])["walkforward"]["grid"] == grid
    assert f"trady rerun {wf.run_id}" in wf.render() and "Datenebene: Handelsplatzdaten" in wf.render()
    report = rerun(conn, wf.run_id, ctx=CTX)
    assert report.matches, report.render()
    assert conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0] == 3      # die Wiederholung zaehlt nicht als Versuch


def test_exam_run_is_stored_and_its_rerun_needs_and_logs_a_grant(conn, clean_git):
    store = CandleStore(conn, full_access="ingest")
    src = SyntheticSource(start=T0, end=T0 + 1200 * DAY, seed=5, max_limit=5000)
    for m in ["BTC/USDC", "USDC/EUR"]:
        store.upsert("bitvavo", m, "1d", src.fetch_candles(m, "1d", T0, 5000))
    guard = HoldoutGuard(conn)
    research = CandleStore(conn)
    load_dataset(research, "bitvavo", ["BTC/USDC"], "1d", guard)            # schreibt die Grenze fest
    cls = get_strategy("sma_trend")
    ev = final_exam(conn, research, guard, "bitvavo", cls, ["BTC/USDC"], {"fast": 10, "slow": 40}, "1d", COSTS,
                    fx_market="USDC/EUR", ctx=CTX)
    row = run_row(conn, ev.run_id)
    assert (row["kind"], row["segment"], row["data_level"]) == ("holdout", "holdout", "research")   # swing handelt Euro, nicht USDC
    assert "Rendite in USDC:" in ev.render() and "in Euro:" in ev.render()
    with pytest.raises(ValueError, match="nur mit HoldoutGuard"):
        rerun(conn, ev.run_id, ctx=CTX)
    before = conn.execute("SELECT COUNT(*) FROM holdout_access_log WHERE purpose = 'rerun' AND allowed").fetchone()[0]
    report = rerun(conn, ev.run_id, guard=guard, ctx=CTX)
    assert report.matches
    assert conn.execute("SELECT COUNT(*) FROM holdout_access_log WHERE purpose = 'rerun' AND allowed").fetchone()[0] == before + 1
    assert guard.exams_so_far() == 1                                        # die Wiederholung ist keine neue Pruefung


def test_usdc_result_is_reported_in_usdc_and_in_euro(conn):
    data = synthetic(400, markets=["BTC/USDC"])
    rate = [Candle(T0 + i * DAY, 1, 1, 1, D("0.90") + D(i) / 4000, 1) for i in range(400)]     # USDC wird in Euro teurer
    fx = FxSeries(rate, "1d")
    buy_hold = get_strategy("buy_and_hold")
    res = run_backtest(buy_hold(["BTC/USDC"]), data, CostModel.free(), fx=fx)
    in_usdc = res.equity_quote[-1][1] / res.initial_quote - 1
    in_eur = res.final_equity / res.initial_capital - 1
    assert res.quote == "USDC" and res.return_quote == in_usdc
    first, last = data.candles["BTC/USDC"][1].open, data.candles["BTC/USDC"][-1].close
    assert in_usdc == pytest.approx(last / first - 1, rel=D("1e-12"))
    fx_gain = fx.rate_at(res.end) / fx.rate_at(T0)
    assert in_eur == pytest.approx((1 + in_usdc) * fx_gain - 1, rel=D("1e-12")) and in_eur != in_usdc
    eur = run_backtest(get_strategy("buy_and_hold")(["BTC/EUR"]), synthetic(400, markets=["BTC/EUR"]), CostModel.free())
    assert eur.quote == "EUR" and eur.return_quote == eur.final_equity / eur.initial_capital - 1


def test_recipe_round_trip():
    plain = get_strategy("sma_trend")(MARKETS, fast=7, slow=33, order_type="limit")
    wrapped = VolatilityFilter(plain, max_atr=0.2)
    for strategy in (plain, wrapped):
        again = build_from_recipe(json.loads(json.dumps(strategy.recipe())))
        assert type(again) is type(strategy) and again.variant_key == strategy.variant_key
        assert again.order_type is strategy.order_type and again.markets == strategy.markets
    assert runs.strategy_version(plain) != runs.strategy_version(wrapped)
    assert runs.strategy_version(plain) == runs.strategy_version(get_strategy("sma_trend")(MARKETS, fast=7, slow=33, order_type="limit"))


def test_environment_without_git_uses_commit_from_build_or_counts_as_dirty(monkeypatch, tmp_path):
    monkeypatch.setattr(runs, "ROOT", tmp_path)
    monkeypatch.delenv("TRADY_COMMIT", raising=False)
    assert runs._git() == (runs.UNKNOWN, True)
    assert runs.environment()["lockfile_checksum"] == runs.UNKNOWN
    monkeypatch.setenv("TRADY_COMMIT", "abc123")
    assert runs._git() == ("abc123", False)
    monkeypatch.setenv("TRADY_COMMIT", "abc123-dirty")
    assert runs._git() == ("abc123-dirty", True)


def test_real_git_state_is_read():
    commit, dirty = runs._git()
    assert len(commit) == 40 and isinstance(dirty, bool)


# --- Kommandozeile --------------------------------------------------------------

def test_cli_backtest_then_rerun(conn, capsys, monkeypatch, clean_git):
    monkeypatch.setenv("TRADY_ENV", "dev")
    assert cli.main(["--synthetic", "download", "--timeframes", "1d", "--quotes", "EUR", "--years", "4"]) == 0
    assert cli.main(["--synthetic", "backtest", "sma_trend", "--timeframe", "1d", "--quote", "EUR"]) == 0
    out = capsys.readouterr().out
    assert "Datenebene: TESTDATEN (synthetisch)" in out and "zaehlt NICHT fuer Freigaben (Testdaten)" in out
    run_id = conn.execute("SELECT MAX(id) FROM backtest_runs").fetchone()[0]
    assert cli.main(["rerun", str(run_id)]) == 0
    assert "ERGEBNIS IDENTISCH" in capsys.readouterr().out
    assert cli.main(["rerun", "99999"]) == 2
    assert "gibt es nicht" in capsys.readouterr().out
    assert cli.main(["runs"]) == 0
    listing = capsys.readouterr().out
    assert f"Wiederholung von {run_id} (identisch)" in listing and "zaehlt nicht: Testdaten" in listing


def test_venue_result_says_when_spread_is_assumed_not_measured(conn, clean_git):
    """P1-F11: Ohne eine Woche Spread-Messung steht am Ergebnis, dass Spread und Tiefe nur angenommen sind."""
    data = synthetic(exchange="bitvavo")
    ev = evaluate_strategy(conn, factory(), data, COSTS, ctx=CTX)
    assert ev.data_level == "venue" and any("ANGENOMMEN" in n for n in ev.data_notes)
    assert not ev.eligible and "Spread und Tiefe nicht gemessen" in ev.ineligible_reason       # zaehlt nicht fuer Freigaben
    for market in MARKETS:                                # acht Tage Messung, eine Probe je Tag und Markt
        for ts in range(0, 8 * 86_400_000, 86_400_000):
            conn.execute("INSERT INTO spread_samples (exchange, market, ts, bid, ask, depth_json) VALUES (?, ?, ?, 1, 2, '{}')",
                         ("bitvavo", market, ts))
    conn.commit()
    ev = evaluate_strategy(conn, factory(), data, COSTS, ctx=CTX)
    assert not any("ANGENOMMEN" in n for n in ev.data_notes)


def test_rerun_matches_when_stored_candles_carry_trailing_zeros(conn, clean_git):
    """Offener Punkt 47: Kraken-Kerzen liegen als 8730.0 im Speicher, im abgelegten Datensatz als 8730."""
    from dataclasses import replace

    from trady.core.money import canon

    store = CandleStore(conn, full_access="ingest")
    src = SyntheticSource(start=T0, end=T0 + 900 * DAY, seed=5, max_limit=5000)
    for m in MARKETS:
        padded = [replace(c, open=D(f"{c.open:.2f}000"), high=D(f"{c.high:.2f}000"), low=D(f"{c.low:.2f}000"),
                          close=D(f"{c.close:.2f}000"), volume=D(f"{c.volume:.2f}000"))
                  for c in src.fetch_candles(m, "1d", T0, 5000)]
        store.upsert("kraken", m, "1d", padded)
    stored = conn.execute("SELECT close::text FROM candles WHERE exchange = 'kraken' LIMIT 1").fetchone()[0]
    assert stored.endswith("0")                                           # Schreibweise mit Nullen am Ende liegt vor
    guard = HoldoutGuard(conn)
    data = load_dataset(CandleStore(conn), "kraken", MARKETS, "1d", guard)
    assert all(str(c.close) == str(canon(c.close)) for c in data.candles[MARKETS[0]])
    ev = evaluate_strategy(conn, factory(), data, COSTS, ctx=CTX)
    report = rerun(conn, ev.run_id, guard=guard, ctx=CTX)
    assert report.matches and report.new_checksum == report.original_checksum
