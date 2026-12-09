"""Datenbank: PostgreSQL, Schema ueber Alembic (Bauplan V1.1, A).

Jede Tabelle traegt eine Konto-ID. Gemeinsame Daten (Kerzen, Nachrichten)
gehoeren dem Systemkonto 0. Protokoll, Trades, Tagebuch und Holdout-Nutzung
sind unveraenderbar: Trigger verhindern UPDATE, DELETE und TRUNCATE.

Jede Umgebung (dev, paper, live) hat ihre eigene Datenbank. Die Datenbank
merkt sich, zu welcher Umgebung sie gehoert. Passt das nicht zu ``TRADY_ENV``,
wird die Verbindung abgelehnt.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable, Sequence

import psycopg

from trady.core.money import jsonable

SCHEMA_HEAD = "0006"            # muss der neuesten Migration entsprechen (Test prueft das)
SYSTEM_ACCOUNT_ID = 0
DEFAULT_ACCOUNT_ID = 1
ENVIRONMENTS = ("dev", "paper", "live")
MIGRATIONS = Path(__file__).resolve().parent / "migrations"

IntegrityError = psycopg.errors.IntegrityError
Error = psycopg.Error


class DatabaseError(RuntimeError):
    """Die Datenbank ist nicht in dem Zustand, den der Bot braucht. Der Bot startet dann nicht."""


class Row(tuple):
    """Zeile mit Zugriff ueber Position und Spaltenname."""

    __slots__ = ()
    _names: tuple[str, ...] = ()
    _index: dict[str, int] = {}

    def __getitem__(self, key):                      # type: ignore[override]
        if isinstance(key, str):
            return tuple.__getitem__(self, self._index[key])
        return tuple.__getitem__(self, key)

    def keys(self) -> tuple[str, ...]:
        return self._names


def _row_factory(cursor):
    names = tuple(c.name for c in cursor.description or ())
    cls = type("Row", (Row,), {"__slots__": (), "_names": names, "_index": {n: i for i, n in enumerate(names)}})
    return cls


_PLACEHOLDER = re.compile(r"\?")


def _sql(query: str) -> str:
    """Abfragen stehen im Code mit ``?``. Werte werden immer getrennt uebergeben, nie in den Text gebaut."""
    return _PLACEHOLDER.sub("%s", query.replace("%", "%%"))


class Connection:
    """Duenne Huelle um die psycopg-Verbindung.

    Schlaegt eine Anweisung fehl, wird die laufende Transaktion zurueckgerollt und der
    Fehler weitergereicht. So bleibt die Verbindung benutzbar, und nichts Halbes wird gespeichert.
    """

    def __init__(self, raw: psycopg.Connection, environment: str) -> None:
        self._raw, self.environment = raw, environment

    def execute(self, query: str, params: Sequence[Any] = ()):
        try:
            return self._raw.execute(_sql(query), tuple(params))
        except psycopg.Error:
            self._raw.rollback()
            raise

    def executemany(self, query: str, rows: Iterable[Sequence[Any]]) -> int:
        try:
            with self._raw.cursor() as cur:
                cur.executemany(_sql(query), [tuple(r) for r in rows])
                return cur.rowcount
        except psycopg.Error:
            self._raw.rollback()
            raise

    @property
    def lost(self) -> bool:
        """True, wenn die Verbindung zur Datenbank weg ist (nicht bei einem gewoehnlichen Abfragefehler)."""
        return self._raw.closed or self._raw.broken

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        self._raw.close()

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def now_ms() -> int:
    return int(time.time() * 1000)


def environment() -> str:
    """Umgebung aus ``TRADY_ENV``. Es gibt bewusst keinen Standardwert."""
    env = os.environ.get("TRADY_ENV")
    if env not in ENVIRONMENTS:
        raise DatabaseError(f"TRADY_ENV muss eine von {ENVIRONMENTS} sein, ist aber {env!r}.")
    return env


def database_url(url: str | None = None) -> str:
    url = url or os.environ.get("TRADY_DATABASE_URL")
    if not url:
        raise DatabaseError("TRADY_DATABASE_URL ist nicht gesetzt.")
    if not url.startswith(("postgresql://", "postgres://")):
        raise DatabaseError("TRADY_DATABASE_URL muss mit postgresql:// beginnen.")
    return url


def _open(url: str) -> psycopg.Connection:
    raw = psycopg.connect(url, row_factory=_row_factory, options="-c timezone=UTC")
    return raw


def upgrade(url: str | None = None, env: str | None = None, revision: str = "head") -> None:
    """Bringt das Schema auf den neuesten Stand und bindet die Datenbank an die Umgebung."""
    from alembic import command
    from alembic.config import Config as AlembicConfig
    from sqlalchemy import create_engine

    url, env = database_url(url), env or environment()
    # Erst pruefen, wem die Datenbank gehoert. Eine fremde Umgebung wird nicht angefasst, auch nicht migriert.
    with _open(url) as raw:
        if raw.execute("SELECT to_regclass('meta')").fetchone()[0] is not None:
            row = raw.execute("SELECT value FROM meta WHERE key = 'environment'").fetchone()
            if row is not None and row[0] != env:
                raise DatabaseError(f"Diese Datenbank gehoert zur Umgebung '{row[0]}', nicht zu '{env}'. Nichts wurde geaendert.")
    engine = create_engine(url.replace("postgres://", "postgresql://", 1).replace("postgresql://", "postgresql+psycopg://", 1))
    try:
        with engine.connect() as connection:
            cfg = AlembicConfig()
            cfg.set_main_option("script_location", str(MIGRATIONS))
            cfg.attributes["connection"] = connection
            command.upgrade(cfg, revision)
            connection.commit()
    finally:
        engine.dispose()
    with _open(url) as raw:
        row = raw.execute("SELECT value FROM meta WHERE key = 'environment'").fetchone()
        if row is None:
            raw.execute("INSERT INTO meta (key, value) VALUES ('environment', %s)", (env,))
        elif row[0] != env:
            raise DatabaseError(f"Diese Datenbank gehoert zur Umgebung '{row[0]}', nicht zu '{env}'.")


def connect(url: str | None = None, env: str | None = None) -> Connection:
    """Oeffnet die Datenbank der Umgebung. Prueft Schema-Stand und Umgebung, legt selbst nichts an."""
    url, env = database_url(url), env or environment()
    raw = _open(url)
    try:
        try:
            version = raw.execute("SELECT version_num FROM alembic_version").fetchone()
            marker = raw.execute("SELECT value FROM meta WHERE key = 'environment'").fetchone()
        except psycopg.errors.UndefinedTable:
            raise DatabaseError("Die Datenbank hat noch kein Schema. Erst 'trady db upgrade' ausfuehren.") from None
        if version is None or version[0] != SCHEMA_HEAD:
            raise DatabaseError(f"Schema-Stand {version[0] if version else None}, erwartet {SCHEMA_HEAD}. Erst 'trady db upgrade' ausfuehren.")
        if marker is None or marker[0] != env:
            raise DatabaseError(f"Diese Datenbank gehoert zur Umgebung '{marker[0] if marker else None}', nicht zu '{env}'.")
        raw.rollback()
    except BaseException:
        raw.close()
        raise
    return Connection(raw, env)


def kv_get(conn: Connection, key: str, default: str | None = None, *, account_id: int = SYSTEM_ACCOUNT_ID) -> str | None:
    """Kleiner Zwischenspeicher je Konto. Ohne Konto: Systemkonto 0 (z. B. Lebenszeichen, Telegram-Zaehler)."""
    row = conn.execute("SELECT value FROM kv WHERE account_id = ? AND key = ?", (account_id, key)).fetchone()
    return row[0] if row else default


def kv_set(conn: Connection, key: str, value: str, *, account_id: int = SYSTEM_ACCOUNT_ID) -> None:
    conn.execute(
        "INSERT INTO kv (account_id, key, value, updated_ts) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (account_id, key) DO UPDATE SET value = excluded.value, updated_ts = excluded.updated_ts",
        (account_id, key, value, now_ms()),
    )
    conn.commit()


def audit(
    conn: Connection,
    event: str,
    payload: dict[str, Any] | None = None,
    *,
    actor: str = "system",
    account_id: int | None = None,
    ts: int | None = None,
) -> int:
    """Schreibt einen unveraenderbaren Protokolleintrag. Ohne Konto: Systemkonto 0."""
    cur = conn.execute(
        "INSERT INTO audit_log (ts, account_id, actor, event, payload_json) VALUES (?, ?, ?, ?, ?) RETURNING id",
        (ts if ts is not None else now_ms(), SYSTEM_ACCOUNT_ID if account_id is None else account_id, actor, event,
         json.dumps(payload or {}, sort_keys=True, default=jsonable)),
    )
    new_id = int(cur.fetchone()[0])
    conn.commit()
    return new_id
