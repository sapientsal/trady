from decimal import Decimal

import pytest

from trady.apps import cli

from trady.core import db


@pytest.fixture
def env(tmp_path, monkeypatch):
    return tmp_path


def test_strategies_command_prints_profiles(capsys):
    assert cli.main(["strategies"]) == 0
    out = capsys.readouterr().out
    assert "sma_trend" in out and "breakout" in out and "Warum:" in out


def test_synthetic_download_and_backtest(env, capsys):
    assert cli.main(["--synthetic", "download", "--timeframes", "1d", "--quotes", "EUR", "USDC", "--years", "3"]) == 0
    assert "Alle Daten geladen und geprueft." in capsys.readouterr().out

    assert cli.main(["--synthetic", "backtest", "sma_trend", "-p", "fast=10", "-p", "slow=40"]) == 0
    out = capsys.readouterr().out
    assert "TESTDATEN" in out and "Kaufen+Halten Mischung" in out and "Gesamturteil" in out
    assert "Unberuehrter Datensatz" in out and "(nicht benutzt)" in out

    assert cli.main(["--synthetic", "backtest", "breakout", "--quote", "USDC"]) == 0
    assert "BTC/USDC" in capsys.readouterr().out

    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM holdout_usage").fetchone()[0] == 0


def test_parse_params():
    assert cli._parse_params(["fast=10", "x=0.5", "mode=limit"]) == {"fast": 10, "x": 0.5, "mode": "limit"}
    with pytest.raises(SystemExit):
        cli._parse_params(["kaputt"])


def test_spread_report_without_data(env, capsys):
    assert cli.main(["spread-report"]) == 0
    assert "Noch keine Empfehlung" in capsys.readouterr().out


