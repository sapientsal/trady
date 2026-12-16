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
        external_ping(conn, ping, PING_ERROR, "heartbeat")


def external_ping(conn: Connection, ping: Callable[[], None], error_key: str, event: str) -> bool:
    """Pingt einen externen Dienst (z. B. healthchecks.io). Ein Fehler haelt den Aufrufer nicht an, wird aber
    festgehalten: einmal beim Ausfall (``<event>_ping_failed``) und einmal bei der Rueckkehr, nicht je Durchlauf."""
    failed = kv_get(conn, error_key)
    try:
        ping()
    except Exception as exc:
        if failed is None:
            kv_set(conn, error_key, f"{type(exc).__name__}: {exc}")
            audit(conn, f"{event}_ping_failed", {"error": f"{type(exc).__name__}: {exc}"})
        return False
    if failed is not None:
        conn.execute("DELETE FROM kv WHERE key = ?", (error_key,))
        conn.commit()
        audit(conn, f"{event}_ping_recovered", {})
    return True


def service_key(name: str) -> str:
    """Lebenszeichen je Dienst. Der Handelsprozess ("bot") behaelt seinen bisherigen Schluessel."""
    if not name or ":" in name:
        raise ValueError(f"Ungueltiger Dienstname {name!r}")
    return KEY if name == "bot" else f"{KEY}:{name}"


def beat_service(conn: Connection, name: str, *, clock: Callable[[], float] = time.time) -> None:
    """Lebenszeichen eines Dienstes ausser dem Handelsprozess (Spread-Messung, Download, Research, Sicherung)."""
    if name == "bot":
        raise ValueError("Das Lebenszeichen des Handelsprozesses schreibt nur beat()")
    kv_set(conn, service_key(name), str(int(clock() * 1000)))


def service_age(conn: Connection, name: str, *, clock: Callable[[], float] = time.time) -> float | None:
    last = kv_get(conn, service_key(name))
    return None if last is None else clock() - int(last) / 1000


def service_report(conn: Connection, services: dict[str, float], *,
                   clock: Callable[[], float] = time.time) -> dict[str, dict[str, float | bool | None]]:
    """Je Dienst: Alter des Lebenszeichens, erlaubtes Hoechstalter, lebt er."""
    out = {}
    for name, max_age in services.items():
        age = service_age(conn, name, clock=clock)
        out[name] = {"age_seconds": age, "max_age_seconds": float(max_age),
                     "alive": age is not None and age <= float(max_age)}
    return out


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
    """Externer Waechter. Meldet einmal beim Ausfall und einmal bei der Rueckkehr, nicht in Dauerschleife.

    Eine Meldung gilt erst als erledigt, wenn sie zugestellt ist: liefert ``notify`` ``False`` oder wirft es, wird
    sie im Abstand ``retry_every`` Sekunden wiederholt, bis sie ankommt (T2-F01: Server- und Netzstoerungen treffen
    oft Bot und Telegram zugleich). Hat der Nutzer vom Ausfall nie erfahren und der Dienst lebt wieder, entfaellt
    auch die Entwarnung."""

    def __init__(self, read_age: Callable[[], float | None], notify: Callable[[str, str], object],
                 max_age: float = MAX_AGE_S, name: str = "Der Bot", retry_every: float = 300.0,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self.read_age = read_age
        self.notify = notify
        self.max_age = max_age
        self.name = name
        self.retry_every, self._monotonic = retry_every, monotonic
        self.down = False                 # letzter gemessener Stand
        self.told_down = False            # der Nutzer hat die Ausfallmeldung bekommen
        self._pending: str | None = None  # Meldung, die noch nicht zugestellt ist
        self._last_try: float | None = None

    def _deliver(self) -> bool:
        if self._pending is None:
            return True
        now = self._monotonic()
        if self._last_try is not None and now - self._last_try < self.retry_every:
            return False
        self._last_try = now
        try:
            delivered = self.notify("alarm", self._pending) is not False
        except Exception:                 # Versand selbst gestoert: bleibt offen und wird wiederholt
            delivered = False
        if delivered:
            self._pending, self._last_try = None, None
        return delivered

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
            self._pending, self._last_try = f"{self.name} meldet sich nicht ({detail}). Bitte pruefen.", None
            self.told_down = self._deliver()
        elif alive and self.down:
            self.down = False
            if self.told_down:
                self._pending, self._last_try = f"{self.name} meldet sich wieder.", None
                self.told_down = False
            else:                         # vom Ausfall hat niemand erfahren: keine Entwarnung ohne Alarm
                self._pending, self._last_try = None, None
            self._deliver()
        elif self._pending is not None:
            delivered = self._deliver()
            if delivered and self.down:
                self.told_down = True
        return alive


def http_age_reader(url: str, token: str, service: str = "bot") -> Callable[[], float | None]:
    """Liest das Alter des Lebenszeichens vom Dashboard (``/health``), fuer einen Waechter auf einem anderen Rechner.

    ``/health`` verlangt das Token aus ``TRADY_HEALTH_TOKEN``; es wird als Bearer-Token mitgeschickt.
    """
    if not token:
        raise ValueError("TRADY_HEALTH_TOKEN fehlt: /health ist nur mit Token erreichbar")

    def read() -> float | None:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
        if service == "bot":
            return data.get("heartbeat_age_seconds")
        entry = data.get("services", {}).get(service)
        if entry is None:
            raise ValueError(f"/health kennt den Dienst {service!r} nicht")
        return entry.get("age_seconds")

    return read
