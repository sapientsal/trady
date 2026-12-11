"""P4-2: Lebenszeichen je Dienst und ein Waechter, der meldet, wenn ein Dienst stehen bleibt."""
import json
from types import SimpleNamespace

import pytest

from trady.apps import cli
from trady.apps.dashboard.app import Dashboard
from trady.core import db, heartbeat
from trady.core.config import Config, ConfigError, load_config


class Clock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


# --- Lebenszeichen je Dienst --------------------------------------------------

def test_service_heartbeat_is_separate_from_the_bot(conn):
    clock = Clock()
    heartbeat.beat_service(conn, "record-spread", clock=clock)
    assert heartbeat.age_seconds(conn, clock=clock) is None          # der Bot hat sich nicht gemeldet
    assert heartbeat.service_age(conn, "record-spread", clock=clock) == 0
    assert heartbeat.service_age(conn, "download", clock=clock) is None
    clock.t += 120
    assert heartbeat.service_age(conn, "record-spread", clock=clock) == 120
    assert heartbeat.service_key("bot") == heartbeat.KEY            # alter Schluessel des Bots bleibt


@pytest.mark.parametrize("name", ["", "a:b"])
def test_invalid_service_names_are_refused(conn, name):
    with pytest.raises(ValueError):
        heartbeat.beat_service(conn, name)


def test_only_the_trading_loop_writes_the_bot_heartbeat(conn):
    with pytest.raises(ValueError):
        heartbeat.beat_service(conn, "bot")


def test_service_report(conn):
    clock = Clock()
    heartbeat.beat_service(conn, "record-spread", clock=clock)
    heartbeat.beat_service(conn, "download", clock=Clock(clock.t - 100_000))
    report = heartbeat.service_report(conn, {"record-spread": 900, "download": 93_600, "backup": 93_600}, clock=clock)
    assert report["record-spread"] == {"age_seconds": 0.0, "max_age_seconds": 900.0, "alive": True}
    assert report["download"]["alive"] is False and report["download"]["age_seconds"] == 100_000
    assert report["backup"] == {"age_seconds": None, "max_age_seconds": 93_600.0, "alive": False}


def test_watchdog_names_the_service_and_alarms_once(conn):
    clock = Clock()
    alerts = []
    dog = heartbeat.Watchdog(lambda: heartbeat.service_age(conn, "record-spread", clock=clock),
                             lambda kind, text: alerts.append(text), max_age=900, name="Dienst record-spread")
    assert not dog.check() and not dog.check()
    assert alerts == ["Dienst record-spread meldet sich nicht (kein Lebenszeichen). Bitte pruefen."]
    heartbeat.beat_service(conn, "record-spread", clock=clock)
    assert dog.check() and alerts[-1] == "Dienst record-spread meldet sich wieder."
    clock.t += 901
    assert not dog.check() and "vor 15 Minuten" in alerts[-1]


def test_http_reader_reads_one_service_and_refuses_unknown(monkeypatch):
    body = {"alive": True, "heartbeat_age_seconds": 12.0,
            "services": {"record-spread": {"age_seconds": 40.0, "max_age_seconds": 900.0, "alive": True}}}
    seen = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(body).encode()

    def urlopen(req, timeout):
        seen.append(req.get_header("Authorization"))
        return Resp()

    monkeypatch.setattr(heartbeat.urllib.request, "urlopen", urlopen)
    assert heartbeat.http_age_reader("https://x/health", "t" * 40)() == 12.0
    assert heartbeat.http_age_reader("https://x/health", "t" * 40, "record-spread")() == 40.0
    with pytest.raises(ValueError, match="kennt den Dienst"):
        heartbeat.http_age_reader("https://x/health", "t" * 40, "download")()
    assert seen[0] == "Bearer " + "t" * 40
    # Der Waechter macht aus dem Fehler einen Alarm, nicht eine stille Annahme
    alerts = []
    dog = heartbeat.Watchdog(heartbeat.http_age_reader("https://x/health", "t" * 40, "download"),
                             lambda k, t: alerts.append(t), name="Dienst download")
    assert not dog.check() and "Dienst download meldet sich nicht" in alerts[0]


