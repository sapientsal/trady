"""Woechentlicher Lernbericht per Telegram: was hat funktioniert, was nicht, was wartet auf Freigabe."""

from __future__ import annotations

import time
from typing import Callable

from trady.db import kv_get, kv_set
from trady.learning.performance import twr
from trady.learning.stage1 import DAY, agent_scores, phase_stats, rebalance

WEEK = 7 * DAY


def weekly_report(engine, now: int, moves: list, *, lookback_days: int = 28) -> str:
    conn = engine.conn
    since, week = now - lookback_days * DAY, now - WEEK
    total = engine.total_equity()
    lines = [f"Lernbericht ({engine.mode})", f"Kapital {total:.2f}, Start {engine.initial_capital():.2f}", "",
             f"Strategien (Rendite {lookback_days} Tage, Trades der Woche, Anteil am Kapital):"]
    moved = {m.strategy: m.amount for m in moves}
    perf = {n: twr(conn, engine.account_id, engine.mode, n, since, now) for n in engine.slots}
    for name in sorted(perf, key=perf.get, reverse=True):
        trades = conn.execute("SELECT COUNT(*) FROM journal WHERE account_id = ? AND mode = ? AND strategy = ? AND ts >= ?",
                              (engine.account_id, engine.mode, name, week)).fetchone()[0]
        share = engine.sleeve_equity(name) / total if total else 0.0
        change = f", Kapital {moved[name]:+.2f}" if name in moved else ""
        lines.append(f"  {name}: {perf[name]:+.1%}, {trades} Trades, {share:.0%}{change}")
    if not moves:
        lines.append("  Keine Umverteilung (zu wenige Trades fuer ein Urteil oder Unterschiede zu klein).")

    phases = [(k, v) for k, v in phase_stats(conn, engine.account_id, engine.mode).items() if v["trades"] >= 5]
    if phases:
        lines += ["", "Marktphasen (ab 5 Trades):"]
        for (strategy, phase), st in sorted(phases, key=lambda kv: kv[1]["avg_pct"], reverse=True):
            lines.append(f"  {strategy} in {phase}: {st['avg_pct']:+.2%} je Trade, Trefferquote {st['win_rate']:.0%}, {st['trades']} Trades")

    scores = agent_scores(conn, engine.account_id, engine.mode)
    if scores:
        lines += ["", "Agenten (Schattenmodus, ohne Wirkung):"]
        for agent, s in sorted(scores.items()):
            hit = "noch kein Urteil" if s["trefferquote"] is None else f"richtig in {s['trefferquote']:.0%} von {s['urteile']} Urteilen"
            lines.append(f"  {agent}: {hit}; als Filter haette er {s['blockiert']} Trades blockiert, Ergebnis {s['filter_effekt']:+.2f}")
    cost = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM agent_costs WHERE ts >= ?", (week,)).fetchone()[0]
    lines.append(f"  API-Kosten der Woche: {cost:.2f} USD")

    open_props = conn.execute("SELECT kind, strategy, status FROM proposals WHERE account_id = ? AND status IN ('offen', 'im_test', 'bestanden')"
                              " ORDER BY id", (engine.account_id,)).fetchall()
    lines += ["", "Vorschlaege:"]
    if open_props:
        for p in open_props:
            note = "wartet auf deine Freigabe" if p["status"] == "bestanden" else p["status"].replace("_", " ")
            lines.append(f"  {p['kind']} {p['strategy']}: {note}")
    else:
        lines.append("  Keine offenen Vorschlaege.")
    return "\n".join(lines)


class LearningLoop:
    """Laeuft als Nebenaufgabe der Dauerschleife. Einmal pro Woche: umverteilen und berichten."""

    def __init__(self, engine, notifier, *, clock: Callable[[], float] = time.time, every: int = WEEK,
                 lookback_days: int = 28) -> None:
        self.engine, self.notifier, self._clock = engine, notifier, clock
        self.every, self.lookback_days = every, lookback_days
        self._key = f"learning:last:{engine.account_id}:{engine.mode}"

    def tick(self) -> bool:
        now = int(self._clock() * 1000)
        last = kv_get(self.engine.conn, self._key)
        if last is None:                    # erster Start: die Woche beginnt jetzt
            kv_set(self.engine.conn, self._key, str(now))
            return False
        if now - int(last) < self.every:
            return False
        kv_set(self.engine.conn, self._key, str(now))
        self.run(now)
        return True

    def run(self, now: int) -> str:
        moves = rebalance(self.engine, now, lookback_days=self.lookback_days)
        text = weekly_report(self.engine, now, moves, lookback_days=self.lookback_days)
        self.notifier.send("bericht", text)
        return text
