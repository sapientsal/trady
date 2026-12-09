import json
import re

import pytest

from tests.conftest import T0
from trady import db
from trady.config import load_config
from trady.dashboard import auth
from trady.dashboard.app import COOKIE, Dashboard
from trady.ops import heartbeat
from trady.risk.limits import seed_limits
from trady.risk.manager import RiskManager

NOW = T0 + 1000 * 3_600_000
PASSWORD = "ein-langes-passwort"


@pytest.fixture
def app(tmp_path):
    path = tmp_path / "t.sqlite"
    conn = db.connect(path)
    auth.create_user(conn, "sal", PASSWORD, now=NOW)
    seed_limits(conn, load_config())
    clock = {"t": NOW / 1000}
    dash = Dashboard(lambda: db.connect(path), load_config(), clock=lambda: clock["t"])
    dash.conn, dash.clock = conn, clock
    return dash


def login(app, password=PASSWORD, user="sal"):
    status, headers, body = app.handle("POST", "/login", {}, f"username={user}&password={password}".encode())
    cookie = headers.get("Set-Cookie", "").split(";")[0]
    return status, {"Cookie": cookie}, body


def csrf_of(app, headers):
    _, _, body = app.handle("GET", "/", headers)
    return re.search(r'name="csrf" value="([^"]+)"', body.decode()).group(1)


def test_passwords_are_hashed_and_rules_enforced(app):
    row = app.conn.execute("SELECT * FROM users").fetchone()
    assert PASSWORD not in row["password_hash"] and len(row["password_hash"]) == 64 and row["role"] == "admin"
    with pytest.raises(auth.AuthError, match="zu kurz"):
        auth.create_user(app.conn, "x", "kurz", now=NOW)
    with pytest.raises(auth.AuthError, match="gibt es schon"):
        auth.create_user(app.conn, "sal", PASSWORD, now=NOW)
    with pytest.raises(auth.AuthError, match="Rolle"):
        auth.create_user(app.conn, "y", PASSWORD, role="kunde", now=NOW)


def test_everything_except_health_needs_a_login(app):
    assert app.handle("GET", "/", {})[0] == 303 and app.handle("GET", "/", {})[1]["Location"] == "/login"
    assert app.handle("POST", "/kill", {}, b"confirm=ja")[0] == 303
    assert not RiskManager(app.conn).killed
    status, headers, body = app.handle("GET", "/health", {})
    assert status == 200 and json.loads(body) == {"alive": False, "heartbeat_age_seconds": None}
    heartbeat.beat(app.conn, clock=lambda: app.clock["t"] - 30)
    assert json.loads(app.handle("GET", "/health", {})[2])["alive"] is True


def test_login_sets_a_hardened_cookie_and_shows_the_dashboard(app):
    status, headers, _ = app.handle("POST", "/login", {}, f"username=sal&password={PASSWORD}".encode())
    cookie = headers["Set-Cookie"]
    assert status == 303 and "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Secure" in cookie
    token = cookie.split(";")[0].split("=", 1)[1]
    assert app.conn.execute("SELECT COUNT(*) FROM sessions WHERE token_hash = ?", (token,)).fetchone()[0] == 0   # nur der Hash liegt in der DB
    status, headers, body = app.handle("GET", "/", {"Cookie": f"{COOKIE}={token}"})
    html = body.decode()
    assert status == 200 and "Übersicht" in html and "Risiko" in html and "Agenten (Schattenmodus" in html
    assert "Kein Lebenszeichen vom Bot" in html and "Stopp bei 30% Gesamtverlust" in html
    assert "default-src 'none'" in headers["Content-Security-Policy"] and headers["X-Frame-Options"] == "DENY"
    # Sitzung laeuft ab
    app.clock["t"] += 13 * 3600
    assert app.handle("GET", "/", {"Cookie": f"{COOKIE}={token}"})[0] == 303


def test_wrong_passwords_are_rejected_and_throttled(app):
    for _ in range(5):
        status, _, body = login(app, "falsch-falsch-falsch")
        assert status == 401 and "falsch" in body.decode()
    status, _, body = login(app)                                      # jetzt gesperrt, auch mit richtigem Passwort
    assert status == 401 and "Zu viele Fehlversuche" in body.decode()
    app.clock["t"] += 16 * 60
    assert login(app)[0] == 303
    assert login(app, user="gibtsnicht")[0] == 401


def test_kill_button_needs_csrf_and_confirmation(app):
    _, headers, _ = login(app)
    token = csrf_of(app, headers)
    assert app.handle("POST", "/kill", headers, b"confirm=ja")[0] == 403
    assert app.handle("POST", "/kill", headers, b"confirm=ja&csrf=falsch")[0] == 403
    assert app.handle("POST", "/kill", headers, f"csrf={token}".encode())[0] == 403           # ohne Bestaetigung
    assert not RiskManager(app.conn).killed
    assert app.handle("POST", "/kill", headers, f"csrf={token}&confirm=ja".encode())[0] == 303
    risk = RiskManager(app.conn)
    assert risk.killed and risk.kill_reason == "Knopf im Dashboard"
    assert app.conn.execute("SELECT actor FROM audit_log WHERE event LIKE '%kill%' ORDER BY id DESC").fetchone()[0] == "sal (dashboard)"
    html = app.handle("GET", "/", headers)[2].decode()
    assert "NOTABSCHALTUNG aktiv" in html and 'action="/kill"' not in html


def test_foreign_text_is_escaped(app):
    app.conn.execute("INSERT INTO notifications (ts, kind, text, delivered) VALUES (?, 'info', '<script>alert(1)</script>', 0)", (NOW,))
    app.conn.execute("INSERT INTO macro_events (ts, topic, direction, importance, recommendation, summary, confirmed)"
                     " VALUES (?, 'zinsen', 'negativ', 0.9, 'risiko_runter', '<img src=x onerror=1>', 1)", (NOW,))
    app.conn.commit()
    _, headers, _ = login(app)
    html = app.handle("GET", "/", headers)[2].decode()
    assert "<script>" not in html and "&lt;script&gt;" in html and "<img" not in html


def test_logout_ends_the_session(app):
    _, headers, _ = login(app)
    token = csrf_of(app, headers)
    assert app.handle("POST", "/logout", headers, f"csrf={token}".encode())[0] == 303
    assert app.handle("GET", "/", headers)[0] == 303


def test_dashboard_renders_a_real_paper_run(tmp_path, monkeypatch, capsys):
    from trady import cli

    monkeypatch.setenv("TRADY_DB_PATH", str(tmp_path / "trady.sqlite"))
    monkeypatch.setenv("TRADY_DASHBOARD_PASSWORD", PASSWORD)
    assert cli.main(["--synthetic", "paper", "--ticks", "1"]) == 0
    assert cli.main(["--synthetic", "dashboard-user", "sal"]) == 0
    assert cli.main(["--synthetic", "dashboard-user", "sal"]) == 2          # gibt es schon
    path = tmp_path / "synthetic.sqlite"
    dash = Dashboard(lambda: db.connect(path), load_config(), synthetic=True)
    _, headers, _ = login(dash)
    status, _, body = dash.handle("GET", "/", headers)
    html = body.decode()
    assert status == 200 and "TESTDATEN" in html and "sma_trend" in html and "volatility_squeeze" in html
    assert "1,000.00" in html and "Kein Lebenszeichen" not in html
