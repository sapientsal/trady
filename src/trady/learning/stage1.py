"""Lernkreislauf Stufe 1: das darf der Bot alleine.

- Kapital umverteilen: gute Strategien bekommen mehr, schwache weniger.
  Feste Grenzen: keine Strategie unter 5 % oder ueber 40 % des Kapitals.
- Marktphasen lernen: welche Strategie funktioniert in welcher Phase.
- Agenten bewerten: welcher Agent lag im Schattenmodus richtig.

Was er nicht darf: Risikogrenzen anfassen, die Aufteilung zwischen Swing- und
Day-Trading-Topf aendern, Strategien echtes Geld geben, Agenten scharfschalten.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from trady.db import audit
from trady.learning.performance import twr

DAY = 86_400_000
MIN_SHARE, MAX_SHARE = 0.05, 0.40       # Bauplan 8b, Anteil am Gesamtkapital


@dataclass(frozen=True)
class Transfer:
    strategy: str
    amount: float


# -- Marktphasen lernen ------------------------------------------------------

def phase_stats(conn: sqlite3.Connection, account_id: int = 1, mode: str = "paper") -> dict[tuple[str, str], dict[str, float]]:
    rows = conn.execute(
        "SELECT strategy, COALESCE(market_phase, 'unbekannt') AS phase, COUNT(*) AS n, SUM(pnl > 0) AS wins, AVG(pnl_pct) AS avg,"
        " SUM(pnl) AS pnl FROM journal WHERE account_id = ? AND mode = ? AND pnl IS NOT NULL GROUP BY strategy, phase",
        (account_id, mode)).fetchall()
    return {(r["strategy"], r["phase"]): {"trades": r["n"], "win_rate": r["wins"] / r["n"], "avg_pct": r["avg"], "pnl": r["pnl"]}
            for r in rows}


def phase_factor(stats: dict[tuple[str, str], dict[str, float]], strategy: str, phase: str | None, min_trades: int = 10) -> float:
    """Gewicht fuer die aktuelle Marktphase. Ohne genug eigene Trades in dieser Phase: 1 (kein Urteil)."""
    st = stats.get((strategy, phase or "unbekannt"))
    if st is None or st["trades"] < min_trades:
        return 1.0
    return 1.25 if st["avg_pct"] > 0 else 0.75


# -- Agenten bewerten --------------------------------------------------------

def agent_scores(conn: sqlite3.Connection, account_id: int = 1, mode: str = "paper", since: int = 0) -> dict[str, dict[str, Any]]:
    """Je Agent: wie oft lag er richtig, und wie waere das Ergebnis gewesen, wenn er als Filter Trades blockiert haette."""
    out: dict[str, dict[str, Any]] = {}
    rows = conn.execute("SELECT pnl, agent_opinion_json FROM journal WHERE account_id = ? AND mode = ? AND pnl IS NOT NULL AND ts >= ?",
                        (account_id, mode, since)).fetchall()
    for row in rows:
        for agent, op in json.loads(row["agent_opinion_json"] or "{}").items():
            s = out.setdefault(agent, {"trades": 0, "urteile": 0, "richtig": 0, "blockiert": 0, "pnl_alle": 0.0, "pnl_mit_filter": 0.0})
            s["trades"] += 1
            s["pnl_alle"] += row["pnl"]
            verdict = op.get("verdict")
            if verdict != "ablehnen":
                s["pnl_mit_filter"] += row["pnl"]
            else:
                s["blockiert"] += 1
            if verdict in ("zustimmen", "ablehnen"):
                s["urteile"] += 1
                s["richtig"] += int((verdict == "zustimmen") == (row["pnl"] > 0))
    for s in out.values():
        s["trefferquote"] = s["richtig"] / s["urteile"] if s["urteile"] else None
        s["filter_effekt"] = s["pnl_mit_filter"] - s["pnl_alle"]
    return out


# -- Kapital umverteilen -----------------------------------------------------

def _fit(raw: dict[str, float], total: float, lo: float | dict[str, float], hi: float | dict[str, float]) -> dict[str, float]:
    """Skaliert auf die Summe ``total`` und haelt jede Zahl zwischen ihrer Unter- und Obergrenze."""
    n = len(raw)
    los = dict(lo) if isinstance(lo, dict) else {k: min(lo, total / n) for k in raw}   # falls die Grenzen fuer
    his = dict(hi) if isinstance(hi, dict) else {k: max(hi, total / n) for k in raw}   # diesen Topf nicht aufgehen
    fixed: dict[str, float] = {}
    free = {k: max(v, 1e-12) for k, v in raw.items()}
    for _ in range(n + 1):
        if not free:
            break
        scale = (total - sum(fixed.values())) / sum(free.values())
        trial = {k: v * scale for k, v in free.items()}
        low = {k: los[k] for k, v in trial.items() if v < los[k] - 1e-12}
        high = {k: his[k] for k, v in trial.items() if v > his[k] + 1e-12}
        if not low and not high:
            return {**fixed, **trial}
        # erst die Seite festsetzen, die staerker verletzt ist; die andere ergibt sich im naechsten Durchgang
        over = sum(trial[k] - his[k] for k in high)
        under = sum(los[k] - trial[k] for k in low)
        chosen = high if over >= under else low
        fixed.update(chosen)
        free = {k: v for k, v in free.items() if k not in chosen}
    return fixed if len(fixed) == n else {**fixed, **free}


def target_shares(scores: dict[str, float], factors: dict[str, float], current: dict[str, float], pot_share: float, *,
                  band: float = 0.10, max_step: float = 0.05) -> dict[str, float]:
    """Zielanteile am Gesamtkapital fuer die Strategien eines Topfs.

    ``scores``: Rendite der letzten Wochen. Wer ``band`` (10 Punkte) ueber dem Schnitt
    liegt, bekommt das 1,5-Fache des Gleichgewichts, wer so weit darunter liegt, die Haelfte.
    Je Durchlauf bewegt sich ein Anteil hoechstens um ``max_step`` (5 Punkte).
    """
    mean = sum(scores.values()) / len(scores)
    raw = {}
    for name, score in scores.items():
        tilt = max(-1.0, min(1.0, (score - mean) / band)) * 0.5
        raw[name] = (1.0 + tilt) * factors.get(name, 1.0)
    wanted = _fit(raw, pot_share, MIN_SHARE, MAX_SHARE)
    n = len(wanted)
    lo, hi = min(MIN_SHARE, pot_share / n), max(MAX_SHARE, pot_share / n)
    # je Strategie: innerhalb der festen Grenzen und hoechstens einen Schritt vom heutigen Anteil entfernt
    los = {k: min(max(lo, current[k] - max_step), hi) for k in wanted}
    his = {k: max(min(hi, current[k] + max_step), lo) for k in wanted}
    if sum(los.values()) > pot_share or sum(his.values()) < pot_share:
        return wanted           # Schrittgrenze geht nicht auf (z. B. nach starken Kursbewegungen): feste Grenzen gehen vor
    return _fit(wanted, pot_share, los, his)


def rebalance(engine, now: int, *, lookback_days: int = 28, min_trades: int = 5, min_move: float = 0.01) -> list[Transfer]:
    """Verschiebt Bargeld zwischen den Strategien eines Topfs. Offene Positionen bleiben unberuehrt.

    Zwischen den Toepfen wird nichts verschoben: deren Aufteilung ist eine Risikogrenze.
    """
    conn: sqlite3.Connection = engine.conn
    since = now - lookback_days * DAY
    total = engine.total_equity()
    if total <= 0 or engine.risk.killed or engine.halted:
        return []
    stats = phase_stats(conn, engine.account_id, engine.mode)
    by_pot: dict[str, list[str]] = {}
    for name, slot in engine.slots.items():
        by_pot.setdefault(slot.pot, []).append(name)
    moves: list[Transfer] = []
    for pot, names in by_pot.items():
        if len(names) < 2:
            continue
        equity = {n: engine.sleeve_equity(n) for n in names}
        pot_equity = sum(equity.values())
        if pot_equity <= 0:
            continue
        scores, factors = {}, {}
        for n in names:
            trades = conn.execute("SELECT COUNT(*) FROM journal WHERE account_id = ? AND mode = ? AND strategy = ? AND ts >= ?",
                                  (engine.account_id, engine.mode, n, since)).fetchone()[0]
            # zu wenige Trades: kein Urteil, die Strategie zaehlt als Durchschnitt (kein Hinterherlaufen hinter Zufall)
            scores[n] = twr(conn, engine.account_id, engine.mode, n, since, now) if trades >= min_trades else None
            factors[n] = phase_factor(stats, n, engine.phase.get(engine.slots[n].timeframe))
        judged = [v for v in scores.values() if v is not None]
        if not judged:
            continue
        neutral = sum(judged) / len(judged)
        scores = {n: neutral if v is None else v for n, v in scores.items()}
        pot_share = pot_equity / total
        target = target_shares(scores, factors, {n: equity[n] / total for n in names}, pot_share)
        delta = {n: target[n] * total - equity[n] for n in names}
        cash = {n: engine._sleeve(n)["cash"] for n in names}
        give = {n: min(-d, max(0.0, cash[n])) for n, d in delta.items() if d < 0}
        need = {n: d for n, d in delta.items() if d > 0}
        moved = min(sum(give.values()), sum(need.values()))
        if moved < min_move * pot_equity:
            continue
        for side, sign in ((give, -1), (need, 1)):
            side_total = sum(side.values())
            for n, amount in side.items():
                part = round(sign * moved * amount / side_total, 8)
                if part:
                    moves.append(Transfer(n, part))
    if not moves:
        return []
    drift = -sum(m.amount for m in moves)                   # Rundungsrest: die Summe muss genau null sein
    moves[-1] = Transfer(moves[-1].strategy, moves[-1].amount + drift)
    for m in moves:
        conn.execute("UPDATE sleeves SET cash = cash + ?, allocated = allocated + ?, updated_ts = ? WHERE account_id = ? AND strategy = ? AND mode = ?",
                     (m.amount, m.amount, now, engine.account_id, m.strategy, engine.mode))
        conn.execute("INSERT INTO capital_transfers (account_id, mode, ts, strategy, amount, reason) VALUES (?, ?, ?, ?, ?, ?)",
                     (engine.account_id, engine.mode, now, m.strategy, m.amount, "Lernkreislauf Stufe 1"))
    conn.commit()
    audit(conn, "capital_rebalanced", {m.strategy: m.amount for m in moves}, actor="learning", account_id=engine.account_id)
    return moves
