"""Korrekturen aus der unabhaengigen Pruefung Teil 2 (REVIEW-TEIL2.md). Je Fund mindestens ein Test, der vor der
Korrektur fehlschlug."""

import pytest

from trady.apps import cli
from trady.core import heartbeat


# --- T2-F01: der Waechter verliert keinen Alarm, wenn Telegram gerade nicht zustellt -------------------------

class Mono:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def dog_with(age, outcomes):
    """``outcomes``: was der Versand nacheinander liefert (False = nicht zugestellt, Exception = Versand gestoert)."""
    mono, tries = Mono(), []

    def notify(kind, text):
        tries.append(text)
        outcome = outcomes.pop(0) if outcomes else True
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return heartbeat.Watchdog(lambda: age["v"], notify, max_age=300, retry_every=300, monotonic=mono), mono, tries


def test_t2_f01_an_undelivered_alarm_is_repeated_until_it_arrives():
    age = {"v": None}
    dog, mono, tries = dog_with(age, [False, ConnectionError("Netz weg"), True])
    for _ in range(4):                       # vier Pruefungen in derselben Minute: ein Versuch, kein Trommelfeuer
        assert not dog.check()
        mono.t += 15
    assert len(tries) == 1 and not dog.told_down
    mono.t = 300
    assert not dog.check() and len(tries) == 2 and not dog.told_down     # zweiter Versuch: Versand wirft
    mono.t = 600
    assert not dog.check() and len(tries) == 3 and dog.told_down         # dritter Versuch kommt an
    mono.t = 5000
    assert not dog.check() and len(tries) == 3                           # zugestellt: nicht noch einmal
    age["v"] = 10.0
    assert dog.check() and tries[-1] == "Der Bot meldet sich wieder." and len(tries) == 4


def test_t2_f01_no_all_clear_for_an_alarm_nobody_received_and_the_all_clear_is_repeated_too():
    age = {"v": None}
    dog, mono, tries = dog_with(age, [False])
    assert not dog.check()
    age["v"] = 10.0
    assert dog.check() and len(tries) == 1          # vom Ausfall erfuhr niemand: keine Entwarnung, nichts mehr offen
    mono.t = 1000
    assert dog.check() and len(tries) == 1

    age = {"v": None}
    dog, mono, tries = dog_with(age, [True, False, True])
    assert not dog.check()
    age["v"] = 10.0
    assert dog.check() and len(tries) == 2          # Entwarnung nicht zugestellt
    mono.t = 300
    assert dog.check() and len(tries) == 3 and tries[-1] == "Der Bot meldet sich wieder."
    mono.t = 900
    assert dog.check() and len(tries) == 3


def test_t2_f01_the_watchdog_refuses_to_run_without_telegram(monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert cli.main(["--synthetic", "watchdog", "--service", "bot"]) == 2
    assert "braucht Telegram" in capsys.readouterr().out
    assert cli.main(["--synthetic", "watchdog", "--once", "--service", "bot"]) == 1     # einmalige Abfrage geht weiter


def test_t2_f01_the_watchdog_survives_a_lost_database_and_still_alarms(monkeypatch, conn):
    """Datenbank weg: Alarm direkt an Telegram, der Prozess endet nicht, und nach der Rueckkehr laeuft er weiter."""
    from trady.core import db
    from trady.core.notify import Notifier

    sent = []

    def transport(method, params):
        sent.append(params["text"])
        return {"ok": True}

    monkeypatch.setattr(Notifier, "from_env", classmethod(lambda cls, c: Notifier(c, transport=transport, chat_id="1")))
    heartbeat.beat(conn)
    conn.commit()
    opened, rounds = [], {"n": 0}
    real_conn = cli._conn

    def tracked(args, cfg):
        c = real_conn(args, cfg)
        opened.append(c)
        return c

    class Stop(Exception):
        pass

    def sleep(seconds):
        rounds["n"] += 1
        if rounds["n"] == 1:
            opened[0].close()                 # die Verbindung des Waechters stirbt
        if rounds["n"] == 4:
            raise Stop

    monkeypatch.setattr(cli, "_conn", tracked)
    monkeypatch.setattr(cli.time, "sleep", sleep)
    with pytest.raises(Stop):
        cli.main(["--synthetic", "watchdog", "--service", "bot", "--interval", "1"])
    assert len(opened) == 2                                              # neu verbunden statt beendet
    assert sent[0] == "[alarm] Der Bot meldet sich nicht (kein Lebenszeichen). Bitte pruefen."
    assert sent[-1] == "[alarm] Der Bot meldet sich wieder." and len(sent) == 2
    check = db.connect()
    assert check.execute("SELECT COUNT(*) FROM notifications WHERE text LIKE '%meldet sich wieder%'").fetchone()[0] == 1
    check.close()


# --- T2-F02: jeder Fehler der Sicherung wird protokolliert und gemeldet --------------------------------------

@pytest.mark.parametrize("error, expected", [
    ("db", "InsufficientPrivilege: permission denied to create database"),
    ("tool", "CalledProcessError"),
    ("secret", "RuntimeError: Verbindung zu postgresql://trady:***@db/trady abgelehnt"),
])
def test_t2_f02_every_backup_failure_is_audited_and_alarmed(error, expected, conn, tmp_path, monkeypatch, capsys):
    """Vorher: nur drei Fehlerarten wurden gefangen; ein Fehler der Datenbank (z. B. Benutzer ohne CREATEDB) endete
    als Traceback, ohne Eintrag und ohne Alarm."""
    import subprocess

    import psycopg

    from trady.core import backup, db

    def boom(*args, **kwargs):
        if error == "db":
            raise psycopg.errors.InsufficientPrivilege("permission denied to create database\nDETAIL: geheim")
        if error == "tool":
            raise subprocess.CalledProcessError(1, ["pg_dump", "--version"])
        raise RuntimeError("Verbindung zu postgresql://trady:hunter2hunter2@db/trady abgelehnt")

    monkeypatch.setattr(backup, "reset_verify_db", boom)
    monkeypatch.setattr(db, "database_url", lambda url=None: "postgresql://trady:hunter2hunter2@db/trady")
    monkeypatch.setenv("TRADY_BACKUP_DIR", str(tmp_path))
    monkeypatch.setenv("TRADY_BACKUP_KEY", backup.new_key())
    monkeypatch.setattr(cli, "_conn", lambda args, cfg: conn)
    assert cli.main(["backup"]) == 1                                   # Rueckgabe 1, kein Traceback
    logged = conn.execute("SELECT payload_json FROM audit_log WHERE event = 'backup_failed'").fetchall()
    alarms = conn.execute("SELECT text FROM notifications WHERE kind = 'alarm'").fetchall()
    assert len(logged) == 1 and len(alarms) == 1
    everything = logged[0][0] + alarms[0][0] + capsys.readouterr().err
    assert expected in alarms[0][0]
    assert "hunter2" not in everything and "geheim" not in everything   # weder Passwort noch Einzelheiten der Datenbank
    assert conn.execute("SELECT COUNT(*) FROM kv WHERE key = 'heartbeat:backup'").fetchone()[0] == 0
