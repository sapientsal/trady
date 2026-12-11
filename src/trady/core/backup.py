"""Taegliche Datenbanksicherung ausserhalb des Servers, Wiederherstellung geprueft (Bauplan F, Phase 4).

Ablauf von ``backup``:

1. Eine Lese-Transaktion (REPEATABLE READ) exportiert ihren Schnappschuss. In genau diesem Schnappschuss werden
   die Zeilen jeder Tabelle gezaehlt, und ``pg_dump --snapshot`` sichert denselben Stand. Zaehlung und Sicherung
   passen damit exakt zusammen, auch wenn die Dienste waehrenddessen weiterschreiben.
2. Die Sicherung (Format ``custom``) wird stueckweise mit AES-256-GCM verschluesselt. Der Schluessel kommt aus
   ``TRADY_BACKUP_KEY`` und steht nie in Datei, Log oder Manifest. Ohne Schluessel keine Sicherung: es gibt
   keinen unverschluesselten Ersatzweg.
3. Datei und Manifest (Zeilenzahlen, Schema-Stand, Pruefsumme der verschluesselten Datei) landen im Zielordner,
   erst unter einem temporaeren Namen, nach dem Schreiben umbenannt. Der Zielordner ist ein Speicher ausserhalb
   des Servers (z. B. eine eingebundene Storage Box).
4. Pruefung: die gerade geschriebene Datei wird aus dem Zielordner zurueckgelesen, entschluesselt und in eine leere
   Pruefdatenbank wiederhergestellt; jede Tabelle muss dieselbe Zeilenzahl haben wie im Manifest. Erst dann gilt
   die Sicherung als gut, alte Sicherungen werden aufgeraeumt und das Lebenszeichen ``backup`` geschrieben.

Jeder Fehler bricht ab und wird gemeldet (Audit-Log und Telegram), nichts wird still uebergangen.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Callable

import psycopg
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from psycopg import conninfo, sql

MAGIC = b"TRADYBK1"
CHUNK = 8 * 1024 * 1024
NAME = re.compile(r"^trady-(?P<env>dev|paper|live)-(?P<stamp>\d{8}T\d{6}Z)\.dump\.enc$")
KEY_ENV = "TRADY_BACKUP_KEY"


class BackupError(RuntimeError):
    """Sicherung oder Wiederherstellung fehlgeschlagen. Nie still behandeln."""


# --- Schluessel und Verschluesselung -------------------------------------------

def load_key(environ: dict[str, str] | None = None) -> bytes:
    """32 Byte aus ``TRADY_BACKUP_KEY`` (Base64). Erzeugen: ``trady backup-key``."""
    raw = (environ if environ is not None else os.environ).get(KEY_ENV)
    if not raw:
        raise BackupError(f"{KEY_ENV} fehlt: ohne Schluessel wird nicht gesichert (keine unverschluesselte Sicherung).")
    try:
        key = base64.b64decode(raw, validate=True)
    except ValueError as exc:
        raise BackupError(f"{KEY_ENV} ist kein gueltiges Base64.") from exc
    if len(key) != 32:
        raise BackupError(f"{KEY_ENV} muss 32 Byte lang sein (ist {len(key)}).")
    return key


def new_key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def _nonce(prefix: bytes, index: int) -> bytes:
    return prefix + struct.pack(">I", index)


def _aad(index: int, last: bool) -> bytes:
    return MAGIC + struct.pack(">I?", index, last)


def encrypt_stream(src: BinaryIO, dst: BinaryIO, key: bytes, chunk: int = CHUNK) -> None:
    """Stueckweise AES-GCM. Jedes Stueck: Laenge, Ende-Kennzeichen, verschluesselte Daten. Nummer und
    Ende-Kennzeichen gehen in den geprueften Zusatz ein, so fallen vertauschte, fehlende oder abgeschnittene
    Stuecke beim Entschluesseln auf."""
    aes, prefix = AESGCM(key), os.urandom(8)
    dst.write(MAGIC + prefix)
    index, block = 0, src.read(chunk)
    while True:
        following = src.read(chunk)
        last = not following
        sealed = aes.encrypt(_nonce(prefix, index), block, _aad(index, last))
        dst.write(struct.pack(">I?", len(sealed), last) + sealed)
        if last:
            return
        index, block = index + 1, following


def decrypt_stream(src: BinaryIO, dst: BinaryIO, key: bytes) -> None:
    head = src.read(len(MAGIC) + 8)
    if head[:len(MAGIC)] != MAGIC or len(head) != len(MAGIC) + 8:
        raise BackupError("Keine Trady-Sicherung (Kennung fehlt).")
    aes, prefix, index = AESGCM(key), head[len(MAGIC):], 0
    while True:
        head = src.read(5)
        if len(head) != 5:
            raise BackupError("Sicherung ist abgeschnitten (Ende-Kennzeichen fehlt).")
        size, last = struct.unpack(">I?", head)
        sealed = src.read(size)
        if len(sealed) != size:
            raise BackupError("Sicherung ist abgeschnitten.")
        try:
            plain = aes.decrypt(_nonce(prefix, index), sealed, _aad(index, last))
        except InvalidTag as exc:
            raise BackupError("Sicherung beschaedigt oder falscher Schluessel (Pruefung fehlgeschlagen).") from exc
        dst.write(plain)
        if last:
            if src.read(1):
                raise BackupError("Daten nach dem Ende der Sicherung.")
            return
        index += 1


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


# --- Werkzeuge ------------------------------------------------------------------

def tool(name: str) -> str:
    """``pg_dump``/``pg_restore`` derselben Hauptversion wie der Server (siehe ``check_versions``)."""
    found = shutil.which(name)
    if found is None:
        raise BackupError(f"{name} nicht gefunden (Paket postgresql-client-16).")
    return found


def _major_of_tool(name: str) -> int:
    out = subprocess.run([tool(name), "--version"], capture_output=True, text=True, check=True).stdout
    match = re.search(r"\(PostgreSQL\)\s+(\d+)", out)
    if match is None:
        raise BackupError(f"Version von {name} nicht lesbar: {out.strip()!r}")
    return int(match.group(1))


def check_versions(conn: psycopg.Connection) -> int:
    server = int(conn.execute("SHOW server_version_num").fetchone()[0]) // 10000
    for name in ("pg_dump", "pg_restore"):
        major = _major_of_tool(name)
        if major != server:
            raise BackupError(f"{name} {major} passt nicht zum Datenbank-Server {server}.")
    return server


def _run(cmd: list[str], url: str, **kw) -> subprocess.CompletedProcess:
    """Programm mit der Datenbankadresse in der Umgebung, nie auf der Befehlszeile (dort waere das Passwort
    fuer jeden Prozess auf dem Rechner sichtbar)."""
    env = {**os.environ, **_libpq_env(url)}
    result = subprocess.run(cmd, env=env, capture_output=True, **kw)
    if result.returncode != 0:
        err = result.stderr.decode(errors="replace") if isinstance(result.stderr, bytes) else result.stderr
        raise BackupError(f"{Path(cmd[0]).name} fehlgeschlagen: {_scrub(err.strip(), url)[-2000:]}")
    return result


def _libpq_env(url: str) -> dict[str, str]:
    info = conninfo.conninfo_to_dict(url)
    names = {"host": "PGHOST", "port": "PGPORT", "dbname": "PGDATABASE", "user": "PGUSER", "password": "PGPASSWORD",
             "sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT", "connect_timeout": "PGCONNECT_TIMEOUT",
             "application_name": "PGAPPNAME"}
    unknown = set(info) - set(names)
    if unknown:
        raise BackupError(f"Nicht unterstuetzte Angaben in der Datenbankadresse: {sorted(unknown)}")
    return {names[k]: str(v) for k, v in info.items()}


def _scrub(text: str, url: str) -> str:
    password = conninfo.conninfo_to_dict(url).get("password")
    return text.replace(str(password), "***") if password else text


# --- Zaehlen ------------------------------------------------------------------

def _tables(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename").fetchall()
    return [r[0] for r in rows]


def count_rows(conn: psycopg.Connection) -> dict[str, int]:
    out = {}
    for table in _tables(conn):
        query = sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(table))
        out[table] = int(conn.execute(query).fetchone()[0])
    return out


def _schema_version(conn: psycopg.Connection) -> str | None:
    if "alembic_version" not in _tables(conn):
        return None
    row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    return None if row is None else row[0]


# --- Sicherung ------------------------------------------------------------------

@dataclass(frozen=True)
class Result:
    file: Path
    manifest: Path
    rows: dict[str, int]
    sha256: str
    size: int
    verified: bool
    removed: list[Path]


def _stamp(now: datetime) -> str:
    if now.tzinfo is None or now.utcoffset() != timezone.utc.utcoffset(now):
        raise BackupError("Zeitpunkt der Sicherung muss UTC sein.")
    return now.strftime("%Y%m%dT%H%M%SZ")


def create(url: str, dest: Path, environment: str, key: bytes, *, now: datetime,
           workdir: Path | None = None) -> tuple[Path, Path, dict[str, int], str]:
    """Schreibt verschluesselte Sicherung und Manifest nach ``dest``. Liefert (Datei, Manifest, Zeilen, Schema)."""
    if not dest.is_dir():
        raise BackupError(f"Zielordner {dest} fehlt (Speicher ausserhalb des Servers eingebunden?).")
    name = f"trady-{environment}-{_stamp(now)}.dump.enc"
    target, manifest = dest / name, dest / (name + ".json")
    if target.exists() or manifest.exists():
        raise BackupError(f"{name} gibt es schon.")
    with psycopg.connect(url) as snap, tempfile.TemporaryDirectory(dir=workdir) as tmp:
        snap.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        snapshot = snap.execute("SELECT pg_export_snapshot()").fetchone()[0]
        check_versions(snap)
        rows = count_rows(snap)
        schema = _schema_version(snap)
        plain = Path(tmp) / "plain.dump"
        _run([tool("pg_dump"), "--format=custom", "--no-owner", "--no-privileges", f"--snapshot={snapshot}",
              f"--file={plain}"], url)
        snap.rollback()
        part = dest / (name + ".part")
        with plain.open("rb") as src, part.open("wb") as dst:
            encrypt_stream(src, dst, key)
            dst.flush()
            os.fsync(dst.fileno())
        part.rename(target)
    info = {"file": name, "environment": environment, "created_utc": now.isoformat(), "schema": schema,
            "sha256": sha256_file(target), "size": target.stat().st_size, "rows": rows, "format": MAGIC.decode()}
    tmp_manifest = dest / (name + ".json.part")
    tmp_manifest.write_text(json.dumps(info, indent=2, sort_keys=True))
    tmp_manifest.rename(manifest)
    return target, manifest, rows, schema


def read_manifest(path: Path) -> dict:
    info = json.loads(path.read_text())
    if NAME.match(info.get("file", "")) is None or path.name != info["file"] + ".json":
        raise BackupError(f"Manifest {path.name} passt nicht zu seiner Datei.")
    return info


def _empty(conn: psycopg.Connection) -> bool:
    return not _tables(conn)


def restore(file: Path, manifest: Path, url: str, key: bytes, *, workdir: Path | None = None) -> dict[str, int]:
    """Stellt eine Sicherung in eine LEERE Datenbank wieder her und prueft jede Zeilenzahl gegen das Manifest.

    Eine Datenbank mit Tabellen wird nie ueberschrieben: Wiederherstellen heisst neue, leere Datenbank anlegen,
    hierhin wiederherstellen und danach die Dienste auf sie umstellen."""
    info = read_manifest(manifest)
    if file.name != info["file"]:
        raise BackupError("Datei und Manifest gehoeren nicht zusammen.")
    if sha256_file(file) != info["sha256"]:
        raise BackupError(f"Pruefsumme von {file.name} stimmt nicht: Datei veraendert oder unvollstaendig.")
    with psycopg.connect(url) as conn:
        if not _empty(conn):
            raise BackupError("Ziel-Datenbank ist nicht leer. Wiederherstellung nur in eine leere Datenbank.")
        check_versions(conn)
    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        plain = Path(tmp) / "plain.dump"
        with file.open("rb") as src, plain.open("wb") as dst:
            decrypt_stream(src, dst, key)
        # --dbname nur mit dem Namen; Rechner, Benutzer und Passwort kommen ueber die Umgebung (_run)
        _run([tool("pg_restore"), "--exit-on-error", "--single-transaction", "--no-owner", "--no-privileges",
              "--dbname=" + _libpq_env(url)["PGDATABASE"], str(plain)], url)
    with psycopg.connect(url) as conn:
        rows = count_rows(conn)
        schema = _schema_version(conn)
    if rows != info["rows"]:
        diff = {t: (info["rows"].get(t), rows.get(t)) for t in set(rows) | set(info["rows"]) if rows.get(t) != info["rows"].get(t)}
        raise BackupError(f"Wiederhergestellte Zeilen weichen vom Manifest ab: {diff}")
    if schema != info["schema"]:
        raise BackupError(f"Schema-Stand {schema} statt {info['schema']}.")
    return rows


def prune(dest: Path, environment: str, keep: int) -> list[Path]:
    """Behaelt die neuesten ``keep`` Sicherungen dieser Umgebung. Fremde Dateien bleiben unberuehrt."""
    if keep < 1:
        raise BackupError("Mindestens eine Sicherung muss bleiben.")
    mine = sorted((p for p in dest.iterdir() if (m := NAME.match(p.name)) and m["env"] == environment),
                  key=lambda p: NAME.match(p.name)["stamp"])
    removed = []
    for old in mine[:-keep]:
        for path in (old, old.with_name(old.name + ".json")):
            if path.exists():
                path.unlink()
                removed.append(path)
    return removed


def backup(url: str, dest: Path, environment: str, key: bytes, *, now: datetime, verify_url: str, keep: int,
           workdir: Path | None = None, before_verify: Callable[[Path], None] | None = None) -> Result:
    """Sichern, aus dem Zielordner zurueck in die leere Pruefdatenbank ``verify_url`` wiederherstellen,
    vergleichen, erst dann aufraeumen."""
    place = lambda u: tuple(_libpq_env(u).get(k) for k in ("PGHOST", "PGPORT", "PGDATABASE"))
    if place(verify_url) == place(url):
        raise BackupError("Pruefdatenbank darf nicht die Betriebsdatenbank sein.")
    file, manifest, rows, _ = create(url, dest, environment, key, now=now, workdir=workdir)
    if before_verify is not None:
        before_verify(file)
    restore(file, manifest, verify_url, key, workdir=workdir)
    removed = prune(dest, environment, keep)
    return Result(file, manifest, rows, read_manifest(manifest)["sha256"], file.stat().st_size, True, removed)


def reset_verify_db(admin_url: str, name: str) -> str:
    """Legt die Pruefdatenbank neu und leer an (vorherige Pruefung wird verworfen). Liefert ihre Adresse."""
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name) or "verify" not in name:
        raise BackupError(f"Ungueltiger Name der Pruefdatenbank {name!r} (muss 'verify' enthalten).")
    with psycopg.connect(admin_url, autocommit=True) as admin:
        ident = sql.Identifier(name)
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(ident))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
    info = conninfo.conninfo_to_dict(admin_url)
    info["dbname"] = name
    return conninfo.make_conninfo(**info)
