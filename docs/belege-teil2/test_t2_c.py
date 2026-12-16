"""Belege Teil 2, Abschnitt C: Nebenwirkungen der Korrekturen 19a6780 (P3-F01) und e4bb46d (P3-F11)."""
import json
from decimal import Decimal as D

import pytest

import tests.test_trading as T
import tests.test_review_phase3 as P
from tests.conftest import HOUR, T0
from trady.core import db
from trady.core.models import Candle, Signal
from trady.trading import engine as engine_module
from trady.trading.ledger import LedgerError
from trady.trading.osm import StopFlags

M, E = P.M, P.E


def bars(i, price=100):
    return {m: Candle(T0 + i * HOUR, D(price), D(price + 1), D(price - 1), D(price), 10) for m in (M, E)}


def test_c1_after_resume_the_bot_trades_on_with_the_fill_still_unbooked(monkeypatch):
    """Nicht buchbare Ausfuehrung -> Pause und EINE Meldung. Hebt ein Mensch die Pause auf (trady resume), ohne dass die
    Buchung inzwischen geht: keine neue Pause, keine neue Meldung. Was macht der Bot dann mit dem Markt, dessen Kauf
    an der Boerse liegt, aber nicht im Buch?"""
    script = {i: [Signal(M, 0.5, "rein"), Signal(E, 0.5, "rein")] for i in range(0, 12)}
    conn, engine = P.engine_with(script, markets=(M, E))
    real = engine_module.book_fill

    def broken(conn_, **kw):
        if kw["market"] == M:
            raise LedgerError("Gebuehr in BNB statt EUR")
        return real(conn_, **kw)

    monkeypatch.setattr(engine_module, "book_fill", broken)
    P.drive(engine, HOUR, [bars(0), bars(1), bars(2)], 30_000)
    told = lambda: len([t for k, t in engine.alerts if "nicht buchbar" in t])
    print("\nC1 nach dem Fehler: Stufe", engine.osm.flags.level(), "| Meldungen:", told(),
          "| Boerse BTC:", engine.venue.balances().get("BTC"), "| Buch:", [(p["market"], str(p["qty"])) for p in engine._positions()])
    before = engine.venue.balances().get("BTC")
    StopFlags(conn).set("none", actor="admin", reason="Freigabe ohne Behebung")            # wie `trady resume`
    P.drive(engine, HOUR, [bars(i) for i in range(3, 9)], 30_000)
    after = engine.venue.balances().get("BTC")
    orders = conn.execute("SELECT COUNT(*) FROM osm_orders WHERE market = ? AND side = 'buy'", (M,)).fetchone()[0]
    unbooked = conn.execute("SELECT COUNT(*) FROM osm_fills f JOIN osm_orders o ON o.id = f.order_id WHERE NOT EXISTS"
                            " (SELECT 1 FROM trades t WHERE t.fill_id = f.fill_id)").fetchone()[0]
    print("C1 nach Freigabe und 6 Kerzen: Stufe", engine.osm.flags.level(), "| Meldungen 'nicht buchbar':", told(),
          "| Kauf-Orders BTC:", orders, "| Boerse BTC vorher/nachher:", before, "/", after, "| ungebuchte Ausfuehrungen:", unbooked)
    print("C1 Abgleich:", [str(d) for d in engine.reconcile()][:3], "| Stufe danach:", engine.osm.flags.level())
    print("C1 alle Meldungen:", [(k, t[:110]) for k, t in engine.alerts])


def test_c2_transient_booking_error_leaves_the_pause_without_all_clear(monkeypatch):
    """Geht die Buchung im naechsten Durchlauf wieder, bleibt die Pause bestehen, und es gibt keine Entwarnung; der Merker
    booking_failed bleibt fuer immer in kv."""
    conn, engine = P.engine_with({0: [Signal(M, 0.5, "rein")]}, markets=(M, E))
    real = engine_module.book_fill
    state = {"fail": True}

    def flaky(conn_, **kw):
        if state["fail"]:
            raise LedgerError("voruebergehend")
        return real(conn_, **kw)

    monkeypatch.setattr(engine_module, "book_fill", flaky)
    P.drive(engine, HOUR, [bars(0), bars(1)], 30_000)
    state["fail"] = False
    P.drive(engine, HOUR, [bars(2), bars(3)], 30_000)
    keys = [r[0] for r in conn.execute("SELECT key FROM kv WHERE key LIKE '%booking_failed%'").fetchall()]
    print("\nC2 Buch:", [(p["market"], str(p["qty"])) for p in engine._positions()], "| Stufe:", engine.osm.flags.level(),
          "| Merker in kv:", len(keys), "| Meldungen:", [(k, t[:60]) for k, t in engine.alerts])
    assert engine.osm.flags.level() == "pause" and len(keys) == 1


def test_c3_flatten_while_the_fill_is_still_unbookable(monkeypatch):
    """Commit-Text: 'Abgleich und Notabschaltung laufen'. Der Test des Commits stellt erst NACH der Behebung glatt.
    Hier: Notabschaltung, solange die Ausfuehrung nicht buchbar ist."""
    conn, engine = P.engine_with({0: [Signal(M, 0.5, "rein"), Signal(E, 0.5, "rein")]}, markets=(M, E))
    real = engine_module.book_fill

    def broken(conn_, **kw):
        if kw["market"] == M:
            raise LedgerError("Gebuehr in BNB statt EUR")
        return real(conn_, **kw)

    monkeypatch.setattr(engine_module, "book_fill", broken)
    P.drive(engine, HOUR, [bars(0), bars(1), bars(2)], 30_000)
    try:
        status = engine.flatten("Test", actor="admin")
    except Exception as exc:
        status = f"AUSNAHME {type(exc).__name__}: {str(exc)[:150]}"
    bal = {k: str(v) for k, v in engine.venue.balances().items() if v != 0}
    print("\nC3 Glattstellung bei nicht buchbarer Ausfuehrung:", status, "| Boerse:", bal,
          "| Buch:", [(p["market"], str(p["qty"])) for p in engine._positions()], "| Stufe:", engine.osm.flags.level())
    try:
        P.drive(engine, HOUR, [bars(3), bars(4)], 30_000)
        print("C3 zwei weitere Kerzen: laufen durch")
    except Exception as exc:
        print("C3 zwei weitere Kerzen: AUSNAHME", type(exc).__name__, str(exc)[:200])
    print("C3 Meldungen:", [(k, t[:90]) for k, t in engine.alerts])
