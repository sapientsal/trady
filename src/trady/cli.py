"""Kommandozeile. Fuehrt nie echte Trades aus.

Beispiele::

    trady strategies
    trady download                     # echte Kerzen von Bitvavo (oeffentlich, kein Schluessel)
    trady backtest sma_trend
    trady --synthetic download         # Testdaten, eigene Datenbank
    trady --synthetic backtest breakout -p entry_lookback=30
    trady record-spread --minutes 10080   # eine Woche Spread aufzeichnen
    trady spread-report
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from trady import db
from trady.backtest.costs import ConstantFx, CostModel, FxSeries
from trady.backtest.runner import evaluate_strategy, final_exam
from trady.backtest.walkforward import expand_grid, walk_forward
from trady.config import Config, load_config
from trady.data.dataset import HoldoutGuard, load_dataset
from trady.data.download import download_history
from trady.data.sources import CcxtSource, SyntheticSource
from trady.data.spread import CcxtOrderBook, analyze, compare_quotes, record_sample
from trady.data.store import CandleStore
from trady.models import MS_PER_YEAR, iso, timeframe_ms
from trady.strategies.base import all_strategies, get_strategy
from trady.strategies.vol_filter import VolatilityFilter


def _now_ms() -> int:
    return int(time.time() * 1000)


def _db_path(cfg: Config, synthetic: bool) -> Path:
    path = cfg.db_path
    return path.with_name("synthetic.sqlite") if synthetic else path


def _source(cfg: Config, synthetic: bool, start: int, end: int):
    if synthetic:
        return SyntheticSource(start=start, end=end)
    return CcxtSource(cfg.get("general.exchange", "bitvavo"))


def _markets(cfg: Config, quote: str) -> list[str]:
    return [f"{coin}/{quote}" for coin in cfg.get("general.coins")]


def _parse_params(items: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items:
        key, _, raw = item.partition("=")
        if not _:
            raise SystemExit(f"Parameter muss die Form name=wert haben: {item!r}")
        for cast in (int, float):
            try:
                out[key] = cast(raw)
                break
            except ValueError:
                continue
        else:
            out[key] = raw
    return out


def cmd_strategies(args, cfg: Config) -> int:
    for cls in all_strategies().values():
        print(cls.profile(), end="\n\n")
    return 0


def cmd_download(args, cfg: Config) -> int:
    conn = db.connect(_db_path(cfg, args.synthetic))
    store = CandleStore(conn)
    timeframes = args.timeframes or cfg.get("data.timeframes")
    quotes = args.quotes or cfg.get("general.quote_candidates")
    years = args.years or cfg.get("data.history_years")
    ok = True
    for timeframe in timeframes:
        step = timeframe_ms(timeframe)
        end = (_now_ms() // step) * step          # nur abgeschlossene Kerzen
        start = end - int(years * MS_PER_YEAR) // step * step
        source = _source(cfg, args.synthetic, start, end)
        markets = [m for q in quotes for m in _markets(cfg, q)]
        if "USDC" in quotes:
            markets.append("USDC/EUR")            # Euro-Kurs der Quote-Waehrung
        for market in markets:
            try:
                res = download_history(source, store, market, timeframe, start, end,
                                       quality_kwargs={"outlier_return": cfg.get("data.outlier_return_threshold", 0.35)})
            except Exception as exc:               # Fehler sichtbar machen, nicht verschlucken
                print(f"{market} {timeframe}: FEHLER beim Laden: {exc}")
                ok = False
                continue
            print(f"[{res.pages} Seiten, {res.fetched} neue Kerzen] {res.report.summary()}")
            ok = ok and res.report.ok
    print("\nAlle Daten geladen und geprueft." if ok else "\nACHTUNG: Mindestens eine Reihe hat die Pruefung nicht bestanden.")
    return 0 if ok else 1


def _fx(cfg: Config, store: CandleStore, exchange: str, quote: str, timeframe: str, end: int):
    if quote == cfg.get("general.base_currency", "EUR"):
        return ConstantFx(1.0)
    candles = store.load(exchange, f"{quote}/EUR", timeframe, None, end)
    if not candles:
        raise SystemExit(f"Kein Euro-Kurs fuer {quote} gespeichert. Erst 'trady download' ausfuehren.")
    return FxSeries(candles, timeframe)


def _setup(args, cfg: Config):
    conn = db.connect(_db_path(cfg, args.synthetic))
    store = CandleStore(conn)
    exchange = "synthetic" if args.synthetic else cfg.get("general.exchange", "bitvavo")
    markets = [f"{c}/{args.quote}" for c in args.coins] if args.coins else _markets(cfg, args.quote)
    cls = get_strategy(args.strategy)
    guard = HoldoutGuard(conn, cfg.get("data.holdout_months", 6))
    common = dict(
        initial_capital=cfg.get("backtest.initial_capital_eur", 1000.0),
        min_trades=cfg.get(f"backtest.min_trades_{cls.area}", 30),
        suspicion=cfg.get("suspicion"),
    )
    if args.synthetic:
        print("*** TESTDATEN (synthetisch). Das Ergebnis sagt nichts ueber echte Maerkte. ***\n")
    return conn, store, exchange, markets, cls, guard, common


def _holdout_note(guard: HoldoutGuard, used: bool = False) -> None:
    h_start, h_end = guard.boundary()
    print(f"\nUnberuehrter Datensatz: {iso(h_start)} bis {iso(h_end)} ({'JETZT VERBRAUCHT' if used else 'nicht benutzt'})")


def cmd_backtest(args, cfg: Config) -> int:
    conn, store, exchange, markets, cls, guard, common = _setup(args, cfg)
    params = _parse_params(args.param)
    dataset = load_dataset(store, exchange, markets, args.timeframe, guard)
    fx = _fx(cfg, store, exchange, args.quote, args.timeframe, dataset.end)

    def factory():
        strategy = cls(markets, **params)
        return VolatilityFilter(strategy) if args.vol_filter else strategy

    ev = evaluate_strategy(conn, factory, dataset, CostModel.from_config(cfg, args.quote), fx=fx, **common)
    print(ev.render())
    _holdout_note(guard)
    return 0


def cmd_walkforward(args, cfg: Config) -> int:
    conn, store, exchange, markets, cls, guard, common = _setup(args, cfg)
    options: dict[str, list[Any]] = {}
    for item in args.grid:
        key, _, raw = item.partition("=")
        options[key] = [_parse_params([f"{key}={v}"])[key] for v in raw.split(",")]
    grid = expand_grid(options) if options else None
    dataset = load_dataset(store, exchange, markets, args.timeframe, guard)
    fx = _fx(cfg, store, exchange, args.quote, args.timeframe, dataset.end)
    per_day = 86_400_000 // timeframe_ms(args.timeframe)
    wf = walk_forward(
        conn, cls, markets, dataset, CostModel.from_config(cfg, args.quote), grid=grid,
        train_bars=args.train_days * per_day, test_bars=args.test_days * per_day, fx=fx,
        wrap=(lambda s: VolatilityFilter(s)) if args.vol_filter else None, **common,
    )
    print(wf.render())
    _holdout_note(guard)
    return 0


def cmd_final_exam(args, cfg: Config) -> int:
    conn, store, exchange, markets, cls, guard, common = _setup(args, cfg)
    params = _parse_params(args.param)
    if not args.confirm_once:
        print("Die Abschlusspruefung verbraucht den unberuehrten Datensatz fuer diese Strategie. Das geht genau einmal.\n"
              "Wer danach die Strategie aendert, hat keinen ungesehenen Datensatz mehr.\n"
              "Zum Ausfuehren --confirm-once angeben.")
        return 2
    bounds = guard.boundary()
    if bounds is None:
        print("Noch keine Daten geladen. Erst 'trady download' und Walk-Forward ausfuehren.")
        return 1
    fx = _fx(cfg, store, exchange, args.quote, args.timeframe, bounds[1])
    ev = final_exam(conn, store, guard, exchange, cls, markets, params, args.timeframe,
                    CostModel.from_config(cfg, args.quote), fx=fx, **common)
    print("ABSCHLUSSPRUEFUNG auf dem unberuehrten Datensatz\n")
    print(ev.render().replace("BESTANDEN (vorlaeufig, Walk-Forward steht aus)", "BESTANDEN"))
    _holdout_note(guard, used=True)
    return 0


def cmd_record_spread(args, cfg: Config) -> int:
    conn = db.connect(cfg.db_path)
    source = CcxtOrderBook(cfg.get("general.exchange", "bitvavo"))
    markets = [m for q in cfg.get("general.quote_candidates") for m in _markets(cfg, q)]
    deadline = time.time() + args.minutes * 60
    while True:
        for market in markets:
            try:
                good = record_sample(conn, source, market)
                if not good:
                    print(f"{market}: leeres oder ungueltiges Orderbuch, uebersprungen")
            except Exception as exc:
                print(f"{market}: FEHLER {exc}")
        if time.time() >= deadline:
            break
        time.sleep(args.interval)
    return cmd_spread_report(args, cfg)


def cmd_spread_report(args, cfg: Config) -> int:
    conn = db.connect(cfg.db_path)
    exchange = cfg.get("general.exchange", "bitvavo")
    stats = {}
    for quote in cfg.get("general.quote_candidates"):
        stats[quote] = []
        for market in _markets(cfg, quote):
            s = analyze(conn, exchange, market, taker_fee=cfg.get(f"fees.{quote}.taker"), order_notional=args.notional)
            if s is None:
                print(f"{market}: keine Messwerte")
                continue
            stats[quote].append(s)
            rt = f"{s.round_trip_cost:.4%}" if s.round_trip_cost is not None else "Buch zu duenn"
            print(f"{market}: {s.samples} Messungen, Spread {s.mean_spread:.4%}, Kauf+Verkauf gesamt {rt}")
    stats = {q: v for q, v in stats.items() if len(v) == len(cfg.get("general.coins"))}
    best, costs = compare_quotes(stats)
    for quote, cost in costs.items():
        print(f"Mittlere Gesamtkosten {quote}: {cost:.4%}")
    print(f"Empfehlung: {best}" if best else "Noch keine Empfehlung moeglich (Messwerte fehlen).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trady", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--synthetic", action="store_true", help="Testdaten statt Boerse, eigene Datenbank")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("strategies", help="Steckbriefe aller Strategien").set_defaults(func=cmd_strategies)

    p = sub.add_parser("download", help="Historie laden und pruefen")
    p.add_argument("--timeframes", nargs="*")
    p.add_argument("--quotes", nargs="*")
    p.add_argument("--years", type=float)
    p.set_defaults(func=cmd_download)

    p = sub.add_parser("backtest", help="Strategie auf den Entwicklungsdaten pruefen")
    p.add_argument("strategy")
    p.add_argument("--quote", default="EUR")
    p.add_argument("--timeframe", default="1d")
    p.add_argument("--coins", nargs="*")
    p.add_argument("-p", "--param", action="append", default=[], metavar="name=wert")
    p.add_argument("--vol-filter", action="store_true", help="Volatilitaetsfilter dazuschalten")
    p.set_defaults(func=cmd_backtest)

    p = sub.add_parser("walkforward", help="Walk-Forward: nur ungesehene Abschnitte zaehlen")
    p.add_argument("strategy")
    p.add_argument("--quote", default="EUR")
    p.add_argument("--timeframe", default="1d")
    p.add_argument("--coins", nargs="*")
    p.add_argument("-g", "--grid", action="append", default=[], metavar="name=w1,w2",
                   help="Werte zur Auswahl je Parameter (insgesamt hoechstens 12 Kombinationen)")
    p.add_argument("--train-days", type=int, default=730)
    p.add_argument("--test-days", type=int, default=180)
    p.add_argument("--vol-filter", action="store_true")
    p.set_defaults(func=cmd_walkforward)

    p = sub.add_parser("final-exam", help="Abschlusspruefung auf dem unberuehrten Datensatz (einmalig)")
    p.add_argument("strategy")
    p.add_argument("--quote", default="EUR")
    p.add_argument("--timeframe", default="1d")
    p.add_argument("--coins", nargs="*")
    p.add_argument("-p", "--param", action="append", default=[], metavar="name=wert")
    p.add_argument("--confirm-once", action="store_true")
    p.set_defaults(func=cmd_final_exam)

    p = sub.add_parser("record-spread", help="Spread und Orderbuchtiefe aufzeichnen")
    p.add_argument("--minutes", type=float, default=0, help="Dauer (0 = eine Messung)")
    p.add_argument("--interval", type=float, default=60, help="Sekunden zwischen Messungen")
    p.add_argument("--notional", type=float, default=250.0)
    p.set_defaults(func=cmd_record_spread)

    p = sub.add_parser("spread-report", help="USDC gegen Euro: Gesamtkosten vergleichen")
    p.add_argument("--notional", type=float, default=250.0)
    p.set_defaults(func=cmd_spread_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args, load_config())


if __name__ == "__main__":
    sys.exit(main())
