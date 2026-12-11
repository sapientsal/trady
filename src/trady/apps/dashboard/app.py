"""Das Dashboard als kleine Web-Anwendung (nur Standardbibliothek, kein JavaScript).

``Dashboard.handle`` ist eine reine Funktion von Anfrage zu Antwort und damit
ohne Netz testbar. Jede Anfrage oeffnet ihre eigene Datenbankverbindung.
Alle Texte aus der Datenbank werden vor der Ausgabe maskiert: Nachrichten und
Agenten-Begruendungen sind fremde Inhalte.
"""

from __future__ import annotations

from decimal import Decimal

from trady.trading.engine import reserves
from trady.core.money import ZERO, jsonable

import hmac
import json
import logging
from trady.core.db import Connection
import time
from html import escape
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs

from trady.intelligence.agents.llm import daily_costs
from trady.core.config import Config
from trady.apps.dashboard import auth
from trady.core.db import DEFAULT_ACCOUNT_ID, kv_get
from trady.trading.performance import twr
from trady.trading.evaluation import agent_scores
from trady.core.models import iso
from trady.core import heartbeat
from trady.trading.risk import config as risk_config
from trady.trading.risk.limits import RiskLimitError, load_limits

COOKIE = "trady_session"
Response = tuple[int, dict[str, str], bytes]

STYLE = """
body{font-family:system-ui,sans-serif;margin:0;background:#f4f5f7;color:#1c1e21}
header{background:#1c1e21;color:#fff;padding:12px 24px;display:flex;justify-content:space-between;align-items:center}
main{padding:16px 24px;max-width:1200px;margin:auto}
section{background:#fff;border-radius:6px;padding:16px;margin-bottom:16px;box-shadow:0 1px 2px #0002}
h1{font-size:18px;margin:0}h2{font-size:16px;margin:0 0 12px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:6px 10px;border-bottom:1px solid #e3e5e8}
th{color:#555;font-weight:600}.num{text-align:right;font-variant-numeric:tabular-nums}
.pos{color:#0a7d33}.neg{color:#c0262d}.warn{background:#fdecea;border:1px solid #c0262d;padding:10px;border-radius:6px;margin-bottom:12px}
.tiles{display:flex;gap:16px;flex-wrap:wrap}.tile{flex:1;min-width:160px}.tile b{display:block;font-size:22px}
.kill{background:#c0262d;color:#fff;border:0;padding:10px 18px;border-radius:6px;font-weight:700;cursor:pointer}
form.inline{display:inline}input[type=text],input[type=password]{padding:8px;margin:4px 0 12px;width:260px;display:block}
.muted{color:#666;font-size:13px}.test{background:#fff7d6;padding:6px 24px;font-size:13px}
"""


def _pct(value: float | None) -> str:
    if value is None:
        return '<td class="num">–</td>'
    cls = "pos" if value > 0 else "neg" if value < 0 else ""
    return f'<td class="num {cls}">{value:+.1%}</td>'


def _money(value: float | None, signed: bool = False) -> str:
    if value is None:
        return '<td class="num">–</td>'
    cls = ("pos" if value > 0 else "neg" if value < 0 else "") if signed else ""
    return f'<td class="num {cls}">{value:{"+" if signed else ""},.2f}</td>'


def _table(head: list[str], rows: list[str], empty: str) -> str:
    if not rows:
        return f'<p class="muted">{escape(empty)}</p>'
    return "<table><tr>" + "".join(f"<th>{escape(h)}</th>" for h in head) + "</tr>" + "".join(rows) + "</table>"


# -- Daten ---------------------------------------------------------------------

def _mark_price(conn: Connection, exchange: str, market: str, fallback: Decimal) -> Decimal:
    """Juengster Schlusskurs dieses Marktes an der eingestellten Boerse (ueber alle Zeitrahmen die neueste Kerze)."""
    row = conn.execute("SELECT close FROM candles WHERE exchange = ? AND market = ? ORDER BY ts DESC, timeframe LIMIT 1",
                       (exchange, market)).fetchone()
    return row[0] if row else fallback


