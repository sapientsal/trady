"""P4-3: Taegliche Sicherung. Der wichtigste Test: die Sicherung laesst sich wirklich wiederherstellen."""
import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest

from trady.apps import cli
from trady.core import backup, db, heartbeat

NOW = datetime(2026, 12, 11, 2, 30, tzinfo=timezone.utc)
KEY = bytes(range(32))


def _fill(conn) -> None:
    """Etwas von allem: Kerzen, Spread mit Tiefe, Audit, ein unveraenderlicher Backtest-Lauf."""
    conn.execute("INSERT INTO spread_samples (exchange, market, ts, bid, ask, depth_json) VALUES (?, ?, ?, ?, ?, ?)",
                 ("bitvavo", "BTC/EUR", 1, "100.5", "100.7", json.dumps({"bids": [["100.5", "1"]], "asks": [["100.7", "2"]]})))
    conn.commit()
    db.audit(conn, "test_event", {"a": 1})
    db.kv_set(conn, "irgendwas", "wert")


@pytest.fixture
def dest(tmp_path):
    path = tmp_path / "storagebox"
    path.mkdir()
    return path


@pytest.fixture
def verify_url(database):
    return backup.reset_verify_db(database, "t_backup_verify_" + database.rsplit("_", 1)[-1][:8])


def _drop(url):
    info = psycopg.conninfo.conninfo_to_dict(url)
    name = info.pop("dbname")
    with psycopg.connect(psycopg.conninfo.make_conninfo(**info, dbname="postgres"), autocommit=True) as admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def cleanup():
    urls = []
    yield urls.append
    for url in urls:
        _drop(url)


# --- Verschluesselung ---------------------------------------------------------

@pytest.mark.parametrize("size", [0, 1, 99, 100, 101, 1000])
def test_encryption_round_trip_in_chunks(size):
    data = os.urandom(size)
    sealed = io.BytesIO()
    backup.encrypt_stream(io.BytesIO(data), sealed, KEY, chunk=100)
    assert size < 16 or data not in sealed.getvalue()
    out = io.BytesIO()
    backup.decrypt_stream(io.BytesIO(sealed.getvalue()), out, KEY)
    assert out.getvalue() == data


def _sealed(data=b"x" * 250, chunk=100) -> bytes:
    sealed = io.BytesIO()
    backup.encrypt_stream(io.BytesIO(data), sealed, KEY, chunk=chunk)
    return sealed.getvalue()


def test_wrong_key_tampering_and_truncation_are_detected():
    blob = _sealed()
    with pytest.raises(backup.BackupError, match="falscher Schluessel"):
        backup.decrypt_stream(io.BytesIO(blob), io.BytesIO(), bytes(32))
    flipped = bytearray(blob)
    flipped[40] ^= 1
    with pytest.raises(backup.BackupError, match="beschaedigt"):
        backup.decrypt_stream(io.BytesIO(bytes(flipped)), io.BytesIO(), KEY)
    # ganze letzte Stuecke weggeschnitten: das Ende-Kennzeichen fehlt
    first_record = len(backup.MAGIC) + 8 + 5 + 100 + 16
    with pytest.raises(backup.BackupError, match="abgeschnitten"):
        backup.decrypt_stream(io.BytesIO(blob[:first_record]), io.BytesIO(), KEY)
    with pytest.raises(backup.BackupError, match="abgeschnitten"):
        backup.decrypt_stream(io.BytesIO(blob[:-3]), io.BytesIO(), KEY)
    with pytest.raises(backup.BackupError, match="nach dem Ende"):
        backup.decrypt_stream(io.BytesIO(blob + b"x"), io.BytesIO(), KEY)
    # ein Stueck als letztes ausgeben, obwohl es nicht das letzte war: faellt auf
    forged = bytearray(blob[:first_record])
    forged[len(backup.MAGIC) + 8 + 4] = 1
    with pytest.raises(backup.BackupError, match="beschaedigt"):
        backup.decrypt_stream(io.BytesIO(bytes(forged)), io.BytesIO(), KEY)
    with pytest.raises(backup.BackupError, match="Kennung"):
        backup.decrypt_stream(io.BytesIO(b"PGDMP..."), io.BytesIO(), KEY)


def test_key_comes_only_from_the_environment():
    with pytest.raises(backup.BackupError, match="fehlt"):
        backup.load_key({})
    with pytest.raises(backup.BackupError, match="Base64"):
        backup.load_key({"TRADY_BACKUP_KEY": "kein base64!"})
    with pytest.raises(backup.BackupError, match="32 Byte"):
        backup.load_key({"TRADY_BACKUP_KEY": "AAAA"})
    key = backup.new_key()
    assert len(backup.load_key({"TRADY_BACKUP_KEY": key})) == 32 and key != backup.new_key()


# --- Sichern und Wiederherstellen ------------------------------------------------