# --- Welche Dienste der Waechter prueft ---------------------------------------

def _cfg(environment: str) -> Config:
    raw = json.loads(json.dumps(load_config().raw))
    raw["general"]["environment"] = environment
    return Config(raw)


def test_bot_is_watched_only_after_the_paper_release_outside_dev(conn):
    paper = _cfg("paper")
    services = cli.watched_services(conn, paper)
    assert "bot" not in services and {"record-spread", "download", "research-jobs", "backup"} <= services.keys()
    db.kv_set(conn, cli.PAPER_RELEASE_KEY, "admin 2026-12-20", account_id=db.DEFAULT_ACCOUNT_ID)
    assert cli.watched_services(conn, paper)["bot"] == 300
    assert "bot" in cli.watched_services(conn, _cfg("dev"))


def test_watched_services_filter_and_config_errors(conn):
    dev = _cfg("dev")
    assert cli.watched_services(conn, dev, ["record-spread"]) == {"record-spread": 900.0}
    with pytest.raises(ConfigError, match="Unbekannte Dienste"):
        cli.watched_services(conn, dev, ["gibtsnicht"])
    raw = json.loads(json.dumps(dev.raw))
    raw["monitoring"]["services"]["download"] = 0
    with pytest.raises(ConfigError, match="positiv"):
        cli.watched_services(conn, Config(raw))
    del raw["monitoring"]["services"]["bot"]
    with pytest.raises(ConfigError, match="bot fehlt"):
        cli.watched_services(conn, Config(raw))


def test_watchdog_command_reports_each_service(capsys):
    assert cli.main(["--synthetic", "watchdog", "--once"]) == 1
    out = capsys.readouterr().out
    for name in ("bot", "record-spread", "download", "research-jobs", "backup"):
        assert f"{name}: KEIN LEBENSZEICHEN" in out
    conn = db.connect()
    for name in ("record-spread", "download", "research-jobs", "backup"):
        heartbeat.beat_service(conn, name)
    assert cli.main(["--synthetic", "watchdog", "--once", "--service", "record-spread", "--service", "download"]) == 0
    assert capsys.readouterr().out.splitlines() == ["record-spread: lebt", "download: lebt"]
    assert cli.main(["--synthetic", "watchdog", "--once"]) == 1          # der Bot fehlt noch
    assert cli.main(["--synthetic", "paper", "--ticks", "1"]) == 0
    capsys.readouterr()
    assert cli.main(["--synthetic", "watchdog", "--once"]) == 0
    assert "KEIN" not in capsys.readouterr().out


# --- Dienste schreiben ihr Lebenszeichen ---------------------------------------

class Book:
    name = "bitvavo"

    def __init__(self, books):
        self.books = books

    def fetch_order_book(self, market, depth=25):
        book = self.books.get(market)
        if isinstance(book, Exception):
            raise book
        return book


GOOD = {"bids": [["100", "1"], ["99", "2"]], "asks": [["101", "1"], ["102", "3"]]}
EMPTY = {"bids": [], "asks": []}


def _record(monkeypatch, books) -> None:
    monkeypatch.setattr(cli, "_market_data", lambda exchange, conn=None: Book(books))
    monkeypatch.setattr(cli, "cmd_spread_report", lambda args, cfg: 0)
    cfg = load_config()
    args = SimpleNamespace(synthetic=False, minutes=0, interval=0, forever=False, depth=2)
    assert cli.cmd_record_spread(args, cfg) == 0


