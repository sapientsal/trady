"""Beleg F / Befund 2: Neustart waermt nur mit Vorlauf + 50 Kerzen auf (runner.py:116). Entscheidet die Strategie danach gleich?

Reine Strategie-Ebene, synthetische Stundenkerzen (kein Datenbankzugriff, keine echten Kerzen).
Aufruf: PYTHONPATH=<checkout>/src python f2_restart_warmup.py
"""
from trady.core.strategies.base import get_strategy, load_builtin
from trady.intelligence.sources import SyntheticSource

load_builtin()
HOUR, DAY = 3_600_000, 86_400_000
T0 = 1_640_995_200_000
MARKETS = ["BTC/EUR", "ETH/EUR", "XRP/EUR"]


def targets(strategy, candles, first, last):
    """Zielgewichte je Kerze im Bereich [first, last), gefuettert ab Index ``first_fed``."""
    out = {}
    for i in range(first, last):
        ts = candles[MARKETS[0]][i].ts
        sig = strategy.handle_bar(ts, {m: candles[m][i] for m in MARKETS})
        out[i] = {s.market: s.target_weight for s in sig}
    return out


def check(name, tf, step, n, seed, restarts):
    src = SyntheticSource(start=T0, end=T0 + n * step, seed=seed, max_limit=100_000)
    candles = {m: src.fetch_candles(m, tf, T0, 100_000) for m in MARKETS}
    n = min(len(c) for c in candles.values())
    cls = get_strategy(name)
    full = targets(cls(MARKETS), candles, 0, n)              # durchgehender Lauf (wie der Backtest)
    warm = cls(MARKETS).warmup + 50                          # runner.py:116 need = warmup + warmup_extra(50)
    differing_restarts, first_examples, total_bars = 0, [], 0
    restarts = [r for r in restarts if r - warm >= 0 and r + 48 <= n]
    for r in restarts:
        s = cls(MARKETS)
        after = targets(s, candles, r - warm, r + 48)        # Neustart bei Kerze r: Aufwaermen r-warm..r, dann 48 Kerzen
        diff = [i for i in range(r, r + 48) if after[i] != full[i]]
        total_bars += len(diff)
        if diff:
            differing_restarts += 1
            if len(first_examples) < 3:
                i = diff[0]
                first_examples.append((r, i - r, {m: (full[i].get(m), after[i].get(m)) for m in MARKETS
                                                  if full[i].get(m) != after[i].get(m)}))
    print(f"{name} {tf}: Vorlauf {warm} Kerzen, {len(restarts)} Neustart-Zeitpunkte, davon {differing_restarts} mit anderem "
          f"Ziel in den 48 Kerzen danach ({total_bars} abweichende Kerzen)")
    for r, k, d in first_examples:
        print(f"   Neustart bei Kerze {r}: erste Abweichung {k} Kerzen spaeter, (durchgehend, nach Neustart) = {d}")


if __name__ == "__main__":
    check("rsi_reversion", "1h", HOUR, 6000, 4, list(range(500, 5900, 37)))
    check("sma_trend", "1d", DAY, 1500, 11, list(range(300, 1400, 7)))
    check("breakout", "1d", DAY, 1500, 11, list(range(300, 1400, 7)))
