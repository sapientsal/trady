"""Datenqualitaet: Luecken, Ausreisser und kaputte Kerzen automatisch finden.

Ein Backtest auf fehlerhaften Daten ist schlimmer als keiner (Bauplan 3).
Darum blockiert ein Bericht mit ``ok = False`` den Backtest.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Sequence

from trady.core.models import Candle, timeframe_ms


@dataclass
class QualityReport:
    market: str
    timeframe: str
    count: int = 0
    expected: int = 0
    first_ts: int | None = None
    last_ts: int | None = None
    gaps: list[tuple[int, int, int]] = field(default_factory=list)   # (von ts, bis ts, fehlende Kerzen)
    missing: int = 0
    max_gap: int = 0
    duplicates: int = 0
    misaligned: int = 0
    ohlc_errors: list[int] = field(default_factory=list)
    outliers: list[tuple[int, float]] = field(default_factory=list)  # (ts, Rendite)
    wick_outliers: list[tuple[int, float]] = field(default_factory=list)
    zero_volume: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def coverage(self) -> float:
        return self.count / self.expected if self.expected else 0.0

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        data = asdict(self)
        data["coverage"] = self.coverage
        data["ok"] = self.ok
        return data

    def summary(self) -> str:
        state = "OK" if self.ok else "FEHLER"
        lines = [
            f"{self.market} {self.timeframe}: {state}, {self.count}/{self.expected} Kerzen "
            f"({self.coverage:.2%}), {len(self.gaps)} Luecken (groesste {self.max_gap}), "
            f"{len(self.outliers)} Ausreisser, {self.zero_volume} ohne Volumen"
        ]
        lines += [f"  FEHLER: {e}" for e in self.errors]
        lines += [f"  Warnung: {w}" for w in self.warnings]
        return "\n".join(lines)


def check_candles(
    candles: Sequence[Candle],
    market: str,
    timeframe: str,
    *,
    expected_start: int | None = None,
    expected_end: int | None = None,
    outlier_return: float = 0.35,
    wick_factor: float = 0.5,
    max_gap_bars: int = 3,
    min_coverage: float = 0.99,
) -> QualityReport:
    """Prueft eine Kerzenreihe. ``expected_end`` ist exklusiv."""
    step = timeframe_ms(timeframe)
    rep = QualityReport(market, timeframe, count=len(candles))
    if not candles:
        rep.errors.append("keine Kerzen vorhanden")
        return rep

    rep.first_ts, rep.last_ts = candles[0].ts, candles[-1].ts
    start = expected_start if expected_start is not None else rep.first_ts
    end = expected_end if expected_end is not None else rep.last_ts + step
    start = -(-start // step) * step  # auf Raster aufrunden
    rep.expected = max(0, (end - start + step - 1) // step)

    prev: Candle | None = None
    unique = 0
    for c in candles:
        if c.ts % step:
            rep.misaligned += 1
        if prev is not None:
            if c.ts == prev.ts:
                rep.duplicates += 1
                continue
            if c.ts < prev.ts:
                rep.errors.append(f"Kerzen nicht aufsteigend sortiert bei ts={c.ts}")
                return rep
            missing = (c.ts - prev.ts) // step - 1
            if missing > 0:
                rep.gaps.append((prev.ts + step, c.ts - step, missing))
            if prev.close > 0:
                ret = c.close / prev.close - 1
                if abs(ret) > outlier_return:
                    rep.outliers.append((c.ts, ret))
        unique += 1
        bad = (
            min(c.open, c.high, c.low, c.close) <= 0
            or c.high < max(c.open, c.close)
            or c.low > min(c.open, c.close)
            or c.volume < 0
            or any(x != x for x in (c.open, c.high, c.low, c.close, c.volume))  # NaN
        )
        if bad:
            rep.ohlc_errors.append(c.ts)
        else:
            body_hi, body_lo = max(c.open, c.close), min(c.open, c.close)
            wick = max(c.high / body_hi - 1, 1 - c.low / body_lo)
            if wick > wick_factor:
                rep.wick_outliers.append((c.ts, wick))
        if c.volume == 0:
            rep.zero_volume += 1
        prev = c

    rep.count = unique
    if candles[0].ts > start:
        lead = (candles[0].ts - start) // step
        rep.gaps.insert(0, (start, candles[0].ts - step, lead))
    if candles[-1].ts + step < end:
        tail = (end - candles[-1].ts) // step - 1
        if tail > 0:
            rep.gaps.append((candles[-1].ts + step, end - step, tail))
    rep.missing = sum(g[2] for g in rep.gaps)
    rep.max_gap = max((g[2] for g in rep.gaps), default=0)

    if rep.ohlc_errors:
        rep.errors.append(f"{len(rep.ohlc_errors)} Kerzen mit unmoeglichen Werten (z. B. Hoch unter Schluss)")
    if rep.duplicates:
        rep.errors.append(f"{rep.duplicates} doppelte Zeitstempel")
    if rep.misaligned:
        rep.errors.append(f"{rep.misaligned} Kerzen liegen nicht auf dem Zeitraster")
    if rep.max_gap > max_gap_bars:
        rep.errors.append(f"Luecke von {rep.max_gap} Kerzen (erlaubt: {max_gap_bars})")
    if rep.coverage < min_coverage:
        rep.errors.append(f"Abdeckung {rep.coverage:.2%} unter {min_coverage:.0%}")
    if rep.gaps and rep.max_gap <= max_gap_bars and max_gap_bars < 10**6:
        rep.warnings.append(f"{len(rep.gaps)} kleine Luecken, {rep.missing} Kerzen fehlen")
    if rep.outliers:
        rep.warnings.append(f"{len(rep.outliers)} Kerzen mit Kurssprung ueber {outlier_return:.0%}: bitte pruefen")
    if rep.wick_outliers:
        rep.warnings.append(f"{len(rep.wick_outliers)} Kerzen mit extremem Docht: bitte pruefen")
    return rep


def fill_small_gaps(candles: Sequence[Candle], timeframe: str, max_gap_bars: int = 3,
                    until: int | None = None, partial: bool = False) -> tuple[list[Candle], int]:
    """Fuellt kleine Luecken mit flachen Kerzen ohne Volumen.

    Bitvavo liefert keine Kerze, wenn in dem Zeitraum nicht gehandelt wurde.
    Der letzte Kurs gilt dann unveraendert weiter; die Kerze nutzt nur den
    vorherigen Schlusskurs, also keine Zukunftsdaten. Groessere Luecken bleiben
    offen und werden vom Qualitaetsbericht als Fehler gemeldet.
    ``until``: auch eine Pause am Ende wird bis zu diesem Zeitpunkt (exklusiv) aufgefuellt, wenn sie klein genug ist.
    Das braucht der laufende Betrieb nach einem Neustart mitten in einer Handelspause.
    ``partial``: von einer zu langen Pause werden die ersten ``max_gap_bars`` Kerzen aufgefuellt, der Rest bleibt
    offen. So sieht es der laufende Bot (er fuellt, bis die Grenze erreicht ist); ein Backtest-Datensatz nutzt das nie.
    """
    step = timeframe_ms(timeframe)
    out: list[Candle] = []
    filled = 0
    for c in candles:
        if out:
            missing = (c.ts - out[-1].ts) // step - 1
            if 0 < missing <= max_gap_bars or (partial and missing > 0):
                px = out[-1].close
                last = out[-1].ts
                for k in range(1, min(missing, max_gap_bars) + 1):
                    out.append(Candle(last + k * step, px, px, px, px, 0))
                    filled += 1
        out.append(c)
    if until is not None and out:
        missing = (until - out[-1].ts) // step - 1
        if 0 < missing <= max_gap_bars or (partial and missing > 0):
            px, last = out[-1].close, out[-1].ts
            for k in range(1, min(missing, max_gap_bars) + 1):
                out.append(Candle(last + k * step, px, px, px, px, 0))
                filled += 1
    return out, filled
