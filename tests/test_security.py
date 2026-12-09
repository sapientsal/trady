"""Sicherheitsregeln, die fuer jeden Commit gelten (Bauplan V1.1, Arbeitsregeln)."""

import ast
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def _need(tool: str) -> str:
    path = shutil.which(tool) or shutil.which(tool, path=str(Path(sys.executable).parent))
    assert path, f"{tool} ist nicht installiert. Ohne {tool} gilt der Test als nicht bestanden."
    return path


def test_no_secrets_in_the_repository():
    result = subprocess.run([_need("gitleaks"), "detect", "--no-git", "--source", str(ROOT), "--redact", "--no-banner"],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_secret_scanner_actually_finds_secrets(tmp_path):
    key = "AKIA" + "Z7QH2LMN4PRS6TUV"          # zusammengesetzt, damit die Zeile selbst nicht als Fund zaehlt
    (tmp_path / "config.py").write_text(f'aws_access_key_id = "{key}"\n')
    result = subprocess.run([_need("gitleaks"), "detect", "--no-git", "--source", str(tmp_path), "--redact", "--no-banner"],
                            capture_output=True, text=True)
    assert result.returncode != 0


def test_pre_commit_hook_runs_the_scanner():
    hook = ROOT / ".githooks" / "pre-commit"
    assert os.access(hook, os.X_OK) and "gitleaks protect --staged" in hook.read_text()


def test_env_files_are_ignored_by_git():
    ignore = (ROOT / ".gitignore").read_text().splitlines()
    assert ".env" in ignore and "config/local.toml" in ignore
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert not [f for f in tracked if Path(f).name == ".env" or f.endswith((".sqlite", ".pem", ".key"))]


def test_dependencies_are_pinned_and_locked():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    deps = project["dependencies"] + [d for group in project["optional-dependencies"].values() for d in group]
    assert deps and all(re.fullmatch(r"[A-Za-z0-9_.\-\[\]]+==[0-9][0-9A-Za-z.]*", d) for d in deps), deps
    check = subprocess.run([_need("uv"), "lock", "--check"], cwd=ROOT, capture_output=True, text=True)
    assert check.returncode == 0, "uv.lock passt nicht zu pyproject.toml: " + check.stderr
    export = subprocess.run([_need("uv"), "export", "--frozen", "--all-extras", "--no-emit-project", "--no-hashes"],
                            cwd=ROOT, capture_output=True, text=True).stdout
    strip = lambda text: [line for line in text.splitlines() if line and not line.lstrip().startswith("#")]
    assert strip(export) == strip((ROOT / "requirements.lock").read_text()), "requirements.lock ist veraltet"
    # Das Image installiert nur Laufzeit-Abhaengigkeiten, jede mit Pruefsumme
    runtime = subprocess.run([_need("uv"), "export", "--frozen", "--no-emit-project", "--extra", "agents"],
                             cwd=ROOT, capture_output=True, text=True).stdout
    locked = (ROOT / "requirements-runtime.lock").read_text()
    assert strip(runtime) == strip(locked), "requirements-runtime.lock ist veraltet"
    assert "--hash=sha256:" in locked and "pytest" not in locked and "pip-audit" not in locked
    docker = (ROOT / "Dockerfile").read_text()
    assert "--require-hashes -r requirements-runtime.lock" in docker and "requirements.lock" not in docker


def test_dependency_audit_finds_no_known_vulnerabilities():
    if os.environ.get("TRADY_OFFLINE") == "1":
        pytest.skip("TRADY_OFFLINE=1: Audit braucht Netz und wurde bewusst ausgelassen")
    result = subprocess.run([_need("pip-audit"), "-r", str(ROOT / "requirements.lock"), "--no-deps", "--disable-pip", "--progress-spinner", "off"],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def _handlers():
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                yield path.relative_to(ROOT), node


def test_no_silently_swallowed_errors():
    """Kein ``except: pass``, kein nacktes ``except``: jeder Fehler wird behandelt, gemeldet oder weitergereicht."""
    bad = []
    for path, node in _handlers():
        only_pass = all(isinstance(stmt, (ast.Pass, ast.Continue)) or
                        (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant)) for stmt in node.body)
        if node.type is None or only_pass:
            bad.append(f"{path}:{node.lineno}")
    assert not bad, "Stille Fehlerbehandlung: " + ", ".join(bad)


def test_no_placeholders_in_the_code():
    hits = []
    for path in SRC.rglob("*.py"):
        for i, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"\b(TODO|FIXME|XXX|Platzhalter)\b|NotImplementedError", line):
                hits.append(f"{path.relative_to(ROOT)}:{i}")
    assert not hits, "Platzhalter im Code: " + ", ".join(hits)
