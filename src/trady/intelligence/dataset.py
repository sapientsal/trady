"""Datensaetze fuer Backtests, mit Schutz des unberuehrten Datensatzes.

Die letzten Monate der Historie (Standard: 6) werden weggelegt. Die Grenze wird
einmal festgeschrieben und wandert nicht mit, wenn neue Kerzen dazukommen.
Entwicklung und Walk-Forward sehen nur Daten vor der Grenze. Der Abschnitt
dahinter laesst sich je Strategie genau einmal laden (Abschlusspruefung).
"""

from __future__ import annotations

from trady.core.db import Connection
from dataclasses import dataclass, field

from trady.intelligence.quality import QualityReport, check_candles, fill_small_gaps
from trady.intelligence.store import CandleStore
from trady.intelligence.holdout import HoldoutError, HoldoutGrant, HoldoutGuard, locked_from, months_before  # noqa: F401  (hier weiter importierbar)
from trady.core.costs import FxSeries
from trady.core.models import Candle, iso, timeframe_ms


class DataQualityError(RuntimeError):
    """Die Daten haben die Pruefung nicht bestanden. Kein Backtest."""


# Standard fuer Aufrufe ohne Konfiguration; derselbe Wert wie ``data.max_no_trade_hours`` (ein Test haelt beide gleich)
DEFAULT_NO_TRADE_HOURS = 8


