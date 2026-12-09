"""Statistik fuer die Freigabekriterien (Bauplan V1.1 final, F).

Alles hier ist Statistik, kein Geld: gerechnet wird mit Gleitkommazahlen auf Renditen. Jeder Zufall
hat einen festen Seed, damit dieselbe Pruefung zweimal dasselbe Ergebnis liefert.

Statistische Ergebnisse sind Evidenz, kein Beweis kuenftiger Profitabilitaet.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from decimal import Decimal
from statistics import NormalDist
from typing import Any, Sequence

from trady.core.costs import CostModel, market_fill_price
from trady.core.models import Candle, OrderType, timeframe_ms
from trady.core.money import ONE, ZERO
from trady.core.regimes import UNKNOWN
from trady.research.engine import BacktestResult, RoundTrip

DAY_MS = 86_400_000
EULER = 0.5772156649015329
MIN_TRIALS = 10                 # Bauplan F4: mindestens 10 Versuche
BOOTSTRAP_DRAWS = 5000
RANDOM_STRATEGIES = 1000
SEED = 20261209


# --- Trade-Gruppen ------------------------------------------------------------

@dataclass
class TradeGroup:
    """Abhaengige Trades zaehlen als EINE Beobachtung."""

    start: int
    end: int
    pnl: Decimal                       # Quote-Waehrung, nach Gebuehren
    trades: list[RoundTrip] = field(default_factory=list)
    phase: str = UNKNOWN

    @property
    def days(self) -> set[int]:
        return {t.entry_ts // DAY_MS for t in self.trades}


def trade_groups(trades: Sequence[RoundTrip], phases: dict[int, str] | None = None) -> list[TradeGroup]:
    """Fasst abhaengige Trades zusammen: gleicher UTC-Tag des Einstiegs oder zeitliche Ueberlappung, egal auf
    welchem der Maerkte (BTC, ETH, XRP sind ein Risikoblock).

    Nach Einstieg sortiert genuegt der Vergleich mit der letzten Gruppe: laege eine fruehere Gruppe naeher,
    haette schon der erste Trade der letzten Gruppe zu ihr gehoert.
    """
    groups: list[TradeGroup] = []
    for t in sorted(trades, key=lambda t: (t.entry_ts, t.exit_ts, t.market)):
        last = groups[-1] if groups else None
        if last is not None and (t.entry_ts < last.end or t.entry_ts // DAY_MS in last.days):
            last.trades.append(t)
            last.end = max(last.end, t.exit_ts)
            last.pnl += t.pnl
        else:
            groups.append(TradeGroup(t.entry_ts, t.exit_ts, t.pnl, [t]))
    if phases is not None:
        keys = sorted(phases)
        for g in groups:
            g.phase = _phase_at(phases, keys, g.start)
    return groups


def _phase_at(phases: dict[int, str], keys: list[int], ts: int) -> str:
    """Phase, die zum Zeitpunkt ``ts`` bekannt war (letzter Eintrag mit Schluessel <= ts)."""
    lo, hi = 0, len(keys)
    while lo < hi:
        mid = (lo + hi) // 2
        if keys[mid] <= ts:
            lo = mid + 1
        else:
            hi = mid
    return phases[keys[lo - 1]] if lo else UNKNOWN


def longest_holding_days(trades: Sequence[RoundTrip]) -> float:
    return max(((t.exit_ts - t.entry_ts) / DAY_MS for t in trades), default=0.0)


# --- Tagesergebnisse ------------------------------------------------------------

def daily_returns(res: BacktestResult) -> list[float]:
    """Rendite je UTC-Tag aus der Euro-Wertkurve. Eine Kerze, die um 00:00 schliesst, gehoert zum Vortag."""
    last: dict[int, float] = {}
    for ts, value in res.equity:
        last[(ts - 1) // DAY_MS] = float(value)
    prev, out = float(res.initial_capital), []
    for day in sorted(last):
        out.append(last[day] / prev - 1 if prev > 0 else 0.0)
        prev = last[day]
    return out


def total_return(returns: Sequence[float]) -> float:
    growth = 1.0
    for r in returns:
        growth *= 1 + r
    return growth - 1


def max_drawdown(returns: Sequence[float]) -> float:
    value, peak, worst = 1.0, 1.0, 0.0
    for r in returns:
        value *= 1 + r
        peak = max(peak, value)
        worst = max(worst, 1 - value / peak)
    return worst


# --- Block-Bootstrap --------------------------------------------------------------

@dataclass
class Bootstrap:
    lower: float                 # untere Grenze der Nettorendite
    upper: float
    median: float
    level: float                 # z. B. 0.90
    block_days: int
    draws: int
    seed: int
    n_days: int

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def block_bootstrap(returns: Sequence[float], block_days: int, *, level: float = 0.90, draws: int = BOOTSTRAP_DRAWS,
                    seed: int = SEED) -> Bootstrap:
    """Intervall der Nettorendite ueber den ganzen Zeitraum aus zufaellig neu zusammengesetzten Bloecken von Tagen.

    Bloecke statt einzelner Tage, weil Tagesergebnisse einer Position zusammenhaengen. Die Bloecke laufen am
    Ende der Reihe am Anfang weiter (kreisfoermig), so ist jeder Tag gleich oft dabei.
    """
    n = len(returns)
    if n < 2:
        raise ValueError("Bootstrap braucht mindestens zwei Tagesergebnisse")
    if not 0 < level < 1:
        raise ValueError("level muss zwischen 0 und 1 liegen")
    block = max(1, min(int(block_days), n))
    logs = [math.log(max(1 + r, 1e-12)) for r in returns]
    prefix = [0.0]
    for x in logs + logs:
        prefix.append(prefix[-1] + x)
    rng = random.Random(seed)
    full, rest = divmod(n, block)
    results = []
    for _ in range(draws):
        total = 0.0
        for _ in range(full):
            s = rng.randrange(n)
            total += prefix[s + block] - prefix[s]
        if rest:
            s = rng.randrange(n)
            total += prefix[s + rest] - prefix[s]
        results.append(math.exp(total) - 1)
    results.sort()
    tail = (1 - level) / 2
    return Bootstrap(lower=_quantile(results, tail), upper=_quantile(results, 1 - tail), median=_quantile(results, 0.5),
                     level=level, block_days=block, draws=draws, seed=seed, n_days=n)


def expected_quantile(returns: Sequence[float], horizon_days: int, block_days: int, *, q: float = 0.05,
                      draws: int = BOOTSTRAP_DRAWS, seed: int = SEED) -> float:
    """``q``-Quantil der Nettorendite ueber ``horizon_days`` Tage, wie sie die Tagesergebnisse ``returns`` erwarten
    lassen: Bloecke von ``block_days`` Tagen werden kreisfoermig gezogen und aneinandergehaengt, bis der Zeitraum
    voll ist. Grundlage der Abschlusspruefung als Konsistenzpruefung (BAUPLAN-AENDERUNGEN 09.12.2026)."""
    n = len(returns)
    if n < 2:
        raise ValueError("Die Erwartung braucht mindestens zwei Tagesergebnisse")
    if horizon_days < 1:
        raise ValueError("Der Zeitraum muss mindestens einen Tag haben")
    if not 0 < q < 1:
        raise ValueError("q muss zwischen 0 und 1 liegen")
    block = max(1, min(int(block_days), n, int(horizon_days)))
    logs = [math.log(max(1 + r, 1e-12)) for r in returns]
    prefix = [0.0]
    for x in logs + logs:
        prefix.append(prefix[-1] + x)
    rng = random.Random(seed)
    full, rest = divmod(int(horizon_days), block)
    results = []
    for _ in range(draws):
        total = 0.0
        for _ in range(full):
            s = rng.randrange(n)
            total += prefix[s + block] - prefix[s]
        if rest:
            s = rng.randrange(n)
            total += prefix[s + rest] - prefix[s]
        results.append(math.exp(total) - 1)
    results.sort()
    return _quantile(results, q)


def _quantile(sorted_values: Sequence[float], q: float) -> float:
    if not sorted_values:
        raise ValueError("leer")
    pos = q * (len(sorted_values) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


# --- Deflated Sharpe Ratio ----------------------------------------------------------

@dataclass
class DeflatedSharpe:
    dsr: float                   # Wahrscheinlichkeit, dass die wahre Sharpe Ratio ueber der Zufallserwartung liegt
    sharpe: float                # je Tag, nicht aufs Jahr gerechnet
    expected_max: float          # Sharpe Ratio, die der beste von N wertlosen Versuchen im Mittel erreicht
    n_trials: int
    trial_variance: float
    skew: float
    kurtosis: float
    n_days: int

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def deflated_sharpe(returns: Sequence[float], n_trials: int, trial_sharpes: Sequence[float] | None = None) -> DeflatedSharpe:
    """Deflated Sharpe Ratio nach Bailey und Lopez de Prado (2014).

    ``n_trials``: alle Varianten der Strategie-Familie, mindestens 10.
    ``trial_sharpes``: Sharpe Ratios (je Tag) der Versuche. Ihre Streuung bestimmt, wie hoch der beste von N
    wertlosen Versuchen zufaellig kommt. Als Untergrenze gilt die Streuung, die eine wertlose Strategie ueber
    diesen Zeitraum ohnehin hat (1/(T-1)): aehnliche Parametersaetze streuen kaum und wuerden die Huerde sonst
    zu niedrig legen.
    """
    t = len(returns)
    if t < 3:
        raise ValueError("Deflated Sharpe Ratio braucht mindestens drei Tagesergebnisse")
    n = max(MIN_TRIALS, int(n_trials))
    mean = sum(returns) / t
    var = sum((r - mean) ** 2 for r in returns) / (t - 1)
    std = math.sqrt(var)
    floor = 1 / (t - 1)
    if std < 1e-15:
        return DeflatedSharpe(0.0, 0.0, 0.0, n, floor, 0.0, 3.0, t)
    sr = mean / std
    m2 = sum((r - mean) ** 2 for r in returns) / t
    skew = (sum((r - mean) ** 3 for r in returns) / t) / m2 ** 1.5
    kurt = (sum((r - mean) ** 4 for r in returns) / t) / m2 ** 2
    variance = floor
    if trial_sharpes is not None and len(trial_sharpes) >= 2:
        m = sum(trial_sharpes) / len(trial_sharpes)
        variance = max(floor, sum((s - m) ** 2 for s in trial_sharpes) / (len(trial_sharpes) - 1))
    z = NormalDist()
    expected_max = math.sqrt(variance) * ((1 - EULER) * z.inv_cdf(1 - 1 / n) + EULER * z.inv_cdf(1 - 1 / (n * math.e)))
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    if denom <= 0:
        # Schaetzung der Streuung nicht moeglich: nicht bestanden statt geraten
        return DeflatedSharpe(0.0, sr, expected_max, n, variance, skew, kurt, t)
    dsr = z.cdf((sr - expected_max) * math.sqrt(t - 1) / math.sqrt(denom))
    return DeflatedSharpe(dsr, sr, expected_max, n, variance, skew, kurt, t)


# --- Zufallsstrategien -------------------------------------------------------------

@dataclass
class RandomComparison:
    actual: float                # Rendite der Strategie, aus ihren Trades auf dieselbe Art gerechnet
    percentile: float            # Anteil der Zufallsstrategien, die schlechter sind
    random_mean: float
    random_p95: float
    n: int
    seed: int
    n_trades: int

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _weights(res: BacktestResult) -> list[float]:
    """Gewicht jedes Trades: eingesetzter Betrag im Verhaeltnis zum Kapital beim Einstieg."""
    times = [ts for ts, _ in res.equity_quote]
    out = []
    for t in res.trades:
        equity = float(res.initial_quote) if res.initial_quote > 0 else float(res.initial_capital)
        lo, hi = 0, len(times)
        while lo < hi:
            mid = (lo + hi) // 2
            if times[mid] <= t.entry_ts:
                lo = mid + 1
            else:
                hi = mid
        if lo:
            equity = float(res.equity_quote[lo - 1][1])
        out.append(float(t.qty * t.entry_price) / equity if equity > 0 else 0.0)
    return out


def trade_return(candles: Sequence[Candle], entry: int, holding: int, costs: CostModel, order_type: OrderType) -> float:
    """Nettorendite eines Trades: Kauf zur Eroeffnung der Kerze ``entry``, Verkauf zur Eroeffnung ``holding`` Kerzen
    spaeter, mit denselben Kosten wie in der Engine."""
    buy_ref, sell_ref = candles[entry].open, candles[entry + holding].open
    if order_type is OrderType.LIMIT:
        buy, sell, fee = buy_ref, sell_ref, costs.maker_fee
    else:
        buy, sell = market_fill_price(buy_ref, True, costs), market_fill_price(sell_ref, False, costs)
        fee = costs.taker_fee
    paid = buy * (ONE + fee)
    got = sell * (ONE - fee)
    return float(got / paid - ONE) if paid > ZERO else 0.0


def random_comparison(res: BacktestResult, candles: dict[str, list[Candle]], costs: CostModel, *,
                      eval_start: int | None = None, order_type: OrderType = OrderType.MARKET,
                      n: int = RANDOM_STRATEGIES, seed: int = SEED) -> RandomComparison:
    """Vergleicht die Strategie mit Zufallsstrategien, die je Markt gleich viele Trades mit denselben Haltedauern
    und Gewichten machen (also dieselbe Exposition), nur zu zufaelligen Zeitpunkten.

    Beide Seiten werden gleich gerechnet: Produkt aus (1 + Gewicht x Nettorendite des Trades). Die Zufallstrades
    zahlen die Kosten des Kostenmodells in der Orderart der Strategie.
    """
    step = timeframe_ms(res.timeframe)
    weights = _weights(res)
    actual = 1.0
    plan: dict[str, list[tuple[int, float]]] = {}
    for t, w in zip(res.trades, weights):
        actual *= 1 + w * float(t.pnl_pct)
        holding = max(1, round((t.exit_ts - t.entry_ts) / step))
        plan.setdefault(t.market, []).append((holding, w))
    usable = {m: [c for c in candles[m] if eval_start is None or c.ts >= eval_start] for m in plan}
    for m, items in plan.items():
        if sum(h for h, _ in items) > len(usable[m]) - 1:
            raise ValueError(f"{m}: Trades passen nicht in den Zeitraum (Haltedauern laenger als die Daten)")
    rng = random.Random(seed)
    cache: dict[tuple[str, int, int], float] = {}
    results = []
    for _ in range(n):
        growth = 1.0
        for m, items in plan.items():
            series = usable[m]
            order = items[:]
            rng.shuffle(order)
            free = len(series) - 1 - sum(h for h, _ in order)
            gaps = sorted(rng.randint(0, free) for _ in order)
            used = 0
            for gap, (holding, w) in zip(gaps, order):
                key = (m, gap + used, holding)
                r = cache.get(key)
                if r is None:
                    r = cache[key] = trade_return(series, gap + used, holding, costs, order_type)
                growth *= 1 + w * r
                used += holding
        results.append(growth - 1)
    results.sort()
    below = sum(1 for r in results if r < actual - 1)
    return RandomComparison(actual=actual - 1, percentile=below / n if n else 0.0,
                            random_mean=sum(results) / n if n else 0.0, random_p95=_quantile(results, 0.95) if n else 0.0,
                            n=n, seed=seed, n_trades=len(res.trades))


# --- Kaufen und Halten bei gleicher Exposition -----------------------------------------

@dataclass
class ExposureBenchmark:
    exposure: float
    strategy_return: float
    strategy_drawdown: float
    benchmark_return: float
    benchmark_drawdown: float
    better_return: bool          # mehr Rendite bei aehnlichem Risiko
    lower_risk: bool             # aehnliche Rendite bei deutlich geringerem Drawdown

    @property
    def passed(self) -> bool:
        return self.better_return or self.lower_risk

    def to_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "passed": self.passed}


def exposure_benchmark(strategy_days: Sequence[float], benchmark_days: Sequence[float], exposure: float, *,
                       similar_risk: float = 1.2, similar_return: float = 0.9, clearly_lower: float = 0.7) -> ExposureBenchmark:
    """Messlatte: Kaufen und Halten, aber nur mit dem Anteil ``exposure`` investiert, der Rest liegt in Cash.

    So zaehlt nicht, dass eine Strategie einfach weniger im Markt war. Die Messlatte wird taeglich ohne Kosten
    auf den Anteil zurueckgestellt, das ist zu ihren Gunsten gerechnet.

    Bestanden nur mit Gewinn, und dann bei mehr Rendite und hoechstens ``similar_risk``-fachem Drawdown, oder bei mindestens
    ``similar_return`` der Rendite und hoechstens ``clearly_lower`` des Drawdowns.
    """
    scaled = [exposure * r for r in benchmark_days]
    s_ret, s_dd = total_return(strategy_days), max_drawdown(strategy_days)
    b_ret, b_dd = total_return(scaled), max_drawdown(scaled)
    # Wer nichts verdient, besteht nie, auch wenn die Messlatte noch mehr verliert
    better = s_ret > 0 and s_ret > b_ret and s_dd <= similar_risk * b_dd
    similar = s_ret >= (similar_return * b_ret if b_ret > 0 else b_ret)
    lower = similar and s_dd <= clearly_lower * b_dd and s_ret > 0
    return ExposureBenchmark(exposure, s_ret, s_dd, b_ret, b_dd, better, lower)


# --- Robustheit ----------------------------------------------------------------------

def pnl_without_best(trades: Sequence[RoundTrip], share: float = 0.05) -> tuple[Decimal, int]:
    """Summe der Trade-Ergebnisse ohne die besten ``share`` der Trades (mindestens einer). Gibt auch zurueck,
    wie viele gestrichen wurden."""
    if not trades:
        return ZERO, 0
    drop = max(1, math.ceil(len(trades) * share))
    ordered = sorted(trades, key=lambda t: t.pnl, reverse=True)
    return sum((t.pnl for t in ordered[drop:]), ZERO), drop


def shifted_params(params: dict[str, Any], shift: float = 0.2) -> list[dict[str, Any]]:
    """Je Zahl-Parameter ein Satz mit -20 % und einer mit +20 % (ganze Zahlen gerundet, mindestens um 1 verschoben)."""
    out = []
    for key, value in params.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        for factor in (1 - shift, 1 + shift):
            if isinstance(value, int):
                new = round(value * factor)
                if new == value:
                    new = value + (1 if factor > 1 else -1)
            else:
                new = value * factor
            out.append({**params, key: new})
    return out


# --- weitere Kennzahlen ----------------------------------------------------------------

def sortino(returns: Sequence[float], periods_per_year: float = 365.0) -> float:
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    downside = math.sqrt(sum(min(r, 0.0) ** 2 for r in returns) / len(returns))
    return mean / downside * math.sqrt(periods_per_year) if downside > 1e-15 else 0.0


def trade_stats(trades: Sequence[RoundTrip]) -> dict[str, float | None]:
    """Profit Factor, Erwartungswert je Trade, durchschnittlicher Gewinn und Verlust (Quote-Waehrung)."""
    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [t.pnl for t in trades if t.pnl < 0]
    gross_win, gross_loss = sum(wins, ZERO), -sum(losses, ZERO)
    return {
        "profit_factor": float(gross_win / gross_loss) if gross_loss > 0 else None,
        "expectancy": float(sum((t.pnl for t in trades), ZERO) / len(trades)) if trades else None,
        "avg_win": float(gross_win / len(wins)) if wins else None,
        "avg_loss": float(-gross_loss / len(losses)) if losses else None,
    }


def trading_costs(res: BacktestResult, costs: CostModel) -> dict[str, float]:
    """Handelskosten in der Quote-Waehrung: gezahlte Gebuehren und der Anteil aus Spread und Slippage
    (bei Market- und Stop-Orders, aus dem Kostenmodell gerechnet)."""
    adj = costs.half_spread + costs.slippage
    implicit = sum((f.qty * f.price * adj for f in res.fills if f.order_type is not OrderType.LIMIT), ZERO)
    return {"fees": float(res.fees), "spread_slippage": float(implicit), "total": float(res.fees + implicit)}
