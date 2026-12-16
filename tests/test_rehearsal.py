"""Generalprobe (apps/rehearsal.py): der ganze Paper-Betrieb im Zeitraffer mit Stoerfaellen, hier auf
synthetischen Kerzen. Der Lauf auf echten Kerzen steht in docs/GENERALPROBE.md."""

import random
import uuid
from decimal import Decimal

import pytest

from trady.core import db
from trady.core.models import Candle
from trady.intelligence.sources import SourceError
from trady.apps.rehearsal import (DAY, HOUR, Plan, Rehearsal, RehearsalError, ReplayWorld, crash, load_candles,
                                      report_markdown)

T = 1_700_006_400_000 // DAY * DAY          # Mitternacht UTC
MARKETS = {"BTC/EUR": Decimal("50000"), "ETH/EUR": Decimal("2000"), "XRP/EUR": Decimal("0.5")}
WARM_DAYS = 260
RUN_DAYS = 16


def hourly(start_price: Decimal, hours: int, seed: int) -> list[Candle]:
    rng = random.Random(seed)
    out, price = [], start_price
    for i in range(hours):
        step = Decimal(rng.randint(-150, 152)) / 10000
        close = (price * (1 + step)).quantize(Decimal("0.0001"))
        high = max(price, close) * Decimal("1.003")
        low = min(price, close) * Decimal("0.997")
        out.append(Candle(T + i * HOUR, price, high.quantize(Decimal("0.0001")), low.quantize(Decimal("0.0001")), close,
                          Decimal(rng.randint(1, 100))))
        price = close
    return out


