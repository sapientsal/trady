from decimal import Decimal as D
import pytest

from trady.core import db
from trady.core.config import load_config
from trady.core.models import Side
from trady.trading.risk.limits import RiskLimitError, load_limits, seed_limits, set_limit
from trady.trading.risk.manager import OrderIntent, RiskContext, RiskManager

HOUR = 3_600_000
DAY = 86_400_000
TS = 20_000 * DAY + 10 * HOUR


@pytest.fixture
def conn():
    c = db.connect()
    seed_limits(c, load_config())
    return c


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def rm(conn):
    alerts = []
    manager = RiskManager(conn, clock=Clock(), on_alert=alerts.append)
    manager.alerts = alerts
    return manager


def buy(qty=1.0, price=100.0, pot="swing", ts=TS, market="BTC/EUR"):
    return OrderIntent(pot, "sma_trend", market, Side.BUY, qty, price, ts, "test")


def sell(qty=1.0, price=100.0, pot="swing", ts=TS):
    return OrderIntent(pot, "sma_trend", "BTC/EUR", Side.SELL, qty, price, ts, "test")


def ctx(**kw):
    base = dict(pot_equity=1000.0, pot_equity_day_start=1000.0, total_equity=1000.0, initial_capital=1000.0,
                position_value=0.0, data_age_ms=0, candle_ms=HOUR)
    base.update(kw)
    return RiskContext(**base)


# --- Grenzen ---------------------------------------------------------------

def test_limits_are_seeded_once_from_config(conn):
    limits = load_limits(conn)
    assert limits.total_loss_pct == D("0.30")
    assert limits.pots["swing"].daily_loss_pct == D("0.05") and limits.pots["daytrading"].daily_loss_pct == D("0.03")
    assert limits.pots["daytrading"].max_trades_per_day == 10 and limits.pots["swing"].max_trades_per_day is None
    # Day Trading pausiert (Entscheidung des Nutzers vom 09.12.2026): Topf 0, der Rest bleibt Reserve
    assert limits.pots["swing"].capital_share == D("0.70") and limits.pots["daytrading"].capital_share == 0
    assert seed_limits(conn, load_config()) is False        # zweites Mal aendert nichts


def test_no_trading_without_limits():
    empty = db.connect()
    with pytest.raises(RiskLimitError):
        RiskManager(empty)


@pytest.mark.parametrize("actor", ["bot", "system", "agent", "strategy", "learning", "BOT", "", "research-agent", "test", "pruefer",
                                   "Admin", "admin ", "admin (agent)"])
def test_bot_can_never_change_limits(conn, actor):
    with pytest.raises(RiskLimitError):
        set_limit(conn, "swing", "max_position_pct", 0.9, actor=actor)
    assert load_limits(conn).pots["swing"].max_position_pct == D("0.20")


def test_human_change_is_validated_logged_and_effective_immediately(conn, rm):
    set_limit(conn, "swing", "max_position_pct", 0.25, actor="admin")
    assert rm.limits.pots["swing"].max_position_pct == D("0.25")
    row = conn.execute("SELECT actor, payload_json FROM audit_log WHERE event = 'risk_limit_changed'").fetchone()
    assert row[0] == "admin" and '"old": "0.2"' in row[1] and '"new": "0.25"' in row[1]
    for bad in (("swing", "max_position_pct", 1.5), ("swing", "gibt_es_nicht", 1), ("mond", "daily_loss_pct", 0.1),
                ("global", "total_loss_pct", -0.1)):
        with pytest.raises(ValueError):
            set_limit(conn, *bad, actor="admin")


# --- Positionsgroesse -------------------------------------------------------

def test_position_size_is_capped_at_limit(rm, conn):
    d = rm.check(buy(qty=5.0), ctx())                 # will 500 von 1000, erlaubt sind 20 %
    assert d.approved and d.qty == pytest.approx(2.0) and d.reduced
    assert rm.check(buy(qty=1.5), ctx()).reasons == ()    # 150 passt: unveraendert
    d = rm.check(buy(qty=1.0), ctx(position_value=150.0))
    assert d.qty == pytest.approx(0.5)                # nur noch 50 Platz
    d = rm.check(buy(qty=1.0), ctx(position_value=200.0))
    assert not d.approved
    events = [r[0] for r in conn.execute("SELECT event FROM audit_log WHERE actor = 'risk_manager'")]
    assert events == ["risk_reduced", "risk_reduced", "risk_rejected"]


def test_high_volatility_shrinks_positions(rm):
    calm = rm.check(buy(qty=5.0), ctx(atr_rel=0.03))
    wild = rm.check(buy(qty=5.0), ctx(atr_rel=0.10))
    assert calm.qty == pytest.approx(2.0)
    assert wild.qty == pytest.approx(1.0)             # doppelte Schwankung: halbe Obergrenze
    assert any("Schwankung" in r for r in wild.reasons)