def buy_and_hold_return(conn: Connection, exchange: str, markets: list[str], since: int) -> float | None:
    """Kaufen und Halten, gleich gewichtet, seit ``since`` (aus den gespeicherten Kerzen)."""
    returns = []
    for market in markets:
        first = conn.execute("SELECT close FROM candles WHERE exchange = ? AND market = ? AND ts >= ? ORDER BY ts, timeframe LIMIT 1",
                             (exchange, market, since)).fetchone()
        last = conn.execute("SELECT close FROM candles WHERE exchange = ? AND market = ? ORDER BY ts DESC, timeframe LIMIT 1",
                            (exchange, market)).fetchone()
        if first and last and first[0] > 0:
            returns.append(float(last[0] / first[0]) - 1)
    return sum(returns) / len(returns) if returns else None


def overview(conn: Connection, cfg: Config, mode: str, now: int, account_id: int = DEFAULT_ACCOUNT_ID) -> dict[str, Any]:
    exchange = cfg.require("general.exchange")
    sleeves = conn.execute("SELECT * FROM sleeves WHERE account_id = ? AND mode = ? ORDER BY pot, strategy", (account_id, mode)).fetchall()
    positions = conn.execute("SELECT * FROM positions WHERE account_id = ? AND mode = ? AND qty > 0 ORDER BY strategy, market",
                             (account_id, mode)).fetchall()
    value: dict[str, Decimal] = {}
    for p in positions:
        value[p["strategy"]] = value.get(p["strategy"], ZERO) + p["qty"] * _mark_price(conn, exchange, p["market"], p["avg_price"])
    equity = {s["strategy"]: s["cash"] + value.get(s["strategy"], ZERO) for s in sleeves}
    reserve = sum(reserves(conn, mode, account_id).values(), ZERO)     # keinem Topf zugeteilt
    start = sum((s["allocated"] for s in sleeves), ZERO) + reserve
    total = sum(equity.values(), ZERO) + reserve
    first = conn.execute("SELECT MIN(ts) FROM equity_snapshots WHERE account_id = ? AND mode = ?", (account_id, mode)).fetchone()[0]
    quote = cfg.require("paper.quote")
    markets = [f"{c}/{quote}" for c in cfg.require("general.coins")]
    return {"mode": mode, "exchange": exchange, "sleeves": sleeves, "positions": positions, "equity": equity, "start": start, "total": total,
            "return": total / start - 1 if start else None,
            "buy_hold": buy_and_hold_return(conn, exchange, markets, first) if first else None, "since": first}


def latest_experiments(conn: Connection) -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for row in conn.execute("SELECT strategy, kind, metrics_json, flags_json FROM experiments WHERE kind IN ('backtest', 'walkforward', 'holdout')"
                            " ORDER BY id"):
        base = row["strategy"].split("+")[0]
        out.setdefault(base, {})[row["kind"]] = {**json.loads(row["metrics_json"]), "flags": json.loads(row["flags_json"])}
    return out


# -- Seiten --------------------------------------------------------------------

def render_login(error: str = "") -> str:
    msg = f'<p class="warn">{escape(error)}</p>' if error else ""
    return (f"<!doctype html><html lang=de><meta charset=utf-8><title>trady – Anmeldung</title><style>{STYLE}</style>"
            f"<header><h1>trady</h1></header><main><section><h2>Anmeldung</h2>{msg}"
            '<form method="post" action="/login"><label>Benutzername<input type="text" name="username" autocomplete="username" required></label>'
            '<label>Passwort<input type="password" name="password" autocomplete="current-password" required></label>'
            '<button type="submit">Anmelden</button></form></section></main></html>')


