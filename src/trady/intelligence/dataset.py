"""Datensaetze fuer Backtests, mit Schutz des unberuehrten Datensatzes.

Die letzten Monate der Historie (Standard: 6) werden weggelegt. Die Grenze wird
einmal festgeschrieben und wandert nicht mit, wenn neue Kerzen dazukommen.
Entwicklung und Walk-Forward sehen nur Daten vor der Grenze. Der Abschnitt
dahinter laesst sich je Strategie genau einmal laden (Abschlusspruefung).
"""

from __future__ import annotations

from trady.core.db import Connection
from dataclasses import dataclass, field
from datetime import datetime, timezone

from trady.intelligence.quality import QualityReport, check_candles, fill_small_gaps
from trady.intelligence.store import CandleStore
from trady.core.db import audit, now_ms
from trady.core.models import Candle, from_ms, iso, timeframe_ms, to_ms


class DataQualityError(RuntimeError):
    """Die Daten haben die Pruefung nicht bestanden. Kein Backtest."""


class HoldoutError(RuntimeError):
    """Unerlaubter Zugriff auf den unberuehrten Datensatz."""


def months_before(ts: int, months: int) -> int:
    dt = from_ms(ts)
    total = dt.year * 12 + (dt.month - 1) - months
    year, month = divmod(total, 12)
    day = min(dt.day, 28)  # vermeidet ungueltige Tage wie 31. Februar
    return to_ms(datetime(year, month + 1, day, tzinfo=timezone.utc))


class HoldoutGuard:
    def __init__(self, conn: Connection, months: int = 6) -> None:
        self.conn = conn
        self.months = months

    def boundary(self) -> tuple[int, int] | None:
        rows = dict(self.conn.execute("SELECT key, value FROM meta WHERE key IN ('holdout_start', 'holdout_end')").fetchall())
        if "holdout_start" not in rows:
            return None
        return int(rows["holdout_start"]), int(rows["holdout_end"])

    def pin(self, data_end: int) -> tuple[int, int]:
        """Schreibt die Grenze fest. ``data_end`` ist das (exklusive) Ende der Historie.

        Ein zweiter Aufruf aendert nichts mehr.
        """
        existing = self.boundary()
        if existing:
            return existing
        start = months_before(data_end, self.months)
        self.conn.execute("INSERT INTO meta (key, value) VALUES ('holdout_start', ?)", (str(start),))
        self.conn.execute("INSERT INTO meta (key, value) VALUES ('holdout_end', ?)", (str(data_end),))
        self.conn.commit()
        audit(self.conn, "holdout_pinned", {"from": iso(start), "to": iso(data_end), "months": self.months})
        return start, data_end

    @staticmethod
    def base_name(strategy: str) -> str:
        """Eine Strategie mit Filter (``name+filter``) ist dieselbe Strategie: sie bekommt keinen zweiten Versuch."""
        return strategy.split("+")[0]

    def used_by(self, strategy: str) -> bool:
        return self.conn.execute("SELECT 1 FROM holdout_usage WHERE strategy = ?",
                                 (self.base_name(strategy),)).fetchone() is not None

    def check_unused(self, strategy: str) -> None:
        if self.used_by(strategy):
            raise HoldoutError(
                f"Strategie {self.base_name(strategy)!r} hat den unberuehrten Datensatz bereits verbraucht. "
                "Wer danach die Strategie aendert, hat keinen ungesehenen Datensatz mehr."
            )

    def claim(self, strategy: str, variant_key: str, note: str = "") -> tuple[int, int]:
        """Verbraucht den unberuehrten Datensatz fuer diese Strategie. Geht nur einmal."""
        bounds = self.boundary()
        if bounds is None:
            raise HoldoutError("Grenze des unberuehrten Datensatzes ist noch nicht festgeschrieben")
        self.check_unused(strategy)
        note = note or (f"Variante {strategy}" if strategy != self.base_name(strategy) else "")
        strategy = self.base_name(strategy)
        self.conn.execute(
            "INSERT INTO holdout_usage (ts, strategy, variant_key, holdout_from, holdout_to, note) VALUES (?, ?, ?, ?, ?, ?)",
            (now_ms(), strategy, variant_key, bounds[0], bounds[1], note),
        )
        self.conn.commit()
        audit(self.conn, "holdout_used", {"strategy": strategy, "variant_key": variant_key})
        return bounds


