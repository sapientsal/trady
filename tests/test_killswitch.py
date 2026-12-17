"""Notabschaltung nach Bauplan V1.1 final, H, gegen die simulierte Boerse.

Stufe Pause: keine neuen Orders, Einstiegs-Orders storniert, Positionen und Stops bleiben.
Stufe Glattstellen in fester Reihenfolge 1 bis 6, mit den Fehlerfaellen: Boerse nicht erreichbar, Verkauf
gescheitert, Verkauf teilweise, Handelsprozess gibt die Warteschlange nicht frei.
"""

from decimal import Decimal as D

import pytest

from trady.core import db
from trady.core.models import Side
from trady.trading.exchange.base import MarketInfo
from trady.trading.exchange.simulated import SimulatedExchange
from trady.trading.killswitch import KillSwitch
from trady.trading.osm import OrderSpec, OrderStateManager, StopFlags

M, E = "BTC/EUR", "ETH/EUR"


class Clock:
    def __init__(self):
        self.now = 1_796_601_600_000

    def __call__(self):
        return self.now


@pytest.fixture
def venue():
    clock = Clock()
    x = SimulatedExchange(balances={"EUR": 10_000}, slippage="0", clock=clock,
                          market_info={M: MarketInfo(M, min_notional="5", min_qty="0.0001"),
                                       E: MarketInfo(E, min_notional="5", min_qty="0.001")})
    x.set_price(M, 100)
    x.set_price(E, 50)
    x.clock = clock
    return x


class Alarm(list):
    def __call__(self, text):
        self.append(text)


def setup(conn, venue):
    alarm, slept = Alarm(), []

    def sleep(seconds):
        slept.append(seconds)
        venue.clock.now += int(seconds * 1000)

    osm = OrderStateManager(conn, venue, mode="dev", operator_id=7, clock=venue.clock, alert=alarm,
                            max_orders_per_minute=10)
    ks = KillSwitch(osm, quote="EUR", actor="admin", alert=alarm, sleep=sleep, price=venue.price,
                    quiet_ms=3_000, poll_ms=1_000, takeover_ms=5_000)
    return osm, ks, alarm, slept


def open_position(osm, market=M, qty="1", stop="90", strategy="sma_trend"):
    osm.submit(OrderSpec(strategy, market, Side.BUY, "market", "entry", f"e-{market}", qty=D(qty)))
    osm.process()
    sid = osm.submit(OrderSpec(strategy, market, Side.SELL, "stopLoss", "stop", f"s-{market}", qty=D(qty),
                               trigger_price=D(stop)))
    osm.process()
    return sid


def state(conn, oid):
    return conn.execute("SELECT state FROM osm_orders WHERE id = ?", (oid,)).fetchone()[0]


def steps(conn, run_id):
    return conn.execute("SELECT step, ok, market, detail FROM flatten_steps WHERE run_id = ? ORDER BY id",
                        (run_id,)).fetchall()


def run_status(conn, run_id):
    return conn.execute("SELECT status, finished_ts FROM flatten_runs WHERE id = ?", (run_id,)).fetchone()


# --- Stufe Pause ----------------------------------------------------------------------------

def test_pause_cancels_entries_keeps_positions_and_stops(conn, venue):
    osm, ks, alarm, _ = setup(conn, venue)
    sid = open_position(osm)
    entry = osm.submit(OrderSpec("breakout", E, Side.BUY, "limit", "entry", "lim", qty=D("1"), limit_price=D("40")))
    osm.process()
    waiting = osm.submit(OrderSpec("breakout", E, Side.BUY, "market", "entry", "wartet", qty=D("1")))
    assert state(conn, entry) == "acknowledged"
    done = ks.pause("Test")
    assert set(done) == {entry, waiting}
    assert state(conn, entry) == "cancelled" and state(conn, waiting) == "cancelled"
    assert state(conn, sid) == "acknowledged"                       # Stop bleibt
    assert venue.balances()["BTC"] == D("1")                         # Position bleibt
    assert StopFlags(conn).level() == "pause"
    later = osm.submit(OrderSpec("breakout", E, Side.BUY, "market", "entry", "danach", qty=D("1")))
    assert osm.process() == 0 and state(conn, later) == "cancelled"   # keine neuen Orders: verworfen, nicht nachgeholt (P3-F05)
    assert any("Pause" in a for a in alarm)


