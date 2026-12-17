"""Backtest-Engine.

Grundregeln (Bauplan 5):

* Die Strategie bekommt die Daten Kerze fuer Kerze ueber ``handle_bar``, genau
  wie im Live-Betrieb. Die Engine gibt ihr nie mehr als die eben geschlossene Kerze.
* Signal bei Kerzenschluss, Ausfuehrung fruehestens zur Eroeffnung der naechsten
  Kerze. Die Engine prueft bei jeder Ausfuehrung, dass sie nach dem Signal liegt.
* Jede Ausfuehrung zahlt Gebuehr, Slippage und halben Spread.
* Eine Limit-Order gilt nur als ausgefuehrt, wenn der Kurs klar DURCH das Limit
  gehandelt hat. Nicht ausgefuehrte Orders werden als verpasst gezaehlt.
* Abgerechnet wird in Euro. Cash in einer anderen Quote-Waehrung traegt
  Waehrungsrisiko.
* Engine-Version 2 (BAUPLAN-AENDERUNGEN, 10.12.2026, Punkt a): Strategien mit Stop werden nach Risiko
  bemessen, mit derselben Funktion wie im Order-Weg (``core.sizing.size_entry``): Risiko je Trade, offenes
  Gesamtrisiko, gebundenes Kapital, Hoechstanteile je Coin und je Strategie, Abrundung auf die Nachkommastellen
  der Boerse, Mindestwert. Wie im Order-Weg zaehlt nur der Wechsel des Ziels von 0 auf ueber 0 (Einstieg) und
  zurueck auf 0 (Ausstieg); eine Gewichtsaenderung bei offener Position handelt nicht.
  Nur ohne Stop (Messlatte Kaufen und Halten, Kontrollen) gilt weiter das Zielgewicht: solche Strategien
  handeln nie im Order-Weg.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache
from typing import Any, Callable, Protocol

from trady.core.costs import ConstantFx, CostModel, limit_is_filled, market_fill_price, stop_fill_price
from trady.intelligence.dataset import Dataset
from trady.core.models import Candle, Fill, OrderType, Side, Signal, timeframe_ms
from trady.core.money import DUST, ONE, ZERO, dec
from trady.core.sizing import Exposure, entry_cost_rate, price_jump_refusal, sell_cost_rate, size_entry
from trady.core.strategies.base import Strategy, TargetTracker
from trady.trading.exchange.base import MarketInfo
from trady.trading.risk.config import RiskConfig
from trady.trading.risk.rules import PositionCaps, capital_of, size_limits

#: Stand des Rechenkerns. Wer die Rechnung aendert (Groesse, Ausfuehrung, Kosten), zaehlt hoch. Gespeicherte Laeufe
#: tragen ihre Version; ein Lauf einer anderen Version wird nicht mit diesem Code wiederholt.
ENGINE_VERSION = 3        # 3: Kurssprung-Schutz (P3-F13, 17.12.2026)


@dataclass(frozen=True)
class Sizing:
    """Was die Groesse nach Risiko braucht, genau wie im Order-Weg: Risikokonfiguration, Hoechstanteile des
    Portfolio Managers und die Angaben der Boerse je Markt (Nachkommastellen, Mindestwert)."""

    risk: RiskConfig
    caps: PositionCaps
    market_info: Callable[[str], MarketInfo] = MarketInfo     # wie die Paper-Boerse ohne eigene Angaben
    # Kurssprung-Schutz: kein Einstieg, wenn die Signalkerze sich staerker bewegt hat. Pflicht, kein Standardwert.
    max_price_jump: Decimal = field(kw_only=True)

    def __post_init__(self) -> None:
        object.__setattr__(self, "max_price_jump", dec(self.max_price_jump))
        if self.max_price_jump <= 0:
            raise ValueError("max_price_jump muss groesser als 0 sein")

    def spec(self, markets: list[str]) -> dict[str, Any]:
        info = {m: self.market_info(m) for m in markets}
        return {"mode": "risk", "max_price_jump": format(self.max_price_jump, "f"),
                "risk": {f: format(getattr(self.risk, f), "f") if not isinstance(getattr(self.risk, f), tuple)
                         else list(getattr(self.risk, f)) for f in self.risk.__dataclass_fields__},
                "caps": {"max_per_coin": format(self.caps.max_per_coin, "f"),
                         "max_per_strategy": format(self.caps.max_per_strategy, "f"),
                         "strategy_amount": None if self.caps.strategy_amount is None
                         else format(self.caps.strategy_amount, "f")},
                "market_info": {m: {"qty_decimals": i.qty_decimals, "min_notional": format(i.min_notional, "f")}
                                for m, i in info.items()}}

    @classmethod
    def from_config(cls, cfg: Any) -> "Sizing":
        from trady.trading.portfolio import PortfolioConfig
        p = PortfolioConfig.from_config(cfg)
        return cls(RiskConfig.from_config(cfg), PositionCaps(p.max_per_coin, p.max_per_strategy),
                   max_price_jump=dec(str(cfg.require("risk.max_price_jump"))))


@lru_cache(maxsize=1)
def default_sizing() -> Sizing:
    """Startwerte aus der Konfiguration des Repositorys, dieselben, mit denen ein neues Konto angelegt wird."""
    from trady.core.config import load_config
    return Sizing.from_config(load_config())


class LookaheadError(AssertionError):
    """Eine Ausfuehrung liegt nicht nach ihrem Signal. Darf nie passieren."""


class Fx(Protocol):
    def rate_at(self, ts: int) -> Decimal: ...


@dataclass
class RoundTrip:
    """Ein abgeschlossener Trade: von der ersten Position bis zurueck auf null."""

    market: str
    entry_ts: int
    exit_ts: int
    qty: Decimal
    entry_price: Decimal
    exit_price: Decimal
    pnl: Decimal          # Quote-Waehrung, nach Gebuehren
    pnl_pct: Decimal
    entry_reason: str
    exit_reason: str


@dataclass
class _Order:
    market: str
    side: Side
    order_type: OrderType
    signal_ts: int
    expected_price: Decimal
    reason: str
    qty: Decimal = ZERO          # Verkauf: Stueckzahl
    notional: Decimal = ZERO     # Kauf: Betrag in Quote-Waehrung
    limit_price: Decimal | None = None
    ttl: int = 1
    stop: Decimal = ZERO         # Kauf nach Risiko: Stop, mit dem die Groesse gerechnet wurde


@dataclass
class _Lot:
    entry_ts: int
    reason: str
    qty_bought: Decimal = ZERO
    cost: Decimal = ZERO
    qty_sold: Decimal = ZERO
    proceeds: Decimal = ZERO


@dataclass
class BacktestResult:
    strategy: str
    params: dict[str, Any]
    variant_key: str
    markets: list[str]
    timeframe: str
    initial_capital: Decimal                   # Euro
    start: int
    end: int
    equity: list[tuple[int, Decimal]] = field(default_factory=list)   # (Schlusszeit, Euro)
    equity_quote: list[tuple[int, Decimal]] = field(default_factory=list)   # dasselbe in der Quote-Waehrung
    initial_quote: Decimal = ZERO              # Startkapital in der Quote-Waehrung (zum Kurs des ersten Messbalkens)
    invested: list[bool] = field(default_factory=list)
    # je Messbalken: Wert der Positionen / Kapital (durchschnittliche Exposition, Bauplan F6)
    invested_share: list[Decimal] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    trades: list[RoundTrip] = field(default_factory=list)
    signals: list[tuple[int, Signal]] = field(default_factory=list)
    fees: Decimal = ZERO                        # Quote-Waehrung
    missed_limits: int = 0                   # verpasste Trades
    limit_fallbacks: int = 0                 # Limit-Ausstieg nicht gefuellt, als Market-Order nachgeholt
    cancelled: int = 0
    stops: int = 0                           # ausgeloeste Stop-Loss-Orders
    rejected: int = 0
    refusals: list[tuple[int, str, str]] = field(default_factory=list)   # (Signalzeit, Markt, Grund) bei Groesse 0
    sizing: str = "weight"                   # risk: Groesse nach Risiko wie im Order-Weg; weight: Zielgewicht
    sizing_spec: dict[str, Any] = field(default_factory=dict)   # womit die Groesse gerechnet wurde (fuer den Lauf-Eintrag)
    engine_version: int = ENGINE_VERSION
    open_positions: dict[str, Decimal] = field(default_factory=dict)
    order_mode: str = "as_signaled"

    @property
    def final_equity(self) -> Decimal:
        return self.equity[-1][1] if self.equity else self.initial_capital

    @property
    def quote(self) -> str:
        return self.markets[0].split("/")[1] if self.markets else ""

    @property
    def return_quote(self) -> Decimal | None:
        """Nettorendite in der Quote-Waehrung (z. B. USDC), ohne den Wechselkurs zum Euro."""
        if not self.equity_quote or self.initial_quote <= 0:
            return None
        return self.equity_quote[-1][1] / self.initial_quote - 1


def run_backtest(
    strategy: Strategy,
    dataset: Dataset,
    costs: CostModel,
    *,
    initial_capital: Decimal | int | str = 1000,
    fx: Fx | None = None,
    eval_start: int | None = None,
    order_mode: str = "as_signaled",
    limit_ttl_bars: int = 1,
    limit_exit_fallback: bool = True,
    min_rebalance: Decimal | str = "0.02",
    protective_stop: Decimal | str | None = None,
    liquidate_at_end: bool = False,
    sizing: Sizing | None = None,
) -> BacktestResult:
    """Spielt eine Strategie auf dem Datensatz durch.

    ``eval_start``: Kerzen davor dienen nur der Aufwaermphase, gehandelt und
    gemessen wird erst ab dort.
    ``order_mode='market_only'``: Worst Case, jede Order als Market-Order
    (Taker-Gebuehr plus Spread).
    ``protective_stop``: Stop-Loss an der Boerse, als Anteil unter dem
    Einstiegspreis (z. B. 0.15). Entspricht Betriebssicherung 1 im Live-Betrieb. Mit Stop wird die Groesse
    nach Risiko gerechnet (``sizing``, ohne Angabe die Startwerte der Konfiguration), ohne Stop nach Zielgewicht.
    ``liquidate_at_end``: offene Positionen werden am Ende zum letzten Schlusskurs als Market-Order
    verkauft (Taker-Gebuehr, Spread, Slippage). Noetig, wenn mehrere Abschnitte aneinandergehaengt
    werden: sonst waere der Ausstieg am Abschnittsende kostenlos und der Trade fehlte in der Statistik.
    """
    if order_mode not in ("as_signaled", "market_only"):
        raise ValueError("order_mode muss 'as_signaled' oder 'market_only' sein")
    unknown = set(strategy.markets) - set(dataset.markets)
    if unknown:
        raise ValueError(f"Maerkte fehlen im Datensatz: {sorted(unknown)}")
    fx = fx or ConstantFx(1)
    keep = ONE - fx.fee        # Anteil, der nach der Tauschgebuehr Euro <-> Quote-Waehrung bleibt (je Richtung)
    initial_capital, min_rebalance = dec(initial_capital), dec(min_rebalance)
    protective_stop = None if protective_stop is None else dec(protective_stop)
    if protective_stop is not None and sizing is None:
        sizing = default_sizing()
    if protective_stop is None:
        sizing = None
    step = timeframe_ms(dataset.timeframe)
    sell_rate, entry_rate = sell_cost_rate(costs), entry_cost_rate(costs)

    by_ts: dict[int, dict[str, Candle]] = {}
    for market in strategy.markets:
        for candle in dataset.candles[market]:
            by_ts.setdefault(candle.ts, {})[market] = candle
    timeline = sorted(by_ts)
    if not timeline:
        raise ValueError("Datensatz ist leer")
    eval_start = timeline[0] if eval_start is None else eval_start

    res = BacktestResult(
        strategy=strategy.name, params=dict(strategy.params), variant_key=strategy.variant_key,
        markets=list(strategy.markets), timeframe=dataset.timeframe, initial_capital=initial_capital,
        start=eval_start, end=timeline[-1] + step, order_mode=order_mode,
        sizing="risk" if sizing is not None else "weight",
        sizing_spec=sizing.spec(strategy.markets) if sizing is not None else {"mode": "weight"},
    )

    cash: Decimal | None = None        # Quote-Waehrung, wird beim ersten gemessenen Balken gesetzt
    qty: dict[str, Decimal] = {m: ZERO for m in strategy.markets}
    last_close: dict[str, Decimal] = {}
    last_return: dict[str, Decimal] = {}      # je Markt: Bewegung der letzten Kerze gegenueber dem Schluss davor
    lots: dict[str, _Lot] = {}
    pending: list[_Order] = []
    tracker = TargetTracker()

    def execute(order: _Order, bar: Candle, ts: int) -> bool:
        """Versucht, die Order auf dieser Kerze auszufuehren. True, wenn erledigt (gefuellt oder abgelehnt)."""
        nonlocal cash
        # Ein Stop liegt seit dem Einstieg an der Boerse und kann schon auf der Einstiegskerze ausloesen.
        # Jede andere Order darf erst nach der Kerze ausgefuehrt werden, aus der ihr Signal stammt.
        standing = order.order_type is OrderType.STOP
        if ts < order.signal_ts or (ts == order.signal_ts and not standing):
            raise LookaheadError(f"Ausfuehrung {ts} nicht nach Signal {order.signal_ts}")
        buy = order.side is Side.BUY
        if order.order_type is OrderType.MARKET:
            price, fee_rate = market_fill_price(bar.open, buy, costs), costs.taker_fee
        elif order.order_type is OrderType.LIMIT:
            limit = order.limit_price
            assert limit is not None
            if not limit_is_filled(limit, bar, buy, costs):
                return False
            price, fee_rate = limit, costs.maker_fee
        else:   # Stop an der Boerse, Preis steht schon fest
            price, fee_rate = order.limit_price, costs.taker_fee

        if buy and order.qty > 0:                       # Groesse nach Risiko: feste Stueckzahl wie im Order-Weg
            amount = order.qty
            if amount * price * (ONE + fee_rate) > cash:
                res.rejected += 1                       # Boerse lehnt ab: nicht genug Guthaben
                res.refusals.append((order.signal_ts, order.market, "nicht genug Guthaben"))
                return True
            fee = amount * price * fee_rate
            cash -= amount * price + fee
            qty[order.market] += amount
            lot = lots.setdefault(order.market, _Lot(ts, order.reason))
            lot.qty_bought += amount
            lot.cost += amount * price + fee
        elif buy:
            spend = min(order.notional, cash)
            amount = spend / (price * (ONE + fee_rate))
            if amount * price <= DUST:
                res.rejected += 1
                return True
            fee = amount * price * fee_rate
            cash -= amount * price + fee
            qty[order.market] += amount
            lot = lots.setdefault(order.market, _Lot(ts, order.reason))
            lot.qty_bought += amount
            lot.cost += amount * price + fee
        else:
            amount = min(order.qty, qty[order.market])
            if amount <= DUST:
                res.rejected += 1
                return True
            fee = amount * price * fee_rate
            cash += amount * price - fee
            qty[order.market] -= amount
            lot = lots[order.market]
            lot.qty_sold += amount
            lot.proceeds += amount * price - fee
            if qty[order.market] <= DUST * max(ONE, lot.qty_bought):
                qty[order.market] = ZERO
                pnl = lot.proceeds - lot.cost
                res.trades.append(RoundTrip(
                    market=order.market, entry_ts=lot.entry_ts, exit_ts=ts, qty=lot.qty_bought,
                    entry_price=lot.cost / lot.qty_bought, exit_price=lot.proceeds / lot.qty_sold,
                    pnl=pnl, pnl_pct=pnl / lot.cost, entry_reason=lot.reason, exit_reason=order.reason,
                ))
                del lots[order.market]
        res.fees += fee
        res.fills.append(Fill(ts, order.market, order.side, amount, price, order.expected_price, fee,
                              order.order_type, order.signal_ts, order.reason))
        return True

    for ts in timeline:
        bars = by_ts[ts]
        measuring = ts >= eval_start
        if measuring and cash is None:
            # Startkapital in Euro wird zum zuletzt bekannten Kurs in die Quote-Waehrung getauscht
            cash = initial_capital / fx.rate_at(ts) * keep
            res.initial_quote = cash

        # 1) Offene Orders aus frueheren Kerzen ausfuehren: Verkaeufe zuerst, dann Kaeufe
        if pending:
            still: list[_Order] = []
            for order in sorted(pending, key=lambda o: o.side is Side.BUY):
                bar = bars.get(order.market)
                if bar is None:
                    still.append(order)      # Markt ohne Kerze: Order wartet
                    continue
                if execute(order, bar, ts):
                    continue
                order.ttl -= 1
                if order.ttl > 0:
                    still.append(order)
                elif order.side is Side.SELL and limit_exit_fallback:
                    # Ausstieg darf nicht haengen bleiben: als Market-Order zur naechsten Kerze
                    res.limit_fallbacks += 1
                    still.append(_Order(order.market, Side.SELL, OrderType.MARKET, ts, bar.close,
                                        order.reason + " (Limit nicht gefuellt)", qty=order.qty))
                else:
                    res.missed_limits += 1
            pending = still

        # 1b) Stop-Loss an der Boerse: gilt fuer jede gehaltene Position, auch fuer eben gekaufte
        if protective_stop is not None and measuring:
            for market, lot in list(lots.items()):
                bar = bars.get(market)
                if bar is None or qty[market] <= 0:
                    continue
                stop = lot.cost / lot.qty_bought * (ONE - protective_stop)
                price = stop_fill_price(stop, bar, costs)
                if price is not None:
                    res.stops += 1
                    pending = [o for o in pending if o.market != market]
                    execute(_Order(market, Side.SELL, OrderType.STOP, lot.entry_ts, stop, "Stop-Loss an der Boerse",
                                   qty=qty[market], limit_price=price), bar, ts)

        for market, bar in bars.items():
            # Bewegung der Kerze gegenueber dem Schluss davor, wie im Order-Weg (engine._observe)
            last_return[market] = bar.close / last_close[market] - 1 if last_close.get(market) else ZERO
            last_close[market] = bar.close

        # 2) Bewertung zum Schlusskurs, in Euro
        close_time = ts + step
        if measuring:
            assert cash is not None
            position_value = sum((qty[m] * last_close[m] for m in qty if qty[m] > 0), ZERO)
            equity_quote = cash + position_value
            res.equity.append((close_time, equity_quote * fx.rate_at(close_time) * keep))
            res.equity_quote.append((close_time, equity_quote))
            res.invested.append(position_value > DUST)
            res.invested_share.append(position_value / equity_quote if equity_quote > 0 else ZERO)

        # 3) Strategie sieht die eben geschlossene Kerze und nichts sonst
        signals = strategy.handle_bar(ts, dict(bars))
        if not measuring or not signals:
            continue
        # Gehandelt wird nur, wenn sich das Ziel eines Marktes aendert
        for sig in tracker.changed(signals):
            if sig.market not in qty:
                raise ValueError(f"Signal fuer unbekannten Markt {sig.market!r}")
            res.signals.append((ts, sig))
            close = last_close.get(sig.market)
            use_limit = sig.order_type is OrderType.LIMIT and order_mode == "as_signaled"
            if sizing is not None and sig.target_weight != ZERO:
                # wie im Order-Weg: investiert oder Einstieg unterwegs -> kein neuer Trade, nichts storniert
                if qty[sig.market] > 0 or any(o.market == sig.market and o.side is Side.BUY for o in pending):
                    continue
            before = len(pending)
            pending = [o for o in pending if o.market != sig.market]
            res.cancelled += before - len(pending)
            if close is None:
                res.rejected += 1
                continue
            common = dict(
                market=sig.market, signal_ts=ts, expected_price=close, reason=sig.reason,
                order_type=OrderType.LIMIT if use_limit else OrderType.MARKET,
                limit_price=sig.limit_price if use_limit else None,
                ttl=limit_ttl_bars if use_limit else 1,
            )
            held = qty[sig.market]
            if sig.target_weight == ZERO:
                if held > 0:
                    pending.append(_Order(side=Side.SELL, qty=held, **common))
                continue
            if sizing is not None:
                assert protective_stop is not None
                jump = price_jump_refusal(last_return.get(sig.market), sizing.max_price_jump)
                if jump is not None:              # dieselbe Funktion wie im Order-Weg
                    res.rejected += 1
                    res.refusals.append((ts, sig.market, jump))
                    continue
                price = sig.limit_price if use_limit and sig.limit_price else close
                stop = price * (ONE - protective_stop)
                rate = fx.rate_at(close_time)
                base = capital_of(equity_quote * rate, sizing.risk) / rate
                info = sizing.market_info(sig.market)
                exposures = [Exposure(strategy.name, strategy.area, m, qty[m], last_close[m],
                                      min(lots[m].cost / lots[m].qty_bought * (ONE - protective_stop), last_close[m]),
                                      sell_rate) for m in qty if qty[m] > 0]
                exposures += [Exposure(strategy.name, strategy.area, o.market, o.qty, o.expected_price,
                                       min(o.stop, o.expected_price), sell_rate)
                              for o in pending if o.side is Side.BUY]
                size = size_entry(strategy=strategy.name, area=strategy.area, market=sig.market, price=price,
                                  stop=stop, cost_rate=entry_rate, capital=base, exposures=exposures,
                                  limits=size_limits(sizing.risk, strategy.area, base, sizing.caps),
                                  qty_decimals=info.qty_decimals, min_notional=info.min_notional)
                if not size.approved:
                    res.rejected += 1
                    res.refusals.append((ts, sig.market, size.reason))
                    continue
                pending.append(_Order(side=Side.BUY, qty=size.qty, stop=stop,
                                      **{**common, "expected_price": price}))
                continue
            delta = sig.target_weight * equity_quote - held * close
            if delta > min_rebalance * equity_quote:
                pending.append(_Order(side=Side.BUY, notional=delta, **common))
            elif delta < -min_rebalance * equity_quote:
                pending.append(_Order(side=Side.SELL, qty=min(held, -delta / close), **common))

    if not res.equity:
        raise ValueError("Kein Balken im Messzeitraum (eval_start liegt hinter den Daten)")
    if liquidate_at_end:
        assert cash is not None
        last_ts = timeline[-1]
        for market in strategy.markets:
            amount = qty[market]
            if amount <= 0:
                continue
            price = market_fill_price(last_close[market], False, costs)
            fee = amount * price * costs.taker_fee
            cash += amount * price - fee
            qty[market] = ZERO
            lot = lots.pop(market)
            lot.qty_sold += amount
            lot.proceeds += amount * price - fee
            pnl = lot.proceeds - lot.cost
            res.trades.append(RoundTrip(
                market=market, entry_ts=lot.entry_ts, exit_ts=res.end, qty=lot.qty_bought,
                entry_price=lot.cost / lot.qty_bought, exit_price=lot.proceeds / lot.qty_sold,
                pnl=pnl, pnl_pct=pnl / lot.cost, entry_reason=lot.reason, exit_reason="Abschnittsende",
            ))
            res.fees += fee
            res.fills.append(Fill(res.end, market, Side.SELL, amount, price, last_close[market], fee,
                                  OrderType.MARKET, last_ts, "Abschnittsende"))
        res.equity[-1] = (res.end, cash * fx.rate_at(res.end) * keep)
        res.equity_quote[-1] = (res.end, cash)
    res.open_positions = {m: q for m, q in qty.items() if q > 0}
    return res