def daily(hours: list[Candle]) -> list[Candle]:
    out = []
    for k in range(0, len(hours) // 24 * 24, 24):
        day = hours[k:k + 24]
        out.append(Candle(day[0].ts, day[0].open, max(c.high for c in day), min(c.low for c in day), day[-1].close,
                          sum(c.volume for c in day)))
    return out


@pytest.fixture
def source(database):
    """Quelle wie die Datenbank mit den gespeicherten Kerzen: Stunden- und Tageskerzen, Holdout dahinter."""
    conn = db.connect()
    hours = (WARM_DAYS + RUN_DAYS + 2) * 24
    rows = []
    for seed, (market, price) in enumerate(MARKETS.items()):
        h = hourly(price, hours, seed)
        for tf, series in (("1h", h), ("1d", daily(h))):
            rows += [("bitvavo", market, tf, c.ts, c.open, c.high, c.low, c.close, c.volume) for c in series]
    conn.executemany("INSERT INTO candles (exchange, market, timeframe, ts, open, high, low, close, volume)"
                     " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    holdout = T + (WARM_DAYS + RUN_DAYS + 1) * DAY
    conn.execute("INSERT INTO holdout_sets (generation, ts_from, ts_to, created_ts) VALUES (1, ?, ?, ?)",
                 (holdout, holdout + 100 * DAY, T))
    conn.commit()
    conn.close()
    return database


def test_the_holdout_is_never_loaded(source):
    end_ok = T + (WARM_DAYS + RUN_DAYS + 1) * DAY
    assert load_candles(source, "bitvavo", ["BTC/EUR"], ["1d"], T, end_ok)
    with pytest.raises(RehearsalError, match="unberuehrten"):
        load_candles(source, "bitvavo", ["BTC/EUR"], ["1d"], T, end_ok + HOUR)


def test_the_world_serves_only_closed_candles_and_can_fail():
    hours = hourly(Decimal("100"), 48, 1)
    world = ReplayWorld("bitvavo", {("BTC/EUR", "1h"): hours}, T + 10 * HOUR + 30_000)
    got = world.fetch_candles("BTC/EUR", "1h", T, 100)
    assert [c.ts for c in got] == [T + i * HOUR for i in range(10)]             # die laufende Kerze fehlt
    assert world.fetch_prices(["BTC/EUR"]) == {"BTC/EUR": hours[10].open}        # Kurs = Eroeffnung der laufenden Kerze
    world.delays[("BTC/EUR", "1h", T + 9 * HOUR)] = 20 * 60_000
    assert world.fetch_candles("BTC/EUR", "1h", T, 100)[-1].ts == T + 8 * HOUR  # verspaetete Kerze noch nicht da
    world.outages.append((T + 10 * HOUR, T + 11 * HOUR))
    with pytest.raises(SourceError):
        world.fetch_candles("BTC/EUR", "1h", T, 100)
    with pytest.raises(SourceError):
        world.fetch_prices(["BTC/EUR"])


def test_a_crash_changes_hour_and_day_alike():
    hours = hourly(Decimal("100"), 48, 2)
    candles = {("BTC/EUR", "1h"): list(hours), ("BTC/EUR", "1d"): daily(hours)}
    crash(candles, "BTC/EUR", T + 30 * HOUR, Decimal("0.30"))
    bar = candles[("BTC/EUR", "1h")][30]
    assert bar.low == hours[30].open * Decimal("0.70")
    assert candles[("BTC/EUR", "1h")][31].open == bar.close                       # naechste Stunde oeffnet am Schluss
    assert candles[("BTC/EUR", "1d")][1].low == bar.low


def test_generalprobe_runs_the_whole_system_through_all_disturbances(source, pg_admin_url):
    start = T + WARM_DAYS * DAY
    plan = Plan(outage_day=1, late_day=2, restart_day=3, db_loss_day=6, backup_day=7, telegram_day=8, pause_day=9,
                pause_days=2, crash_day=12)
    rehearsal = Rehearsal(admin_url=pg_admin_url, source_url=source, start=start, end=start + RUN_DAYS * DAY, plan=plan,
                          hang_seconds=0.2, agent_wait=10.0, warm_days=WARM_DAYS, name=f"t_probe_{uuid.uuid4().hex[:8]}",
                          log=lambda line: None)
    try:
        res = rehearsal.run()
    finally:
        rehearsal.drop_databases()

    assert res.findings == [], res.findings
    kinds = {e.kind for e in res.events}
    assert {"start", "stoerfall", "absturz", "neustart", "abbruch", "sicherung", "notabschaltung", "freigabe"} <= kinds
    assert not [e for e in res.events if e.kind == "neustart" and "ohne Abweichung" not in e.detail]
    c = res.checks
    assert c["after_stop"]["open_positions"] == 0 and set(c["after_stop"]["balances"]) <= {"EUR"}
    assert c["duplicate_client_order_ids"] == 0 and c["reconcile_before_stop"] == []
    assert c["dashboard"] and set(c["dashboard"].values()) == {200}
    assert c["audit"].get("telegram_foreign_chat") == 1                       # fremder /stop: ignoriert, protokolliert
    assert [t for _, t in res.watchdog if "meldet sich nicht" in t] and [t for _, t in res.watchdog if "wieder" in t]
    assert sum(t.get("paper", 0) for t in res.trades.values()) > 0             # es wurde gehandelt und verglichen
    assert sum(t.get("exact", 0) for t in res.trades.values()) > 0
    assert c["agents"] and c["journal_with_opinion"] > 0                      # Agenten urteilen, ohne Wirkung
    assert res.agent_late == 0
    text = report_markdown(res)
    assert "## Befunde" in text and "- keine" in text


# --- T2-F03: erklaert ist nur, was der Stoerfall wirklich erzeugen kann ------------------------------------

def _bare(**kw):
    return Rehearsal(admin_url="postgresql://x/y", source_url="postgresql://x/z", start=T, end=T + 360 * DAY,
                     log=lambda line: None, **kw)


def test_t2_f03_a_trade_that_merely_spans_a_disturbance_is_not_explained():
    """Vorher erklaerte jeder Stoerfall jeden Trade, dessen Laufzeit ihn beruehrte, in jedem Markt: ein Tages-Trade
    ueber 35 Tage mit falschem Preis galt durch eine 20 Minuten verspaetete Stundenkerze als erklaert."""
    r = _bare()
    outage = (T + 30 * DAY, T + 30 * DAY + 8 * HOUR, "Boerse 8 Stunden weg")
    r.windows.append(outage)
    entry, exit_ = T + 20 * DAY, T + 55 * DAY                       # laeuft ueber den Ausfall hinweg
    assert r._downtime_at([entry], DAY) is None and r._downtime_at([exit_], DAY) is None
    assert r._downtime_at([entry, exit_], DAY) is None
    # erklaert ist nur eine Ausfuehrung IM Ausfall oder in der Kerze danach
    assert r._downtime_at([T + 30 * DAY], DAY) == "Ausfallzeit: Boerse 8 Stunden weg"
    assert r._downtime_at([T + 31 * DAY + 8 * HOUR], DAY) is not None
    assert r._downtime_at([T + 31 * DAY + 9 * HOUR], DAY) is None
    assert r._downtime_at([T + 30 * DAY + 9 * HOUR], HOUR) is not None        # Stundenstrategie: eine Stunde danach
    assert r._downtime_at([T + 30 * DAY + 10 * HOUR], HOUR) is None


def test_t2_f03_the_late_candle_explains_nothing(source, pg_admin_url):
    """Die verspaetete Kerze bekommt kein Fenster mehr, und ein voller Lauf bleibt trotzdem ohne Befund: was sie
    bewirkt (Zeit innerhalb der Kerze), laesst der Vergleich ohnehin zu."""
    start = T + WARM_DAYS * DAY
    plan = Plan(outage_day=100, late_day=2, restart_day=100, db_loss_day=100, backup_day=100, telegram_day=100,
                pause_day=100, crash_day=12)
    rehearsal = Rehearsal(admin_url=pg_admin_url, source_url=source, start=start, end=start + RUN_DAYS * DAY, plan=plan,
                          hang_seconds=0.05, agent_wait=10.0, warm_days=WARM_DAYS, name=f"t_probe_{uuid.uuid4().hex[:8]}",
                          strategies=["rsi_reversion"], log=lambda line: None)
    try:
        res = rehearsal.run()
    finally:
        rehearsal.drop_databases()
    assert not [w for w in rehearsal.windows if "Kerze" in w[2]]
    assert [e for e in res.events if "zu spaet" in e.detail]
    assert res.findings == [], res.findings
    t = res.trades["rsi_reversion"]
    # Eine Strategie allein: auch die Menge jedes Trades ist exakt die des Backtests, nichts musste erklaert werden
    assert list(res.trades) == ["rsi_reversion"] and t["qty_strict"]
    assert t["paper"] == t["backtest"] == t["exact"] > 5 and t["exact_other_qty"] == 0
    assert t["explained"] == [] and t["open_paper"] == t["open_backtest"]


def test_t2_f03_unknown_strategies_are_refused():
    with pytest.raises(RehearsalError, match="Strategien"):
        _bare(strategies=["gibt_es_nicht"])
    with pytest.raises(RehearsalError, match="Strategien"):
        _bare(strategies=[])