def test_backup_restores_into_an_empty_database_with_identical_rows(conn, database, dest, verify_url, cleanup):
    cleanup(verify_url)
    _fill(conn)
    res = backup.backup(database, dest, "dev", KEY, now=NOW, verify_url=verify_url, keep=3)
    assert res.verified and res.file.name == "trady-dev-20261211T023000Z.dump.enc"
    assert sorted(p.name for p in dest.iterdir()) == [res.file.name, res.manifest.name]   # keine Reste (.part)
    raw = res.file.read_bytes()
    assert raw.startswith(backup.MAGIC) and b"BTC/EUR" not in raw and b"PGDMP" not in raw   # verschluesselt
    info = json.loads(res.manifest.read_text())
    assert info["rows"]["spread_samples"] == 1 and info["schema"] == db.SCHEMA_HEAD and info["sha256"] == res.sha256
    assert "TRADY_BACKUP_KEY" not in res.manifest.read_text() and KEY.hex() not in res.manifest.read_text()

    # Die Pruefdatenbank enthaelt jetzt genau die gesicherten Daten
    with psycopg.connect(verify_url) as restored:
        row = restored.execute("SELECT bid, ask, depth_json FROM spread_samples").fetchone()
        assert str(row[0]) == "100.5" and str(row[1]) == "100.7" and "100.7" in str(row[2])
        assert backup.count_rows(restored) == info["rows"]
        # auch die Schutzregeln kommen mit: Laeufe bleiben unveraenderlich
        triggers = restored.execute("SELECT COUNT(*) FROM pg_trigger WHERE NOT tgisinternal").fetchone()[0]
    with psycopg.connect(database) as live:
        assert triggers == live.execute("SELECT COUNT(*) FROM pg_trigger WHERE NOT tgisinternal").fetchone()[0] > 0


def test_counts_and_dump_share_one_snapshot(conn, database, dest, verify_url, cleanup):
    """Schreibt ein Dienst waehrend der Sicherung, passen Zaehlung und Sicherung trotzdem zusammen."""
    cleanup(verify_url)
    _fill(conn)
    real_run = backup._run

    def write_meanwhile(cmd, url, **kw):
        if Path(cmd[0]).name == "pg_dump":
            with psycopg.connect(database, autocommit=True) as other:
                other.execute("INSERT INTO kv (account_id, key, value, updated_ts) VALUES (1, 'waehrenddessen', 'x', 0)")
        return real_run(cmd, url, **kw)

    backup._run = write_meanwhile
    try:
        res = backup.backup(database, dest, "dev", KEY, now=NOW, verify_url=verify_url, keep=3)
    finally:
        backup._run = real_run
    assert db.kv_get(conn, "waehrenddessen", account_id=1) == "x"                   # die Zeile gibt es im Betrieb ...
    with psycopg.connect(verify_url) as restored:                       # ... aber nicht in dieser Sicherung
        assert restored.execute("SELECT COUNT(*) FROM kv WHERE key = 'waehrenddessen'").fetchone()[0] == 0
    assert res.rows == backup.count_rows(psycopg.connect(verify_url))


def test_a_damaged_file_in_the_target_fails_the_check(conn, database, dest, verify_url, cleanup):
    cleanup(verify_url)

    def damage(path: Path) -> None:
        data = bytearray(path.read_bytes())
        data[100] ^= 1
        path.write_bytes(bytes(data))

    with pytest.raises(backup.BackupError, match="Pruefsumme"):
        backup.backup(database, dest, "dev", KEY, now=NOW, verify_url=verify_url, keep=3, before_verify=damage)


def test_restore_never_overwrites_a_database_with_tables(conn, database, dest, verify_url, cleanup):
    cleanup(verify_url)
    res = backup.backup(database, dest, "dev", KEY, now=NOW, verify_url=verify_url, keep=3)
    with pytest.raises(backup.BackupError, match="nicht leer"):
        backup.restore(res.file, res.manifest, database, KEY)       # Betriebsdatenbank: abgelehnt
    with pytest.raises(backup.BackupError, match="nicht leer"):
        backup.restore(res.file, res.manifest, verify_url, KEY)     # schon wiederhergestellt: abgelehnt
    with pytest.raises(backup.BackupError, match="Betriebsdatenbank"):
        backup.backup(database, dest, "dev", KEY, now=NOW + timedelta(days=1), verify_url=database, keep=3)


def test_restore_detects_a_manifest_that_does_not_match(conn, database, dest, verify_url, cleanup, pg_admin_url):
    cleanup(verify_url)
    res = backup.backup(database, dest, "dev", KEY, now=NOW, verify_url=verify_url, keep=3)
    info = json.loads(res.manifest.read_text())
    info["rows"]["audit_log"] += 1
    res.manifest.write_text(json.dumps(info))
    fresh = backup.reset_verify_db(database, psycopg.conninfo.conninfo_to_dict(verify_url)["dbname"])
    with pytest.raises(backup.BackupError, match="weichen vom Manifest ab"):
        backup.restore(res.file, res.manifest, fresh, KEY)
    with pytest.raises(backup.BackupError, match="falscher Schluessel"):
        backup.restore(res.file, res.manifest, backup.reset_verify_db(database, psycopg.conninfo.conninfo_to_dict(fresh)["dbname"]),
                       bytes(32))


