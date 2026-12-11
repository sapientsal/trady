import json
import re

import pytest

from tests.conftest import T0
from trady.core import db
from trady.core.config import load_config
from trady.apps.dashboard import auth
from trady.apps.dashboard.app import COOKIE, Dashboard
from trady.core import heartbeat
from trady.trading.risk.limits import seed_limits
from trady.trading.osm import StopFlags
from trady.trading.risk import config as risk_config

NOW = T0 + 1000 * 3_600_000
PASSWORD = "ein-langes-passwort"


@pytest.fixture
def app():
    conn = db.connect()
    auth.create_user(conn, "sal", PASSWORD, now=NOW)
    seed_limits(conn, load_config())
    risk_config.seed(conn, load_config())                  # wie build_paper beim ersten Start
    clock = {"t": NOW / 1000}
    dash = Dashboard(db.connect, load_config(), clock=lambda: clock["t"])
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


HEALTH_TOKEN = "h" * 40


def test_every_endpoint_needs_authentication(app):
    assert app.handle("GET", "/", {})[0] == 303 and app.handle("GET", "/", {})[1]["Location"] == "/login"
    assert app.handle("POST", "/kill", {}, b"confirm=ja")[0] == 303
    assert StopFlags(app.conn).level() == "none"
    # /health gibt es ohne eingerichtetes Token gar nicht, und mit Token nur fuer den, der es kennt
    assert app.handle("GET", "/health", {})[0] == 401
    assert app.handle("GET", "/health", {"Authorization": f"Bearer {HEALTH_TOKEN}"})[0] == 401
    guarded = Dashboard(db.connect, load_config(), clock=lambda: app.clock["t"], health_token=HEALTH_TOKEN)
    for headers in ({}, {"Authorization": "Bearer falsch"}, {"Authorization": HEALTH_TOKEN}, {"Authorization": "Bearer "}):
        status, _, body = guarded.handle("GET", "/health", headers)
        assert status == 401 and b"heartbeat" not in body
    ok = {"authorization": f"Bearer {HEALTH_TOKEN}"}
    status, _, body = guarded.handle("GET", "/health", ok)
    assert status == 200 and {k: v for k, v in json.loads(body).items() if k != "services"} == {"alive": False, "heartbeat_age_seconds": None}
    heartbeat.beat(app.conn, clock=lambda: app.clock["t"] - 30)
    assert json.loads(guarded.handle("GET", "/health", ok)[2])["alive"] is True
    with pytest.raises(ValueError):
        Dashboard(db.connect, load_config(), health_token="kurz")


def test_post_without_valid_csrf_token_is_refused(app):
    _, headers, _ = login(app)
    for body in (b"", b"csrf=", b"csrf=falsch"):
        status, _, text = app.handle("POST", "/logout", headers, body)
        assert status == 403 and "CSRF" in text.decode()
    assert app.handle("GET", "/", headers)[0] == 200                # die Sitzung lebt noch: niemand wurde abgemeldet


