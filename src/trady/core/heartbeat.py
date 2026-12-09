"""Lebenszeichen und Alarm (Betriebssicherung 3).

Der Bot schreibt bei jedem Durchlauf ein Lebenszeichen. Ein EXTERNER Waechter
(eigener Prozess, am besten auf einem anderen Rechner) prueft es und warnt per
Telegram, wenn es aelter als 5 Minuten ist. Zusaetzlich kann der Bot einen
Dienst wie healthchecks.io anpingen (``HEALTHCHECK_URL``), der selbst Alarm
schlaegt, wenn der Ping ausbleibt. Das deckt auch den Fall ab, dass der ganze
Server ausfaellt.
"""

from __future__ import annotations

import json
from trady.core.db import Connection
import time
import urllib.request
from typing import Callable

from trady.core.db import audit, kv_get, kv_set

KEY = "heartbeat"
PING_ERROR = "heartbeat_ping_error"
MAX_AGE_S = 300


def beat(conn: Connection, *, clock: Callable[[], float] = time.time,
         ping: Callable[[], None] | None = None) -> None:
    kv_set(conn, KEY, str(int(clock() * 1000)))
    if ping:
        failed = kv_get(conn, PING_ERROR)
        try:
            ping()
        except Exception as exc:        # der Handel laeuft weiter, aber der Ausfall wird festgehalten (einmal, nicht je Durchlauf)
            if failed is None:
                kv_set(conn, PING_ERROR, f"{type(exc).__name__}: {exc}")
                audit(conn, "heartbeat_ping_failed", {"error": f"{type(exc).__name__}: {exc}"})
        else:
            if failed is not None:
                conn.execute("DELETE FROM kv WHERE key = ?", (PING_ERROR,))
                conn.commit()
                audit(conn, "heartbeat_ping_recovered", {})


def url_ping(url: str) -> Callable[[], None]:
    return lambda: urllib.request.urlopen(url, timeout=10).close()


def age_seconds(conn: Connection, *, clock: Callable[[], float] = time.time) -> float | None:
    """Alter des letzten Lebenszeichens oder None, wenn es noch keines gab."""
    last = kv_get(conn, KEY)
    return None if last is None else clock() - int(last) / 1000


def is_alive(conn: Connection, *, max_age: float = MAX_AGE_S, clock: Callable[[], float] = time.time) -> bool:
    age = age_seconds(conn, clock=clock)
    return age is not None and age <= max_age


class Watchdog:
    """Externer Waechter. Meldet einmal beim Ausfall und einmal bei der Rueckkehr, nicht in Dauerschleife."""

    def __init__(self, read_age: Callable[[], float | None], notify: Callable[[str, str], object],
                 max_age: float = MAX_AGE_S) -> None:
        self.read_age = read_age
        self.notify = notify
        self.max_age = max_age
        self.down = False

    def check(self) -> bool:
        """True, wenn der Bot lebt."""
        try:
            age = self.read_age()
        except Exception:
            age = None
        alive = age is not None and age <= self.max_age
        if not alive and not self.down:
            self.down = True
            detail = "kein Lebenszeichen" if age is None else f"letztes Lebenszeichen vor {age / 60:.0f} Minuten"
            self.notify("alarm", f"Der Bot meldet sich nicht ({detail}). Bitte pruefen.")
        elif alive and self.down:
            self.down = False
            self.notify("alarm", "Der Bot meldet sich wieder.")
        return alive


def http_age_reader(url: str, token: str) -> Callable[[], float | None]:
    """Liest das Alter des Lebenszeichens vom Dashboard (``/health``), fuer einen Waechter auf einem anderen Rechner.

    ``/health`` verlangt das Token aus ``TRADY_HEALTH_TOKEN``; es wird als Bearer-Token mitgeschickt.
    """
    if not token:
        raise ValueError("TRADY_HEALTH_TOKEN fehlt: /health ist nur mit Token erreichbar")

    def read() -> float | None:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode()).get("heartbeat_age_seconds")

    return read
