"""Risikogrenzen in der Datenbank, je Konto und Kapitaltopf.

Das sind die Grenzen des bisherigen Risk Managers (V1). Sie gelten im Paper-Betrieb, bis der
neue Order-Weg (Phase 3) die Risikokonfiguration nach V1.1 final B durchsetzt (``risk/config.py``).

Aendern darf sie nur ein Mensch (Rolle admin). Jede Aenderung wird unveraenderbar protokolliert.
``set_limit`` nimmt nur diese Rolle an; alle anderen Namen werden abgelehnt.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal

from trady.core.money import DUST, ONE, ZERO, dec

from trady.core.db import Connection
from dataclasses import dataclass

from trady.core.config import Config
from trady.core.db import DEFAULT_ACCOUNT_ID, audit, now_ms

GLOBAL = "global"
POTS = ("swing", "daytrading")
#: Nur diese Rollen duerfen Grenzen aendern, Stopps aufheben und Vorschlaege freigeben.
#: Eine Positivliste: jeder andere Name (Bot, Agent, Research, Tippfehler) wird abgelehnt.
HUMAN_ACTORS = frozenset({"admin"})

GLOBAL_KEYS = ("total_loss_pct", "max_orders_per_minute", "max_price_jump", "max_data_age_candles", "vol_target_atr")
POT_KEYS = ("capital_share", "max_position_pct", "daily_loss_pct", "max_trades_per_day", "exchange_stop_pct")


class RiskLimitError(PermissionError):
    pass


def require_human(actor: str, what: str) -> None:
    """Wirft ``RiskLimitError``, wenn ``actor`` kein Mensch mit Rolle admin ist."""
    if actor not in HUMAN_ACTORS:
        raise RiskLimitError(f"{actor!r} darf {what} nicht. Das entscheidet nur ein Mensch (Rolle admin).")


@dataclass(frozen=True)
class PotLimits:
    capital_share: Decimal
    max_position_pct: Decimal
    daily_loss_pct: Decimal
    max_trades_per_day: int | None = None
    exchange_stop_pct: Decimal | None = None      # Stop-Loss an der Boerse, Anteil unter dem Einstand


@dataclass(frozen=True)
class RiskLimits:
    total_loss_pct: Decimal
    max_orders_per_minute: int
    max_price_jump: Decimal
    max_data_age_candles: Decimal
    vol_target_atr: Decimal
    pots: dict[str, PotLimits]


def _validate(pot: str, name: str, value: Decimal) -> None:
    if pot == GLOBAL:
        if name not in GLOBAL_KEYS:
            raise ValueError(f"Unbekannte Grenze {name!r}")
    elif pot in POTS:
        if name not in POT_KEYS:
            raise ValueError(f"Unbekannte Grenze {name!r} fuer Topf {pot!r}")
    else:
        raise ValueError(f"Unbekannter Topf {pot!r}")
    if value < 0:
        raise ValueError("Grenzen duerfen nicht negativ sein")
    if name.endswith("_pct") or name == "capital_share":
        if value > 1:
            raise ValueError(f"{name} ist ein Anteil und muss zwischen 0 und 1 liegen")


def seed_limits(conn: Connection, cfg: Config, account_id: int = DEFAULT_ACCOUNT_ID) -> bool:
    """Legt die Startwerte aus der Konfiguration an, falls fuer das Konto noch keine Grenzen existieren."""
    if conn.execute("SELECT 1 FROM risk_limits WHERE account_id = ?", (account_id,)).fetchone():
        return False
    risk = cfg.get("risk") or {}
    rows = [(GLOBAL, k, dec(risk[k])) for k in GLOBAL_KEYS if k in risk]
    for pot in POTS:
        rows += [(pot, k, dec(v)) for k, v in (risk.get(pot) or {}).items() if k in POT_KEYS]
    for pot, name, value in rows:
        _validate(pot, name, value)
    conn.executemany(
        "INSERT INTO risk_limits (account_id, pot, name, value, updated_ts) VALUES (?, ?, ?, ?, ?)",
        [(account_id, pot, name, value, now_ms()) for pot, name, value in rows],
    )
    conn.commit()
    audit(conn, "risk_limits_seeded", {f"{p}.{n}": v for p, n, v in rows}, actor="setup", account_id=account_id)
    return True


def load_limits(conn: Connection, account_id: int = DEFAULT_ACCOUNT_ID) -> RiskLimits:
    rows = conn.execute("SELECT pot, name, value FROM risk_limits WHERE account_id = ?", (account_id,)).fetchall()
    if not rows:
        raise RiskLimitError("Keine Risikogrenzen gesetzt. Ohne Grenzen wird nicht gehandelt.")
    data: dict[str, dict[str, Decimal]] = {}
    for pot, name, value in rows:
        data.setdefault(pot, {})[name] = value
    g = data.get(GLOBAL, {})
    missing = [k for k in GLOBAL_KEYS if k not in g]
    if missing:
        raise RiskLimitError(f"Risikogrenzen unvollstaendig: {missing}")
    pots = {}
    for pot in POTS:
        p = data.get(pot)
        if not p or any(k not in p for k in ("capital_share", "max_position_pct", "daily_loss_pct")):
            raise RiskLimitError(f"Risikogrenzen fuer Topf {pot!r} unvollstaendig")
        trades = p.get("max_trades_per_day")
        pots[pot] = PotLimits(p["capital_share"], p["max_position_pct"], p["daily_loss_pct"],
                              int(trades) if trades is not None else None, p.get("exchange_stop_pct"))
    return RiskLimits(g["total_loss_pct"], int(g["max_orders_per_minute"]), g["max_price_jump"],
                      g["max_data_age_candles"], g["vol_target_atr"], pots)


def set_limit(conn: Connection, pot: str, name: str, value: Decimal, *, actor: str,
              account_id: int = DEFAULT_ACCOUNT_ID) -> None:
    """Aendert eine Grenze. Nur fuer Menschen (z. B. actor='admin')."""
    require_human(actor, "Risikogrenzen aendern")
    value = dec(value)
    _validate(pot, name, value)
    row = conn.execute("SELECT value FROM risk_limits WHERE account_id = ? AND pot = ? AND name = ?",
                       (account_id, pot, name)).fetchone()
    old = row[0] if row else None
    conn.execute(
        "INSERT INTO risk_limits (account_id, pot, name, value, updated_ts) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT (account_id, pot, name) DO UPDATE SET value = excluded.value, updated_ts = excluded.updated_ts",
        (account_id, pot, name, value, now_ms()),
    )
    conn.commit()
    audit(conn, "risk_limit_changed", {"pot": pot, "name": name, "old": old, "new": value},
          actor=actor, account_id=account_id)
