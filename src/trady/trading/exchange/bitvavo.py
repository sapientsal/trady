"""Bitvavo-Anbindung fuer echtes Geld. VORBEREITET, NICHT AKTIV.

Diese Klasse laesst sich nur erzeugen, wenn in der Konfiguration ausdruecklich
``[live] enabled = true`` steht UND die Umgebungsvariable ``TRADY_LIVE`` auf
``ICH_WILL_ECHTES_GELD`` gesetzt ist. Beides zu setzen ist eine Entscheidung
ueber echtes Geld und damit immer Sache des Menschen (Bauplan 8b, Stufe 3).

Sicherheitsregeln:

* Es gibt in dieser Klasse keine Funktion fuer Auszahlungen. Der API-Schluessel
  soll nur Handelsrecht haben, niemals Auszahlungsrecht (im Bitvavo-Konto so
  anlegen, dazu 2FA und IP-Sperre auf die Server-IP).
* Jede Anfrage laeuft ueber den zentralen Begrenzer.
* Vor dem Start wird die Uhr mit der Boerse verglichen.
* Gebuehren und Marktregeln werden live abgefragt, nicht fest hinterlegt.

Stand: gegen einen nachgebauten ccxt-Client getestet. Vor der Mikro-Live-Phase
muss sie mit dem echten Konto und Kleinstbetraegen geprueft werden (siehe
docs/DEPLOY.md), insbesondere die Felder clientOrderId und operatorId.
"""

from __future__ import annotations

from decimal import Decimal

from trady.core.money import dec

import os
import time
import uuid
from typing import Any, Callable

from trady.core.config import Config
from trady.trading.exchange.base import ExecFill, ExecOrder, ExecutionError, MarketInfo
from trady.core.limiter import RateLimiter
from trady.core.models import Candle, Side

LIVE_ENV = "TRADY_LIVE"
LIVE_PHRASE = "ICH_WILL_ECHTES_GELD"
_NAMESPACE = uuid.UUID("6f1c2a54-0a44-4f0e-9d0f-7c1d2b3a4e5f")


class LiveTradingDisabled(RuntimeError):
    """Echtes Geld ist nicht freigegeben."""