def test_record_spread_beats_only_with_a_stored_sample(monkeypatch):
    conn = db.connect()
    cfg = load_config()
    markets = [m for q in cfg.require("general.quote_candidates") for m in cli._markets(cfg, q)]
    _record(monkeypatch, {m: EMPTY for m in markets})
    assert heartbeat.service_age(conn, "record-spread") is None        # nur leere Buecher: kein Lebenszeichen
    _record(monkeypatch, {m: RuntimeError("weg") for m in markets})
    assert heartbeat.service_age(conn, "record-spread") is None        # nur Fehler: kein Lebenszeichen
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'spread_recording_failed'").fetchone()[0] == len(markets)
    _record(monkeypatch, {markets[0]: GOOD, **{m: RuntimeError("weg") for m in markets[1:]}})
    assert heartbeat.service_age(conn, "record-spread") is not None
    row = conn.execute("SELECT market, bid, ask, depth_json FROM spread_samples").fetchone()
    assert row["market"] == markets[0] and len(json.loads(row["depth_json"])["asks"]) == 2   # Tiefe wird gespeichert


def test_download_beats_only_when_every_series_loaded(monkeypatch, capsys):
    conn = db.connect()
    assert cli.main(["--synthetic", "download", "--timeframes", "1d", "--quotes", "EUR", "--years", "1"]) == 0
    assert heartbeat.service_age(conn, "download") is not None
    conn.execute("DELETE FROM kv")
    conn.commit()

    def broken(*a, **k):
        raise RuntimeError("Boerse weg")

    monkeypatch.setattr(cli, "download_history", broken)
    assert cli.main(["--synthetic", "download", "--timeframes", "1d", "--quotes", "EUR", "--years", "1"]) == 1
    assert heartbeat.service_age(conn, "download") is None


def test_research_jobs_beat_each_round(conn):
    from trady.research.jobs import ResearchJobs

    rounds = []
    jobs = ResearchJobs.__new__(ResearchJobs)
    jobs.conn = conn
    jobs.tick = lambda: rounds.append(1)

    def sleep(seconds):
        assert heartbeat.service_age(conn, "research-jobs") is not None
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        jobs.run_forever(interval=1, sleep=sleep)
    assert rounds == [1]


def test_health_lists_the_services():
    clock = Clock()
    token = "h" * 40
    app = Dashboard(db.connect, load_config(), clock=clock, health_token=token)
    heartbeat.beat_service(db.connect(), "record-spread", clock=Clock(clock.t - 60))
    status, _, body = app.handle("GET", "/health", {"Authorization": f"Bearer {token}"})
    data = json.loads(body)
    assert status == 200 and data["alive"] is False and "bot" not in data["services"]
    assert data["services"]["record-spread"] == {"age_seconds": 60.0, "max_age_seconds": 900.0, "alive": True}
    assert data["services"]["backup"]["alive"] is False


def test_watchdog_pings_its_own_external_check(monkeypatch, capsys):
    pinged = []
    monkeypatch.setenv("WATCHDOG_HEALTHCHECK_URL", "https://hc.example/abc")
    monkeypatch.setattr(heartbeat, "url_ping", lambda url: lambda: pinged.append(url))
    cli.main(["--synthetic", "watchdog", "--once", "--service", "record-spread"])
    assert pinged == ["https://hc.example/abc"]          # auch wenn ein Dienst fehlt: der Waechter selbst lebt

    def down():
        raise ConnectionError("weg")

    monkeypatch.setattr(heartbeat, "url_ping", lambda url: down)
    cli.main(["--synthetic", "watchdog", "--once", "--service", "record-spread"])
    cli.main(["--synthetic", "watchdog", "--once", "--service", "record-spread"])
    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'watchdog_ping_failed'").fetchone()[0] == 1
    monkeypatch.setattr(heartbeat, "url_ping", lambda url: lambda: None)
    cli.main(["--synthetic", "watchdog", "--once", "--service", "record-spread"])
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE event = 'watchdog_ping_recovered'").fetchone()[0] == 1
