"""Nachpruefung Teil 2, Runde 2: Waechter (T2-F01) und Sicherung (T2-F02). Zeigt das heutige Verhalten (7166013).
Aufruf in einer Kopie: PYTHONPATH=<Kopie>/src pytest -p no:cacheprovider -q -s tests/test_r2_a.py"""
import logging

import psycopg
import pytest

from trady.apps import cli
from trady.core import backup, db, heartbeat
from trady.core.notify import Notifier


class Mono:
    t = 0.0

    def __call__(self):
        return self.t


def mk(age, outcome):
    mono, tries = Mono(), []

    def notify(kind, text):
        tries.append((mono.t, text))
        return outcome(len(tries))
    return heartbeat.Watchdog(lambda: age["v"], notify, max_age=300, retry_every=300, monotonic=mono), mono, tries


def test_w1_original_case_fixed():
    """Runde 1, W1: Telegram stellt nicht zu, 50 Pruefungen im Minutentakt."""
    age = {"v": None}
    dog, mono, tries = mk(age, lambda n: n >= 4)
    for i in range(50):
        dog.check()
        mono.t += 60
    print("\nW1 Versuche:", len(tries), "zu", [int(t) for t, _ in tries], "| told_down:", dog.told_down)
    assert len(tries) == 4 and dog.told_down


def test_w2_permanent_failure_rate():
    """Trommelfeuer? Telegram 24 h weg, Pruefung jede Minute."""
    age = {"v": None}
    dog, mono, tries = mk(age, lambda n: False)
    for i in range(24 * 60):
        dog.check()
        mono.t += 60
    print("\nW2 Versuche in 24 h:", len(tries))
    assert len(tries) == 288


def test_w3_flapping_dead_alive_dead():
    """tot (zugestellt) -> lebt (Entwarnung nicht zugestellt) -> tot (Alarm nicht zugestellt) -> lebt."""
    age = {"v": None}
    dog, mono, tries = mk(age, lambda n: n == 1)
    dog.check()                       # Alarm zugestellt
    age["v"] = 1.0; mono.t += 60; dog.check()      # Entwarnung scheitert
    age["v"] = None; mono.t += 60; dog.check()     # Alarm 2 scheitert
    age["v"] = 1.0; mono.t += 60; dog.check()      # lebt wieder
    for _ in range(100):
        mono.t += 300; dog.check()
    print("\nW3 Versuche:", [x for _, x in tries], "| offen:", dog._pending, "| Nutzer weiss zuletzt:", tries[0][1])
    assert len(tries) == 3 and dog._pending is None     # letzter ZUGESTELLTER Stand beim Nutzer: 'meldet sich nicht'


def test_w4_stale_text():
    age = {"v": 400.0}
    dog, mono, tries = mk(age, lambda n: n >= 3)
    dog.check()
    age["v"] = 400.0 + 600
    mono.t = 300; dog.check()
    mono.t = 600; dog.check()
    print("\nW4 zugestellt nach 10 Minuten:", tries[-1][1])
    assert "vor 7 Minuten" in tries[-1][1]


def test_w5_none_counts_as_delivered():
    age = {"v": None}
    dog, mono, tries = mk(age, lambda n: None)
    dog.check(); mono.t = 1000; dog.check()
    print("\nW5 Rueckgabe None: Versuche", len(tries), "told_down", dog.told_down)
    assert len(tries) == 1 and dog.told_down


class Stop(Exception):
    pass


def _loop(monkeypatch, rounds, hook=lambda n: None, step=60.0):
    mono = Mono()
    state = {"n": 0}

    def sleep(seconds):
        state["n"] += 1
        mono.t += step
        hook(state["n"])
        if state["n"] >= rounds:
            raise Stop
    monkeypatch.setattr(cli.time, "sleep", sleep)
    monkeypatch.setattr(heartbeat.time, "monotonic", mono)
    return mono