def live_allowed(cfg: Config, env: dict[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return (cfg.get("general.environment") == "live" and env.get("TRADY_ENV") == "live"
            and cfg.get("live.enabled") is True and env.get(LIVE_ENV) == LIVE_PHRASE)


def exchange_uuid(client_order_id: str) -> str:
    """Bitvavo erwartet eine UUID. Sie wird fest aus unserer Order-ID abgeleitet (gleiche Order, gleiche UUID)."""
    return str(uuid.uuid5(_NAMESPACE, client_order_id))


class BitvavoExecutor:
    mode = "live"

    def __init__(self, client: Any, *, cfg: Config, env: dict[str, str] | None = None,
                 limiter: RateLimiter | None = None, operator_id: int = 1, max_clock_drift_ms: int = 1000,
                 poll_attempts: int = 5, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time) -> None:
        if not live_allowed(cfg, env):
            raise LiveTradingDisabled(
                "Echtes Geld ist nicht freigegeben. Noetig sind die Umgebung live, [live] enabled = true in config/live.toml "
                f"und die Umgebungsvariable {LIVE_ENV}={LIVE_PHRASE}. Das entscheidet nur ein Mensch.")
        self._client = client
        self._limiter = limiter or RateLimiter(rate=5, burst=10)
        self._operator_id = operator_id
        self._poll_attempts = poll_attempts
        self._sleep = sleep
        self._clock = clock
        self._exchange_ids: dict[str, str] = {}
        self._stops: dict[str, str] = {}
        self._fees: dict[str, tuple[Decimal, Decimal]] = {}
        self._markets: dict[str, Any] | None = None
        drift = abs(self._call("fetch_time") - clock() * 1000)
        if drift > max_clock_drift_ms:
            raise ExecutionError(f"Serveruhr weicht {drift:.0f} ms von der Boerse ab. Bitte NTP pruefen.")

    def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Jede Anfrage: erst Begrenzer, dann Boerse. Fehler werden als ExecutionError weitergereicht."""
        self._limiter.acquire()
        try:
            return getattr(self._client, method)(*args, **kwargs)
        except Exception as exc:
            raise ExecutionError(f"Bitvavo {method}: {exc}") from exc

    # -- Marktregeln und Gebuehren -----------------------------------------

    def market_info(self, market: str) -> MarketInfo:
        if self._markets is None:
            self._markets = self._call("load_markets")
        m = self._markets[market]
        limits, precision = m.get("limits", {}), m.get("precision", {})
        amount = precision.get("amount", 8)
        amount = dec(amount)
        decimals = int(amount) if amount == amount.to_integral_value() and amount >= 1 else max(0, -amount.adjusted())
        return MarketInfo(market, min_qty=dec((limits.get("amount") or {}).get("min") or 0),
                          min_notional=dec((limits.get("cost") or {}).get("min") or 0),
                          qty_decimals=decimals, price_decimals=8, quote_decimals=2)

    def fees(self, market: str) -> tuple[Decimal, Decimal]:
        if market not in self._fees:
            fee = self._call("fetch_trading_fee", market)
            self._fees[market] = (dec(fee["maker"]), dec(fee["taker"]))
        return self._fees[market]

    # -- Orders -------------------------------------------------------------

    def _params(self, order: ExecOrder) -> dict[str, Any]:
        return {"clientOrderId": exchange_uuid(order.client_order_id), "operatorId": self._operator_id}

    def _wait_filled(self, market: str, raw: dict[str, Any]) -> dict[str, Any]:
        for _ in range(self._poll_attempts):
            if raw.get("status") in ("closed", "canceled", "rejected", "expired"):
                break
            self._sleep(0.5)
            raw = self._call("fetch_order", raw["id"], market)
        return raw

    def _fill(self, order: ExecOrder, raw: dict[str, Any], ts: int) -> ExecFill | None:
        filled = dec(raw.get("filled") or 0)
        if filled <= 0:
            return None
        price = dec(raw.get("average") or raw.get("price"))
        fee = dec((raw.get("fee") or {}).get("cost") or 0)
        return ExecFill(order.client_order_id, filled, price, fee, ts, str(raw.get("id")))

    def fill_market(self, order: ExecOrder, ref_price: Decimal, ts: int) -> ExecFill | None:
        params = self._params(order)
        if order.side is Side.BUY:
            params["amountQuote"] = str(order.notional)
            raw = self._call("create_order", order.market, "market", "buy", None, None, params)
        else:
            raw = self._call("create_order", order.market, "market", "sell", str(order.qty), None, params)
        raw = self._wait_filled(order.market, raw)
        if raw.get("status") != "closed":
            fill = self._fill(order, raw, ts)
            detail = f"nur {fill.qty} gefuellt" if fill else "nicht gefuellt"
            # Teilausfuehrung: der Abgleich mit dem Konto haelt den Bot danach an
            raise ExecutionError(f"Market-Order {order.market} {raw.get('status')}: {detail}")
        return self._fill(order, raw, ts)

    def place_limit(self, order: ExecOrder, ts: int) -> None:
        params = {**self._params(order), "postOnly": True}      # Maker: nie als Taker ausfuehren
        raw = self._call("create_order", order.market, "limit", order.side.value, str(order.qty), str(order.limit_price), params)
        self._exchange_ids[order.client_order_id] = str(raw["id"])

    def check_limit(self, order: ExecOrder, bar: Candle, ts: int) -> ExecFill | None:
        exchange_id = self._exchange_ids.get(order.client_order_id)
        if exchange_id is None:
            return None
        raw = self._call("fetch_order", exchange_id, order.market)
        if raw.get("status") != "closed":
            return None
        self._exchange_ids.pop(order.client_order_id, None)
        return self._fill(order, raw, ts)

    def limit_reached(self, order: ExecOrder, bar: Candle) -> bool:
        """An der echten Boerse entscheidet die Boerse: eine Order ohne Deckung nimmt sie gar nicht erst an."""
        return False

    def cancel(self, order: ExecOrder) -> None:
        exchange_id = self._exchange_ids.pop(order.client_order_id, None)
        if exchange_id is not None:
            self._call("cancel_order", exchange_id, order.market)

    # -- Stop-Loss an der Boerse -------------------------------------------

    def set_stop(self, key: str, market: str, qty: Decimal, stop_price: Decimal | None) -> None:
        old = self._stops.pop(key, None)
        if old is not None:
            self._call("cancel_order", old, market)
        if stop_price is None or qty <= 0:
            return
        params = {"stopLossPrice": str(stop_price), "operatorId": self._operator_id,
                  "clientOrderId": exchange_uuid(f"stop|{key}|{stop_price}|{qty}")}
        raw = self._call("create_order", market, "market", "sell", str(qty), None, params)
        self._stops[key] = str(raw["id"])

    def check_stop(self, key: str, market: str, bar: Candle, ts: int) -> tuple[Decimal, Decimal] | None:
        exchange_id = self._stops.get(key)
        if exchange_id is None:
            return None
        raw = self._call("fetch_order", exchange_id, market)
        if raw.get("status") != "closed":
            return None
        self._stops.pop(key, None)
        price = dec(raw.get("average") or raw.get("price"))
        cost = dec(raw.get("filled") or 0) * price
        fee = dec((raw.get("fee") or {}).get("cost") or 0)
        return price, (fee / cost if cost else self.fees(market)[1])

    def settle_stop(self, order: ExecOrder, price: Decimal, fee_rate: Decimal, ts: int) -> ExecFill:
        return ExecFill(order.client_order_id, order.qty, price, order.qty * price * fee_rate, ts)

    # -- Abgleich -----------------------------------------------------------

    def balances(self) -> dict[str, Decimal]:
        raw = self._call("fetch_balance")
        return {asset: dec(amount) for asset, amount in (raw.get("total") or {}).items() if amount}

    def open_orders(self) -> list[dict[str, Any]]:
        return self._call("fetch_open_orders")

