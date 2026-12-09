"""Benachrichtigungen per Telegram bei Trades, Fehlern und Stopps (Bauplan 9).

Jede Meldung wird zuerst in der Datenbank gespeichert, dann verschickt. Ohne
Token laeuft alles genauso, nur ohne Versand: die Meldungen stehen dann im
Dashboard. Token und Chat-ID kommen aus Umgebungsvariablen, nie aus dem Repo.

Telegram-Befehle (nur aus dem eingestellten Chat): ``/stop`` loest die
Notabschaltung aus, ``/status`` zeigt den Zustand.
"""

from __future__ import annotations

import json
import logging
import os
from trady.core.db import Connection
import urllib.parse
import urllib.request
from typing import Any, Callable

from trady.core.db import audit, kv_get, kv_set, now_ms

Transport = Callable[[str, dict[str, Any]], dict[str, Any]]

API = "https://api.telegram.org/bot{token}/{method}"


def http_transport(token: str) -> Transport:
    def call(method: str, params: dict[str, Any]) -> dict[str, Any]:
        data = urllib.parse.urlencode(params).encode()
        with urllib.request.urlopen(API.format(token=token, method=method), data=data, timeout=15) as resp:
            return json.loads(resp.read().decode())

    return call


class Notifier:
    """Speichert jede Meldung und verschickt sie, wenn Telegram eingerichtet ist."""

    def __init__(self, conn: Connection, *, transport: Transport | None = None, chat_id: str | None = None) -> None:
        self.conn = conn
        self.transport = transport
        self.chat_id = str(chat_id) if chat_id else None

    @classmethod
    def from_env(cls, conn: Connection) -> "Notifier":
        token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
        if token and chat:
            return cls(conn, transport=http_transport(token), chat_id=chat)
        return cls(conn)

    @property
    def enabled(self) -> bool:
        return self.transport is not None and self.chat_id is not None

    def __call__(self, kind: str, text: str) -> bool:
        return self.send(kind, text)

    def send(self, kind: str, text: str) -> bool:
        delivered, error = False, None
        if self.enabled:
            try:
                reply = self.transport("sendMessage", {"chat_id": self.chat_id, "text": f"[{kind}] {text}"[:4000]})
                delivered = bool(reply.get("ok"))
                if not delivered:
                    error = str(reply.get("description", "unbekannter Fehler"))
            except Exception as exc:        # Versandfehler duerfen den Bot nie anhalten
                error = str(exc)
        self.conn.execute("INSERT INTO notifications (ts, kind, text, delivered, error) VALUES (?, ?, ?, ?, ?)",
                          (now_ms(), kind, text, int(delivered), error))
        self.conn.commit()
        return delivered

    def send_direct(self, kind: str, text: str) -> bool:
        """Alarm ohne Datenbank: fuer den Fall, dass genau die Datenbank ausgefallen ist.

        Geht an Telegram (falls eingerichtet) und immer ins Prozess-Log.
        """
        logging.getLogger("trady").critical("[%s] %s", kind, text)
        if not self.enabled:
            return False
        try:
            return bool(self.transport("sendMessage", {"chat_id": self.chat_id, "text": f"[{kind}] {text}"[:4000]}).get("ok"))
        except Exception as exc:        # mehr als das Log bleibt dann nicht
            logging.getLogger("trady").critical("Alarm nicht zustellbar: %r", exc)
            return False

    def poll_commands(self) -> list[str]:
        """Holt neue Befehle. Nachrichten aus fremden Chats werden verworfen und protokolliert."""
        if not self.enabled:
            return []
        offset = int(kv_get(self.conn, "telegram_offset", "0"))
        try:
            reply = self.transport("getUpdates", {"offset": offset, "timeout": 0})
        except Exception as exc:
            audit(self.conn, "telegram_error", {"error": str(exc)})
            return []
        commands = []
        for update in reply.get("result", []):
            offset = max(offset, int(update["update_id"]) + 1)
            message = update.get("message") or {}
            text = (message.get("text") or "").strip()
            chat = str((message.get("chat") or {}).get("id"))
            if chat != self.chat_id:
                audit(self.conn, "telegram_foreign_chat", {"chat": chat})
                continue
            if text.startswith("/"):
                commands.append(text.split()[0].split("@")[0].lower())
        kv_set(self.conn, "telegram_offset", str(offset))
        return commands
