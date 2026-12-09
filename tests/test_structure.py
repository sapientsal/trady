"""Abhaengigkeitsregel der vier Pakete (Bauplan V1.1, A).

core kennt keines der anderen Pakete. intelligence kennt weder trading noch research.
trading kennt research nicht: Research laeuft nie im Handelsprozess.
"""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "trady"
FORBIDDEN = {
    "core": {"trading", "intelligence", "research", "apps"},
    "intelligence": {"trading", "research", "apps"},
    "trading": {"research", "apps"},
    "research": {"apps"},
}


def imports(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path}: relative Importe sind nicht erlaubt"
            names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
        for name in names:
            parts = name.split(".")
            if parts[0] == "trady" and len(parts) > 1:
                found.add(parts[1])
    return found


def test_only_the_four_packages_and_apps_exist():
    assert {p.name for p in SRC.iterdir() if p.is_dir() and p.name != "__pycache__"} == {"core", "trading", "intelligence", "research", "apps"}
    assert {p.name for p in SRC.glob("*.py")} == {"__init__.py"}


@pytest.mark.parametrize("package", sorted(FORBIDDEN))
def test_dependency_rule(package):
    bad = [(str(f.relative_to(SRC)), sorted(imports(f) & FORBIDDEN[package]))
           for f in sorted((SRC / package).rglob("*.py")) if imports(f) & FORBIDDEN[package]]
    assert bad == []


def test_trading_process_never_loads_research():
    """Gegenprobe zur Laufzeit: der Handelsprozess laedt kein Research-Modul, auch nicht ueber Umwege."""
    code = ("import sys, trady.trading.setup, trady.trading.runner, trady.trading.engine;"
            "print([m for m in sys.modules if m.startswith('trady.research')])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip()
    assert out == "[]"
