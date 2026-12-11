"""Seiten des Dashboards V1 (Bauplan V1.1 J): Uebersicht, Strategien, Risiko-Zentrum, Journal, Infrastruktur.

Nur lesend: keine Funktion hier schreibt in die Datenbank. Jeder Text aus der Datenbank wird vor der Ausgabe
maskiert (Nachrichten, Agenten-Begruendungen und Fehlermeldungen sind fremde Inhalte). Weitere Bereiche stehen
nur in der Navigation und sind nicht gebaut.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from html import escape
from typing import Any, Callable

from trady.apps.dashboard import auth
from trady.core import heartbeat
from trady.core.config import Config
from trady.core.db import Connection, kv_get
from trady.core.models import iso
from trady.core.money import ZERO, dec
from trady.intelligence.agents.llm import daily_costs
from trady.trading.engine import reserves
from trady.trading.evaluation import agent_scores
from trady.trading.performance import twr
from trady.trading.risk import config as risk_config
from trady.trading.risk.limits import RiskLimitError, load_limits

DAY_MS = 86_400_000
MONTH_DAYS = Decimal("30.4375")

STYLE = """
body{font-family:system-ui,sans-serif;margin:0;background:#f4f5f7;color:#1c1e21}
header{background:#1c1e21;color:#fff;padding:12px 24px;display:flex;justify-content:space-between;align-items:center}
nav{background:#2b2e33;padding:0 24px;display:flex;gap:4px;flex-wrap:wrap}
nav a,nav span{color:#d6d8db;padding:10px 12px;text-decoration:none;font-size:14px}
nav a.active{color:#fff;border-bottom:3px solid #4c8bf5}nav span{color:#7a7e85;cursor:default}
main{padding:16px 24px;max-width:1200px;margin:auto}
section{background:#fff;border-radius:6px;padding:16px;margin-bottom:16px;box-shadow:0 1px 2px #0002}
h1{font-size:18px;margin:0}h2{font-size:16px;margin:0 0 12px}h3{font-size:14px;margin:16px 0 8px}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:6px 10px;border-bottom:1px solid #e3e5e8}
th{color:#555;font-weight:600}.num{text-align:right;font-variant-numeric:tabular-nums}
.pos{color:#0a7d33}.neg{color:#c0262d}.warn{background:#fdecea;border:1px solid #c0262d;padding:10px;border-radius:6px;margin-bottom:12px}
.ok{color:#0a7d33;font-weight:600}.bad{color:#c0262d;font-weight:600}
.tiles{display:flex;gap:16px;flex-wrap:wrap}.tile{flex:1;min-width:160px}.tile b{display:block;font-size:22px}
form.inline{display:inline}input[type=text],input[type=password]{padding:8px;margin:4px 0 12px;width:260px;display:block}
.muted{color:#666;font-size:13px}.test{background:#fff7d6;padding:6px 24px;font-size:13px}
"""


def _pct(value: float | Decimal | None) -> str:
    if value is None:
        return '<td class="num">–</td>'
    cls = "pos" if value > 0 else "neg" if value < 0 else ""
    return f'<td class="num {cls}">{value:+.1%}</td>'


def _money(value: Decimal | float | None, signed: bool = False) -> str:
    if value is None:
        return '<td class="num">–</td>'
    cls = ("pos" if value > 0 else "neg" if value < 0 else "") if signed else ""
    return f'<td class="num {cls}">{value:{"+" if signed else ""},.2f}</td>'


def _table(head: list[str], rows: list[str], empty: str) -> str:
    if not rows:
        return f'<p class="muted">{escape(empty)}</p>'
    return "<table><tr>" + "".join(f"<th>{escape(h)}</th>" for h in head) + "</tr>" + "".join(rows) + "</table>"


def _age(seconds: float | None) -> str:
    if seconds is None:
        return "noch nie"
    if seconds < 120:
        return f"vor {seconds:.0f} s"
    if seconds < 7200:
        return f"vor {seconds / 60:.0f} min"
    return f"vor {seconds / 3600:.1f} h"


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


def overview(conn: Connection, cfg: Config, mode: str, now: int, account_id: int) -> dict[str, Any]:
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
            "return": total / start - 1 if start else None, "quote": quote,
            "buy_hold": buy_and_hold_return(conn, exchange, markets, first) if first else None, "since": first}


def latest_experiments(conn: Connection) -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for row in conn.execute("SELECT strategy, kind, metrics_json, flags_json FROM experiments WHERE kind IN ('backtest', 'walkforward', 'holdout')"
                            " ORDER BY id"):
        base = row["strategy"].split("+")[0]
        out.setdefault(base, {})[row["kind"]] = {**json.loads(row["metrics_json"]), "flags": json.loads(row["flags_json"])}
    return out


def usd_in_quote(conn: Connection, exchange: str, quote: str) -> Decimal | None:
    """Kurs fuer KI-Kosten (USD) in der Quote-Waehrung: USDC als USD, aus der juengsten gespeicherten Kerze.
    Ohne Kurs gibt es kein Ergebnis nach Kosten (kein geschaetzter Ersatzkurs)."""
    if quote in ("USD", "USDC"):
        return Decimal(1)
    row = conn.execute("SELECT close FROM candles WHERE exchange = ? AND market = ? ORDER BY ts DESC, timeframe LIMIT 1",
                       (exchange, f"USDC/{quote}")).fetchone()
    return None if row is None else dec(row[0])


@dataclass(frozen=True)
class Costs:
    ai_usd: Decimal
    ai_quote: Decimal | None
    fixed: Decimal
    days: Decimal

    @property
    def total(self) -> Decimal | None:
        return None if self.ai_quote is None else self.ai_quote + self.fixed


def operating_costs(conn: Connection, cfg: Config, since: int, now: int, exchange: str, quote: str) -> Costs:
    """Betriebskosten seit ``since``: KI-Aufrufe (gemessen) und feste Kosten (Server, Speicher) anteilig je Tag."""
    ai = dec(conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM agent_costs WHERE ts >= ?", (since,)).fetchone()[0])
    rate = usd_in_quote(conn, exchange, quote)
    days = Decimal(max(now - since, 0)) / DAY_MS
    fixed = dec(cfg.require("operations.fixed_costs_per_month")) * days / MONTH_DAYS
    return Costs(ai, None if rate is None else ai * rate, fixed, days)


def risk_view(conn: Connection, account_id: int, equity: Decimal) -> dict[str, Decimal | None]:
    """Aktuelle Verluste gegen die Grenzen, aus dem Zustand, den der Risk Manager fuehrt (nur gelesen)."""
    state = {r[0][len("v11:"):]: r[1] for r in conn.execute(
        "SELECT key, value FROM risk_state WHERE account_id = ? AND key LIKE 'v11:%'", (account_id,)).fetchall()}

    def loss(ref: str | None) -> Decimal | None:
        if ref is None or dec(ref) <= 0:
            return None
        return max(ZERO, (dec(ref) - equity) / dec(ref))

    return {"drawdown": loss(state.get("peak")), "day": loss(state.get("day_start")), "week": loss(state.get("week_start")),
            "peak": None if state.get("peak") is None else dec(state["peak"])}


# -- Seiten --------------------------------------------------------------------

def render_login(error: str = "") -> str:
    msg = f'<p class="warn">{escape(error)}</p>' if error else ""
    return (f"<!doctype html><html lang=de><meta charset=utf-8><title>trady – Anmeldung</title><style>{STYLE}</style>"
            f"<header><h1>trady</h1></header><main><section><h2>Anmeldung</h2>{msg}"
            '<form method="post" action="/login"><label>Benutzername<input type="text" name="username" autocomplete="username" required></label>'
            '<label>Passwort<input type="password" name="password" autocomplete="current-password" required></label>'
            '<button type="submit">Anmelden</button></form></section></main></html>')


@dataclass
class Ctx:
    conn: Connection
    cfg: Config
    sess: auth.Session
    now: int
    synthetic: bool

    @property
    def account_id(self) -> int:
        return self.sess.account_id


def _stop_status(ctx: Ctx) -> str | None:
    reason = None
    flag = ctx.conn.execute("SELECT level, reason FROM stop_flags WHERE account_id = ? ORDER BY id DESC LIMIT 1",
                            (ctx.account_id,)).fetchone()
    if flag is not None and flag["level"] != "none":
        reason = f"{flag['level']}: {flag['reason']}"
    stopped = ctx.conn.execute("SELECT value FROM risk_state WHERE account_id = ? AND key = 'v11:stopped'",
                               (ctx.account_id,)).fetchone()
    if stopped is not None:
        reason = f"Risk Manager gestoppt: {stopped[0]}"
    return reason


def _services(ctx: Ctx) -> dict[str, dict[str, Any]]:
    clock = lambda: ctx.now / 1000
    others = {str(k): float(v) for k, v in ctx.cfg.require("monitoring.services").items() if k != "bot"}
    report = heartbeat.service_report(ctx.conn, others, clock=clock)
    age = heartbeat.age_seconds(ctx.conn, clock=clock)
    bot_max = float(ctx.cfg.require("monitoring.services.bot"))
    return {"bot": {"age_seconds": age, "max_age_seconds": bot_max, "alive": age is not None and age <= bot_max}, **report}


def _banners(ctx: Ctx) -> list[str]:
    out = []
    reason = _stop_status(ctx)
    if reason:
        out.append(f'<div class="warn"><b>NOTABSCHALTUNG aktiv:</b> {escape(reason)}. '
                   "Freigabe nur durch einen Menschen: <code>trady resume --actor admin</code></div>")
    bot = _services(ctx)["bot"]
    if not bot["alive"]:
        out.append(f'<div class="warn"><b>Kein Lebenszeichen vom Bot</b> (zuletzt {_age(bot["age_seconds"])}).</div>')
    for halted in ctx.conn.execute("SELECT value FROM kv WHERE account_id = ? AND key LIKE '%:halted' ORDER BY key",
                                   (ctx.account_id,)).fetchall():
        out.append(f'<div class="warn"><b>Bot hält an:</b> {escape(halted[0])}. Freigabe nur durch einen Menschen.</div>')
    return out


def page_overview(ctx: Ctx) -> str:
    views = [overview(ctx.conn, ctx.cfg, mode, ctx.now, ctx.account_id) for mode in ("paper", "live")]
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
    parts = [f'<section><h2>Übersicht</h2><div class="tiles">{"".join(tiles)}</div></section>']

    rows = []
    for v in views:
        if not v["sleeves"] or v["since"] is None:
            continue
        costs = operating_costs(ctx.conn, ctx.cfg, v["since"], ctx.now, v["exchange"], v["quote"])
        before = v["total"] - v["start"]
        after = None if costs.total is None else before - costs.total
        ai = "–" if costs.ai_quote is None else f"{costs.ai_quote:,.2f}"
        rows.append(f"<tr><td>{'Paper' if v['mode'] == 'paper' else 'Live'}</td>{_money(before, True)}"
                    f'<td class="num">{ai} (USD {costs.ai_usd:,.2f})</td>{_money(costs.fixed)}{_money(after, True)}'
                    f'<td class="num">{costs.days:.1f}</td></tr>')
    parts.append("<section><h2>Ergebnis vor und nach Betriebskosten</h2>" + _table(
        ["Modus", "Ergebnis vor Kosten", "KI-Kosten", "Feste Kosten (anteilig)", "Ergebnis nach Kosten", "Tage"], rows,
        "Noch kein Handel: es gibt noch kein Ergebnis.")
        + '<p class="muted">KI-Kosten gemessen je Aufruf, umgerechnet mit dem jüngsten USDC-Kurs (ohne Kurs: kein Ergebnis nach '
          'Kosten). Feste Kosten aus <code>[operations]</code>, anteilig je Tag.</p></section>')

    services = _services(ctx)
    down = [name for name, s in services.items() if not s["alive"]]
    state = '<span class="ok">alle Dienste melden sich</span>' if not down else \
        f'<span class="bad">kein Lebenszeichen: {escape(", ".join(down))}</span>'
    reason = _stop_status(ctx)
    stop = '<span class="ok">keine</span>' if reason is None else f'<span class="bad">{escape(reason)}</span>'
    parts.append(f'<section><h2>Zustand</h2><table><tr><td>Notabschaltung</td><td>{stop}</td></tr>'
                 f'<tr><td>Dienste</td><td>{state} (<a href="/infrastructure">Infrastruktur</a>)</td></tr></table></section>')
    return "".join(parts)


def page_strategies(ctx: Ctx) -> str:
    paper = overview(ctx.conn, ctx.cfg, "paper", ctx.now, ctx.account_id)
    exps = latest_experiments(ctx.conn)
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
        deviates = kv_get(ctx.conn, f"research:deviation:paper:{name}", account_id=ctx.account_id) == "flagged"
        state = "weicht vom Backtest ab: prüfen" if deviates else s["status"]
        rows.append(f"<tr><td>{escape(name)}</td><td>{escape(s['pot'])}</td><td>{escape(s['timeframe'])}</td>{cell('backtest')}"
                    f"{cell('walkforward')}{cell('holdout')}{_pct(twr(ctx.conn, ctx.account_id, 'paper', name))}"
                    f"{_money(paper['equity'][name])}<td class=\"num\">{share:.0%}</td><td>{escape(state)}</td></tr>")
    parts = ["<section><h2>Strategien im Paper Trading</h2>" + _table(
        ["Strategie", "Bereich", "Zeitrahmen", "Backtest", "Walk-Forward", "Abschlussprüfung", "Paper", "Kapital", "Anteil", "Status"],
        rows, "Noch keine Strategie im Paper Trading.") + '<p class="muted">⚠ = Misstrauens-Alarm oder Hürde nicht erreicht: erst prüfen.</p></section>']

    rows = []
    for v in ctx.conn.execute(
            "SELECT v.id, v.family, v.name, v.area, v.timeframe, v.markets_json, v.exchange, v.created_ts,"
            " (SELECT to_status FROM strategy_status_log l WHERE l.version_id = v.id ORDER BY l.id DESC LIMIT 1) AS status,"
            " (SELECT reason FROM strategy_status_log l WHERE l.version_id = v.id ORDER BY l.id DESC LIMIT 1) AS reason,"
            " (SELECT passed FROM gate_runs g WHERE g.version_id = v.id ORDER BY g.id DESC LIMIT 1) AS gates,"
            " (SELECT COUNT(*) FROM exam_results x WHERE x.version_id = v.id) AS exams"
            " FROM strategy_versions v ORDER BY v.family, v.id").fetchall():
        gates = "–" if v["gates"] is None else ("bestanden" if v["gates"] else "nicht bestanden")
        markets = ", ".join(json.loads(v["markets_json"]))
        rows.append(f"<tr><td class=\"num\">{v['id']}</td><td>{escape(v['family'])}</td><td>{escape(v['name'])}</td>"
                    f"<td>{escape(v['area'])}</td><td>{escape(markets)} {escape(v['timeframe'])}</td><td>{escape(v['exchange'])}</td>"
                    f"<td><b>{escape(v['status'] or '–')}</b></td><td>{escape(gates)}</td>"
                    f"<td>{'ja' if v['exams'] else 'nein'}</td><td>{escape((v['reason'] or '')[:160])}</td></tr>")
    parts.append("<section><h2>Register (Versionen und Status)</h2>" + _table(
        ["Version", "Familie", "Name", "Bereich", "Märkte", "Börse", "Status", "Prüfprogramm", "Abschlussprüfung", "Letzter Grund"],
        rows, "Noch keine Version im Register.")
        + '<p class="muted">Status ändern nur Register-Befehle mit Grund; Approved und Champion nur durch einen Menschen.</p></section>')
    return "".join(parts)


def page_risk(ctx: Ctx) -> str:
    conn, account_id = ctx.conn, ctx.account_id
    parts = []
    try:
        limits = load_limits(conn, account_id)
    except RiskLimitError:          # Bot noch nie gestartet: es gibt noch keine Grenzen, also auch keinen Handel
        limits = None
    try:
        rcfg = risk_config.current(conn, account_id) if limits is not None else None
    except risk_config.RiskConfigError as exc:
        rcfg = None
        parts.append(f'<div class="warn"><b>Risikokonfiguration ungültig:</b> {escape(str(exc))}. Es wird nicht gehandelt.</div>')
    reason = _stop_status(ctx)
    state = "STOPP" if reason else "aktiv"
    paper = overview(conn, ctx.cfg, "paper", ctx.now, account_id)
    now_view = risk_view(conn, account_id, paper["total"]) if paper["sleeves"] else None

    def used(value: Decimal | None, limit: Decimal) -> str:
        if value is None:
            return '<td class="num">–</td>'
        cls = "bad" if value >= limit else "ok"
        return f'<td class="num"><span class="{cls}">{value:.2%}</span> von {limit:.2%}</td>'

    rows = []
    if rcfg is not None:
        rows.append(f"<tr><td>Risiko je Trade</td><td>Swing {rcfg.risk_per_trade_swing:.2%} · Day Trading {rcfg.risk_per_trade_day:.2%}"
                    f" · offenes Risiko höchstens {rcfg.max_open_risk:.2%}</td><td>{state}</td></tr>")
        rows.append(f"<tr><td>Gebundenes Kapital</td><td>gesamt {rcfg.max_committed:.0%} · Swing {rcfg.max_committed_swing:.0%}"
                    f" · Day Trading {rcfg.max_committed_day:.0%}</td><td></td></tr>")
        rows.append(f"<tr><td>Verlustgrenzen</td><td>Tag {rcfg.daily_loss:.2%} · Woche {rcfg.weekly_loss:.2%} · Drawdown Pause "
                    f"{rcfg.drawdown_pause:.0%}, Glattstellen {rcfg.drawdown_flatten:.0%}</td><td></td></tr>")
    for pot, p in (limits.pots if limits else {}).items():
        rows.append(f"<tr><td>Topf {escape(pot)}</td><td>Kapitalanteil {p.capital_share:.0%}</td><td></td></tr>")
    parts.append("<section><h2>Grenzen</h2>" + _table(["Bereich", "Grenze", "Status"], rows,
                                                         "Noch keine Risikogrenzen gesetzt: der Bot wurde noch nicht gestartet und handelt nicht.")
                 + "</section>")

    if rcfg is not None and now_view is not None:
        rows = [f"<tr><td>Tagesverlust</td>{used(now_view['day'], rcfg.daily_loss)}</tr>",
                f"<tr><td>Wochenverlust</td>{used(now_view['week'], rcfg.weekly_loss)}</tr>",
                f"<tr><td>Drawdown (Pause)</td>{used(now_view['drawdown'], rcfg.drawdown_pause)}</tr>",
                f"<tr><td>Drawdown (Glattstellen)</td>{used(now_view['drawdown'], rcfg.drawdown_flatten)}</tr>"]
        parts.append("<section><h2>Stand gegen die Grenzen (Paper)</h2>" + _table(["Grenze", "Stand"], rows, "")
                     + f'<p class="muted">Kapital {paper["total"]:,.2f}, Höchststand '
                       f'{"–" if now_view["peak"] is None else format(now_view["peak"], ",.2f")}. Gerechnet mit dem jüngsten '
                       'Kurs; maßgeblich ist der Stand, den der Risk Manager bei jeder Kerze führt.</p></section>')

    rows = []
    for p in paper["positions"]:
        price = _mark_price(conn, paper["exchange"], p["market"], p["avg_price"])
        rows.append(f"<tr><td>{escape(p['strategy'])}</td><td>{escape(p['market'])}</td><td class=\"num\">{p['qty']:.6f}</td>"
                    f"{_money(p['avg_price'])}{_money(price)}{_money(p['qty'] * (price - p['avg_price']), True)}</tr>")
    parts.append("<section><h2>Offene Positionen</h2>" + _table(["Strategie", "Markt", "Menge", "Einstand", "Kurs", "Ergebnis"], rows,
                                                                   "Keine offenen Positionen.") + "</section>")

    rows = [f"<tr><td>{iso(f['ts'])}</td><td>{escape(f['level'])}</td><td>{escape(f['actor'])}</td><td>{escape(f['reason'])}</td></tr>"
            for f in conn.execute("SELECT * FROM stop_flags WHERE account_id = ? ORDER BY id DESC LIMIT 10", (account_id,))]
    parts.append("<section><h2>Notabschaltung</h2>"
                 + (f'<p><span class="bad">aktiv: {escape(reason)}</span></p>' if reason else '<p><span class="ok">nicht aktiv</span></p>')
                 + _table(["Zeit (UTC)", "Stufe", "Von", "Grund"], rows, "Noch nie ausgelöst.")
                 + '<p class="muted">Das Dashboard ist nur lesend. Stoppen: <code>trady kill</code> oder Telegram <code>/stop</code>. '
                   'Grenzen ändert nur ein Mensch: <code>trady risk-config set … --actor admin --reason …</code>. '
                   'Jede Änderung steht im Protokoll.</p></section>')

    rows = [f"<tr><td>{iso(g['ts'])}</td><td>{escape(g['guard'])}</td><td>{escape(g['state'])}</td><td>{escape(g['detail_json'][:160])}</td></tr>"
            for g in conn.execute("SELECT * FROM guard_events WHERE account_id = ? ORDER BY id DESC LIMIT 10", (account_id,))]
    parts.append("<section><h2>Wächter</h2>" + _table(["Zeit (UTC)", "Wächter", "Zustand", "Angaben"], rows,
                                                         "Keine Ereignisse.") + "</section>")
    return "".join(parts)


def page_journal(ctx: Ctx) -> str:
    conn, account_id = ctx.conn, ctx.account_id
    rows = [f"<tr><td>{iso(t['ts'])}</td><td>{escape(t['mode'])}</td><td>{escape(t['strategy'])}</td><td>{escape(t['market'])}</td>"
            f"<td>{'Kauf' if t['side'] == 'buy' else 'Verkauf'}</td><td class=\"num\">{t['qty']:.6f}</td>{_money(t['price'])}{_money(t['fee'])}</tr>"
            for t in conn.execute("SELECT * FROM trades WHERE account_id = ? ORDER BY ts DESC, id DESC LIMIT 50", (account_id,))]
    parts = ["<section><h2>Letzte Trades</h2>" + _table(["Zeit (UTC)", "Modus", "Strategie", "Markt", "Seite", "Menge", "Preis", "Gebühr"],
                                                         rows, "Noch keine Trades.") + "</section>"]
    rows = [f"<tr><td>{iso(j['exit_ts'] or j['ts'])}</td><td>{escape(j['strategy'])}</td><td>{escape(j['market'])}</td>{_money(j['pnl'], True)}"
            f"{_pct(j['pnl_pct'])}<td>{escape(j['market_phase'] or '–')}</td><td>{escape(j['signal_reason'])}</td><td>{escape(j['exit_reason'])}</td></tr>"
            for j in conn.execute("SELECT * FROM journal WHERE account_id = ? ORDER BY ts DESC, id DESC LIMIT 50", (account_id,))]
    parts.append("<section><h2>Trade-Tagebuch</h2>" + _table(["Zeit (UTC)", "Strategie", "Markt", "Ergebnis", "%", "Marktphase", "Einstieg", "Ausstieg"],
                                                              rows, "Noch keine abgeschlossenen Trades.") + "</section>")
    rows = []
    for agent, s in sorted(agent_scores(conn, account_id).items()):
        hit = "–" if s["trefferquote"] is None else f"{s['trefferquote']:.0%}"
        rows.append(f"<tr><td>{escape(agent)}</td><td class=\"num\">{s['trades']}</td><td class=\"num\">{s['urteile']}</td>"
                    f"<td class=\"num\">{hit}</td><td class=\"num\">{s['blockiert']}</td>{_money(s['filter_effekt'], True)}</tr>")
    warnings = [f"<tr><td>{iso(w['ts'])}</td><td>{escape(w['topic'])}</td><td>{escape(w['recommendation'])}</td><td>{escape(w['summary'])}</td></tr>"
                for w in conn.execute("SELECT * FROM macro_events WHERE confirmed = 1 ORDER BY ts DESC LIMIT 5")]
    parts.append('<section><h2>Agenten (Schattenmodus, ohne Wirkung auf den Handel)</h2>'
                 + _table(["Agent", "Trades", "Urteile", "Richtig", "Hätte blockiert", "Filter-Effekt"], rows, "Noch keine bewerteten Trades.")
                 + "<h3>Bestätigte Makro-Meldungen</h3>"
                 + _table(["Zeit (UTC)", "Thema", "Empfehlung", "Meldung"], warnings, "Keine.") + "</section>")
    rows = [f"<tr><td>{iso(p['ts'])}</td><td>{escape(p['kind'])}</td><td>{escape(p['strategy'])}</td><td>{escape(p['status'])}</td>"
            f"<td>{escape(p['payload_json'][:160])}</td></tr>" for p in conn.execute("SELECT * FROM proposals ORDER BY id DESC LIMIT 10")]
    parts.append("<section><h2>Vorschläge des Lernkreislaufs</h2>" + _table(["Zeit (UTC)", "Art", "Strategie", "Status", "Inhalt"], rows,
                                                                              "Keine Vorschläge.") + "</section>")
    return "".join(parts)


def page_infrastructure(ctx: Ctx) -> str:
    conn = ctx.conn
    rows = []
    for name, s in _services(ctx).items():
        state = '<span class="ok">lebt</span>' if s["alive"] else '<span class="bad">kein Lebenszeichen</span>'
        rows.append(f"<tr><td>{escape(name)}</td><td>{state}</td><td>{_age(s['age_seconds'])}</td>"
                    f"<td class=\"num\">{s['max_age_seconds'] / 60:,.0f} min</td></tr>")
    parts = ["<section><h2>Dienste</h2>" + _table(["Dienst", "Zustand", "Letztes Lebenszeichen", "Erlaubt"], rows, "")
             + '<p class="muted">Den Bot prüft der Wächter erst nach der Freigabe des Paper-Betriebs.</p></section>']

    rows = []
    for event in conn.execute("SELECT ts, event, payload_json FROM audit_log WHERE event IN ('backup_done', 'backup_failed')"
                              " ORDER BY id DESC LIMIT 7").fetchall():
        info = json.loads(event["payload_json"])
        if event["event"] == "backup_done":
            detail = f"{info.get('file', '')} · {int(info.get('size', 0)) / 1_000_000:,.1f} MB · Wiederherstellung geprüft"
            state = '<span class="ok">gut</span>'
        else:
            detail, state = info.get("error", ""), '<span class="bad">fehlgeschlagen</span>'
        rows.append(f"<tr><td>{iso(event['ts'])}</td><td>{state}</td><td>{escape(detail)}</td></tr>")
    parts.append("<section><h2>Sicherungen</h2>" + _table(["Zeit (UTC)", "Ergebnis", "Angaben"], rows, "Noch keine Sicherung.") + "</section>")

    since = ctx.now - DAY_MS
    rows = [f"<tr><td>{escape(r['exchange'])}</td><td>{escape(r['market'])}</td><td class=\"num\">{r['n']}</td><td>{iso(r['last'])}</td></tr>"
            for r in conn.execute("SELECT exchange, market, COUNT(*) AS n, MAX(ts) AS last FROM spread_samples WHERE ts >= ?"
                                  " GROUP BY exchange, market ORDER BY exchange, market", (since,)).fetchall()]
    parts.append("<section><h2>Spread und Orderbuch-Tiefe (letzte 24 Stunden)</h2>"
                 + _table(["Börse", "Markt", "Messungen", "Letzte (UTC)"], rows, "Keine Messungen in den letzten 24 Stunden.") + "</section>")

    rows = [f"<tr><td>{escape(r['exchange'])}</td><td>{escape(r['market'])}</td><td>{escape(r['timeframe'])}</td><td>{iso(r['last'])}</td></tr>"
            for r in conn.execute("SELECT exchange, market, timeframe, MAX(ts) AS last FROM candles GROUP BY exchange, market, timeframe"
                                  " ORDER BY exchange, market, timeframe").fetchall()]
    parts.append("<section><h2>Kerzen (jüngste je Reihe)</h2>" + _table(["Börse", "Markt", "Zeitrahmen", "Jüngste Kerze (UTC)"], rows,
                                                                          "Noch keine Kerzen.") + "</section>")

    costs = [f"<tr><td>{escape(day)}</td><td class=\"num\">{cost:.4f}</td><td class=\"num\">{calls}</td></tr>"
             for day, cost, calls in daily_costs(conn, 7)]
    parts.append("<section><h2>KI-Kosten pro Tag (USD)</h2>" + _table(["Tag", "Kosten", "Aufrufe"], costs, "Noch keine Kosten.") + "</section>")
    rows = [f"<tr><td>{iso(n['ts'])}</td><td>{escape(n['kind'])}</td><td><pre style=\"margin:0;white-space:pre-wrap;font:inherit\">{escape(n['text'])}</pre></td>"
            f"<td>{'Telegram' if n['delivered'] else 'nur hier'}</td></tr>"
            for n in conn.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT 20")]
    parts.append("<section><h2>Meldungen</h2>" + _table(["Zeit (UTC)", "Art", "Text", "Zugestellt"], rows, "Keine Meldungen.") + "</section>")
    return "".join(parts)


PAGES: dict[str, tuple[str, Callable[[Ctx], str]]] = {
    "/": ("Übersicht", page_overview),
    "/strategies": ("Strategien", page_strategies),
    "/risk": ("Risiko-Zentrum", page_risk),
    "/journal": ("Journal", page_journal),
    "/infrastructure": ("Infrastruktur", page_infrastructure),
}
# Nur in der Navigation vorgesehen, nicht gebaut (Bauplan V1.1 J)
PLANNED = ("Research", "Berichte", "Einstellungen", "Konten")


def render_page(conn: Connection, cfg: Config, sess: auth.Session, now: int, path: str, *, synthetic: bool = False) -> str:
    """Eine Seite mit Kopf, Navigation und Warnungen. Nur lesend."""
    title, body = PAGES[path]
    ctx = Ctx(conn, cfg, sess, now, synthetic)
    nav = "".join(f'<a href="{href}"{" class=active" if href == path else ""}>{escape(label)}</a>' for href, (label, _) in PAGES.items())
    nav += "".join(f'<span title="folgt später">{escape(label)}</span>' for label in PLANNED)
    parts = [f"<!doctype html><html lang=de><meta charset=utf-8><meta http-equiv=refresh content=60><title>trady – {escape(title)}</title>"
             f"<style>{STYLE}</style>",
             f'<header><h1>trady</h1><span>{escape(sess.username)} ({escape(sess.role)}) '
             f'<form class="inline" method="post" action="/logout"><input type="hidden" name="csrf" value="{escape(sess.csrf)}">'
             '<button type="submit">Abmelden</button></form></span></header>', f"<nav>{nav}</nav>"]
    if synthetic:
        parts.append('<div class="test">TESTDATEN: Zufallskurse, keine echten Märkte.</div>')
    parts.append("<main>")
    parts.extend(_banners(ctx))
    parts.append(body(ctx))
    parts.append("</main></html>")
    return "".join(parts)
