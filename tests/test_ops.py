import pytest

from tests.conftest import DAY, T0, make_candles
from trady.core import db
from trady.core.regimes import BEAR, BULL, CHAOS, SIDEWAYS
from trady.core.limiter import RateLimiter
from trady.core import heartbeat
from trady.core.notify import Notifier
from trady.core.strategies.base import TargetTracker
from trady.core.strategies.regime_gate import DEFAULT_PHASES, RegimeGate
from trady.core.strategies.sma_trend import SmaTrend

M = "BTC/EUR"


class FakeTelegram:
    def __init__(self, updates=None, fail=False):
        self.sent, self.updates, self.fail = [], updates or [], fail

    def __call__(self, method, params):
        if self.fail:
            raise ConnectionError("Telegram nicht erreichbar")
        if method == "sendMessage":
            self.sent.append(params)
            return {"ok": True}
        if method == "getUpdates":
            return {"ok": True, "result": [u for u in self.updates if u["update_id"] >= params["offset"]]}
        raise AssertionError(method)


def update(uid, text, chat=42):
    return {"update_id": uid, "message": {"text": text, "chat": {"id": chat}}}


# --- Telegram ----------------------------------------------------------------

def test_notifications_are_stored_and_sent(conn):
    tg = FakeTelegram()
    notify = Notifier(conn, transport=tg, chat_id=42)
    assert notify("trade", "Kauf BTC") is True
    assert tg.sent == [{"chat_id": "42", "text": "[trade] Kauf BTC"}]
    assert tuple(conn.execute("SELECT kind, text, delivered FROM notifications").fetchone()) == ("trade", "Kauf BTC", 1)


def test_without_token_messages_are_only_stored(conn, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    notify = Notifier.from_env(conn)
    assert not notify.enabled and notify("fehler", "x") is False and notify.poll_commands() == []
    assert conn.execute("SELECT delivered FROM notifications").fetchone()[0] == 0


def test_telegram_failure_never_raises(conn):
    notify = Notifier(conn, transport=FakeTelegram(fail=True), chat_id=42)
    assert notify("stopp", "Tageslimit") is False
    row = conn.execute("SELECT delivered, error FROM notifications").fetchone()
    assert row[0] == 0 and "nicht erreichbar" in row[1]
    assert notify.poll_commands() == []


def test_commands_only_from_own_chat_and_never_twice(conn):
    tg = FakeTelegram([update(1, "/stop"), update(2, "/stop", chat=666), update(3, "hallo"), update(4, "/Status@trady_bot x")])
    notify = Notifier(conn, transport=tg, chat_id=42)
    assert notify.poll_commands() == ["/stop", "/status"]
    assert notify.poll_commands() == []                          # schon verarbeitet
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'telegram_foreign_chat'").fetchone()[0] == 1


# --- Lebenszeichen -----------------------------------------------------------

def test_heartbeat_age_and_watchdog(conn):
    now = [1000.0]
    clock = lambda: now[0]
    assert heartbeat.age_seconds(conn, clock=clock) is None and not heartbeat.is_alive(conn, clock=clock)
    pings = []
    heartbeat.beat(conn, clock=clock, ping=lambda: pings.append(1))
    heartbeat.beat(conn, clock=clock, ping=lambda: 1 / 0)          # kaputter Ping stoert nicht
    assert pings == [1] and heartbeat.is_alive(conn, clock=clock)

    alerts = []
    dog = heartbeat.Watchdog(lambda: heartbeat.age_seconds(conn, clock=clock), lambda k, t: alerts.append((k, t)))
    now[0] += 299
    assert dog.check() and alerts == []
    now[0] += 2                                                     # ueber 5 Minuten
    assert not dog.check() and not dog.check()
    assert len(alerts) == 1 and alerts[0][0] == "alarm" and "meldet sich nicht" in alerts[0][1]   # nur EIN Alarm
    heartbeat.beat(conn, clock=clock)
    assert dog.check() and "meldet sich wieder" in alerts[1][1]


def test_watchdog_alarms_when_bot_is_unreachable():
    alerts = []

    def unreachable():
        raise ConnectionError("Server weg")

    dog = heartbeat.Watchdog(unreachable, lambda k, t: alerts.append(t))
    assert not dog.check() and "kein Lebenszeichen" in alerts[0]


# --- Begrenzer ---------------------------------------------------------------

def test_rate_limiter_enforces_rate():
    now, slept = [0.0], []

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(rate=2, burst=3, clock=lambda: now[0], sleep=sleep)
    for _ in range(3):
        limiter.acquire()
    assert slept == []                       # die ersten drei gehen sofort
    for _ in range(4):
        limiter.acquire()
    assert slept == pytest.approx([0.5] * 4) and now[0] == pytest.approx(2.0)
    now[0] += 10                             # Pause fuellt wieder auf, aber nie ueber burst
    for _ in range(3):
        limiter.acquire()
    assert len(slept) == 4
    limiter.acquire()
    assert len(slept) == 5
    with pytest.raises(ValueError):
        RateLimiter(0, 1)


# --- Marktphasen-Filter ------------------------------------------------------

def test_regime_gate_turns_strategy_off_outside_allowed_phases():
    class AlwaysLong(SmaTrend):
        def on_bar(self, ts, bars):
            return [self.signal(M, 1.0, "immer drin", bars[M].close)]

    rising = [100 * 1.02 ** i for i in range(25)]
    falling = [rising[-1] * 0.97 ** i for i in range(1, 25)]
    gate = RegimeGate(AlwaysLong([M], fast=1, slow=2), allowed=(BULL,), regime_days=10)
    tracker, log = TargetTracker(), []
    for i, c in enumerate(make_candles(rising + falling)):
        for s in tracker.changed(gate.handle_bar(c.ts, {M: c})):
            log.append((i, s.target_weight, s.reason))
    assert [w for _, w, _ in log] == [1.0, 0.0]
    assert log[0][0] == 11 and "Phasenfilter" in log[1][2]          # erst nach der Aufwaermphase, raus im Abschwung
    assert gate.name == "sma_trend+phasenfilter" and "phasenfilter" in gate.variant_key
    assert gate.variant_key != gate.inner.variant_key


def test_nothing_trades_in_chaos():
    assert all(CHAOS not in phases for phases in DEFAULT_PHASES.values())
    with pytest.raises(ValueError):
        RegimeGate(SmaTrend([M]), allowed=(BULL, CHAOS))
    assert RegimeGate(SmaTrend([M])).allowed == (BULL, SIDEWAYS, BEAR)