@dataclass
class Dataset:
    exchange: str
    timeframe: str
    candles: dict[str, list[Candle]]
    segment: str                       # dev | holdout
    reports: dict[str, QualityReport] = field(default_factory=dict)
    filled: dict[str, int] = field(default_factory=dict)

    @property
    def markets(self) -> list[str]:
        return list(self.candles)

    @property
    def start(self) -> int:
        return min(c[0].ts for c in self.candles.values() if c)

    @property
    def end(self) -> int:
        """Exklusives Ende: Schlusszeit der letzten Kerze."""
        return max(c[-1].ts for c in self.candles.values() if c) + timeframe_ms(self.timeframe)

    def slice(self, start: int | None = None, end: int | None = None) -> "Dataset":
        cut = {
            m: [c for c in cs if (start is None or c.ts >= start) and (end is None or c.ts < end)]
            for m, cs in self.candles.items()
        }
        return Dataset(self.exchange, self.timeframe, cut, self.segment, self.reports, self.filled)


def load_dataset(
    store: CandleStore,
    exchange: str,
    markets: list[str],
    timeframe: str,
    guard: HoldoutGuard,
    *,
    segment: str = "dev",
    strategy: str | None = None,
    variant_key: str | None = None,
    start: int | None = None,
    warmup_bars: int = 0,
    max_gap_bars: int = 3,
    quality_kwargs: dict | None = None,
) -> Dataset:
    """Laedt geprueften Datensatz. ``segment='holdout'`` verbraucht den unberuehrten Datensatz.

    ``warmup_bars``: so viele Kerzen VOR dem unberuehrten Abschnitt werden mitgeladen,
    damit Indikatoren Vorlauf haben. Gemessen wird erst ab der Grenze.
    """
    if segment not in ("dev", "holdout"):
        raise ValueError("segment muss 'dev' oder 'holdout' sein")
    step = timeframe_ms(timeframe)
    bounds = guard.boundary()
    if bounds is None:
        ends = [s[1] + step for m in markets if (s := store.span(exchange, m, timeframe))]
        if not ends:
            raise DataQualityError(f"Keine Kerzen fuer {markets} {timeframe} auf {exchange} gespeichert")
        bounds = guard.pin(min(ends))
    h_start, h_end = bounds

    if segment == "holdout":
        if not strategy or not variant_key:
            raise HoldoutError("Der unberuehrte Datensatz braucht Strategie und Variante (wird protokolliert)")
        guard.check_unused(strategy)        # schon verbraucht: gar nicht erst laden
        lo, hi = h_start - warmup_bars * step, h_end
    else:
        lo, hi = start, h_start

    data: dict[str, list[Candle]] = {}
    reports: dict[str, QualityReport] = {}
    filled: dict[str, int] = {}
    for market in markets:
        raw = store.load(exchange, market, timeframe, lo, hi)
        candles, n_filled = fill_small_gaps(raw, timeframe, max_gap_bars)
        kwargs = dict(quality_kwargs or {})
        kwargs.setdefault("max_gap_bars", 0)  # nach dem Fuellen darf keine Luecke mehr offen sein
        rep = check_candles(candles, market, timeframe, **kwargs)
        if n_filled:
            rep.warnings.append(f"{n_filled} fehlende Kerzen ohne Handel flach aufgefuellt")
        if not rep.ok:
            raise DataQualityError(f"Datenpruefung fehlgeschlagen, kein Backtest:\n{rep.summary()}")
        data[market], reports[market], filled[market] = candles, rep, n_filled
    if segment == "holdout":
        # Verbraucht wird erst jetzt: die Daten sind geladen und geprueft, die Auswertung findet wirklich statt.
        # Scheitert vorher die Datenpruefung, bleibt der einmalige Versuch erhalten.
        guard.claim(strategy, variant_key)
    return Dataset(exchange, timeframe, data, segment, reports, filled)