def test_walkforward_and_final_exam_commands(env, capsys):
    assert cli.main(["--synthetic", "download", "--timeframes", "1d", "--quotes", "EUR", "--years", "4"]) == 0
    capsys.readouterr()
    args = ["--synthetic", "walkforward", "sma_trend", "-g", "fast=5,10", "-g", "slow=30,60",
            "--train-days", "300", "--test-days", "90"]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "NUR UNGESEHENE DATEN" in out and "4 Parametersaetze" in out and "(nicht benutzt)" in out

    # Register: Version aus dem Walk-Forward-Lauf anmelden, Pruefprogramm, Abschlusspruefung nur ueber die Version
    conn = db.connect()
    run_id = conn.execute("SELECT id FROM backtest_runs WHERE kind = 'walkforward' ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert cli.main(["register", str(run_id)]) == 0
    assert "Version 1: sma_trend v1" in capsys.readouterr().out
    assert cli.main(["versions"]) == 0
    assert "research" in capsys.readouterr().out

    exam = ["--synthetic", "final-exam", "1"]
    assert cli.main(exam) == 2                                  # ohne Bestaetigung passiert nichts
    assert "genau einmal" in capsys.readouterr().out
    assert cli.main(exam + ["--confirm-once"]) == 4             # ohne erfuelltes Pruefprogramm: abgelehnt, kein Absturz
    assert "Punkte 1 bis 8" in capsys.readouterr().err
    assert conn.execute("SELECT COUNT(*) FROM holdout_usage").fetchone()[0] == 0

    assert cli.main(["--synthetic", "validate", "1", "--train-days", "300", "--test-days", "90"]) == 1
    out = capsys.readouterr().out
    assert "FREIGABE-PRUEFPROGRAMM" in out and "bleibt in Validation" in out
    assert " 8. Validierung auf dem Handelsmarkt: NICHT ERFUELLT" in out         # Testdaten sind kein Handelsmarkt
    assert "10. Critic ohne offenen Einwand: NICHT ERFUELLT" in out               # kein Schluessel: Critic laeuft nicht
    assert cli.main(["versions"]) == 0
    assert "validation" in capsys.readouterr().out
    assert cli.main(exam + ["--confirm-once"]) == 4
    assert conn.execute("SELECT COUNT(*) FROM holdout_usage").fetchone()[0] == 0
    assert cli.main(["--synthetic", "validate", "1", "--refresh"]) == 1
    capsys.readouterr()

    # Status: Challenger nicht ohne bestandenes Pruefprogramm, approved nie ohne dich
    assert cli.main(["status-set", "1", "challenger", "--reason", "bitte"]) == 4
    assert "ALLE zehn" in capsys.readouterr().err
    assert cli.main(["status-set", "1", "retired", "--reason", "Test beendet", "--actor", "admin"]) == 0
    assert "retired" in capsys.readouterr().out
    assert cli.main(["--synthetic", "validate", "1", "--train-days", "300", "--test-days", "90"]) == 4

    # Critic: Bericht ansehen, schliessen nur als admin mit Grund
    assert cli.main(["critic", "1"]) == 0
    out = capsys.readouterr().out
    assert "NICHT GELAUFEN" in out and "(rules)" in out


def test_cost_check_command(env, capsys):
    assert cli.main(["cost-check", "--area", "daytrading"]) == 0
    out = capsys.readouterr().out
    assert "EUR, angenommener Spread" in out and "USDC, doppelter Spread" in out and "sma_trend" not in out
    assert "Kleinster Stop-Abstand, mit dem die Regel erfuellt ist: 3.74%  2.72%  1.70%" in out


def test_paper_loop_status_kill_and_resume(env, capsys):
    assert cli.main(["--synthetic", "paper", "--ticks", "2"]) == 0
    out = capsys.readouterr().out
    assert "TESTDATEN" in out and "Modus paper, Kapital 1000.00" in out and "vor 0 s" in out
    conn = db.connect()
    sleeves = {r["strategy"]: r["cash"] for r in conn.execute("SELECT strategy, cash FROM sleeves")}
    # Day Trading pausiert (09.12.2026): drei Swing-Strategien teilen 70 %, die 30 % des Day-Trading-Topfs bleiben Reserve
    assert len(sleeves) == 3 and abs(sum(sleeves.values()) - 700) < Decimal("0.000001")
    assert abs(sleeves["sma_trend"] - Decimal(700) / 3) < Decimal("0.000001")
    # zweiter Start bucht das virtuelle Startkapital nicht noch einmal ein
    assert cli.main(["--synthetic", "status"]) == 0
    assert "Kapital 1000.00" in capsys.readouterr().out
    from trady.core.config import load_config
    from trady.trading.setup import build_paper
    engine, _ = build_paper(conn, load_config(), agents=False, read_only=True)
    assert engine.reconcile() == []                                    # Paper-Boerse und Buch stimmen: nichts doppelt

    assert cli.main(["--synthetic", "kill", "--reason", "Test"]) == 0
    assert cli.main(["--synthetic", "status"]) == 0
    assert "ANGEHALTEN: flatten: Test" in capsys.readouterr().out
    assert cli.main(["--synthetic", "resume", "--actor", "bot"]) == 2       # nur Menschen duerfen freigeben
    assert cli.main(["--synthetic", "resume", "--actor", "admin"]) == 0
    assert cli.main(["--synthetic", "status"]) == 0
    assert "ANGEHALTEN" not in capsys.readouterr().out


def test_risk_limits_only_change_with_a_human_actor(env, capsys):
    assert cli.main(["--synthetic", "risk", "show"]) == 0
    out = capsys.readouterr().out
    assert "swing: Kapitalanteil 70%" in out and "trady risk-config" in out and "Gesamtverlust" not in out
    assert cli.main(["--synthetic", "risk", "set", "swing", "capital_share", "0.6", "--actor", "bot"]) == 2
    assert "Abgelehnt" in capsys.readouterr().out
    assert cli.main(["--synthetic", "risk", "set", "swing", "capital_share", "0.6", "--actor", "admin"]) == 0
    assert "swing: Kapitalanteil 60%" in capsys.readouterr().out
    conn = db.connect()
    assert conn.execute("SELECT actor FROM audit_log WHERE event = 'risk_limit_changed'").fetchone()[0] == "admin"


def test_watchdog_and_journal_commands(env, capsys):
    assert cli.main(["--synthetic", "watchdog", "--once", "--service", "bot"]) == 1   # noch nie ein Lebenszeichen
    assert "KEIN LEBENSZEICHEN" in capsys.readouterr().out
    assert cli.main(["--synthetic", "paper", "--ticks", "1"]) == 0
    assert cli.main(["--synthetic", "watchdog", "--once", "--service", "bot"]) == 0
    assert cli.main(["--synthetic", "journal"]) == 0


def test_paper_does_not_start_outside_dev_without_a_human_release(env, monkeypatch, capsys):
    """Vorgabe vom 10.12.2026: kein Paper-Betrieb vor bestandener Vollpruefung von Phase 3."""
    import json
    from types import SimpleNamespace

    from trady.core.config import Config, load_config

    raw = json.loads(json.dumps(load_config().raw))
    raw["general"]["environment"] = "paper"
    cfg = Config(raw)
    monkeypatch.setattr(cli, "_conn", lambda args, cfg: db.connect())
    args = SimpleNamespace(synthetic=False, ticks=1)
    assert cli.cmd_paper(args, cfg) == 3
    assert "noch nicht freigegeben" in capsys.readouterr().out
    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM sleeves").fetchone()[0] == 0           # nichts angelegt, keine Frist
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'orderpath_v11_start'").fetchone()[0] == 0
    assert cli.main(["paper-release", "--actor", "bot", "--reason", "x"]) == 2         # nur Menschen
    assert cli.main(["paper-release", "--actor", "admin", "--reason", " "]) == 2       # nur mit Grund
    assert cli.paper_released(conn) is None
    assert cli.main(["paper-release", "--actor", "admin", "--reason", "Vollpruefung Phase 3 bestanden"]) == 0
    assert "Vollpruefung" in cli.paper_released(conn)
    assert conn.execute("SELECT actor FROM audit_log WHERE event = 'paper_start_released'").fetchone()[0] == "admin"


def test_image_never_starts_paper_trading_by_itself():
    from pathlib import Path

    docker = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    cmd = [line for line in docker.splitlines() if line.startswith("CMD")]
    assert cmd == ['CMD ["trady", "db", "upgrade"]']


# Erlaubter Stand der geschuetzten Module bis zur bestandenen Vollpruefung von Phase 3 (docs/PRUEFUNG-NACH-PHASE3.md).
# Jede Aenderung hier braucht einen erlaubten Punkt und einen Eintrag in dieser Liste und dort. Erlaubt sind:
# 1, 3, a, b (Vorgabe vom 10.12.2026) und, seit der Freigabe vom 17.12.2026, die Korrekturen der Funde aus
# REVIEW-PHASE3.md (P3-F..) sowie die Entscheidungen zu P3-F13 (Kurssprung-Schutz) und zu Befund 3 und 4 der Generalprobe;
# seit der Freigabe vom 18.12.2026 dazu P3-N01, P3-N02 und die Sperre fuer Limit-Strategien (REVIEW-PHASE3-NACHPRUEFUNG.md).
# Der Kommentar je Zeile nennt, welche Punkte im Stand der Datei stecken.
PROTECTED = {
    "src/trady/trading/risk/rules.py": "7356ca790a2e9a1e12d7353e4f77692ca68272b4c9077b3cd75cd9e090860353",     # mit a); Befund 3: Drawdown-Pause haelt bis zur Freigabe
    "src/trady/trading/risk/config.py": "f7812f69106ae10a0e5e735cdd41d17ad2a8307effdf986f1d902aae2ba3b1a3",    # Stand 8ccb307
    "src/trady/trading/portfolio.py": "377bbdb2c58165b07070fef1c0528cea872037f20826bfb939def192d851293e",      # mit a)
    "src/trady/trading/osm.py": "dc8d18adbad184b6487de127cf02f044661343fc5944671a160198c5b22b49ff",            # mit b), P3-F03, P3-F05, P3-F06, P3-F07, P3-F08, P3-F10; Befund 3: Ausstiege in der Pause; P3-N02; P3-N01 (Vermerk NEVER_ARRIVED)
    "src/trady/trading/killswitch.py": "04f9eff30325ad94823fc8cb209b0629fcf1414e09bdc3e80baa5b8e8797fb48",     # P3-F09, P3-N02
    "src/trady/core/sizing.py": "339cedd1758bbc98d90179df72745faae18666a875472cae31ca710c3f4926eb",            # neu mit a): die gemeinsame Groessenfunktion; P3-F13: Kurssprung-Schutz
}

UNCHANGED_SINCE_8CCB307 = ("src/trady/trading/risk/config.py",)


def test_protected_modules_are_unchanged_since_phase3_build():
    """Bis zur bestandenen Vollpruefung von Phase 3 aendern sich Risk Manager, Portfolio Manager, Order State Manager
    und Notabschaltung nur durch die erlaubten Punkte 1, 3, a) und b) (Vorgabe vom 10.12.2026). Die gemeinsame
    Groessenfunktion aus a) (core/sizing.py) ist ebenso geschuetzt."""
    import hashlib
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    got = {f: hashlib.sha256((root / f).read_bytes()).hexdigest() for f in PROTECTED}
    assert got == PROTECTED
    # Dateien ohne erlaubte Aenderung sind byte-genau die aus 8ccb307
    known = subprocess.run(["git", "cat-file", "-e", "8ccb307^{commit}"], cwd=root, capture_output=True)
    if known.returncode != 0:
        pytest.skip("Commit 8ccb307 nicht im Klon (flacher Klon)")
    for f in UNCHANGED_SINCE_8CCB307:
        old = subprocess.run(["git", "show", f"8ccb307:{f}"], cwd=root, capture_output=True, check=True).stdout
        assert hashlib.sha256(old).hexdigest() == PROTECTED[f], f