# --- Stufe Glattstellen: Normalfall -----------------------------------------------------------

def test_flatten_runs_the_six_steps_in_order_and_confirms(conn, venue):
    osm, ks, alarm, _ = setup(conn, venue)
    sid = open_position(osm)
    open_position(osm, market=E, qty="2", stop="45", strategy="breakout")
    result = ks.flatten("Test")
    assert result.status == "confirmed" and result.remaining == {}
    assert StopFlags(conn).level() == "flatten"
    order = [s[0] for s in steps(conn, result.run_id)]
    assert order == sorted(order) and order[0] == 1 and order[-1] == 6
    assert {1, 2, 3, 4, 5, 6} == set(order)
    assert state(conn, sid) == "cancelled"
    bal = venue.balances()
    assert "BTC" not in bal and "ETH" not in bal
    status, finished = run_status(conn, result.run_id)
    assert status == "confirmed" and finished is not None
    assert alarm[-1] == "Glattstellung bestaetigt."


def test_stop_is_cancelled_immediately_before_the_sale_of_its_market(conn, venue):
    osm, ks, _, _ = setup(conn, venue)
    open_position(osm)
    open_position(osm, market=E, qty="2", stop="45", strategy="breakout")
    venue.calls.clear()
    ks.flatten("Test")
    seq = [c for c in venue.calls if c[0] in ("cancel", "place")]
    # je Markt: erst der Stop storniert, direkt danach verkauft; nicht alle Stops auf einmal am Anfang
    assert seq == [("cancel", M), ("place", M), ("cancel", E), ("place", E)]


def test_step_three_cancels_open_orders_until_quiet_even_unknown_ones(conn, venue):
    osm, ks, _, slept = setup(conn, venue)
    open_position(osm)
    lim = osm.submit(OrderSpec("breakout", M, Side.BUY, "limit", "entry", "lim", qty=D("1"), limit_price=D("80")))
    osm.process()
    # Order an der Boerse, die der Bot nicht kennt (z. B. von Hand in der App gesetzt)
    venue.place(M, Side.BUY, "limit", client_order_id="00000000-0000-4000-8000-000000000001", operator_id=7,
                amount=D("1"), price=D("70"))
    result = ks.flatten("Test")
    assert result.status == "confirmed"
    assert state(conn, lim) == "cancelled"
    assert venue.open_orders(M) == []
    quiet = [s for s in steps(conn, result.run_id) if s[0] == 3 and "keine offene Order" in s[3]]
    assert len(quiet) == 1
    assert sum(slept) >= 3                                          # mindestens einige Sekunden Ruhe abgewartet


def test_holdings_come_from_the_exchange_not_the_database(conn, venue):
    osm, ks, _, _ = setup(conn, venue)
    open_position(osm)
    venue.deposit("ETH", "3")                                      # nie ueber den Bot gekauft
    result = ks.flatten("Test")
    assert result.status == "confirmed"
    assert "ETH" not in venue.balances()


def test_dust_below_minimum_counts_as_flat(conn, venue):
    osm, ks, _, _ = setup(conn, venue)
    venue.deposit("BTC", "0.00001")                                # unter Mindestmenge
    venue.deposit("ETH", "0.002")                                  # ueber Mindestmenge, aber nur 0,10 EUR wert
    result = ks.flatten("Test")
    assert result.status == "confirmed"
    assert venue.balances()["BTC"] == D("0.00001")


# --- Fehlerfaelle -------------------------------------------------------------------------