def test_prune_keeps_the_newest_and_leaves_foreign_files(conn, database, dest, verify_url, cleanup):
    cleanup(verify_url)
    (dest / "fremd.txt").write_text("bleibt")
    (dest / "trady-paper-20200101T000000Z.dump.enc").write_text("andere Umgebung")
    files = []
    for day in range(4):
        url = backup.reset_verify_db(database, psycopg.conninfo.conninfo_to_dict(verify_url)["dbname"])
        files.append(backup.backup(database, dest, "dev", KEY, now=NOW + timedelta(days=day), verify_url=url, keep=2))
    names = sorted(p.name for p in dest.iterdir())
    assert names == sorted(["fremd.txt", "trady-paper-20200101T000000Z.dump.enc",
                            files[2].file.name, files[2].manifest.name, files[3].file.name, files[3].manifest.name])
    assert [p.name for p in files[3].removed] == [files[1].file.name, files[1].manifest.name]
    with pytest.raises(backup.BackupError):
        backup.prune(dest, "dev", 0)


def test_guards(conn, database, tmp_path):
    with pytest.raises(backup.BackupError, match="Zielordner"):
        backup.create(database, tmp_path / "gibtsnicht", "dev", KEY, now=NOW)
    with pytest.raises(backup.BackupError, match="UTC"):
        backup.create(database, tmp_path, "dev", KEY, now=datetime(2026, 12, 11, 2, 30))
    with pytest.raises(backup.BackupError, match="verify"):
        backup.reset_verify_db(database, "trady_paper")                  # nie eine echte Datenbank loeschen
    with pytest.raises(backup.BackupError, match="verify"):
        backup.reset_verify_db(database, 'x"; DROP')


def test_password_never_reaches_the_command_line_or_the_error(monkeypatch):
    seen = {}

    class Done:
        returncode, stderr = 1, b"FATAL: password authentication failed for geheim123"

    def fake_run(cmd, env, capture_output):
        seen["cmd"], seen["env"] = cmd, env
        return Done()

    monkeypatch.setattr(backup.subprocess, "run", fake_run)
    with pytest.raises(backup.BackupError) as err:
        backup._run(["/usr/bin/pg_dump", "--format=custom"], "postgresql://trady:geheim123@db:5432/trady")
    assert "geheim123" not in " ".join(seen["cmd"]) and seen["env"]["PGPASSWORD"] == "geheim123"
    assert "geheim123" not in str(err.value) and "***" in str(err.value)


def test_tool_versions_must_match_the_server(conn, database, monkeypatch):
    with psycopg.connect(database) as c:
        server = backup.check_versions(c)
        monkeypatch.setattr(backup, "_major_of_tool", lambda name: server + 1)
        with pytest.raises(backup.BackupError, match="passt nicht"):
            backup.check_versions(c)


# --- Kommandozeile ---------------------------------------------------------------

def test_backup_command_beats_audits_and_alarms(dest, monkeypatch, capsys, cleanup, database):
    cleanup(psycopg.conninfo.make_conninfo(**{**psycopg.conninfo.conninfo_to_dict(database), "dbname": "trady_backup_verify"}))
    monkeypatch.setenv("TRADY_BACKUP_DIR", str(dest))
    monkeypatch.delenv("TRADY_BACKUP_KEY", raising=False)
    conn = db.connect()
    assert cli.main(["backup"]) == 1                                         # ohne Schluessel: keine Sicherung
    assert "TRADY_BACKUP_KEY fehlt" in capsys.readouterr().err
    assert list(dest.iterdir()) == [] and heartbeat.service_age(conn, "backup") is None
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'backup_failed'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM notifications WHERE kind = 'alarm'").fetchone()[0] == 1

    key = backup.new_key()
    monkeypatch.setenv("TRADY_BACKUP_KEY", key)
    assert cli.main(["backup"]) == 0
    out = capsys.readouterr().out
    assert "Wiederherstellung geprueft" in out and key not in out
    assert heartbeat.service_age(conn, "backup") is not None
    detail = conn.execute("SELECT payload_json FROM audit_log WHERE event = 'backup_done'").fetchone()[0]
    assert key not in str(detail)

    # Wiederherstellen per Befehl: nur in eine leere Datenbank
    file = next(p for p in dest.iterdir() if p.name.endswith(".enc"))
    monkeypatch.setenv("TRADY_RESTORE_URL", database)
    assert cli.main(["backup-restore", str(file)]) == 1
    assert "nicht leer" in capsys.readouterr().err
    empty = backup.reset_verify_db(database, "t_restore_verify_" + os.urandom(3).hex())
    cleanup(empty)
    monkeypatch.setenv("TRADY_RESTORE_URL", empty)
    assert cli.main(["backup-restore", str(file)]) == 0
    assert "Zeilenzahlen wie im Manifest" in capsys.readouterr().out


def test_backup_key_command_prints_a_valid_key(capsys):
    assert cli.main(["backup-key"]) == 0
    key = capsys.readouterr().out.strip()
    assert len(backup.load_key({"TRADY_BACKUP_KEY": key})) == 32