def test_w6_no_telegram_mode_repeats_forever_and_never_all_clear(monkeypatch, conn):
    """--no-telegram: send liefert immer False. Bot 2 h tot, dann wieder da."""
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    def hook(n):
        if n == 120:
            c = db.connect(); heartbeat.beat(c); c.commit(); c.close()
    # Watchdog nimmt time.monotonic als Vorgabewert zur Definitionszeit: darum echte Uhr ersetzen ueber retry
    orig = heartbeat.Watchdog.__init__

    mono = _loop(monkeypatch, 125, hook)

    def init(self, *a, **kw):
        kw.setdefault("monotonic", mono)
        orig(self, *a, **kw)
    monkeypatch.setattr(heartbeat.Watchdog, "__init__", init)
    with pytest.raises(Stop):
        cli.main(["--synthetic", "watchdog", "--no-telegram", "--service", "bot", "--interval", "60"])
    c = db.connect()
    rows = c.execute("SELECT text, COUNT(*) FROM notifications GROUP BY text").fetchall()
    c.close()
    print("\nW6 --no-telegram, 2 h tot dann zurueck: notifications =", [tuple(r) for r in rows])


def test_w7_backend_terminated_then_db_unreachable_then_back(monkeypatch, conn, pg_admin_url, caplog):
    """Echter Abbruch durch den Server (pg_terminate_backend), danach 3 Runden nicht erreichbar, dann zurueck.
    Telegram stellt in dieser Zeit ebenfalls nicht zu (Runde 1-2)."""
    sent, state = [], {"n": 0, "down": False}

    def transport(method, params):
        sent.append((state["n"], params["text"]))
        return {"ok": state["n"] >= 3}
    monkeypatch.setattr(Notifier, "from_env", classmethod(lambda cls, c: Notifier(c, transport=transport, chat_id="1")))
    heartbeat.beat(conn); conn.commit()
    real = cli._conn
    opened = []

    def tracked(args, cfg):
        if state["down"]:
            raise psycopg.OperationalError("connection to server at \"10.1.2.3\", port 5432 failed: Connection refused")
        c = real(args, cfg); opened.append(c); return c
    monkeypatch.setattr(cli, "_conn", tracked)

    def hook(n):
        state["n"] = n
        if n == 1:
            pid = opened[0]._raw.info.backend_pid
            with psycopg.connect(pg_admin_url, autocommit=True) as admin:
                admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
            state["down"] = True
        if n == 4:
            state["down"] = False
            c = db.connect(); heartbeat.beat(c); c.commit(); c.close()
    orig = heartbeat.Watchdog.__init__
    mono = _loop(monkeypatch, 8, hook, step=300.0)

    def init(self, *a, **kw):
        kw.setdefault("monotonic", mono)
        orig(self, *a, **kw)
    monkeypatch.setattr(heartbeat.Watchdog, "__init__", init)
    with caplog.at_level(logging.CRITICAL, logger="trady"):
        with pytest.raises(Stop):
            cli.main(["--synthetic", "watchdog", "--service", "bot", "--interval", "60"])
    print("\nW7 Telegram-Versuche (Runde, Text):", sent)
    print("W7 Verbindungen geoeffnet:", len(opened), "| Log:", [r.getMessage()[:90] for r in caplog.records][:6])
    assert len(opened) == 2
    assert any("meldet sich nicht" in t for _, t in sent) and "meldet sich wieder" in sent[-1][1]


# ---------------- Sicherung ---------------------------------------------------------------------

def test_b3_real_role_without_createdb(conn, database, tmp_path, monkeypatch, capsys, pg_admin_url):
    name = database.rsplit("/", 1)[1]
    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        admin.execute("DROP ROLE IF EXISTS t2_app")
        admin.execute("CREATE ROLE t2_app LOGIN NOCREATEDB PASSWORD 'geheimes-passwort-123'")
    with psycopg.connect(database, autocommit=True) as own:
        own.execute("GRANT ALL ON ALL TABLES IN SCHEMA public TO t2_app")
        own.execute("GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO t2_app")
    url = database.replace("postgres@", "t2_app:geheimes-passwort-123@") if "postgres@" in database \
        else database.replace("://", "://t2_app:geheimes-passwort-123@", 1)
    monkeypatch.setenv("TRADY_DATABASE_URL", url)
    monkeypatch.setenv("TRADY_BACKUP_DIR", str(tmp_path))
    key = backup.new_key()
    monkeypatch.setenv("TRADY_BACKUP_KEY", key)
    try:
        rc = cli.main(["backup"])
        conn.rollback()
        audit = [r[0] for r in conn.execute("SELECT payload_json FROM audit_log WHERE event = 'backup_failed'")]
        alarm = [r[0] for r in conn.execute("SELECT text FROM notifications")]
        hb = conn.execute("SELECT COUNT(*) FROM kv WHERE key = 'heartbeat:backup'").fetchone()[0]
        io = capsys.readouterr()
        print("\nB3 rc:", rc, "| backup_failed:", audit, "| Meldungen:", alarm, "| Lebenszeichen backup:", hb)
        print("B3 stderr:", io.err.strip())
        everything = "".join(audit + alarm) + io.err + io.out
        assert rc == 1 and len(audit) == 1 and len(alarm) == 1 and hb == 0
        assert "geheimes-passwort" not in everything and key not in everything
    finally:
        with psycopg.connect(database, autocommit=True) as own:
            own.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM t2_app")
            own.execute("REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM t2_app")
        with psycopg.connect(pg_admin_url, autocommit=True) as admin:
            admin.execute("DROP ROLE IF EXISTS t2_app")