def test_exchange_unreachable_cancels_nothing_and_keeps_stops(conn, venue):
    osm, ks, alarm, _ = setup(conn, venue)
    sid = open_position(osm)
    venue.down = True
    venue.calls.clear()
    result = ks.flatten("Test")
    assert result.status == "waiting_exchange"
    assert not [c for c in venue.calls if c[0] in ("cancel", "place")]
    venue.down = False
    assert state(conn, sid) == "acknowledged" and len(venue.open_orders(M)) == 1
    assert run_status(conn, result.run_id)[0] == "waiting_exchange"
    assert any("nicht erreichbar" in a for a in alarm)


def test_failed_sale_resets_the_stop_and_reports_incomplete(conn, venue):
    osm, ks, alarm, _ = setup(conn, venue)
    open_position(osm)
    venue.fail_next("place", "reject")
    result = ks.flatten("Test")
    assert result.status == "incomplete"
    assert result.remaining == {M: D("1")}
    stops = [o for o in venue.open_orders(M) if o.order_type == "stopLoss"]
    assert len(stops) == 1 and stops[0].trigger_price == D("90") and stops[0].amount == D("1")
    assert any("Glattstellung unvollstaendig" in a and M in a and "Rest 1" in a for a in alarm)
    assert run_status(conn, result.run_id)[0] == "incomplete"


def test_partial_sale_reports_market_and_rest(conn, venue):
    osm, ks, alarm, _ = setup(conn, venue)
    open_position(osm, qty="2")
    venue.partial_next("0.5")
    result = ks.flatten("Test")
    assert result.status == "incomplete" and result.remaining == {M: D("1")}
    stops = [o for o in venue.open_orders(M) if o.order_type == "stopLoss"]
    assert len(stops) == 1 and stops[0].amount == D("1")            # Stop nur noch fuer den Rest
    assert any("Rest 1" in a for a in alarm)


def test_trading_process_holding_the_queue_stops_the_flatten_at_step_two(conn, venue):
    osm, ks, alarm, _ = setup(conn, venue)
    sid = open_position(osm)
    other = db.connect()
    try:
        bot = OrderStateManager(other, venue, mode="dev", operator_id=7, clock=venue.clock, max_orders_per_minute=10)
        with bot.queue():
            result = ks.flatten("Test")
        assert result.status == "incomplete"
        last = steps(conn, result.run_id)[-1]
        assert last[0] == 2 and last[1] is False
        assert state(conn, sid) == "acknowledged"                    # nichts angefasst
        assert StopFlags(conn).level() == "flatten"                  # Kennzeichen steht trotzdem
        assert any("Warteschlange" in a for a in alarm)
    finally:
        other.close()


def test_flatten_until_done_retries_with_growing_delay_and_repeats_alarm(conn, venue):
    osm, ks, alarm, slept = setup(conn, venue)
    open_position(osm)
    venue.down = True
    calls = {"n": 0}
    real = ks.flatten

    def flaky(reason):
        calls["n"] += 1
        if calls["n"] == 3:
            venue.down = False
        return real(reason)

    ks.flatten = flaky
    result = ks.flatten_until_done("Test", first_delay_s=5)
    assert result.status == "confirmed"
    assert [s for s in slept if s >= 5][:2] == [5, 10]
    assert sum("nicht erreichbar" in a for a in alarm) == 2


def test_flatten_until_done_gives_up_loudly(conn, venue):
    osm, ks, alarm, _ = setup(conn, venue)
    open_position(osm)
    venue.down = True
    result = ks.flatten_until_done("Test", max_attempts=3, first_delay_s=1)
    assert result.status == "waiting_exchange"
    assert "NOTFALL" in alarm[-1]
    assert conn.execute("SELECT COUNT(*) FROM flatten_runs").fetchone()[0] == 3


def test_flatten_steps_are_append_only(conn, venue):
    osm, ks, _, _ = setup(conn, venue)
    result = ks.flatten("Test")
    with pytest.raises(db.Error):
        conn.execute("UPDATE flatten_steps SET ok = false WHERE run_id = ?", (result.run_id,))
    conn.rollback()