# --- Verlustgrenzen ---------------------------------------------------------

def test_daily_loss_stops_the_pot_until_next_day(rm):
    assert rm.check(buy(), ctx(pot_equity=951.0)).approved          # -4,9 %: noch erlaubt
    d = rm.check(buy(), ctx(pot_equity=950.0))                      # -5 %: Stopp
    assert not d.approved and "Tagesverlust" in d.reasons[0]
    assert rm.day_stopped("swing", TS) and rm.alerts
    # auch wenn der Topf sich erholt: heute kein Kauf mehr
    assert not rm.check(buy(), ctx(pot_equity=1000.0)).approved
    # Verkaufen bleibt erlaubt, der andere Topf ist nicht betroffen
    assert rm.check(sell(), ctx(pot_equity=950.0)).approved
    assert rm.check(buy(pot="daytrading"), ctx()).approved
    # naechster Tag: wieder frei
    assert rm.check(buy(ts=TS + DAY), ctx()).approved


def test_daytrading_pot_stops_at_three_percent_and_counts_trades(rm):
    assert not rm.check(buy(pot="daytrading"), ctx(pot_equity=970.0)).approved
    d = rm.check(buy(pot="daytrading", ts=TS + DAY), ctx(trades_today=10))
    assert not d.approved and "Maximal 10 Trades" in d.reasons[0]
    assert rm.check(buy(pot="daytrading", ts=TS + DAY), ctx(trades_today=9)).approved
    assert rm.check(buy(pot="swing", ts=TS + DAY), ctx(trades_today=500)).approved   # Swing hat kein Tageslimit


def test_total_loss_stops_everything_and_survives_restart(rm, conn):
    d = rm.check(buy(), ctx(total_equity=700.0))
    assert not d.approved and rm.killed and "Gesamtverlust" in rm.kill_reason
    assert not rm.check(buy(pot="daytrading", ts=TS + 5 * DAY), ctx()).approved      # ohne Ausnahme, auch Tage spaeter
    restarted = RiskManager(conn)
    assert restarted.killed and not restarted.check(buy(), ctx()).approved
    assert restarted.check(sell(), ctx()).approved                                   # raus darf man immer


def test_only_a_human_can_reset_the_kill_switch(rm):
    assert rm.activate_kill_switch("Knopf gedrueckt", actor="admin")
    assert rm.activate_kill_switch("nochmal") is False
    with pytest.raises(RiskLimitError):
        rm.reset_kill_switch("bot")
    assert rm.killed
    rm.reset_kill_switch("admin")
    assert not rm.killed and rm.check(buy(), ctx()).approved
    assert rm.status(TS) == {"killed": False, "kill_reason": None, "day_stops": []}


# --- Technische Sicherungen -------------------------------------------------

def test_no_buy_on_stale_data_connection_error_or_price_jump(rm):
    assert rm.check(buy(), ctx(data_age_ms=2 * HOUR)).approved
    stale = rm.check(buy(), ctx(data_age_ms=2 * HOUR + 1))
    assert not stale.approved and "veraltet" in stale.reasons[0]
    off = rm.check(buy(), ctx(connection_ok=False))
    assert not off.approved and "Verbindungsfehler" in off.reasons[0]
    assert rm.check(sell(), ctx(connection_ok=False)).approved          # Verkaeufe bauen Risiko ab: nie blockiert
    for jump in (0.2, -0.2):
        d = rm.check(buy(), ctx(last_return=jump))
        assert not d.approved and "Kurssprung" in d.reasons[0]
    assert rm.check(sell(), ctx(last_return=-0.5, data_age_ms=99 * HOUR)).approved


def test_invalid_orders_are_rejected(rm):
    assert not rm.check(buy(qty=0), ctx()).approved
    assert not rm.check(buy(price=-1), ctx()).approved
    assert not rm.check(buy(pot="mond"), ctx()).approved


def test_order_storm_trips_the_kill_switch(rm):
    for _ in range(10):
        assert rm.check(buy(qty=0.1), ctx()).approved
    d = rm.check(buy(qty=0.1), ctx())
    assert not d.approved and rm.killed and "Order-Sturm" in rm.kill_reason
    assert not rm.check(sell(), ctx()).approved                 # normale Orders: alles gestoppt
    assert rm.check(sell(), ctx(), emergency=True).approved     # Positionen schliessen geht trotzdem
    with pytest.raises(ValueError):
        rm.check(buy(), ctx(), emergency=True)


def test_order_counter_forgets_after_a_minute(rm):
    for _ in range(10):
        rm.check(buy(qty=0.1), ctx())
    rm._clock.t += 61
    assert rm.check(buy(qty=0.1), ctx()).approved and not rm.killed
