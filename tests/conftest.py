from datetime import datetime, timezone

import pytest

from trady.core import db
from trady.intelligence.sources import SyntheticSource
from trady.intelligence.store import CandleStore
from trady.core.models import Candle, to_ms

T0 = to_ms(datetime(2022, 1, 1, tzinfo=timezone.utc))
T1 = to_ms(datetime(2024, 1, 1, tzinfo=timezone.utc))
HOUR = 3_600_000
DAY = 86_400_000


@pytest.fixture
def conn():
    connection = db.connect()
    yield connection
    connection.close()


@pytest.fixture
def store(conn):
    return CandleStore(conn)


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
