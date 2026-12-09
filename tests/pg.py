"""Test-Datenbank: echtes PostgreSQL, keine Attrappe.

Mit ``TRADY_TEST_ADMIN_URL`` wird ein vorhandener Server benutzt (das Konto muss
Datenbanken anlegen duerfen). Sonst startet ein eigener Wegwerf-Cluster aus den
installierten PostgreSQL-Programmen. Fehlen sie, schlagen die Tests fehl statt
still uebersprungen zu werden.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

BIN_DIRS = ["/usr/lib/postgresql/16/bin", "/usr/lib/postgresql/17/bin", "/usr/lib/postgresql/15/bin",
            "/opt/homebrew/opt/postgresql@16/bin", "/usr/local/opt/postgresql@16/bin"]


def _bin(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for d in BIN_DIRS:
        if (Path(d) / name).exists():
            return str(Path(d) / name)
    raise RuntimeError(f"PostgreSQL-Programm '{name}' nicht gefunden. PostgreSQL 16 installieren oder TRADY_TEST_ADMIN_URL setzen.")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Cluster:
    """Wegwerf-Cluster nur fuer Tests: lauscht auf 127.0.0.1, ohne Passwort, ohne fsync."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="trady-pg-"))
        self.port = _free_port()
        self.as_root = os.geteuid() == 0
        if self.as_root:                                 # PostgreSQL startet nie als root
            shutil.chown(self.dir, "postgres", "postgres")

    def _run(self, *cmd: str) -> None:
        full = ["runuser", "-u", "postgres", "--", *cmd] if self.as_root else list(cmd)
        result = subprocess.run(full, capture_output=True, text=True, cwd=self.dir)
        if result.returncode != 0:
            raise RuntimeError(f"{cmd[0]} fehlgeschlagen: {result.stdout}\n{result.stderr}")

    def start(self) -> str:
        data = str(self.dir / "data")
        self._run(_bin("initdb"), "-D", data, "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C")
        options = (f"-p {self.port} -c listen_addresses=127.0.0.1 -c unix_socket_directories='' -c fsync=off"
                   " -c synchronous_commit=off -c full_page_writes=off -c max_connections=200 -c timezone=UTC")
        self._run(_bin("pg_ctl"), "-D", data, "-o", options, "-l", str(self.dir / "log"), "-w", "start")
        return f"postgresql://postgres@127.0.0.1:{self.port}/postgres"

    def stop(self) -> None:
        self._run(_bin("pg_ctl"), "-D", str(self.dir / "data"), "-m", "immediate", "stop")
        shutil.rmtree(self.dir, ignore_errors=True)
