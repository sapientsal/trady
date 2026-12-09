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


# --- Unberuehrter Datensatz: technische Sperre (Bauplan V1.1 final, F) -------

def _sources(package: str):
    return [(f, f.read_text()) for f in sorted((SRC / package).rglob("*.py"))]


def test_research_reads_candles_only_through_the_locked_store():
    """Research fragt die Kerzentabelle und die abgelegten Datensaetze nie direkt ab."""
    import re
    bad = [str(f.relative_to(SRC)) for f, text in _sources("research")
           if re.search(r"\b(FROM|JOIN|INTO|UPDATE)\s+(candles|datasets|holdout_usage|holdout_sets)\b", text, re.I)]
    assert bad == []


def test_only_two_documented_places_in_research_get_recent_candles():
    """Vollen Zugriff (wie der Handelsprozess) gibt es in Research nur fuer den Abgleich Paper gegen Backtest und
    den Vorwaertstest. Beide rechnen Kerzen nach, auf denen (Schatten-)Paper schon gelaufen ist."""
    hits = sorted((str(f.relative_to(SRC)), text.count("full_access=")) for f, text in _sources("research")
                  if "full_access=" in text)
    assert hits == [("research/jobs.py", 1), ("research/proposals.py", 1)]


def test_grants_are_issued_only_by_the_guard():
    bad = []
    for package in ("core", "trading", "intelligence", "research", "apps"):
        for f, text in _sources(package):
            if "HoldoutGrant(" in text and f.name != "holdout.py":
                bad.append(str(f.relative_to(SRC)))
    assert bad == []
    # und der Guard stellt sie nur an einer Stelle aus
    assert (SRC / "intelligence" / "holdout.py").read_text().count("HoldoutGrant(") == 1


def test_strategy_code_has_no_database_or_store_access():
    bad = [str(f.relative_to(SRC)) for f in sorted((SRC / "core" / "strategies").rglob("*.py"))
           if imports(f) & {"intelligence", "trading", "research", "apps"} or "trady.core.db" in f.read_text()]
    assert bad == []
