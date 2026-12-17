"""Pausen des Risk Managers und der Notabschaltung (Klarstellung vom 17.12.2026, docs/BAUPLAN-AENDERUNGEN.md;
Befund 3 der Generalprobe):

* Jede Pause sendet eine Meldung mit Grund und Stand.
* Die Pause bei 10 % Drawdown endet nur durch einen Menschen (``trady resume``); solange sie gilt, kommt einmal
  taeglich eine Erinnerung.
* Tages- und Wochenverlustgrenze enden automatisch zum naechsten Tag bzw. Wochenbeginn (UTC), mit Meldung.
* Ausstiege und Stops laufen in jeder Pause weiter.
"""

from decimal import Decimal as D

import pytest

import tests.test_trading as T
from tests.conftest import DAY, T0, make_candles
from trady.apps import cli
from trady.core.config import load_config
from trady.core.models import Signal
from trady.trading.osm import StopFlags
from trady.trading.risk import config as risk_config
from trady.trading.risk.rules import RiskState, mode

M = "BTC/EUR"
MONDAY = (T0 // (7 * DAY)) * 7 * DAY + 4 * DAY + 7 * DAY          # ein Montag 00:00 UTC nach T0


def state(conn):
    risk_config.seed(conn, load_config())
    cfg = risk_config.current(conn)
    return cfg, RiskState(conn, cfg)


# --- Risk Manager: die Drawdown-Pause haelt, bis ein Mensch sie aufhebt --------------------------------------

def test_the_drawdown_pause_latches_and_only_a_human_releases_it(conn):
    cfg, rs = state(conn)
    assert mode(rs.update(1000, MONDAY), cfg).entries
    book = rs.update(899, MONDAY + 1000)                              # 10,1 % unter dem Hoechststand
    assert mode(book, cfg).pause and "Drawdown" in book.paused
    book = rs.update(990, MONDAY + 8 * DAY)                           # der Stand erholt sich: die Pause bleibt
    m = mode(book, cfg)
    assert m.pause and not m.entries and not m.flatten and "trady resume" in m.reason
    with pytest.raises(PermissionError):
        rs.release_pause(actor="risk", reason="von selbst")
    with pytest.raises(ValueError):
        rs.release_pause(actor="admin", reason=" ")
    assert mode(rs.update(990, MONDAY + 8 * DAY), cfg).pause
    rs.release_pause(actor="admin", reason="geprueft")
    assert mode(rs.update(990, MONDAY + 8 * DAY + 1000), cfg).entries
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event IN ('risk_paused', 'risk_pause_released')").fetchone()[0] == 2


def test_after_a_release_the_pause_counts_from_the_new_level_but_the_stop_at_15_percent_keeps_the_old_peak(conn):
    """Die Freigabe darf den Stopp bei 15 % nicht aufweichen: er misst weiter vom Hoechststand."""
    cfg, rs = state(conn)
    rs.update(1000, MONDAY)
    rs.update(899, MONDAY + 1000)
    rs.release_pause(actor="admin", reason="geprueft")
    assert mode(rs.update(899, MONDAY + 14 * DAY), cfg).entries       # freigegeben bei 899 (neue Woche: keine Tagesgrenze)
    assert mode(rs.update(860, MONDAY + 22 * DAY), cfg).entries       # 4,3 % unter 899, 14 % unter 1000: weder noch
    book = rs.update(849, MONDAY + 23 * DAY)                          # 15,1 % unter dem Hoechststand 1000
    m = mode(book, cfg)
    assert m.flatten and book.stopped and rs.stopped


def test_daily_and_weekly_limits_end_on_their_own(conn):
    cfg, rs = state(conn)
    rs.update(1000, MONDAY)
    m = mode(rs.update(984, MONDAY + 3600_000), cfg)                  # 1,6 % am Tag
    assert not m.entries and not m.pause and "Tagesverlust" in m.reason
    assert mode(rs.update(984, MONDAY + DAY), cfg).entries            # naechster UTC-Tag
    m = mode(rs.update(959, MONDAY + 2 * DAY), cfg)                   # 4,1 % in der Woche
    assert not m.entries and "Wochenverlust" in m.reason
    assert not mode(rs.update(959, MONDAY + 6 * DAY), cfg).entries    # Sonntag: gilt weiter
    assert mode(rs.update(959, MONDAY + 7 * DAY), cfg).entries        # Montag 00:00 UTC


# --- Meldungen ----------------------------------------------------------------------------------------------

def engine_at(conn):
    engine = T.build(conn)
    engine.add_strategy(T.Scripted([M], {}), timeframe="1d", capital=D(1000))
    level = {"equity": D(1000)}
    engine.total_equity = lambda: level["equity"]
    return engine, level


def notes(engine, word):
    return [t for k, t in engine.alerts if word in t]


def test_every_pause_is_reported_with_reason_and_level_and_the_drawdown_pause_reminds_daily(conn):
    engine, level = engine_at(conn)
    engine._book_state(MONDAY)
    assert engine.alerts == []
    level["equity"] = D(899)
    engine._book_state(MONDAY + 3600_000)
    (told,) = notes(engine, "Drawdown")
    assert "10.1%" in told and "1000.00" in told and "899.00" in told           # Grund und Stand
    assert "trady resume" in told and "Ausstiege und Stops laufen weiter" in told
    engine._book_state(MONDAY + 7200_000)                             # derselbe Tag: keine zweite Meldung
    assert len(notes(engine, "Drawdown")) == 1
    engine._book_state(MONDAY + DAY + 3600_000)                       # naechster Tag: eine Erinnerung
    engine._book_state(MONDAY + DAY + 7200_000)
    reminders = notes(engine, "Erinnerung")
    assert len(reminders) == 1 and "Drawdown-Pause" in reminders[0] and "trady resume" in reminders[0]
    engine._book_state(MONDAY + 2 * DAY)
    assert len(notes(engine, "Erinnerung")) == 2
    engine.resume("admin", "geprueft")                                # nur ein Mensch hebt auf
    engine._book_state(MONDAY + 2 * DAY + 1000)
    assert len(notes(engine, "aufgehoben")) == 1
    engine._book_state(MONDAY + 3 * DAY)
    assert len(notes(engine, "Erinnerung")) == 2                      # danach keine Erinnerung mehr


def test_daily_and_weekly_limits_report_start_and_automatic_end(conn):
    engine, level = engine_at(conn)
    engine._book_state(MONDAY)
    level["equity"] = D(984)
    engine._book_state(MONDAY + 3600_000)
    engine._book_state(MONDAY + 7200_000)
    (start,) = notes(engine, "Tagesverlust")
    assert "1.6%" in start and "984.00" in start and "naechsten UTC-Tag" in start
    engine._book_state(MONDAY + DAY)
    ended = [t for t in notes(engine, "Tagesverlust") if "wieder erlaubt" in t]
    assert len(ended) == 1 and len(notes(engine, "Tagesverlust")) == 2
    level["equity"] = D(959)
    engine._book_state(MONDAY + 2 * DAY)
    assert len(notes(engine, "Wochenverlust")) == 1
    engine._book_state(MONDAY + 7 * DAY)
    assert [t for t in notes(engine, "Wochenverlust") if "wieder erlaubt" in t]


def test_messages_survive_a_restart_without_repeating(conn):
    engine, level = engine_at(conn)
    engine._book_state(MONDAY)
    level["equity"] = D(899)
    engine._book_state(MONDAY + 3600_000)
    again, level2 = engine_at(__import__("trady.core.db", fromlist=["db"]).connect())
    level2["equity"] = D(899)
    again._book_state(MONDAY + 7200_000)                              # nach dem Neustart, derselbe Tag
    assert notes(again, "Drawdown") == []


# --- Ausstiege und Stops laufen in jeder Pause weiter --------------------------------------------------------

def day(engine, c):
    engine.clock.t = c.ts / 1000
    engine.on_open("1d", c.ts, {M: c.open})
    engine.clock.t = (c.ts + DAY) / 1000
    engine.on_close("1d", c.ts, {M: c})


@pytest.mark.parametrize("pause", ["drawdown", "kennzeichen"])
def test_exits_and_stops_continue_in_every_pause_and_entries_do_not(pause):
    cs = make_candles([100] * 8)
    conn, engine = T.setup()
    engine.add_strategy(T.Scripted([M], {0: [Signal(M, 1.0)], 3: [Signal(M, 0.0)], 5: [Signal(M, 1.0)]}),
                        timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    for c in cs[:3]:
        day(engine, c)
    assert len(engine._positions()) == 1
    stops = [o for o in engine.venue.open_orders(M) if o.order_type == "stopLoss"]
    assert len(stops) == 1
    if pause == "drawdown":
        real = engine.total_equity
        engine.total_equity = lambda: real() * D("0.89")              # 11 % unter dem Hoechststand
    else:
        StopFlags(conn).set("pause", actor="reconcile", reason="Abgleich weicht ab")
    day(engine, cs[3])                                                # Ausstieg entschieden ...
    assert [o for o in engine.venue.open_orders(M) if o.order_type == "stopLoss"]     # der Stop liegt weiter
    day(engine, cs[4])                                                # ... und in der Pause ausgefuehrt
    assert engine._positions() == [] and engine.venue.balances().get("BTC", D(0)) == 0
    day(engine, cs[5])                                                # Einstiegssignal in der Pause
    day(engine, cs[6])
    assert engine._positions() == []                                  # kein Einstieg
    refused = conn.execute("SELECT reason FROM portfolio_decisions WHERE action = 'entry' AND NOT approved").fetchall()
    assert len(refused) == 1


def test_trady_resume_ends_the_drawdown_pause(conn, capsys, monkeypatch):
    cfg, rs = state(conn)
    rs.update(1000, MONDAY)
    rs.update(899, MONDAY + 1000)
    assert rs.paused
    monkeypatch.setattr(cli, "_conn", lambda args, cfg_: conn)
    assert cli.main(["resume", "--actor", "risk"]) == 2 and rs.paused          # nur ein Mensch
    assert cli.main(["resume", "--actor", "admin", "--reason", "geprueft"]) == 0
    assert not rs.paused and "Drawdown-Pause aufgehoben" in capsys.readouterr().out


# --- Befund 4: Guthaben ueber dem Boersenlimit ist eine taegliche Info, kein Alarm ---------------------------

def test_balance_above_the_exchange_limit_is_a_daily_info_with_the_amount_to_withdraw(conn):
    """Vorher: bei jedem Cent ueber 1000 EUR eine Meldung der Kategorie 'stopp' (47 im Jahr der Generalprobe).
    Entscheidung vom 17.12.2026: einmal taeglich eine Info mit dem Betrag zum Abheben, keine Pause, kein Alarm,
    das Limit bleibt."""
    engine, level = engine_at(conn)
    level["equity"] = D("1012.34")
    for hour in range(5):                                             # fuenf Kerzen am selben Tag
        engine._book_state(MONDAY + hour * 3600_000)
    infos = [(k, t) for k, t in engine.alerts if "Boersenlimit" in t]
    assert len(infos) == 1 and infos[0][0] == "info"
    assert "12.34" in infos[0][1] and "abheben" in infos[0][1].lower() and "1000" in infos[0][1]
    assert not [t for k, t in engine.alerts if k == "stopp"]         # kein Alarm
    assert engine.osm.flags.level() == "none"                        # keine Pause
    assert mode(engine.risk.update(level["equity"], MONDAY + 5 * 3600_000), engine.risk.cfg).entries

    level["equity"] = D("999.90")                                     # darunter: nichts
    engine._book_state(MONDAY + 6 * 3600_000)
    level["equity"] = D("1000.50")                                    # am selben Tag wieder darueber: keine zweite Info
    engine._book_state(MONDAY + 7 * 3600_000)
    assert len([t for k, t in engine.alerts if "Boersenlimit" in t]) == 1
    engine._book_state(MONDAY + DAY)                                  # naechster Tag, noch darueber: wieder eine
    infos = [t for k, t in engine.alerts if "Boersenlimit" in t]
    assert len(infos) == 2 and "0.50" in infos[1]
    assert engine.risk.cfg.trading_capital_eur == D(1000)             # das Limit bleibt, wie es ist
