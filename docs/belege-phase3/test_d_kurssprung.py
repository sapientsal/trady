"""Beleg D: Der Kurssprung-Schutz (alt: risk/manager.py:220, |Kerzenrendite| > 15 % -> kein Kauf) hat keinen Ersatz.
Die Groesse wird zum Schlusskurs der Signalkerze gerechnet, gekauft wird zur naechsten Eroeffnung, ohne neue Pruefung."""
from decimal import Decimal as D

import tests.test_trading as T
from tests.conftest import DAY, T0
from trady.core.models import Candle, Signal

M = "BTC/EUR"


def test_entry_right_after_a_50_percent_candle_is_approved_and_doubles_the_risk_per_trade():
    cs = [Candle(T0, D(100), D(101), D(99), D(100), 10),
          Candle(T0 + DAY, D(100), D(100), D(50), D(50), 10),        # Kerze mit -50 % (Ausreisser oder Absturz)
          Candle(T0 + 2 * DAY, D(100), D(101), D(99), D(100), 10),   # naechste Eroeffnung wieder bei 100
          Candle(T0 + 3 * DAY, D(100), D(101), D(99), D(100), 10)]
    conn, engine = T.setup(caps=(D("0.20"), D("0.20")))
    engine.add_strategy(T.Scripted([M], {1: [Signal(M, 1.0, "Kauf nach Absturz")]}), timeframe="1d", capital=D(1000))
    T.run(engine, {M: cs})
    d = conn.execute("SELECT approved, qty, reason FROM portfolio_decisions WHERE action = 'entry'").fetchone()
    pos = engine._positions()[0]
    fill = conn.execute("SELECT price FROM trades WHERE side = 'buy'").fetchone()[0]
    risk = pos["qty"] * (pos["cost"] / pos["qty"] - pos["stop_price"])
    print(f"\n[D] Kerzenrendite der Signalkerze -50 %; Entscheidung: "
          f"{'freigegeben' if d['approved'] else 'abgelehnt'} ({d['reason']})")
    print(f"[D] gekauft {pos['qty']} zu {fill:.2f}; Verlust bis zum Stop {risk:.2f} EUR = {risk / 1000:.2%} des Kapitals "
          f"(Grenze je Trade 0,50 %), Positionswert {pos['qty'] * fill:.2f} EUR")
    assert d["approved"] and risk / 1000 > D("0.009")