def test_rendering_the_dashboard_writes_nothing(app):
    """Nur lesend, auch technisch: nach dem Anzeigen steht in keiner Tabelle eine Zeile mehr (ausser der Sitzung vom Login)."""
    app.conn.execute("DELETE FROM risk_limits")                    # Bot noch nie gestartet: keine Grenzen
    app.conn.commit()
    _, headers, _ = login(app)
    tables = [r[0] for r in app.conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' ORDER BY 1").fetchall()]

    def counts():
        app.conn.commit()
        return {t: app.conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}

    before = counts()
    for page in ("/", "/strategies", "/risk", "/journal", "/infrastructure"):
        assert app.handle("GET", page, headers)[0] == 200
    assert "Noch keine Risikogrenzen gesetzt" in app.handle("GET", "/risk", headers)[2].decode()
    assert counts() == before


def test_login_sets_a_hardened_cookie_and_shows_the_dashboard(app):
    status, headers, _ = app.handle("POST", "/login", {}, f"username=sal&password={PASSWORD}".encode())
    cookie = headers["Set-Cookie"]
    assert status == 303 and "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Secure" in cookie
    token = cookie.split(";")[0].split("=", 1)[1]
    assert app.conn.execute("SELECT COUNT(*) FROM sessions WHERE token_hash = ?", (token,)).fetchone()[0] == 0   # nur der Hash liegt in der DB
    status, headers, body = app.handle("GET", "/", {"Cookie": f"{COOKIE}={token}"})
    html = body.decode()
    assert status == 200 and "Übersicht" in html and "Kein Lebenszeichen vom Bot" in html
    risk = app.handle("GET", "/risk", {"Cookie": f"{COOKIE}={token}"})[2].decode()
    journal = app.handle("GET", "/journal", {"Cookie": f"{COOKIE}={token}"})[2].decode()
    assert "Drawdown Pause 10%" in risk and "Kein Lebenszeichen vom Bot" in risk     # Warnungen auf jeder Seite
    assert "Agenten (Schattenmodus" in journal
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


def test_dashboard_is_read_only(app):
    """V1.1, J: nur lesend. Ausser An- und Abmelden gibt es keine schreibende Route, auch nicht mit gueltigem Token."""
    _, headers, _ = login(app)
    token = csrf_of(app, headers)
    for path in ("/kill", "/resume", "/risk", "/orders", "/settings", "/"):
        assert app.handle("POST", path, headers, f"csrf={token}&confirm=ja".encode())[0] in (404, 405)
    assert StopFlags(app.conn).level() == "none"
    for page in ("/", "/strategies", "/risk", "/journal", "/infrastructure"):
        html = app.handle("GET", page, headers)[2].decode()
        assert html.count("<form") == 1 and 'action="/logout"' in html       # einziges Formular: Abmelden
        assert "<script" not in html


def test_foreign_text_is_escaped(app):
    app.conn.execute("INSERT INTO notifications (ts, kind, text, delivered) VALUES (?, 'info', '<script>alert(1)</script>', 0)", (NOW,))
    app.conn.execute("INSERT INTO macro_events (ts, topic, direction, importance, recommendation, summary, confirmed)"
                     " VALUES (?, 'zinsen', 'negativ', 0.9, 'risiko_runter', '<img src=x onerror=1>', 1)", (NOW,))
    app.conn.commit()
    _, headers, _ = login(app)
    html = "".join(app.handle("GET", p, headers)[2].decode() for p in ("/", "/journal", "/infrastructure"))
    assert "<script>" not in html and "&lt;script&gt;" in html and "<img" not in html


def test_logout_ends_the_session(app):
    _, headers, _ = login(app)
    token = csrf_of(app, headers)
    assert app.handle("POST", "/logout", headers, f"csrf={token}".encode())[0] == 303
    assert app.handle("GET", "/", headers)[0] == 303


def test_dashboard_renders_a_real_paper_run(tmp_path, monkeypatch, capsys):
    from trady.apps import cli

    monkeypatch.setenv("TRADY_DASHBOARD_PASSWORD", PASSWORD)
    assert cli.main(["--synthetic", "paper", "--ticks", "1"]) == 0
    assert cli.main(["--synthetic", "dashboard-user", "sal"]) == 0
    assert cli.main(["--synthetic", "dashboard-user", "sal"]) == 2          # gibt es schon
    dash = Dashboard(db.connect, load_config(), synthetic=True)
    _, headers, _ = login(dash)
    status, _, body = dash.handle("GET", "/", headers)
    html = body.decode()
    assert status == 200 and "TESTDATEN" in html and "1,000.00" in html and "Kein Lebenszeichen vom Bot" not in html
    strategies = dash.handle("GET", "/strategies", headers)[2].decode()
    assert "sma_trend" in strategies and "rsi_reversion" in strategies
    risk = dash.handle("GET", "/risk", headers)[2].decode()
    assert "Tagesverlust" in risk and "Drawdown (Glattstellen)" in risk     # Stand noch leer: der Risk Manager hat noch nichts gefuehrt


def test_risk_view_reads_the_state_of_the_risk_manager(app):
    from decimal import Decimal

    from trady.apps.dashboard.pages import risk_view

    for key, value in (("peak", "1100"), ("day_start", "1000"), ("week_start", "950")):
        app.conn.execute("INSERT INTO risk_state (account_id, key, value, updated_ts) VALUES (1, ?, ?, 0)", ("v11:" + key, value))
    app.conn.commit()
    view = risk_view(app.conn, 1, Decimal("990"))
    assert view["drawdown"] == Decimal("0.1") and view["day"] == Decimal("0.01") and view["week"] == Decimal(0)
    assert risk_view(app.conn, 2, Decimal("990")) == {"drawdown": None, "day": None, "week": None, "peak": None}


def test_operating_costs_need_a_real_exchange_rate(app):
    from decimal import Decimal

    from trady.apps.dashboard.pages import operating_costs

    day = 86_400_000
    app.conn.execute("INSERT INTO agent_costs (ts, agent, model, cost_usd) VALUES (?, 'news', 'm', '2.0')", (NOW - day,))
    app.conn.commit()
    cfg = load_config()
    costs = operating_costs(app.conn, cfg, NOW - 10 * day, NOW, "bitvavo", "EUR")
    assert costs.ai_usd == Decimal("2.0") and costs.ai_quote is None and costs.total is None    # kein Kurs: kein Ergebnis
    assert costs.fixed == Decimal(cfg.require("operations.fixed_costs_per_month")) * 10 / Decimal("30.4375")
    app.conn.execute("INSERT INTO candles (exchange, market, timeframe, ts, open, high, low, close, volume)"
                     " VALUES ('bitvavo', 'USDC/EUR', '1d', ?, 0.9, 0.9, 0.9, 0.9, 1)", (NOW - day,))
    app.conn.commit()
    costs = operating_costs(app.conn, cfg, NOW - 10 * day, NOW, "bitvavo", "EUR")
    assert costs.ai_quote == Decimal("1.8") and costs.total == Decimal("1.8") + costs.fixed


def test_navigation_shows_only_the_five_built_pages(app):
    _, headers, _ = login(app)
    html = app.handle("GET", "/infrastructure", headers)[2].decode()
    links = re.findall(r'<a href="([^"]+)"', html)
    assert links[:5] == ["/", "/strategies", "/risk", "/journal", "/infrastructure"]
    assert '<a href="/infrastructure" class=active>Infrastruktur</a>' in html and html.count("class=active") == 1
    for planned in ("Research", "Einstellungen"):
        assert f'<span title="folgt später">{planned}</span>' in html
        assert app.handle("GET", "/" + planned.lower(), headers)[0] == 404      # nur vorgesehen, nicht gebaut
    assert app.handle("GET", "/strategies", {})[0] == 303                        # jede Seite nur angemeldet


def test_infrastructure_shows_services_backups_and_recordings(app):
    from trady.core import db as core_db

    _, headers, _ = login(app)
    heartbeat.beat_service(app.conn, "record-spread", clock=lambda: app.clock["t"] - 30)
    core_db.audit(app.conn, "backup_done", {"file": "trady-dev-20261211T023000Z.dump.enc", "size": 2_500_000})
    core_db.audit(app.conn, "backup_failed", {"error": "<b>Platte voll</b>"})
    app.conn.execute("INSERT INTO spread_samples (exchange, market, ts, bid, ask, depth_json) VALUES ('bitvavo', 'BTC/EUR', ?, 1, 2, '{}')",
                     (NOW - 1000,))
    app.conn.commit()
    html = app.handle("GET", "/infrastructure", headers)[2].decode()
    assert "record-spread</td><td><span class=\"ok\">lebt" in html and "download</td><td><span class=\"bad\">kein Lebenszeichen" in html
    assert "2.5 MB · Wiederherstellung geprüft" in html and "&lt;b&gt;Platte voll" in html and "<b>Platte" not in html
    assert "BTC/EUR</td><td class=\"num\">1</td>" in html
