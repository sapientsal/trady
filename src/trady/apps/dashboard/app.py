"""Das Dashboard als kleine Web-Anwendung (nur Standardbibliothek, kein JavaScript). Seiten in ``pages.py``.

``Dashboard.handle`` ist eine reine Funktion von Anfrage zu Antwort und damit
ohne Netz testbar. Jede Anfrage oeffnet ihre eigene Datenbankverbindung.
Alle Texte aus der Datenbank werden vor der Ausgabe maskiert: Nachrichten und
Agenten-Begruendungen sind fremde Inhalte.
"""

from __future__ import annotations

import hmac
import json
import logging
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs

from trady.apps.dashboard import auth
from trady.apps.dashboard.pages import PAGES, render_login, render_page
from trady.core import heartbeat
from trady.core.config import Config
from trady.core.db import Connection
from trady.core.money import jsonable

COOKIE = "trady_session"
Response = tuple[int, dict[str, str], bytes]

# -- Anfragen ------------------------------------------------------------------

class Dashboard:
    def __init__(self, connect: Callable[[], Connection], cfg: Config, *, clock: Callable[[], float] = time.time,
                 secure_cookie: bool = True, synthetic: bool = False, health_token: str | None = None) -> None:
        self._connect, self.cfg, self._clock = connect, cfg, clock
        self.secure_cookie, self.synthetic = secure_cookie, synthetic
        if health_token is not None and len(health_token) < 32:
            raise ValueError("TRADY_HEALTH_TOKEN muss mindestens 32 Zeichen haben")
        self._health_token = health_token       # ohne Token gibt es /health nicht

    def _health_allowed(self, headers: dict[str, str]) -> bool:
        given = {k.lower(): v for k, v in headers.items()}.get("authorization", "")
        expected = f"Bearer {self._health_token}"
        return self._health_token is not None and hmac.compare_digest(given.encode(), expected.encode())

    def _headers(self, extra: dict[str, str] | None = None, content: str = "text/html; charset=utf-8") -> dict[str, str]:
        base = {"Content-Type": content, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"}
        return {**base, **(extra or {})}

    def _cookie(self, token: str, max_age: int) -> str:
        secure = "; Secure" if self.secure_cookie else ""
        return f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}{secure}"

    def _redirect(self, to: str, cookie: str | None = None) -> Response:
        headers = self._headers({"Location": to})
        if cookie:
            headers["Set-Cookie"] = cookie
        return 303, headers, b""

    def handle(self, method: str, path: str, headers: dict[str, str], body: bytes = b"") -> Response:
        path = path.split("?", 1)[0]
        now = int(self._clock() * 1000)
        conn = self._connect()
        try:
            if path == "/health" and method == "GET":       # fuer den Waechter: nur mit Token, nur das Alter des Lebenszeichens
                if not self._health_allowed(headers):
                    return 401, self._headers(content="text/plain; charset=utf-8"), b"Nicht angemeldet."
                age = heartbeat.age_seconds(conn, clock=self._clock)
                others = {str(k): float(v) for k, v in self.cfg.require("monitoring.services").items() if k != "bot"}
                data = {"alive": age is not None and age <= heartbeat.MAX_AGE_S, "heartbeat_age_seconds": age,
                        "services": heartbeat.service_report(conn, others, clock=self._clock)}
                return 200, self._headers(content="application/json"), json.dumps(data, default=jsonable).encode()
            cookies = SimpleCookie(headers.get("Cookie", ""))
            token = cookies[COOKIE].value if COOKIE in cookies else None
            sess = auth.session(conn, token, now)
            form = {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()} if method == "POST" else {}

            if path == "/login":
                if method == "GET":
                    return 200, self._headers(), render_login().encode()
                try:
                    new = auth.login(conn, form.get("username", ""), form.get("password", ""), now)
                except auth.AuthError as exc:
                    return 401, self._headers(), render_login(str(exc)).encode()
                return self._redirect("/", self._cookie(new, auth.SESSION_MS // 1000))
            if sess is None:
                return self._redirect("/login")
            if method == "POST":
                if not form.get("csrf") or form["csrf"] != sess.csrf:
                    return 403, self._headers(), "Ungültige Anfrage (CSRF).".encode()
                if path == "/logout":
                    auth.logout(conn, token)
                    return self._redirect("/login", self._cookie("", 0))
                return 404, self._headers(), b"Nicht gefunden."
            if path in PAGES and method == "GET":
                return 200, self._headers(), render_page(conn, self.cfg, sess, now, path, synthetic=self.synthetic).encode()
            return 404, self._headers(), b"Nicht gefunden."
        finally:
            conn.close()


def serve(app: Dashboard, host: str = "127.0.0.1", port: int = 8080) -> None:
    class Handler(BaseHTTPRequestHandler):
        def _run(self, method: str) -> None:
            length = min(int(self.headers.get("Content-Length") or 0), 10_000)
            body = self.rfile.read(length) if length else b""
            try:
                status, headers, payload = app.handle(method, self.path, dict(self.headers.items()), body)
            except Exception:           # keine Interna nach aussen, aber vollstaendig ins Log
                logging.getLogger("trady.dashboard").exception("Fehler bei %s %s", method, self.path.split("?", 1)[0])
                status, headers, payload = 500, {"Content-Type": "text/plain; charset=utf-8"}, b"Interner Fehler."
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            self._run("GET")

        def do_POST(self) -> None:
            self._run("POST")

        def log_message(self, *args: Any) -> None:
            pass

    ThreadingHTTPServer((host, port), Handler).serve_forever()
