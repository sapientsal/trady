"""Konfiguration: config/default.toml, ueberlagert von config/<umgebung>.toml (dev, paper, live).

Die Umgebung kommt aus ``TRADY_ENV``, das Verzeichnis aus ``TRADY_CONFIG_DIR`` (sonst ``config/`` im Repo).

Geheimnisse (API-Schluessel) kommen ausschliesslich aus Umgebungsvariablen und
werden hier bewusst nicht geladen oder gespeichert.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
ENVIRONMENTS = ("dev", "paper", "live")


class ConfigError(RuntimeError):
    """Die Konfiguration fehlt oder passt nicht. Der Bot startet dann nicht."""


def config_dir() -> Path:
    return Path(os.environ.get("TRADY_CONFIG_DIR") or REPO_ROOT / "config")


def environment() -> str:
    """Umgebung aus ``TRADY_ENV``. Es gibt bewusst keinen Standardwert."""
    env = os.environ.get("TRADY_ENV")
    if env not in ENVIRONMENTS:
        raise ConfigError(f"TRADY_ENV muss eine von {ENVIRONMENTS} sein, ist aber {env!r}.")
    return env


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


@dataclass(frozen=True)
class Config:
    raw: dict[str, Any] = field(default_factory=dict)

    def get(self, dotted: str) -> Any:
        """Wert oder ``None``, wenn er fehlt. Nur fuer Stellen, die das Fehlen selbst behandeln.

        Einen Ersatzwert gibt es bewusst nicht: was der Bot braucht, holt er mit ``require``.
        """
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node

    def require(self, dotted: str) -> Any:
        """Pflichtwert. Fehlt er, startet der Bot nicht: keine stillen Standardwerte."""
        value = self.get(dotted)
        if value is None:
            raise ConfigError(f"Konfiguration unvollstaendig: '{dotted}' fehlt.")
        return value

    def market(self, coin: str, quote: str) -> str:
        return f"{coin}/{quote}"


def load_config(*paths: Path) -> Config:
    """Laedt die Konfiguration. Ohne Argumente: default.toml + <umgebung>.toml. Eine fehlende Datei ist ein Fehler."""
    if paths:
        files = list(paths)
    else:
        env = environment()
        files = [config_dir() / "default.toml", config_dir() / f"{env}.toml"]
    raw: dict[str, Any] = {}
    for path in files:
        if not path.is_file():
            raise ConfigError(f"Konfigurationsdatei fehlt: {path}")
        with path.open("rb") as fh:
            raw = _merge(raw, tomllib.load(fh))
    if not paths:
        declared = raw.get("general", {}).get("environment")
        if declared != env:
            raise ConfigError(f"{files[1]} nennt die Umgebung {declared!r}, erwartet {env!r}.")
    return Config(raw)
