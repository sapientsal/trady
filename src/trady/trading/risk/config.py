"""Risikokonfiguration nach Bauplan V1.1 final, Abschnitt B.

Eine zentrale Konfiguration. Jede Aenderung wird als neue, unveraenderliche Zeile
gespeichert und protokolliert. Aendern darf nur ein Mensch (Rolle admin).

Was dieses Modul leistet und was nicht:

* ``change`` nimmt nur die Rolle admin an und verlangt einen Grund. ``current`` verwirft jede Zeile,
  deren Pruefsumme nicht stimmt oder die nicht von ``setup`` oder einem Menschen stammt.
* Das schuetzt vor Fehlern und vor Code, der ueber dieses Modul geht. Wer direkt in die Datenbank
  schreiben kann, kann auch eine gueltige Zeile faelschen. Dagegen hilft nur eine eigene
  Datenbank-Rolle ohne Schreibrecht fuer Agenten und Research; die kommt mit dem Deployment (Phase 4).
* STAND: Die Werte werden beim Start angelegt und geprueft, aber noch NICHT im Order-Weg
  durchgesetzt. Das tun Portfolio Manager und Risk Manager, die in Phase 3 entstehen. Bis dahin
  gelten im Paper-Betrieb die alten Grenzen aus ``risk/limits.py``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields, replace
from decimal import Decimal
from typing import Any

from trady.core.config import Config
from trady.core.db import DEFAULT_ACCOUNT_ID, Connection, audit, now_ms
from trady.core.money import ONE, ZERO, dec

#: Nur diese Rollen duerfen die Risikokonfiguration aendern. Alles andere wird abgelehnt.
HUMAN_ACTORS = frozenset({"admin"})
SETUP_ACTOR = "setup"       # legt genau einmal die Startwerte aus der Konfigurationsdatei an


class RiskConfigError(RuntimeError):
    """Die Risikokonfiguration fehlt, ist unvollstaendig, beschaedigt oder darf so nicht geaendert werden."""


@dataclass(frozen=True)
class RiskConfig:
    risk_per_trade_swing: Decimal       # Anteil des Gesamtkapitals, der je Swing-Trade am Stop verloren gehen darf
    risk_per_trade_day: Decimal         # dasselbe fuer Day Trading
    max_open_risk: Decimal              # offenes Gesamtrisiko; BTC, ETH, XRP zaehlen als ein Block
    max_committed: Decimal              # gebundenes Kapital insgesamt
    max_committed_swing: Decimal
    max_committed_day: Decimal
    daily_loss: Decimal                 # keine neuen Einstiege bis zum naechsten UTC-Tag, Day-Positionen schliessen
    weekly_loss: Decimal                # keine neuen Einstiege bis zur naechsten Woche
    drawdown_pause: Decimal             # vom Hoechststand: Pause, nur Stops aktiv
    drawdown_flatten: Decimal           # glattstellen, Stopp, Neustart nur durch den Nutzer
    max_cost_share_of_risk: Decimal     # Trade nur, wenn erwartete Kosten <= dieser Anteil des Trade-Risikos
    usdc_peg_tolerance: Decimal         # Stablecoin-Waechter: Abweichung vom Sollwert 1
    trading_capital_eur: Decimal        # Boersenlimit: hoechstens dieser Betrag liegt auf der Boerse
    risk_block: tuple[str, ...]         # Coins, die als ein Risikoblock zaehlen

    def __post_init__(self) -> None:
        for f in fields(self):
            if f.name == "risk_block":
                block = tuple(str(c) for c in self.risk_block)
                if not block or len(set(block)) != len(block):
                    raise RiskConfigError("risk_block braucht mindestens einen Coin, ohne Wiederholung")
                object.__setattr__(self, "risk_block", block)
                continue
            try:
                value = dec(getattr(self, f.name))
            except (TypeError, ValueError, ArithmeticError) as exc:
                raise RiskConfigError(f"{f.name}: kein gueltiger Wert ({exc})") from None
            object.__setattr__(self, f.name, value)
            if f.name == "trading_capital_eur":
                if value <= ZERO:
                    raise RiskConfigError("trading_capital_eur muss positiv sein")
            elif not ZERO < value <= ONE:
                raise RiskConfigError(f"{f.name} ist ein Anteil und muss groesser 0 und hoechstens 1 sein")
        if self.risk_per_trade_swing > self.max_open_risk or self.risk_per_trade_day > self.max_open_risk:
            raise RiskConfigError("Risiko je Trade darf das offene Gesamtrisiko nicht uebersteigen")
        if self.max_committed_swing > self.max_committed or self.max_committed_day > self.max_committed:
            raise RiskConfigError("Ein Topf darf nicht mehr Kapital binden als insgesamt erlaubt")
        if self.daily_loss >= self.weekly_loss:
            raise RiskConfigError("Tagesverlust muss kleiner sein als Wochenverlust")
        if self.drawdown_pause >= self.drawdown_flatten:
            raise RiskConfigError("Drawdown fuer Pause muss kleiner sein als Drawdown fuer Glattstellen")

    def to_dict(self) -> dict[str, Any]:
        return {f.name: list(self.risk_block) if f.name == "risk_block" else str(getattr(self, f.name)) for f in fields(self)}

    @property
    def checksum(self) -> str:
        return checksum(self.to_dict())

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RiskConfig":
        names = {f.name for f in fields(cls)}
        missing, unknown = sorted(names - set(data)), sorted(set(data) - names)
        if missing or unknown:
            raise RiskConfigError(f"Risikokonfiguration passt nicht: fehlend {missing}, unbekannt {unknown}")
        return cls(**data)

    @classmethod
    def from_config(cls, cfg: Config) -> "RiskConfig":
        section = cfg.get("risk_limits")
        if not isinstance(section, dict):
            raise RiskConfigError("Abschnitt [risk_limits] fehlt in der Konfiguration")
        return cls.from_dict(section)


def checksum(data: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _store(conn: Connection, config: RiskConfig, *, actor: str, reason: str, account_id: int) -> None:
    data = config.to_dict()
    conn.execute("INSERT INTO risk_config_versions (account_id, ts, actor, reason, config_json, checksum) VALUES (?, ?, ?, ?, ?, ?)",
                 (account_id, now_ms(), actor, reason, json.dumps(data, sort_keys=True), checksum(data)))
    conn.commit()


def seed(conn: Connection, cfg: Config, account_id: int = DEFAULT_ACCOUNT_ID) -> bool:
    """Legt die Startwerte aus der Konfigurationsdatei an, wenn das Konto noch keine Risikokonfiguration hat."""
    if conn.execute("SELECT 1 FROM risk_config_versions WHERE account_id = ?", (account_id,)).fetchone():
        return False
    config = RiskConfig.from_config(cfg)
    _store(conn, config, actor=SETUP_ACTOR, reason="Startwerte aus der Konfigurationsdatei", account_id=account_id)
    audit(conn, "risk_config_seeded", config.to_dict(), actor=SETUP_ACTOR, account_id=account_id)
    return True


def current(conn: Connection, account_id: int = DEFAULT_ACCOUNT_ID) -> RiskConfig:
    """Die gueltige Risikokonfiguration. Fehlt sie oder stimmt die Pruefsumme nicht, wird nicht gehandelt."""
    row = conn.execute("SELECT config_json, checksum, actor FROM risk_config_versions WHERE account_id = ? ORDER BY id DESC LIMIT 1",
                       (account_id,)).fetchone()
    if row is None:
        raise RiskConfigError("Keine Risikokonfiguration gesetzt. Ohne Grenzen wird nicht gehandelt.")
    data = json.loads(row["config_json"])
    if checksum(data) != row["checksum"]:
        raise RiskConfigError("Risikokonfiguration beschaedigt: Pruefsumme stimmt nicht. Es wird nicht gehandelt.")
    if row["actor"] not in HUMAN_ACTORS | {SETUP_ACTOR}:
        raise RiskConfigError(f"Risikokonfiguration stammt von {row['actor']!r}, nicht von einem Menschen. Es wird nicht gehandelt.")
    return RiskConfig.from_dict(data)


def change(conn: Connection, name: str, value: Any, *, actor: str, reason: str,
           account_id: int = DEFAULT_ACCOUNT_ID) -> RiskConfig:
    """Aendert einen Wert. Nur ein Mensch, immer mit Grund, immer protokolliert."""
    if actor not in HUMAN_ACTORS:
        audit(conn, "risk_config_change_refused", {"name": name, "actor": actor}, actor="risk_config", account_id=account_id)
        raise RiskConfigError(f"{actor!r} darf die Risikokonfiguration nicht aendern. Das entscheidet nur ein Mensch.")
    if not reason.strip():
        raise RiskConfigError("Eine Aenderung der Risikokonfiguration braucht einen Grund")
    old = current(conn, account_id)
    if name not in {f.name for f in fields(RiskConfig)}:
        raise RiskConfigError(f"Unbekannte Grenze {name!r}")
    new = replace(old, **{name: value})         # prueft Wert und Zusammenhaenge
    _store(conn, new, actor=actor, reason=reason, account_id=account_id)
    audit(conn, "risk_config_changed", {"name": name, "old": old.to_dict()[name], "new": new.to_dict()[name], "reason": reason},
          actor=actor, account_id=account_id)
    return new