def test_b5_database_gone_before_start(monkeypatch, tmp_path, capsys):
    """Die Datenbank ist beim Start der Sicherung nicht erreichbar (Server weg)."""
    sent = []
    monkeypatch.setattr(Notifier, "from_env", classmethod(
        lambda cls, c: Notifier(c, transport=lambda m, p: sent.append(p["text"]) or {"ok": True}, chat_id="1")))
    monkeypatch.setenv("TRADY_DATABASE_URL", "postgresql://trady:geheimes-passwort-123@127.0.0.1:1/trady?connect_timeout=2")
    monkeypatch.setenv("TRADY_BACKUP_DIR", str(tmp_path))
    monkeypatch.setenv("TRADY_BACKUP_KEY", backup.new_key())
    try:
        rc = cli.main(["backup"])
        print("\nB5 rc:", rc, "| Telegram:", sent, "| stderr:", capsys.readouterr().err.strip()[:200])
    except Exception as exc:
        print("\nB5 Ausnahme bis nach oben:", type(exc).__name__, str(exc).strip().splitlines()[0][:160], "| Telegram:", sent)
        assert "geheimes-passwort" not in str(exc)


def test_b6_database_lost_during_backup(monkeypatch, conn, tmp_path, capsys, caplog):
    """Verbindung des Befehls stirbt waehrend der Sicherung; pg_dump scheitert."""
    sent = []
    monkeypatch.setattr(Notifier, "from_env", classmethod(
        lambda cls, c: Notifier(c, transport=lambda m, p: sent.append(p["text"]) or {"ok": True}, chat_id="1")))
    monkeypatch.setenv("TRADY_BACKUP_DIR", str(tmp_path))
    monkeypatch.setenv("TRADY_BACKUP_KEY", backup.new_key())
    monkeypatch.setattr(cli, "_conn", lambda args, cfg: conn)

    def boom(*a, **k):
        conn.close()
        raise psycopg.OperationalError('connection to server at "10.1.2.3", port 5432 failed: Connection refused\n\tIs the server running?')
    monkeypatch.setattr(backup, "reset_verify_db", boom)
    rc = cli.main(["backup"])
    print("\nB6 rc:", rc, "| Telegram:", sent, "| stderr:", capsys.readouterr().err.strip())
    assert rc == 1 and len(sent) == 1


def test_b7_scrub_only_knows_the_decoded_password(monkeypatch, conn, tmp_path, capsys):
    """Passwort mit Sonderzeichen: in der Adresse steht es kodiert. Ein Fehlertext, der die Adresse woertlich traegt,
    wird nicht bereinigt. (Kuenstlicher Fehlertext, wie der Fall 'secret' im Test des Commits.)"""
    url = "postgresql://trady:hunter%402hunter@db/trady"
    monkeypatch.setattr(db, "database_url", lambda u=None: url)
    monkeypatch.setenv("TRADY_BACKUP_DIR", str(tmp_path))
    monkeypatch.setenv("TRADY_BACKUP_KEY", backup.new_key())
    monkeypatch.setattr(cli, "_conn", lambda args, cfg: conn)

    def boom(*a, **k):
        raise RuntimeError(f"Verbindung zu {url} abgelehnt")
    monkeypatch.setattr(backup, "reset_verify_db", boom)
    rc = cli.main(["backup"])
    alarm = conn.execute("SELECT text FROM notifications").fetchone()[0]
    print("\nB7 rc:", rc, "| Meldung:", alarm)