def allowed_gap_bars(timeframe: str, max_no_trade_hours: float, min_bars: int = 0) -> int:
    """So viele aufeinanderfolgende Kerzen duerfen fehlen und gelten als "kein Handel".

    Die Grenze ist eine Zeitspanne (Stunden), damit sie fuer Minuten- und Stundenkerzen dasselbe bedeutet.
    Eine laengere Pause ist kein duenner Markt mehr, sondern ein Ausfall oder ein Markt, den es noch nicht
    richtig gab: auf solchen Daten wird nicht gerechnet. Bei Tageskerzen ist darum schon EINE fehlende Kerze zu viel.
    """
    return max(min_bars, int(max_no_trade_hours * 3_600_000 // timeframe_ms(timeframe)))


@dataclass
class Dataset:
    exchange: str
    timeframe: str
    candles: dict[str, list[Candle]]
    segment: str                       # dev | holdout
    reports: dict[str, QualityReport] = field(default_factory=dict)
    filled: dict[str, int] = field(default_factory=dict)   # je Markt: als "kein Handel" aufgefuellte Kerzen
    grant: HoldoutGrant | None = field(default=None, repr=False, compare=False)   # nur bei segment='holdout'
    fx_candles: list[Candle] | None = field(default=None, repr=False, compare=False)   # Euro-Kurs der Pruefung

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
    max_gap_bars: int | None = None,
    quality_kwargs: dict | None = None,
    claim: bool = True,
    fx_market: str | None = None,
) -> Dataset:
    """Laedt geprueften Datensatz. ``segment='holdout'`` verbraucht den unberuehrten Datensatz.

    ``warmup_bars``: so viele Kerzen VOR dem unberuehrten Abschnitt werden mitgeladen,
    damit Indikatoren Vorlauf haben. Gemessen wird erst ab der Grenze.
    ``fx_market``: Markt fuer den Euro-Kurs (z. B. ``USDC/EUR``). Er wird mit derselben Freigabe geladen und muss
    den Zeitraum decken; sonst findet die Pruefung nicht statt und der Versuch bleibt erhalten.
    Laden ohne Verbrauchen (``claim=False``) gibt es nicht: wer den unberuehrten Datensatz bekommt, hat ihn verbraucht.
    """
    if not claim:
        raise HoldoutError("Der unberuehrte Datensatz laesst sich nicht laden, ohne den Versuch zu verbrauchen.")
    if segment not in ("dev", "holdout"):
        raise ValueError("segment muss 'dev' oder 'holdout' sein")
    if max_gap_bars is None:
        max_gap_bars = allowed_gap_bars(timeframe, DEFAULT_NO_TRADE_HOURS)
    step = timeframe_ms(timeframe)
    bounds = guard.boundary()
    if bounds is None:
        ends = [s[1] + step for m in markets if (s := store.span(exchange, m, timeframe))]
        if not ends:
            raise DataQualityError(f"Keine Kerzen fuer {markets} {timeframe} auf {exchange} gespeichert")
        bounds = guard.pin(min(ends))
    current = guard.current()
    if current is not None and current.consumed:
        # Nach 5 Pruefungen gehoert der alte Datensatz zu den Forschungsdaten. Sind seither genug neue Kerzen
        # angefallen, entsteht daraus der Nachfolger (Bauplan F).
        ends = [s[1] + step for m in markets if (s := store.span(exchange, m, timeframe))]
        if ends and guard.rotate(min(ends)) is not None:
            bounds = guard.boundary()
    h_start, h_end = bounds

    if segment == "holdout":
        if not strategy or not variant_key:
            raise HoldoutError("Der unberuehrte Datensatz braucht Strategie und Variante (wird protokolliert)")
        # schon verbraucht: gar nicht erst laden (die Freigabe prueft das, die Ablehnung wird protokolliert)
        grant = guard.grant("exam", f"{strategy} [{variant_key}] {exchange} {','.join(markets)} {timeframe}", strategy=strategy,
                            exchange=exchange, markets=[*markets, *([fx_market] if fx_market else [])])
        lo, hi = h_start - warmup_bars * step, h_end
    else:
        grant = None
        # Ende der Entwicklungsdaten: der Beginn des unberuehrten Datensatzes. Ist der verbraucht, gehoert er
        # zu den Forschungsdaten, und gesperrt ist erst, was danach kommt.
        lo, hi = start, locked_from(store.conn)

    # Der Euro-Kurs wird VOR den Kerzen geprueft: scheitert er, hat noch niemand gesperrte Kerzen gesehen
    # (der Versuch bleibt dann erhalten). Der Zeitraum kommt aus den gespeicherten Zeitstempeln, nicht aus den Kerzen.
    fx_candles = None
    if segment == "holdout" and fx_market is not None:
        fx_candles = store.load(exchange, fx_market, timeframe, None, hi, grant=grant, _exam_internal=True)
        try:
            if not fx_candles:
                raise ValueError(f"Kein Euro-Kurs {fx_market} gespeichert")
            spans = [s for m in markets if (s := store.span(exchange, m, timeframe))]
            if not spans:
                raise DataQualityError(f"Keine Kerzen fuer {markets} {timeframe} auf {exchange} gespeichert")
            first = max(lo, min(s[0] for s in spans))
            last = min(hi, max(s[1] for s in spans) + step)
            FxSeries(fx_candles, timeframe, market=fx_market).require_coverage(first, last)
        except (ValueError, DataQualityError) as exc:
            guard.release(grant, f"Euro-Kurs nicht brauchbar: {exc}")
            raise

    data: dict[str, list[Candle]] = {}
    reports: dict[str, QualityReport] = {}
    filled: dict[str, int] = {}
    for market in markets:
        raw = store.load(exchange, market, timeframe, lo, hi, grant=grant, _exam_internal=True)
        candles, n_filled = fill_small_gaps(raw, timeframe, max_gap_bars)
        kwargs = dict(quality_kwargs or {})
        kwargs.setdefault("max_gap_bars", 0)  # nach dem Fuellen darf keine Luecke mehr offen sein
        rep = check_candles(candles, market, timeframe, **kwargs)
        if n_filled:
            rep.warnings.append(f"{n_filled} fehlende Kerzen ohne Handel flach aufgefuellt")
        if not rep.ok:
            hint = ""
            big = [g for g in rep.gaps if g[2] > 0]
            if big and segment == "dev":
                usable = big[-1][1] + step
                hint = (f"\nLetzte zu lange Handelspause endet {iso(usable)}. Ab dort sind die Daten durchgehend "
                        f"nutzbar (Startdatum angeben).")
            if grant is not None:
                # Die Auswertung findet nicht statt: der einmalige Versuch bleibt erhalten, mit Grund im Protokoll
                guard.release(grant, f"Datenpruefung {market} nicht bestanden")
            raise DataQualityError(f"Datenpruefung fehlgeschlagen, kein Backtest:\n{rep.summary()}{hint}")
        data[market], reports[market], filled[market] = candles, rep, n_filled
    if segment == "holdout":
        # Verbraucht wird erst jetzt: Kerzen und Euro-Kurs sind geladen und geprueft, die Auswertung findet wirklich
        # statt. Scheitert vorher eine Pruefung, bleibt der einmalige Versuch erhalten (mit Grund im Protokoll).
        guard.claim(strategy, variant_key)
    return Dataset(exchange, timeframe, data, segment, reports, filled, grant, fx_candles)
