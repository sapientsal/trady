import pytest

from trady import cli, db


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADY_DB_PATH", str(tmp_path / "trady.sqlite"))
    return tmp_path


def test_strategies_command_prints_profiles(capsys):
    assert cli.main(["strategies"]) == 0
    out = capsys.readouterr().out
    assert "sma_trend" in out and "breakout" in out and "Warum:" in out


def test_synthetic_download_and_backtest(env, capsys):
    assert cli.main(["--synthetic", "download", "--timeframes", "1d", "--quotes", "EUR", "USDC", "--years", "3"]) == 0
    assert "Alle Daten geladen und geprueft." in capsys.readouterr().out
    # Testdaten landen in einer eigenen Datenbank, nie in der echten
    assert (env / "synthetic.sqlite").exists() and not (env / "trady.sqlite").exists()

    assert cli.main(["--synthetic", "backtest", "sma_trend", "-p", "fast=10", "-p", "slow=40"]) == 0
    out = capsys.readouterr().out
    assert "TESTDATEN" in out and "Kaufen+Halten Mischung" in out and "Gesamturteil" in out
    assert "Unberuehrter Datensatz" in out and "(nicht benutzt)" in out

    assert cli.main(["--synthetic", "backtest", "breakout", "--quote", "USDC"]) == 0
    assert "BTC/USDC" in capsys.readouterr().out

    conn = db.connect(env / "synthetic.sqlite")
    assert conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM holdout_usage").fetchone()[0] == 0


def test_parse_params():
    assert cli._parse_params(["fast=10", "x=0.5", "mode=limit"]) == {"fast": 10, "x": 0.5, "mode": "limit"}
    with pytest.raises(SystemExit):
        cli._parse_params(["kaputt"])


def test_spread_report_without_data(env, capsys):
    assert cli.main(["spread-report"]) == 0
    assert "Noch keine Empfehlung" in capsys.readouterr().out
