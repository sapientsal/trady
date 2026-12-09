import os
import uuid
from datetime import datetime, timezone

import psycopg
import pytest

from tests.pg import Cluster

from trady.core import db
from trady.intelligence.sources import SyntheticSource
from trady.intelligence.store import CandleStore
from trady.core.models import Candle, to_ms

T0 = to_ms(datetime(2022, 1, 1, tzinfo=timezone.utc))
T1 = to_ms(datetime(2024, 1, 1, tzinfo=timezone.utc))
HOUR = 3_600_000
DAY = 86_400_000


@pytest.fixture(scope="session")
def pg_admin_url():
    """Server fuer die Tests und eine fertig migrierte Vorlage, aus der jeder Test seine eigene Datenbank bekommt."""
    cluster = None
    url = os.environ.get("TRADY_TEST_ADMIN_URL")
    if not url:
        cluster = Cluster()
        url = cluster.start()
    template = url.rsplit("/", 1)[0] + "/trady_template"
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS trady_template WITH (FORCE)")
        admin.execute("CREATE DATABASE trady_template")
    db.upgrade(template, "dev")
    yield url
    if cluster:
        cluster.stop()


@pytest.fixture(autouse=True)
def database(pg_admin_url, monkeypatch):
    """Jeder Test laeuft in der Umgebung dev auf einer frischen, eigenen Datenbank."""
    name = f"t_{uuid.uuid4().hex}"
    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}" TEMPLATE trady_template')
    url = pg_admin_url.rsplit("/", 1)[0] + "/" + name
    monkeypatch.setenv("TRADY_ENV", "dev")
    monkeypatch.setenv("TRADY_DATABASE_URL", url)
    yield url
    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
def new_database(pg_admin_url, monkeypatch):
    """Liefert eine Funktion, die mitten im Test auf eine weitere frische Datenbank umschaltet."""
    made = []

    def switch() -> str:
        name = f"t_{uuid.uuid4().hex}"
        with psycopg.connect(pg_admin_url, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{name}" TEMPLATE trady_template')
        made.append(name)
        url = pg_admin_url.rsplit("/", 1)[0] + "/" + name
        monkeypatch.setenv("TRADY_DATABASE_URL", url)
        return url

    yield switch
    with psycopg.connect(pg_admin_url, autocommit=True) as admin:
        for name in made:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
def conn():
    connection = db.connect()
    yield connection
    connection.close()


@pytest.fixture
def store(conn):
    return CandleStore(conn, full_access="ingest")


@pytest.fixture
def synthetic():
    return SyntheticSource(start=T0, end=T1, seed=7, max_limit=500)


def make_candles(closes, *, start=T0, step=DAY, spread=0.01, opens=None):
    """Kerzen aus Schlusskursen. Eroeffnung = vorheriger Schluss (oder ``opens``)."""
    out = []
    prev = closes[0]
    for i, close in enumerate(closes):
        open_ = opens[i] if opens else prev
        hi = max(open_, close) * (1 + spread)
        lo = min(open_, close) * (1 - spread)
        out.append(Candle(start + i * step, open_, hi, lo, close, 100.0))
        prev = close
    return out
