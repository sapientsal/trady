"""Anmeldung: Passwoerter als scrypt-Hash, Sitzungen in der Datenbank, Bremse gegen Durchprobieren."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from dataclasses import dataclass

from trady.core.db import DEFAULT_ACCOUNT_ID, audit

SESSION_MS = 12 * 3_600_000
LOCK_WINDOW_MS = 15 * 60_000
MAX_FAILURES = 5
MIN_PASSWORD = 12
ROLES = ("admin",)


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class Session:
    user_id: int
    username: str
    role: str
    csrf: str


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32).hex()


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_user(conn: sqlite3.Connection, username: str, password: str, *, role: str = "admin", now: int,
                account_id: int = DEFAULT_ACCOUNT_ID) -> None:
    if role not in ROLES:
        raise AuthError(f"Unbekannte Rolle {role!r}")
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"Passwort zu kurz: mindestens {MIN_PASSWORD} Zeichen")
    if not username or not username.replace("_", "").replace("-", "").isalnum():
        raise AuthError("Benutzername: nur Buchstaben, Ziffern, - und _")
    salt = secrets.token_bytes(16)
    try:
        conn.execute("INSERT INTO users (account_id, username, password_hash, salt, role, created_ts) VALUES (?, ?, ?, ?, ?, ?)",
                     (account_id, username, _hash(password, salt), salt.hex(), role, now))
    except sqlite3.IntegrityError:
        conn.rollback()         # sonst bleibt die Schreibsperre stehen und blockiert den Bot
        raise AuthError(f"Benutzer {username!r} gibt es schon") from None
    conn.commit()
    audit(conn, "user_created", {"username": username, "role": role}, actor="setup", account_id=account_id)


def set_password(conn: sqlite3.Connection, username: str, password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"Passwort zu kurz: mindestens {MIN_PASSWORD} Zeichen")
    salt = secrets.token_bytes(16)
    cur = conn.execute("UPDATE users SET password_hash = ?, salt = ? WHERE username = ?", (_hash(password, salt), salt.hex(), username))
    if not cur.rowcount:
        raise AuthError(f"Benutzer {username!r} gibt es nicht")
    conn.execute("DELETE FROM sessions WHERE user_id = (SELECT id FROM users WHERE username = ?)", (username,))
    conn.commit()
    audit(conn, "password_changed", {"username": username}, actor="setup")


def login(conn: sqlite3.Connection, username: str, password: str, now: int) -> str:
    """Liefert den Sitzungs-Token. Nach 5 Fehlversuchen in 15 Minuten ist der Benutzer voruebergehend gesperrt."""
    username = username[:64]
    failures = conn.execute("SELECT COUNT(*) FROM login_attempts WHERE username = ? AND ok = 0 AND ts > ?",
                            (username, now - LOCK_WINDOW_MS)).fetchone()[0]
    if failures >= MAX_FAILURES:
        raise AuthError("Zu viele Fehlversuche. Bitte in 15 Minuten erneut versuchen.")
    row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    # auch ohne Treffer rechnen, damit die Antwortzeit nicht verraet, ob es den Benutzer gibt
    candidate = _hash(password, bytes.fromhex(row["salt"]) if row else b"0" * 16)
    ok = row is not None and hmac.compare_digest(candidate, row["password_hash"])
    conn.execute("INSERT INTO login_attempts (ts, username, ok) VALUES (?, ?, ?)", (now, username, int(ok)))
    conn.commit()
    if not ok:
        audit(conn, "login_failed", {"username": username})
        raise AuthError("Benutzername oder Passwort falsch.")
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM sessions WHERE expires_ts < ?", (now,))
    conn.execute("INSERT INTO sessions (token_hash, user_id, csrf, expires_ts) VALUES (?, ?, ?, ?)",
                 (_digest(token), row["id"], secrets.token_urlsafe(24), now + SESSION_MS))
    conn.commit()
    audit(conn, "login", {"username": username}, actor=username)
    return token


def session(conn: sqlite3.Connection, token: str | None, now: int) -> Session | None:
    if not token:
        return None
    row = conn.execute("SELECT s.csrf, u.id, u.username, u.role FROM sessions s JOIN users u ON u.id = s.user_id"
                       " WHERE s.token_hash = ? AND s.expires_ts > ?", (_digest(token), now)).fetchone()
    return Session(row["id"], row["username"], row["role"], row["csrf"]) if row else None


def logout(conn: sqlite3.Connection, token: str | None) -> None:
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_digest(token),))
        conn.commit()
