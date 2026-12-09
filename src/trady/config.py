"""Konfiguration: config/default.toml, optional ueberlagert von config/local.toml.

Geheimnisse (API-Schluessel) kommen ausschliesslich aus Umgebungsvariablen und
werden hier bewusst nicht geladen oder gespeichert.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = REPO_ROOT / "config" / "default.toml"
LOCAL_CONFIG = REPO_ROOT / "config" / "local.toml"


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

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    @property
    def db_path(self) -> Path:
        path = Path(os.environ.get("TRADY_DB_PATH") or self.get("general.db_path", "data/trady.sqlite"))
        return path if path.is_absolute() else REPO_ROOT / path

    def market(self, coin: str, quote: str) -> str:
        return f"{coin}/{quote}"


def load_config(*paths: Path) -> Config:
    """Laedt die Konfiguration. Ohne Argumente: default.toml + local.toml."""
    files = list(paths) if paths else [DEFAULT_CONFIG, LOCAL_CONFIG]
    raw: dict[str, Any] = {}
    for path in files:
        if path.exists():
            with path.open("rb") as fh:
                raw = _merge(raw, tomllib.load(fh))
    return Config(raw)
