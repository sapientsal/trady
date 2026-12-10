"""Kontrolltests der Backtest-Engine (Bauplan V1.1 final, F, Punkt 1).

Drei Pruefungen, die vor jeder Freigabe gruen sein muessen:

1. Zukunftstest: Wer in die Zukunft schaut, wird erkannt; ehrliche Strategien bestehen.
2. Kaufen und Halten ergibt EXAKT die Kursentwicklung minus Kosten (von Hand nachgerechnet).
3. Zufallseinstiege ergeben im Mittel die negativen Kosten: ohne Kosten null, mit Kosten genau den
   Kostenabzug. Wuerde die Engine irgendwo Geld erfinden oder verlieren, fiele es hier auf.
4. Handrechnung je Orderart: Kauf UND Verkauf als Market-Order, als Limit-Order, Ausstieg ueber den Stop und der
   Euro-Ausweis einer fremden Quote-Waehrung, jeweils exakt gegen eine Rechnung, die keine Funktion der Engine
   benutzt. (Kontrollen 2 und 3 allein bemerken einen zu guten Verkaufspreis nicht: Kaufen und Halten verkauft
   nie, und der Vergleich mit und ohne Kosten enthaelt denselben Fehler zweimal.)
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from trady.core.costs import CostModel, FxSeries
from trady.core.models import Bar, Candle, OrderType, Signal
from trady.core.money import ONE, dec
from trady.core.strategies.base import Strategy, all_strategies
from trady.core.strategies.buy_and_hold import BuyAndHold
from trady.intelligence.dataset import Dataset
from trady.intelligence.sources import SyntheticSource
from trady.research.engine import default_sizing, run_backtest
from trady.research.lookahead import LookaheadDetected, check_no_lookahead

DAY = 86_400_000
T0 = 1_577_836_800_000          # 2020-01-01 UTC, fest: die Kontrollen sind bei jedem Lauf dieselben
MARKET = "BTC/EUR"


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


@dataclass
class ControlReport:
    checks: list[Check] = field(default_factory=list)
    seeds: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(c.ok for c in self.checks)

    def render(self) -> str:
        lines = ["Kontrolltests der Backtest-Engine"]
        lines += [f"  [{'OK' if c.ok else 'FEHLER'}] {c.name}: {c.detail}" for c in self.checks]
        lines.append("ALLE BESTANDEN." if self.ok else "NICHT BESTANDEN: keine Freigabe auf Basis dieser Engine.")
        return "\n".join(lines)


# --- Hilfsstrategien (bewusst nicht angemeldet: sie sind keine Handelsstrategien) ---

class RandomEntries(Strategy):
    """Geht zufaellig rein und raus. Kennt nur ihren Zufallsgenerator, keine Kurse."""

    name = "kontrolle_zufall"
    idea = "Zufall"
    why = "Kontrolltest"
    default_params = {"seed": 1, "flip": 0.1}

    def __init__(self, markets: list[str], **params: Any) -> None:
        super().__init__(markets, **params)
        self._rng = random.Random(self.params["seed"])
        self._in = False

    @property
    def warmup(self) -> int:
        return 0

    def on_bar(self, ts: int, bars: dict[str, Bar]) -> list[Signal]:
        if self._rng.random() < self.params["flip"]:
            self._in = not self._in
        return [Signal(self.markets[0], 1.0 if self._in else 0.0, "Zufall")]


class Peeker(Strategy):
    """Schaut absichtlich in die Zukunft. Der Zukunftstest MUSS sie erkennen."""

    name = "kontrolle_zukunft"
    idea = "Betrug"
    why = "Kontrolltest"
    default_params = {}

    def __init__(self, markets: list[str], dataset: Dataset) -> None:
        super().__init__(markets)
        step = dataset.candles[markets[0]][1].ts - dataset.candles[markets[0]][0].ts
        self._next = {c.ts - step: c for c in dataset.candles[markets[0]]}

    @property
    def warmup(self) -> int:
        return 0

    def on_bar(self, ts: int, bars: dict[str, Bar]) -> list[Signal]:
        nxt = self._next.get(ts)
        return [] if nxt is None else [Signal(self.markets[0], 1.0 if nxt.close > nxt.open else 0.0, "Zukunft")]


def martingale(bars: int, seed: int, sigma: float = 0.005) -> Dataset:
    """Kursreihe ohne Drift: der erwartete Kurs von morgen ist der Kurs von heute. Eroeffnung = letzter Schluss."""
    rng = random.Random(seed)
    price, candles = 100.0, []
    for i in range(bars):
        close = price * math.exp(sigma * rng.gauss(0, 1) - sigma * sigma / 2)
        wick = abs(rng.gauss(0, sigma / 4))
        candles.append(Candle(T0 + i * DAY, repr(price), repr(max(price, close) * (1 + wick)),
                              repr(min(price, close) * (1 - wick)), repr(close), "10"))
        price = close
    return Dataset("synthetic", "1d", {MARKET: candles}, "dev")


# --- 1. Zukunftstest -----------------------------------------------------------

def control_lookahead(seed: int = 7) -> Check:
    src = SyntheticSource(start=T0, end=T0 + 500 * DAY, seed=seed, max_limit=1000)
    markets = ["BTC/EUR", "ETH/EUR", "XRP/EUR"]
    data = Dataset("synthetic", "1d", {m: src.fetch_candles(m, "1d", T0, 1000) for m in markets}, "dev")
    try:
        check_no_lookahead(lambda d: Peeker([MARKET], d), data)
    except LookaheadDetected:
        caught = True
    else:
        caught = False
    if not caught:
        return Check("Zukunftstest", False, "eine Strategie, die die naechste Kerze liest, wurde NICHT erkannt")
    passed = []
    def honest(cls: type[Strategy]):
        return lambda: cls(markets)

    for name, cls in sorted(all_strategies().items()):
        try:
            check_no_lookahead(honest(cls), data)
        except LookaheadDetected as exc:
            return Check("Zukunftstest", False, f"Strategie {name}: {exc}")
        passed.append(name)
    return Check("Zukunftstest", True, f"Betrueger erkannt, {len(passed)} Strategien an je 3 Stichtagen ohne Zukunftsdaten")


# --- 2. Kaufen und Halten ------------------------------------------------------

def control_buy_and_hold(costs: CostModel, seed: int = 7, capital: int = 1000) -> Check:
    src = SyntheticSource(start=T0, end=T0 + 400 * DAY, seed=seed, max_limit=1000)
    candles = src.fetch_candles(MARKET, "1d", T0, 1000)
    res = run_backtest(BuyAndHold([MARKET]), Dataset("synthetic", "1d", {MARKET: candles}, "dev"), costs,
                       initial_capital=capital)
    # Handrechnung: Signal am Schluss der ersten Kerze, Kauf zur Eroeffnung der zweiten als Market-Order
    price = candles[1].open * (ONE + costs.half_spread + costs.slippage)
    qty = dec(capital) / (price * (ONE + costs.taker_fee))
    expected = qty * candles[-1].close
    change = candles[-1].close / candles[1].open
    by_ratio = dec(capital) * change / ((ONE + costs.half_spread + costs.slippage) * (ONE + costs.taker_fee))
    diff = abs(res.final_equity - expected)
    ok = (diff <= Decimal("1e-18") and abs(expected - by_ratio) <= Decimal("1e-18") and len(res.fills) == 1
          and res.fills[0].qty == qty and res.fees == qty * price * costs.taker_fee and not res.trades)
    return Check("Kaufen und Halten exakt", ok,
                 f"Kursentwicklung {float(change - 1):+.4%}, Ergebnis {float(res.final_equity / capital - 1):+.4%}, "
                 f"Abweichung von der Handrechnung {diff:.1E}")


# --- 3. Zufallseinstiege -------------------------------------------------------

def control_random_entries(costs: CostModel, runs: int = 200, bars: int = 400, seed: int = 1) -> Check:
    a, f = costs.half_spread + costs.slippage, costs.taker_fee
    per_trade = (ONE - a) * (ONE - f) / ((ONE + a) * (ONE + f))     # Faktor eines kompletten Trades (Kauf und Verkauf)
    free = CostModel.free()
    r_cost, r_free, expected_cost, worst = [], [], [], Decimal(0)
    for i in range(runs):
        data = martingale(bars, seed * 100_000 + i)
        with_costs = run_backtest(RandomEntries([MARKET], seed=seed * 7919 + i), data, costs, liquidate_at_end=True)
        without = run_backtest(RandomEntries([MARKET], seed=seed * 7919 + i), data, free, liquidate_at_end=True)
        n = len(with_costs.trades)
        if n != len(without.trades):
            return Check("Zufallseinstiege", False, f"Lauf {i}: Kosten veraendern die Zahl der Trades ({n} gegen {len(without.trades)})")
        g_cost = with_costs.final_equity / with_costs.initial_capital
        g_free = without.final_equity / without.initial_capital
        # Buchhaltung je Lauf: mit Kosten = ohne Kosten mal Kostenfaktor je Trade, exakt
        worst = max(worst, abs(g_cost / (g_free * per_trade ** n) - 1))
        r_cost.append(float(g_cost - 1))
        r_free.append(float(g_free - 1))
        expected_cost.append(float(g_free * per_trade ** n - g_free))

    def mean(xs):
        return sum(xs) / len(xs)

    def stderr(xs):
        m = mean(xs)
        return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1) / len(xs))

    m_free, se_free, m_cost, m_exp = mean(r_free), stderr(r_free), mean(r_cost), mean(expected_cost)
    exact = worst <= Decimal("1e-12")
    no_edge = abs(m_free) <= 3 * se_free                      # ohne Kosten: im Mittel null (innerhalb der Zufallsstreuung)
    # mit Kosten: genau der Kostenabzug kommt dazu, und der ist negativ
    costs_only = abs((m_cost - m_free) - m_exp) <= 1e-9 and (m_exp < 0 or per_trade == 1) and abs(m_cost - m_exp) <= 3 * se_free
    detail = (f"{runs} Laeufe: Mittel ohne Kosten {m_free:+.3%} (Zufallsstreuung +/-{3 * se_free:.3%}), mit Kosten {m_cost:+.3%}, "
              f"erwarteter Kostenabzug {m_exp:+.3%}, groesste Buchungsabweichung {worst:.1E}")
    return Check("Zufallseinstiege", exact and no_edge and costs_only, detail)


# --- 4. Handrechnung je Orderart ----------------------------------------------

class Scripted(Strategy):
    """Gibt zu festen Kerzen feste Signale aus. Kennt keine Kurse."""

    name = "kontrolle_drehbuch"
    idea = "Drehbuch"
    why = "Kontrolltest"
    default_params: dict[str, Any] = {}

    def __init__(self, markets: list[str], plan: dict[int, Signal]) -> None:
        super().__init__(markets)
        self._plan = plan

    @property
    def warmup(self) -> int:
        return 0

    def on_bar(self, ts: int, bars: dict[str, Bar]) -> list[Signal]:
        sig = self._plan.get(ts)
        return [sig] if sig else []


# Feste Kerzen (Eroeffnung, Hoch, Tief, Schluss). Von Hand gewaehlt, damit jede Orderart genau einmal greift.
_BARS = [(100, 101, 99, 100), (100, 102, 99, 101), (101, 103, 100, 102), (102, 104, 97, 103), (103, 106, 102, 105),
         (105, 108, 104, 107), (107, 112, 106, 110), (110, 111, 108, 109), (109, 110, 90, 95), (95, 96, 94, 95)]


def control_hand_calculation(costs: CostModel, capital: int = 1000) -> Check:
    candles = [Candle(T0 + i * DAY, *map(str, b), 1) for i, b in enumerate(_BARS)]
    data = Dataset("synthetic", "1d", {MARKET: candles}, "dev")
    ts = [c.ts for c in candles]
    a, f, m, c0 = costs.half_spread + costs.slippage, costs.taker_fee, costs.maker_fee, dec(capital)
    worst, notes = Decimal(0), []

    def compare(name: str, got: Decimal, expected: Decimal, fills: int, want_fills: int) -> None:
        nonlocal worst
        diff = abs(got - expected)
        worst = max(worst, diff)
        if diff > Decimal("1e-18") or fills != want_fills:
            notes.append(f"{name}: Engine {got}, Handrechnung {expected}, Ausfuehrungen {fills} statt {want_fills}")

    # a) Market: Signal Kerze 1 -> Kauf Eroeffnung Kerze 2 (101); Signal Kerze 5 -> Verkauf Eroeffnung Kerze 6 (107)
    plan = {ts[1]: Signal(MARKET, 1, "rein"), ts[5]: Signal(MARKET, 0, "raus")}
    res = run_backtest(Scripted([MARKET], plan), data, costs, initial_capital=capital)
    qty = c0 / (Decimal(101) * (ONE + a) * (ONE + f))
    market_end = qty * Decimal(107) * (ONE - a) * (ONE - f)
    compare("Market", res.final_equity, market_end, len(res.fills), 2)

    # b) Limit: Kauf zu 99 (Kerze 3 handelt bis 97, klar darunter), Verkauf zu 110 (Kerze 6 handelt bis 112)
    plan = {ts[2]: Signal(MARKET, 1, "rein", OrderType.LIMIT, Decimal(99)),
            ts[5]: Signal(MARKET, 0, "raus", OrderType.LIMIT, Decimal(110))}
    res = run_backtest(Scripted([MARKET], plan), data, costs, initial_capital=capital)
    through = (Decimal(97) < Decimal(99) * (ONE - costs.limit_through)
               and Decimal(112) > Decimal(110) * (ONE + costs.limit_through))
    if through:
        compare("Limit", res.final_equity, c0 / (Decimal(99) * (ONE + m)) * Decimal(110) * (ONE - m), len(res.fills), 2)
    else:
        notes.append("Limit: nicht pruefbar, limit_through passt nicht zu den Kontrollkerzen")

    # b2) Limit, das NICHT erreicht wird: Kauf zu 96, die Kerze handelt nur bis 97. Kein Trade, Kapital unveraendert
    res = run_backtest(Scripted([MARKET], {ts[2]: Signal(MARKET, 1, "rein", OrderType.LIMIT, Decimal(96))}), data, costs,
                       initial_capital=capital)
    compare("Limit nicht erreicht", res.final_equity, c0, len(res.fills), 0)

    # c) Stop: Kauf wie a), aber mit Stop: Groesse nach Risiko (Engine-Version 2), hier unabhaengig von Hand
    #    gerechnet aus den Startwerten der Konfiguration. Signal zum Schluss 101, Stop 5 % darunter, Kosten je Stueck
    #    Kauf und Verkauf. Stop 5 % unter dem Einstand (mit Gebuehr). Kerze 8 faellt auf 90: Verkauf zum Stop
    sz = default_sizing()
    close, k = Decimal(101), 2 * (f + a)
    per_unit = close - close * Decimal("0.95") + close * k
    risk_qty = min(sz.risk.risk_per_trade_swing, sz.risk.max_open_risk) * c0 / per_unit
    value_qty = min(sz.caps.max_per_coin, sz.caps.max_per_strategy, sz.risk.max_committed_swing,
                    sz.risk.max_committed) * c0 / close
    stop_qty = min(risk_qty, value_qty).quantize(Decimal(1).scaleb(-sz.market_info(MARKET).qty_decimals),
                                                rounding="ROUND_DOWN")
    bought = stop_qty * Decimal(101) * (ONE + a) * (ONE + f)
    res = run_backtest(Scripted([MARKET], {ts[1]: Signal(MARKET, 1, "rein")}), data, costs, initial_capital=capital,
                       protective_stop="0.05")
    stop = Decimal(101) * (ONE + a) * (ONE + f) * Decimal("0.95")
    if Decimal(97) > stop and Decimal(90) <= stop < Decimal(109):      # sonst passen die Kosten nicht zu diesen Kerzen
        compare("Stop", res.final_equity, c0 - bought + stop_qty * stop * (ONE - a) * (ONE - f), len(res.fills), 2)
        if res.stops != 1:
            notes.append(f"Stop: {res.stops} Ausloesungen statt 1")
    else:
        notes.append("Stop: nicht pruefbar, die Kosten passen nicht zu den Kontrollkerzen")

    # c2) Stop mit Kursluecke: Kerze 8 eroeffnet bei 90, also unter dem Stop. Verkauft wird zur (schlechteren) Eroeffnung
    gap = [Candle(c.ts, "90", "92", "85", "88", 1) if i == 8 else c for i, c in enumerate(candles)]
    res = run_backtest(Scripted([MARKET], {ts[1]: Signal(MARKET, 1, "rein")}), Dataset("synthetic", "1d", {MARKET: gap}, "dev"),
                       costs, initial_capital=capital, protective_stop="0.05")
    if Decimal(97) > stop > Decimal(90):
        compare("Stop mit Kursluecke", res.final_equity, c0 - bought + stop_qty * Decimal(90) * (ONE - a) * (ONE - f),
                len(res.fills), 2)
    else:
        notes.append("Stop mit Kursluecke: nicht pruefbar, die Kosten passen nicht zu den Kontrollkerzen")

    # d) Euro-Ausweis: dieselbe Market-Rundreise, Quote-Waehrung kostet erst 0,90 und am Ende 0,80 Euro
    rates = ["0.90"] * 5 + ["0.80"] * 5
    fx = FxSeries([Candle(T0 + (i - 1) * DAY, r, r, r, r, 1) for i, r in enumerate(rates + ["0.80"])], "1d",
                  fee="0.001")
    plan = {ts[1]: Signal(MARKET, 1, "rein"), ts[5]: Signal(MARKET, 0, "raus")}
    res = run_backtest(Scripted([MARKET], plan), data, costs, initial_capital=capital, fx=fx)
    # Hin- und Ruecktausch kosten je 0,10 %
    compare("Euro-Ausweis", res.final_equity,
            market_end / Decimal("0.90") * Decimal("0.999") * Decimal("0.80") * Decimal("0.999"), len(res.fills), 2)

    ok = not notes
    detail = (f"Market, Limit, Stop und Euro-Ausweis stimmen mit der Handrechnung, groesste Abweichung {worst:.1E}"
              if ok else "; ".join(notes))
    return Check("Handrechnung je Orderart", ok, detail)


def run_engine_controls(costs: CostModel, *, seed: int = 1, runs: int = 200) -> ControlReport:
    report = ControlReport(seeds={"lookahead": 7, "buy_and_hold": 7, "random": seed, "runs": runs})
    report.checks.append(control_lookahead())
    report.checks.append(control_buy_and_hold(costs))
    report.checks.append(control_random_entries(costs, runs=runs, seed=seed))
    report.checks.append(control_hand_calculation(costs))
    return report