def render_dashboard(conn: Connection, cfg: Config, sess: auth.Session, now: int, *, synthetic: bool = False) -> str:
    """Nur lesend: diese Funktion schreibt nichts in die Datenbank."""
    account_id = sess.account_id
    try:
        limits = load_limits(conn, account_id)
    except RiskLimitError:          # Bot noch nie gestartet: es gibt noch keine Grenzen, also auch keinen Handel
        limits = None
    status = {"killed": False, "kill_reason": None, "day_stops": []}
    flag = conn.execute("SELECT level, reason FROM stop_flags WHERE account_id = ? ORDER BY id DESC LIMIT 1",
                        (account_id,)).fetchone()
    if flag is not None and flag["level"] != "none":
        status = {"killed": True, "kill_reason": f"{flag['level']}: {flag['reason']}", "day_stops": []}
    stopped = conn.execute("SELECT value FROM risk_state WHERE account_id = ? AND key = 'v11:stopped'",
                           (account_id,)).fetchone()
    if stopped is not None:
        status = {"killed": True, "kill_reason": f"Risk Manager gestoppt: {stopped[0]}", "day_stops": []}
    age = heartbeat.age_seconds(conn, clock=lambda: now / 1000)
    alive = age is not None and age <= heartbeat.MAX_AGE_S
    parts = [f"<!doctype html><html lang=de><meta charset=utf-8><meta http-equiv=refresh content=60><title>trady</title><style>{STYLE}</style>",
             f'<header><h1>trady</h1><span>{escape(sess.username)} ({escape(sess.role)}) '
             f'<form class="inline" method="post" action="/logout"><input type="hidden" name="csrf" value="{escape(sess.csrf)}">'
             '<button type="submit">Abmelden</button></form></span></header>']
    if synthetic:
        parts.append('<div class="test">TESTDATEN: Zufallskurse, keine echten Märkte.</div>')
    parts.append("<main>")
    if status["killed"]:
        parts.append(f'<div class="warn"><b>NOTABSCHALTUNG aktiv:</b> {escape(str(status["kill_reason"]))}. '
                     "Freigabe nur durch einen Menschen: <code>trady resume --actor admin</code></div>")
    if not alive:
        detail = "noch nie" if age is None else f"vor {age / 60:.0f} Minuten"
        parts.append(f'<div class="warn"><b>Kein Lebenszeichen vom Bot</b> (zuletzt {detail}).</div>')
    for halted in conn.execute("SELECT value FROM kv WHERE account_id = ? AND key LIKE '%:halted' ORDER BY key", (account_id,)).fetchall():
        parts.append(f'<div class="warn"><b>Bot hält an:</b> {escape(halted[0])}. '
                     "Freigabe nur durch einen Menschen.</div>")

    # Übersicht
    views = [overview(conn, cfg, mode, now, account_id) for mode in ("paper", "live")]
    tiles = []
    for v in views:
        label = "Paper (virtuell)" if v["mode"] == "paper" else "Live (echtes Geld)"
        if not v["sleeves"]:
            tiles.append(f'<div class="tile"><span class="muted">{label}</span><b>–</b><span class="muted">nicht aktiv</span></div>')
            continue
        ret = "–" if v["return"] is None else f"{v['return']:+.1%}"
        bh = "–" if v["buy_hold"] is None else f"{v['buy_hold']:+.1%}"
        tiles.append(f'<div class="tile"><span class="muted">{label}</span><b>{v["total"]:,.2f}</b>'
                     f'<span class="muted">Start {v["start"]:,.2f} · Rendite {ret} · Kaufen und Halten {bh}</span></div>')
    parts.append(f'<section><h2>Übersicht</h2><div class="tiles">{"".join(tiles)}</div></section>')

    # Strategien
    paper = views[0]
    exps = latest_experiments(conn)
    rows = []
    for s in paper["sleeves"]:
        name = s["strategy"]
        e = exps.get(name, {})

        def cell(kind: str) -> str:
            m = e.get(kind)
            if not m:
                return '<td class="num">–</td>'
            flag = " ⚠" if m.get("flags") else ""
            return _pct(m.get("annual_return")).replace("</td>", f" p.a.{flag}</td>")
        share = paper["equity"][name] / paper["total"] if paper["total"] else 0.0
        # Abgleich Paper gegen Backtest: Ergebnis des Research-Prozesses, nur zur Anzeige
        deviates = kv_get(conn, f"research:deviation:paper:{name}", account_id=account_id) == "flagged"
        state = "weicht vom Backtest ab: prüfen" if deviates else s["status"]
        rows.append(f"<tr><td>{escape(name)}</td><td>{escape(s['pot'])}</td><td>{escape(s['timeframe'])}</td>{cell('backtest')}"
                    f"{cell('walkforward')}{cell('holdout')}{_pct(twr(conn, account_id, 'paper', name))}"
                    f"{_money(paper['equity'][name])}<td class=\"num\">{share:.0%}</td><td>{escape(state)}</td></tr>")
    parts.append("<section><h2>Strategien</h2>" + _table(
        ["Strategie", "Bereich", "Zeitrahmen", "Backtest", "Walk-Forward", "Abschlussprüfung", "Paper", "Kapital", "Anteil", "Status"],
        rows, "Noch keine Strategie im Paper Trading.") + '<p class="muted">⚠ = Misstrauens-Alarm oder Hürde nicht erreicht: erst prüfen.</p></section>')

    # Positionen und Trades
    rows = []
    for p in paper["positions"]:
        price = _mark_price(conn, paper["exchange"], p["market"], p["avg_price"])
        rows.append(f"<tr><td>{escape(p['strategy'])}</td><td>{escape(p['market'])}</td><td class=\"num\">{p['qty']:.6f}</td>"
                    f"{_money(p['avg_price'])}{_money(price)}{_money(p['qty'] * (price - p['avg_price']), True)}</tr>")
    parts.append("<section><h2>Offene Positionen</h2>" + _table(["Strategie", "Markt", "Menge", "Einstand", "Kurs", "Ergebnis"], rows,
                                                                   "Keine offenen Positionen.") + "</section>")
    rows = [f"<tr><td>{iso(t['ts'])}</td><td>{escape(t['mode'])}</td><td>{escape(t['strategy'])}</td><td>{escape(t['market'])}</td>"
            f"<td>{'Kauf' if t['side'] == 'buy' else 'Verkauf'}</td><td class=\"num\">{t['qty']:.6f}</td>{_money(t['price'])}{_money(t['fee'])}</tr>"
            for t in conn.execute("SELECT * FROM trades WHERE account_id = ? ORDER BY ts DESC, id DESC LIMIT 20", (account_id,))]
    parts.append("<section><h2>Letzte Trades</h2>" + _table(["Zeit (UTC)", "Modus", "Strategie", "Markt", "Seite", "Menge", "Preis", "Gebühr"],
                                                             rows, "Noch keine Trades.") + "</section>")
    rows = [f"<tr><td>{iso(j['exit_ts'] or j['ts'])}</td><td>{escape(j['strategy'])}</td><td>{escape(j['market'])}</td>{_money(j['pnl'], True)}"
            f"{_pct(j['pnl_pct'])}<td>{escape(j['market_phase'] or '–')}</td><td>{escape(j['signal_reason'])}</td><td>{escape(j['exit_reason'])}</td></tr>"
            for j in conn.execute("SELECT * FROM journal WHERE account_id = ? ORDER BY ts DESC, id DESC LIMIT 15", (account_id,))]
    parts.append("<section><h2>Trade-Tagebuch</h2>" + _table(["Zeit (UTC)", "Strategie", "Markt", "Ergebnis", "%", "Marktphase", "Einstieg", "Ausstieg"],
                                                              rows, "Noch keine abgeschlossenen Trades.") + "</section>")

    # Agenten
    rows = []
    for agent, s in sorted(agent_scores(conn).items()):
        hit = "–" if s["trefferquote"] is None else f"{s['trefferquote']:.0%}"
        rows.append(f"<tr><td>{escape(agent)}</td><td class=\"num\">{s['trades']}</td><td class=\"num\">{s['urteile']}</td>"
                    f"<td class=\"num\">{hit}</td><td class=\"num\">{s['blockiert']}</td>{_money(s['filter_effekt'], True)}</tr>")
    costs = [f"<tr><td>{escape(day)}</td><td class=\"num\">{cost:.4f}</td><td class=\"num\">{calls}</td></tr>" for day, cost, calls in daily_costs(conn, 7)]
    warnings = [f"<tr><td>{iso(w['ts'])}</td><td>{escape(w['topic'])}</td><td>{escape(w['recommendation'])}</td><td>{escape(w['summary'])}</td></tr>"
                for w in conn.execute("SELECT * FROM macro_events WHERE confirmed = 1 ORDER BY ts DESC LIMIT 5")]
    parts.append('<section><h2>Agenten (Schattenmodus, ohne Wirkung auf den Handel)</h2>'
                 + _table(["Agent", "Trades", "Urteile", "Richtig", "Hätte blockiert", "Filter-Effekt"], rows, "Noch keine bewerteten Trades.")
                 + "<h2 style=\"margin-top:16px\">API-Kosten pro Tag (USD)</h2>" + _table(["Tag", "Kosten", "Aufrufe"], costs, "Noch keine Kosten.")
                 + "<h2 style=\"margin-top:16px\">Bestätigte Makro-Meldungen</h2>"
                 + _table(["Zeit (UTC)", "Thema", "Empfehlung", "Meldung"], warnings, "Keine.") + "</section>")

    # Risiko (Regeln aus Bauplan V1.1 B, durchgesetzt vom Risk Manager im Order-Weg)
    rows = []
    try:
        rcfg = risk_config.current(conn, account_id) if limits is not None else None
    except risk_config.RiskConfigError as exc:
        rcfg = None
        parts.append(f'<div class="warn"><b>Risikokonfiguration ungültig:</b> {escape(str(exc))}. Es wird nicht gehandelt.</div>')
    state = "STOPP" if status["killed"] else "aktiv"
    if rcfg is not None:
        rows.append(f"<tr><td>Risiko je Trade</td><td>Swing {rcfg.risk_per_trade_swing:.2%} · Day Trading {rcfg.risk_per_trade_day:.2%}"
                    f" · offenes Risiko höchstens {rcfg.max_open_risk:.2%}</td><td>{state}</td></tr>")
        rows.append(f"<tr><td>Gebundenes Kapital</td><td>gesamt {rcfg.max_committed:.0%} · Swing {rcfg.max_committed_swing:.0%}"
                    f" · Day Trading {rcfg.max_committed_day:.0%}</td><td></td></tr>")
        rows.append(f"<tr><td>Verlustgrenzen</td><td>Tag {rcfg.daily_loss:.2%} · Woche {rcfg.weekly_loss:.2%} · Drawdown Pause "
                    f"{rcfg.drawdown_pause:.0%}, Glattstellen {rcfg.drawdown_flatten:.0%}</td><td></td></tr>")
    for pot, p in (limits.pots if limits else {}).items():
        rows.append(f"<tr><td>Topf {escape(pot)}</td><td>Kapitalanteil {p.capital_share:.0%}</td><td></td></tr>")
    parts.append("<section><h2>Risiko</h2>" + _table(["Bereich", "Grenze", "Status"], rows, "Noch keine Risikogrenzen gesetzt: der Bot wurde noch nicht gestartet und handelt nicht.")
                 + '<p class="muted">Das Dashboard ist nur lesend. Stoppen: <code>trady kill</code>. Grenzen ändert nur ein Mensch: <code>trady risk-config set … --actor admin --reason …</code>. Jede Änderung steht im Protokoll.</p></section>')

    # Vorschläge und Meldungen
    rows = [f"<tr><td>{iso(p['ts'])}</td><td>{escape(p['kind'])}</td><td>{escape(p['strategy'])}</td><td>{escape(p['status'])}</td>"
            f"<td>{escape(p['payload_json'][:160])}</td></tr>" for p in conn.execute("SELECT * FROM proposals ORDER BY id DESC LIMIT 10")]
    parts.append("<section><h2>Vorschläge des Lernkreislaufs</h2>" + _table(["Zeit (UTC)", "Art", "Strategie", "Status", "Inhalt"], rows,
                                                                              "Keine Vorschläge.") + "</section>")
    rows = [f"<tr><td>{iso(n['ts'])}</td><td>{escape(n['kind'])}</td><td><pre style=\"margin:0;white-space:pre-wrap;font:inherit\">{escape(n['text'])}</pre></td>"
            f"<td>{'Telegram' if n['delivered'] else 'nur hier'}</td></tr>"
            for n in conn.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT 20")]
    parts.append("<section><h2>Meldungen</h2>" + _table(["Zeit (UTC)", "Art", "Text", "Zugestellt"], rows, "Keine Meldungen.") + "</section>")
    parts.append("</main></html>")
    return "".join(parts)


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
            if path == "/" and method == "GET":
                return 200, self._headers(), render_dashboard(conn, self.cfg, sess, now, synthetic=self.synthetic).encode()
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
