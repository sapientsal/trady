"""Kommandozeile. Fuehrt nie echte Trades aus.

Beispiele::

    trady strategies
    trady download                     # echte Kerzen von Bitvavo (oeffentlich, kein Schluessel)
    trady backtest sma_trend
    trady --synthetic download         # Testdaten, eigene Datenbank
    trady --synthetic backtest breakout -p entry_lookback=30
    trady record-spread --minutes 10080   # eine Woche Spread aufzeichnen
    trady spread-report
    trady paper                        # Paper Trading als Dauerschleife (virtuelles Geld)
    trady status
    trady kill --reason "..."          # Notabschaltung
    trady risk show
    trady risk set swing max_position_pct 0.25 --actor admin
    trady journal
    trady watchdog --url https://.../health
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

from trady.core import db
from trady.core.costs import ConstantFx, CostModel, FxSeries
from trady.research.runner import evaluate_strategy, final_exam
from trady.research.controls import run_engine_controls
from trady.core.retired import retired_reason
from trady.research import costrule, critic, registry
from trady.research.gates import GateConfig, refresh_gates, run_exam, run_gates
from trady.research.runs import RunContext, rerun
from trady.research.explore import ExploreError
from trady.research.walkforward import TooLittleData, expand_grid, walk_forward
from trady.core.config import Config, ConfigError, load_config
from trady.intelligence.bitvavo_public import BitvavoPublic
from trady.intelligence.dataset import DataQualityError, HoldoutError, HoldoutGuard, allowed_gap_bars, load_dataset
from trady.intelligence.download import download_history
from trady.intelligence.sources import CcxtSource, SyntheticSource
from trady.intelligence.spread import CcxtOrderBook, analyze, compare_quotes, record_sample
from trady.intelligence.store import CandleStore
from trady.core.models import MS_PER_YEAR, iso, timeframe_ms
from trady.core.strategies.base import all_strategies, get_strategy
from trady.core.strategies.vol_filter import VolatilityFilter
from trady.intelligence.agents.llm import NoKeyLLM, daily_costs
from trady.intelligence.agents.service import anthropic_from_config, metered_from_config
from trady.core import backup, heartbeat
from trady.core.notify import Notifier
from trady.trading.risk import config as risk_config
from trady.trading.risk.limits import GLOBAL, RiskLimitError, load_limits, require_human, seed_limits, set_limit
from trady.trading.journal import journal_entries, journal_stats
from trady.trading.runner import CcxtPrices, LastClosePrices, status_text
from trady.trading.setup import build_paper


def _now_ms() -> int:
    return int(time.time() * 1000)


def _connect(args, cfg: Config):
    """Datenbank der Umgebung. Testdaten (--synthetic) sind nur in der Umgebung dev erlaubt."""
    if getattr(args, "synthetic", False) and cfg.require("general.environment") != "dev":
        raise SystemExit("--synthetic gibt es nur in der Umgebung dev (TRADY_ENV=dev).")
    return db.connect()


def _source(cfg: Config, synthetic: bool, start: int, end: int, conn=None):
    if synthetic:
        return SyntheticSource(start=start, end=end)
    return _market_data(cfg.require("general.exchange"), conn)


BAN_KEY = "bitvavo:banned_until"


def _market_data(exchange: str, conn=None):
    """Oeffentliche Marktdaten. Bitvavo ueber den eigenen, gegen die Doku gebauten Client, andere ueber ccxt.

    Mit Datenbank merkt sich der Client eine Sperre der Boerse (429) fuer alle Prozesse und ueber Neustarts hinweg."""
    if exchange == "bitvavo":
        client = BitvavoPublic()
        if conn is not None:
            client._load_ban = lambda: float(db.kv_get(conn, BAN_KEY, "0"))
            client._save_ban = lambda until: db.kv_set(conn, BAN_KEY, repr(until))
        return client
    return CcxtSource(exchange)


def _markets(cfg: Config, quote: str) -> list[str]:
    return [f"{coin}/{quote}" for coin in cfg.require("general.coins")]


def _cast(raw: str) -> Any:
    """Zahl, wenn es eine ist, sonst der Text."""
    try:
        return int(raw)
    except ValueError:
        try:
            return float(raw)
        except ValueError:
            return raw


def _parse_params(items: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in items:
        key, sep, raw = item.partition("=")
        if not sep:
            raise SystemExit(f"Parameter muss die Form name=wert haben: {item!r}")
        out[key] = _cast(raw)
    return out


def cmd_strategies(args, cfg: Config) -> int:
    for name, cls in all_strategies().items():
        why = retired_reason(name)
        print(cls.profile() + (f"\nSTILLGELEGT (Retired): {why}" if why else ""), end="\n\n")
    return 0


def cmd_download(args, cfg: Config) -> int:
    conn = _connect(args, cfg)
    store = CandleStore(conn, full_access="ingest")
    timeframes = args.timeframes or cfg.require("data.timeframes")
    quotes = args.quotes or cfg.require("general.quote_candidates")
    years = args.years or cfg.require("data.history_years")
    refresh_days = cfg.require("data.refresh_days") if args.refresh_days is None else args.refresh_days
    if refresh_days < 0:
        raise SystemExit("--refresh-days darf nicht negativ sein.")
    ok = True
    loaded = True
    for timeframe in timeframes:
        step = timeframe_ms(timeframe)
        end = (_now_ms() // step) * step          # nur abgeschlossene Kerzen
        start = end - int(years * MS_PER_YEAR) // step * step
        source = _source(cfg, args.synthetic, start, end, conn)
        markets = [m for q in quotes for m in _markets(cfg, q)]
        if "USDC" in quotes:
            markets.append("USDC/EUR")            # Euro-Kurs der Quote-Waehrung
        for market in markets:
            try:
                res = download_history(source, store, market, timeframe, start, end,
                                       quality_kwargs={"outlier_return": cfg.require("data.outlier_return_threshold")},
                                       max_tail_bars=max(1, allowed_gap_bars(timeframe, cfg.require("data.max_no_trade_hours"))),
                                       refresh_bars=int(refresh_days * 86_400_000 // step))
            except Exception as exc:               # Fehler sichtbar machen, nicht verschlucken
                print(f"{market} {timeframe}: FEHLER beim Laden: {exc}")
                ok = loaded = False
                continue
            print(f"[{res.pages} Seiten, {res.fetched} neue Kerzen] {res.report.summary()}")
            ok = ok and res.report.ok
    print("\nAlle Daten geladen und geprueft." if ok else "\nACHTUNG: Mindestens eine Reihe hat die Pruefung nicht bestanden.")
    if loaded:          # Lebenszeichen nur, wenn jede Reihe geladen werden konnte (Pruefbefunde meldet der Bericht)
        heartbeat.beat_service(conn, "download")
    return 0 if ok else 1


def _fx(cfg: Config, store: CandleStore, exchange: str, quote: str, timeframe: str, end: int, start: int | None = None):
    """Euro-Kurs der Quote-Waehrung. Mit ``start`` wird vorab geprueft, dass er den ganzen Zeitraum deckt."""
    if quote == cfg.require("general.base_currency"):
        return ConstantFx(1.0)
    candles = store.load(exchange, f"{quote}/EUR", timeframe, None, end)
    if not candles:
        raise SystemExit(f"Kein Euro-Kurs fuer {quote} gespeichert. Erst 'trady download' ausfuehren.")
    fx = FxSeries(candles, timeframe, exchange=exchange, market=f"{quote}/EUR", fee=cfg.require(f"fees.{quote}.conversion"))
    if start is not None:
        try:
            fx.require_coverage(start, end)
        except ValueError as exc:
            raise SystemExit(f"Euro-Kurs deckt den Zeitraum nicht, kein Lauf: {exc}. "
                             f"'trady download' ausfuehren oder ein spaeteres Startdatum (--start) waehlen.") from exc
    return fx


def _setup(args, cfg: Config):
    conn = _connect(args, cfg)
    store = CandleStore(conn)
    exchange = "synthetic" if args.synthetic else (getattr(args, "exchange", None) or cfg.require("general.exchange"))
    if not args.synthetic and exchange != cfg.require("general.exchange"):
        print(f"Forschungsdaten von {exchange}. Gehandelt wird auf {cfg.require('general.exchange')}: Kosten nach dessen "
              f"Kostenmodell, das Ergebnis zaehlt nicht als Validierung auf dem Handelsmarkt.\n")
    markets = [f"{c}/{args.quote}" for c in args.coins] if args.coins else _markets(cfg, args.quote)
    cls = get_strategy(args.strategy)
    guard = HoldoutGuard(conn, cfg.require("data.holdout_months"))
    common = dict(
        initial_capital=cfg.require("backtest.initial_capital_eur"),
        min_trades=cfg.require(f"backtest.min_trades_{cls.area}"),
        suspicion=cfg.require("suspicion"),
        ctx=RunContext.from_config(cfg),
    )
    if args.synthetic:
        print("*** TESTDATEN (synthetisch). Das Ergebnis sagt nichts ueber echte Maerkte. ***\n")
    return conn, store, exchange, markets, cls, guard, common


def _data_args(args, cfg: Config) -> dict[str, Any]:
    """Startdatum (optional) und erlaubte Handelspause fuer das Laden der Entwicklungsdaten."""
    out: dict[str, Any] = {"max_gap_bars": allowed_gap_bars(args.timeframe, cfg.require("data.max_no_trade_hours"))}
    if getattr(args, "start", None):
        out["start"] = int(datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    return out


def _holdout_note(guard: HoldoutGuard, used: bool = False) -> None:
    h_start, h_end = guard.boundary()
    print(f"\nUnberuehrter Datensatz: {iso(h_start)} bis {iso(h_end)} ({'JETZT VERBRAUCHT' if used else 'nicht benutzt'})")


def cmd_backtest(args, cfg: Config) -> int:
    conn, store, exchange, markets, cls, guard, common = _setup(args, cfg)
    params = _parse_params(args.param)
    dataset = load_dataset(store, exchange, markets, args.timeframe, guard, **_data_args(args, cfg))
    fx = _fx(cfg, store, exchange, args.quote, args.timeframe, dataset.end, dataset.start)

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
    dataset = load_dataset(store, exchange, markets, args.timeframe, guard, **_data_args(args, cfg))
    fx = _fx(cfg, store, exchange, args.quote, args.timeframe, dataset.end, dataset.start)
    per_day = 86_400_000 // timeframe_ms(args.timeframe)
    wf = walk_forward(
        conn, cls, markets, dataset, CostModel.from_config(cfg, args.quote), grid=grid,
        train_bars=args.train_days * per_day, test_bars=args.test_days * per_day, fx=fx,
        wrap=(lambda s: VolatilityFilter(s)) if args.vol_filter else None, **common,
    )
    print(wf.render())
    _holdout_note(guard)
    return 0


def _version(conn, version_id: int) -> registry.Version:
    return registry.get_version(conn, version_id)


def _critic_llm(conn, cfg: Config):
    """Sprachmodell fuer den Critic. Der Schluessel kommt nur aus der Umgebung; ohne ihn laeuft der Critic nicht."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return NoKeyLLM()
    return metered_from_config(conn, cfg, anthropic_from_config(cfg, "critic"), "critic")


def _venue_market(cfg: Config, version: registry.Version) -> tuple[str, str]:
    """(Boerse, Quote-Waehrung) des Marktes, auf dem eine Strategie dieses Bereichs spaeter handelt."""
    return cfg.require("general.exchange"), cfg.require("venue.quotes")[version.area]


def cmd_register(args, cfg: Config) -> int:
    conn = db.connect()
    v = registry.register_version(conn, args.run_id)
    print(f"Version {v.id}: {v.label}, Status {registry.status(conn, v.id)}")
    return 0


def cmd_versions(args, cfg: Config) -> int:
    conn = db.connect()
    _apply_retired(conn)
    versions = registry.list_versions(conn, args.family)
    if not versions:
        print("Noch keine Version im Register. Anmelden: trady register <Lauf>")
        return 0
    for v in versions:
        gate = registry.latest_gate_run(conn, v.id)
        done = ""
        if gate is not None:
            n = conn.execute("SELECT COUNT(*) FROM gate_results WHERE gate_run_id = ? AND passed", (gate[0],)).fetchone()[0]
            done = f", Pruefprogramm {gate[0]}: {n} von 10 erfuellt"
        exam = registry.exam_of(conn, v.exam_key)
        exam_text = "" if exam is None else f", Abschlusspruefung {'bestanden' if exam['passed'] else 'NICHT bestanden'}"
        print(f"{v.id:>4}  {registry.status(conn, v.id):<12} {v.label}  {v.params}{done}{exam_text}")
    return 0


def cmd_validate(args, cfg: Config) -> int:
    """Freigabe-Pruefprogramm mit den zehn Kriterien (Bauplan V1.1 final, F)."""
    conn = _connect(args, cfg)
    store, guard = CandleStore(conn), HoldoutGuard(conn, cfg.require("data.holdout_months"))
    v = _version(conn, args.version)
    if args.refresh:
        report = refresh_gates(conn, v, guard, GateConfig.from_config(cfg))
        print(report.render())
        return 0 if report.passed else 1
    quote = v.markets[0].split("/")[1]
    args.timeframe = v.timeframe
    data = load_dataset(store, v.exchange, v.markets, v.timeframe, guard, **_data_args(args, cfg))
    fx = _fx(cfg, store, v.exchange, quote, v.timeframe, data.end, data.start)
    venue_exchange, venue_quote = _venue_market(cfg, v)
    venue = venue_costs = venue_fx = None
    # Testdaten haben keinen Handelsmarkt: Punkt 8 bleibt dann offen
    if v.exchange != "synthetic" and (v.exchange, quote) != (venue_exchange, venue_quote):
        venue_markets = [f"{m.split('/')[0]}/{venue_quote}" for m in v.markets]
        venue = load_dataset(store, venue_exchange, venue_markets, v.timeframe, guard,
                             max_gap_bars=allowed_gap_bars(v.timeframe, cfg.require("data.max_no_trade_hours")),
                             **({"start": _day(args.venue_start)} if args.venue_start else {}))
        venue_costs = CostModel.from_config(cfg, venue_quote)
        venue_fx = _fx(cfg, store, venue_exchange, venue_quote, v.timeframe, venue.end, venue.start)
    per_day = 86_400_000 // timeframe_ms(v.timeframe)
    report = run_gates(conn, v, data, CostModel.from_config(cfg, quote), train_bars=args.train_days * per_day,
                       test_bars=args.test_days * per_day, fx=fx,
                       venue=venue, venue_costs=venue_costs, venue_fx=venue_fx, guard=guard,
                       ctx=RunContext.from_config(cfg), llm=_critic_llm(conn, cfg), cfg=GateConfig.from_config(cfg),
                       initial_capital=cfg.require("backtest.initial_capital_eur"))
    print(report.render())
    return 0 if report.passed else 1


def _day(text: str) -> int:
    return int(datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def cmd_final_exam(args, cfg: Config) -> int:
    """Abschlusspruefung einer Version auf dem unberuehrten Datensatz ihres Handelsmarktes. Je Version genau einmal."""
    conn = _connect(args, cfg)
    store, guard = CandleStore(conn), HoldoutGuard(conn, cfg.require("data.holdout_months"))
    v = _version(conn, args.version)
    if not args.confirm_once:
        print("Die Abschlusspruefung verbraucht den unberuehrten Datensatz fuer diese Version. Das geht genau einmal.\n"
              "Faellt die Version durch, ist sie Retired: keine Nachbesserung auf demselben Datensatz.\n"
              "Zum Ausfuehren --confirm-once angeben.")
        return 2
    exchange, quote = _venue_market(cfg, v)
    markets = [f"{m.split('/')[0]}/{quote}" for m in v.markets]
    fx_market = None if quote == cfg.require("general.base_currency") else f"{quote}/EUR"
    ev, outcome = run_exam(conn, store, guard, v, CostModel.from_config(cfg, quote), exchange=exchange, markets=markets,
                           fx_market=fx_market, fx_fee=cfg.require(f"fees.{quote}.conversion") if fx_market else 0,
                           max_gap_bars=allowed_gap_bars(v.timeframe, cfg.require("data.max_no_trade_hours")),
                           ctx=RunContext.from_config(cfg), cfg=GateConfig.from_config(cfg),
                           initial_capital=cfg.require("backtest.initial_capital_eur"))
    print("ABSCHLUSSPRUEFUNG auf dem unberuehrten Datensatz\n")
    print(ev.render().replace("BESTANDEN (vorlaeufig, Walk-Forward steht aus)", "siehe unten"))
    floor = "nicht berechenbar" if outcome["lower_bound"] is None else f"{outcome['lower_bound']:.1%}"
    print(f"\n{outcome['divisor']}. Pruefung auf diesem Datensatz (Konsistenzpruefung). Nettoergebnis nach Kosten "
          f"{outcome['net_return']:.1%}; noetig: ueber 0 und nicht unter {floor} "
          f"({outcome['quantile']:.0%}-Perzentil der Erwartung aus der Validation fuer diesen Zeitraum).")
    print("ERGEBNIS: BESTANDEN" if outcome["passed"] else "ERGEBNIS: NICHT BESTANDEN. Die Version ist Retired.")
    _holdout_note(guard, used=True)
    return 0 if outcome["passed"] else 1


def cmd_status_set(args, cfg: Config) -> int:
    conn = db.connect()
    registry.set_status(conn, args.version, args.status, args.reason, actor=args.actor, approved_by=args.approved_by,
                        conditions_confirmed=args.confirm_conditions)
    print(f"Version {args.version}: Status {registry.status(conn, args.version)}")
    return 0


def cmd_critic(args, cfg: Config) -> int:
    conn = db.connect()
    if args.close is not None:
        report_id, objection = args.close
        if not (args.reason or "").strip():
            raise registry.RegistryError("Einen Einwand schliessen braucht einen Grund (--reason)")
        try:
            critic.close_objection(conn, report_id, objection, actor=args.actor, reason=args.reason)
        except ValueError as exc:
            raise registry.RegistryError(str(exc)) from exc
        print(f"Einwand {report_id}/{objection} geschlossen.")
        return 0
    rows = conn.execute("SELECT id, source, available, model FROM critic_reports WHERE version_id = ? ORDER BY id DESC LIMIT 2",
                        (args.version,)).fetchall()
    if not rows:
        print("Fuer diese Version gibt es noch keinen Critic-Bericht (entsteht im Pruefprogramm: trady validate).")
        return 0
    for report_id, source, available, model in sorted(rows):
        if not available:
            print(f"Bericht {report_id} ({source}): NICHT GELAUFEN")
            continue
        opened = critic.open_objections(conn, int(report_id))
        print(f"Bericht {report_id} ({source}{', ' + model if model else ''}): {len(opened)} offene Einwaende")
        for index, objection in opened:
            print(f"  {report_id}/{index} [{objection['severity']}] {objection['text']}")
    print("\nSchliessen (nur du): trady critic <Version> --close <Bericht> <Nr> --actor admin --reason \"...\"")
    return 0


def cmd_cost_check(args, cfg: Config) -> int:
    """Kostenregel: Kann eine Strategie mit ihrem Stop-Abstand die Grenze von 15 % ueberhaupt erfuellen?"""
    limit = cfg.require("risk_limits.max_cost_share_of_risk")
    for quote in args.quotes:
        base = CostModel.from_config(cfg, quote)
        for label, costs in ((f"{quote}, angenommener Spread", base), (f"{quote}, doppelter Spread", base.double_spread())):
            print(f"\n{label} (Maker {float(costs.maker_fee):.2%}, Taker {float(costs.taker_fee):.2%}, halber Spread "
                  f"{float(costs.half_spread):.2%}, Slippage {float(costs.slippage):.2%}); Grenze {float(limit):.0%} des Trade-Risikos")
            for cls in all_strategies().values():
                if cls.benchmark or (args.area and cls.area != args.area):
                    continue
                stop = cls.default_params.get("stop", cls.stop_loss)
                cases = costrule.check(stop, costs, limit)
                cells = "  ".join(f"{float(c.share):>5.0%} {'ok  ' if c.ok else 'NEIN'}" for c in cases)
                print(f"  {cls.name:<24}{cls.area:<12}Stop {float(stop):>5.1%}   {cells}")
            names = list(costrule.round_trip_costs(costs))
            mins = "  ".join(f"{float(c.min_stop):.2%}" for c in costrule.check("0.01", costs, limit))
            print(f"  Spalten: {' | '.join(names)}")
            print(f"  Kleinster Stop-Abstand, mit dem die Regel erfuellt ist: {mins}")
    return 0


def cmd_rerun(args, cfg: Config) -> int:
    """Wiederholt einen gespeicherten Backtest-Lauf und vergleicht das Ergebnis (Bauplan V1.1 final, G)."""
    conn = db.connect()
    guard = HoldoutGuard(conn, cfg.require("data.holdout_months"))
    try:
        report = rerun(conn, args.run_id, guard=guard, ctx=RunContext.from_config(cfg))
    except (KeyError, ValueError) as exc:
        print(f"Nicht wiederholt: {exc}")
        return 2
    print(report.render())
    return 0 if report.matches else 1


def cmd_engine_check(args, cfg: Config) -> int:
    """Kontrolltests der Backtest-Engine: Zukunftstest, Kaufen und Halten exakt, Zufallseinstiege."""
    report = run_engine_controls(CostModel.from_config(cfg, args.quote), runs=args.runs)
    print(report.render())
    return 0 if report.ok else 1


def cmd_runs(args, cfg: Config) -> int:
    """Listet gespeicherte Backtest-Laeufe."""
    conn = db.connect()
    rows = conn.execute(
        "SELECT id, ts, kind, strategy, data_level, segment, exchange, markets_json, git_commit, git_dirty, eligible,"
        " ineligible_reason, rerun_of, matches FROM backtest_runs ORDER BY id DESC LIMIT ?", (args.limit,)).fetchall()
    for r in rows:
        state = "zaehlt" if r[10] else f"zaehlt nicht: {r[11]}"
        again = f", Wiederholung von {r[12]} ({'identisch' if r[13] else 'ABWEICHEND'})" if r[12] is not None else ""
        print(f"{r[0]:>5}  {iso(r[1])[:16]}  {r[2]:<11} {r[3]:<28} {r[4]:<9} {r[5]:<7} {r[6]} {r[7]}  "
              f"Commit {r[8][:10]}{'+' if r[9] else ''}  [{state}{again}]")
    if not rows:
        print("Noch keine Laeufe gespeichert.")
    return 0


def cmd_kraken_import(args, cfg: Config) -> int:
    """Krakens Kerzen-Archiv (Forschungsdaten) unveraendert ablegen, pruefen und uebernehmen."""
    from pathlib import Path

    from trady.intelligence import kraken_archive as ka

    conn = _connect(args, cfg)
    path = Path(args.zip)
    digest = ka.sha256_file(path)
    if digest != args.sha256.lower():
        print(f"ABGELEHNT: Pruefsumme des Archivs ist {digest}, erwartet {args.sha256}. Nichts uebernommen.")
        return 4
    print(f"Archiv {path.name}: Pruefsumme stimmt mit der veroeffentlichten ueberein.")
    results = ka.import_archive(conn, CandleStore(conn, full_access="ingest"), path, Path(args.dest), archive_sha256=digest)
    bad = [r for r in results if not r.usable]
    print(f"\n{len(results) - len(bad)} von {len(results)} Dateien uebernommen." if not bad else
          f"\nACHTUNG: {len(bad)} von {len(results)} Dateien haben die Pruefung nicht bestanden: {', '.join(r.name for r in bad)}")
    return 0 if not bad else 1


def cmd_kraken_fetch(args, cfg: Config) -> int:
    """Krakens Kerzen-Archiv herunterladen (oeffentlich, kein Schluessel), Teile pruefen und zusammensetzen."""
    from pathlib import Path

    from trady.intelligence import kraken_archive as ka

    path, digest = ka.fetch_archive(Path(args.dest))
    print(f"\nArchiv: {path}\nSHA-256: {digest}")
    print("Diese Pruefsumme mit der von Kraken veroeffentlichten vergleichen (docs/KRAKEN.md), dann:")
    print(f"  trady kraken-import --zip {path} --sha256 <veroeffentlichte Pruefsumme> --dest <Ordner>")
    return 0


def cmd_kraken_sample(args, cfg: Config) -> int:
    """Stichprobe: Archivkerzen gegen Kerzen aus Krakens oeffentlicher Handelshistorie."""
    from trady.intelligence import kraken_archive as ka

    conn = _connect(args, cfg)
    checks = ka.spot_check(conn, CandleStore(conn, full_access="ingest"), ka.KrakenTrades(), days_per_market=args.days,
                           seed=args.seed)
    bad = [c for c in checks if not c.ok]
    for c in bad:
        print(f"\n{c.market} {iso(c.day)[:10]} {c.timeframe}: {len(c.differences)} Abweichungen")
        for line in c.differences[:10]:
            print("   ", line)
    print(f"\nStichprobe: {len(checks) - len(bad)} von {len(checks)} Vergleichen ohne Abweichung.")
    return 0 if not bad else 1


def cmd_record_spread(args, cfg: Config) -> int:
    """Spread und Tiefe aufzeichnen. Mit --forever als Dauerdienst (Bauplan J: dauerhaft aufzeichnen)."""
    conn = _connect(args, cfg)
    exchange = cfg.require("general.exchange")
    source = _market_data(exchange, conn) if exchange == "bitvavo" else CcxtOrderBook(exchange)
    markets = [m for q in cfg.require("general.quote_candidates") for m in _markets(cfg, q)]
    deadline = time.time() + args.minutes * 60
    failing: set[str] = set()
    while True:
        recorded = 0
        for market in markets:
            try:
                good = record_sample(conn, source, market, depth=args.depth)
                recorded += bool(good)
                if not good:
                    print(f"{market}: leeres oder ungueltiges Orderbuch, uebersprungen")
                if market in failing:
                    failing.discard(market)
                    db.audit(conn, "spread_recording_recovered", {"market": market})
            except Exception as exc:           # Aufzeichnung laeuft weiter; der Ausfall wird einmal je Markt festgehalten
                print(f"{market}: FEHLER {exc}")
                if market not in failing:
                    failing.add(market)
                    db.audit(conn, "spread_recording_failed", {"market": market, "error": str(exc)})
        if recorded:            # Lebenszeichen nur, wenn in dieser Runde mindestens eine gueltige Messung gespeichert wurde
            heartbeat.beat_service(conn, "record-spread")
        if not args.forever and time.time() >= deadline:
            break
        time.sleep(args.interval)
    return cmd_spread_report(args, cfg)


def cmd_spread_report(args, cfg: Config) -> int:
    conn = _connect(args, cfg)
    exchange = cfg.require("general.exchange")
    stats = {}
    for quote in cfg.require("general.quote_candidates"):
        stats[quote] = []
        for market in _markets(cfg, quote):
            s = analyze(conn, exchange, market, taker_fee=cfg.require(f"fees.{quote}.taker"), order_notional=args.notional)
            if s is None:
                print(f"{market}: keine Messwerte")
                continue
            stats[quote].append(s)
            rt = f"{s.round_trip_cost:.4%}" if s.round_trip_cost is not None else "Buch zu duenn"
            print(f"{market}: {s.samples} Messungen, Spread {s.mean_spread:.4%}, Kauf+Verkauf gesamt {rt}")
    stats = {q: v for q, v in stats.items() if len(v) == len(cfg.require("general.coins"))}
    best, costs = compare_quotes(stats)
    for quote, cost in costs.items():
        print(f"Mittlere Gesamtkosten {quote}: {cost:.4%}")
    print(f"Empfehlung: {best}" if best else "Noch keine Empfehlung moeglich (Messwerte fehlen).")
    return 0


def _conn(args, cfg: Config):
    return _connect(args, cfg)


PAPER_RELEASE_KEY = "paper_start_released"


def paper_released(conn) -> str | None:
    """Freigabe des Paper-Betriebs durch einen Menschen (Vorgabe vom 10.12.2026: erst nach bestandener Vollpruefung
    von Phase 3). Ohne sie startet ``trady paper`` ausserhalb von dev nicht, und die 6-Wochen-Frist beginnt nicht."""
    return db.kv_get(conn, PAPER_RELEASE_KEY, account_id=db.DEFAULT_ACCOUNT_ID)


def cmd_paper_release(args, cfg: Config) -> int:
    conn = _conn(args, cfg)
    try:
        require_human(args.actor, "den Paper-Betrieb freigeben")
    except RiskLimitError as exc:
        print(f"Abgelehnt: {exc}")
        return 2
    if not args.reason.strip():
        print("Abgelehnt: Grund fehlt (z. B. Datum und Ergebnis der Vollpruefung).")
        return 2
    db.kv_set(conn, PAPER_RELEASE_KEY, f"{args.actor}: {args.reason}", account_id=db.DEFAULT_ACCOUNT_ID)
    db.audit(conn, "paper_start_released", {"reason": args.reason}, actor=args.actor, account_id=db.DEFAULT_ACCOUNT_ID)
    print("Paper-Betrieb freigegeben. Start mit `trady paper`.")
    return 0


def cmd_paper(args, cfg: Config) -> int:
    """Paper Trading: echte Kurse, virtuelles Geld. Sendet nie eine Order an die Boerse."""
    conn = _conn(args, cfg)
    if cfg.require("general.environment") != "dev" and paper_released(conn) is None:
        print("Paper-Betrieb ist noch nicht freigegeben (erst nach bestandener Vollpruefung von Phase 3). "
              "Freigabe nur durch einen Menschen: trady paper-release --actor admin --reason \"...\"")
        conn.close()
        return 3
    now = _now_ms()
    if args.synthetic:
        source = SyntheticSource(start=now - 400 * 86_400_000, end=now)
        prices = LastClosePrices(CandleStore(conn, full_access="trading"), source.name)
        print("TESTDATEN: Zufallskurse, keine echten Maerkte.")
    else:
        source = _market_data(cfg.require("general.exchange"), conn)
        # Bitvavo: eigener Client fuer Kerzen UND Kurse (Decimal, ein Zaehler fuers Anfragelimit)
        prices = source if isinstance(source, BitvavoPublic) else CcxtPrices(source._client)
    url = os.environ.get("HEALTHCHECK_URL")
    engine, runner = build_paper(conn, cfg, source=source, prices=prices, ping=heartbeat.url_ping(url) if url else None,
                                 agents=False if args.synthetic else None)   # Testdaten: keine Abrufe im Netz
    interval = float(cfg.require("paper.interval_seconds"))
    if args.ticks is None:
        runner.run_forever(interval)
        return 0
    try:
        runner.start()
        for _ in range(args.ticks):
            runner.tick()
        print(status_text(engine))
    finally:
        conn.close()                    # gibt die Sperre gegen einen zweiten Handelsprozess frei
    return 0


def cmd_status(args, cfg: Config) -> int:
    try:
        engine, _ = build_paper(_conn(args, cfg), cfg, read_only=True)     # Status veraendert nichts
    except RiskLimitError:
        print("Der Bot wurde in dieser Umgebung noch nie gestartet: keine Grenzen, keine Positionen.")
        return 0
    print(status_text(engine))
    for row in engine._positions():
        print(f"  {row['strategy']:<24} {row['market']:<10} Menge {row['qty']:.8f} Einstand {row['avg_price']:.4f}")
    return 0


def cmd_kill(args, cfg: Config) -> int:
    """Notabschaltung als eigenes Programm, unabhaengig vom Bot (Bauplan H).

    Stufe Pause: Stopp-Kennzeichen, Einstiegs-Orders storniert, Positionen und Stops bleiben. Stufe Glattstellen: die
    feste Reihenfolge aus H, gegen die Boerse. Laeuft der Bot, gibt er die Warteschlange zwischen zwei Durchlaeufen frei;
    das Kennzeichen setzt er im naechsten Durchlauf ohnehin selbst um."""
    from trady.trading.exchange.paper_venue import PaperVenue
    from trady.trading.killswitch import KillSwitch
    from trady.trading.osm import OrderStateManager

    conn = _conn(args, cfg)
    notifier = Notifier.from_env(conn)
    quote = cfg.require("paper.quote")
    venue = PaperVenue(conn, CostModel.from_config(cfg, quote), mode="paper")
    alert = lambda text: notifier.send("stopp", text)
    osm = OrderStateManager(conn, venue, mode="paper", operator_id=int(cfg.require("live.operator_id")), alert=alert,
                            max_orders_per_minute=int(cfg.require("orders.max_per_minute")))
    ks = KillSwitch(osm, quote=quote, actor=f"{args.actor} (cli)", alert=alert, price=venue.price)
    if args.level == "pause":
        done = ks.pause(args.reason)
        print(f"Pause aktiv. {len(done)} Einstiegs-Orders storniert, Positionen und Stops bleiben.")
        return 0
    result = ks.flatten_until_done(args.reason, max_attempts=args.attempts)
    print(f"Glattstellung: {result.status}. {result.detail}")
    if result.status != "confirmed":
        print("Siehe docs/NOTFALL.md.")
        return 1
    return 0


def cmd_resume(args, cfg: Config) -> int:
    """Hebt Pause oder Glattstellung auf, auf Wunsch auch den Stopp nach 15 % Drawdown. Nur Menschen."""
    from trady.trading.osm import StopFlags
    from trady.trading.risk.rules import RiskState

    conn = _conn(args, cfg)
    try:
        require_human(args.actor, "den Halt aufheben")
    except RiskLimitError as exc:
        print(f"Abgelehnt: {exc}")
        return 2
    StopFlags(conn).set("none", actor=args.actor, reason=args.reason)
    state = RiskState(conn, risk_config.current(conn))
    if state.paused:                    # die Pause bei 10 % Drawdown endet nur hier, durch einen Menschen
        state.release_pause(actor=args.actor, reason=args.reason)
        print("Drawdown-Pause aufgehoben. Sie misst ab jetzt vom aktuellen Stand; der Stopp bei 15 % misst weiter "
              "vom Hoechststand.")
    if state.stopped:
        if not args.risk_stop:
            print(f"Stopp-Kennzeichen aufgehoben. Der Risk Manager bleibt gestoppt ({state.stopped}). "
                  "Aufheben mit --risk-stop.")
            return 0
        state.reset(actor=args.actor, reason=args.reason)
    print("Freigegeben. Der Bot handelt ab der naechsten Kerze wieder.")
    return 0


def cmd_risk_config(args, cfg: Config) -> int:
    """Risikokonfiguration nach V1.1 final B. Jede Aenderung ist eine neue, unveraenderliche Zeile."""
    conn = _conn(args, cfg)
    risk_config.seed(conn, cfg)
    if args.action == "set":
        if not (args.name and args.value is not None and args.actor):
            raise SystemExit("Aufruf: trady risk-config set <grenze> <wert> --actor admin --reason <grund>")
        value = args.value.split(",") if args.name == "risk_block" else args.value
        try:
            risk_config.change(conn, args.name, value, actor=args.actor, reason=args.reason)
        except risk_config.RiskConfigError as exc:
            print(f"Abgelehnt: {exc}")
            return 2
        print(f"Geaendert: {args.name} = {args.value} (durch {args.actor}, im Protokoll vermerkt)")
    for name, value in risk_config.current(conn).to_dict().items():
        print(f"{name:<26} {value}")
    print("Diese Grenzen setzt der Risk Manager im Order-Weg durch (seit Phase 3).")
    return 0


def cmd_risk(args, cfg: Config) -> int:
    conn = _conn(args, cfg)
    seed_limits(conn, cfg)
    if args.action == "set":
        if not (args.pot and args.name and args.value is not None and args.actor):
            raise SystemExit("Aufruf: trady risk set <topf|global> <grenze> <wert> --actor <name>")
        try:
            set_limit(conn, args.pot, args.name, args.value, actor=args.actor)
        except (RiskLimitError, ValueError) as exc:
            print(f"Abgelehnt: {exc}")
            return 2
        print(f"Geaendert: {args.pot}.{args.name} = {args.value} (durch {args.actor}, im Protokoll vermerkt)")
    limits = load_limits(conn)
    print(f"{GLOBAL}: Daten hoechstens {limits.max_data_age_candles} Kerzen alt (sonst kein Einstieg)")
    for pot, p in limits.pots.items():
        print(f"{pot}: Kapitalanteil {p.capital_share:.0%} (Buchhaltung und Anzeige je Strategie)")
    print("Die Risikogrenzen des Order-Wegs (Bauplan V1.1 B) zeigt und aendert `trady risk-config`. Die uebrigen alten "
          "Werte dieser Tabelle steuern den Handel nicht mehr (DECISIONS.md 236).")
    return 0


def cmd_journal(args, cfg: Config) -> int:
    conn = _conn(args, cfg)
    for key, st in sorted(journal_stats(conn, mode=args.mode, group_by=args.group_by).items()):
        print(f"{key:<26} Trades {st['trades']:>4}  Trefferquote {st['win_rate']:.0%}  Ergebnis {st['pnl']:+.2f}  "
              f"Schnitt {st['avg_pct']:+.2%}")
    for row in journal_entries(conn, mode=args.mode, strategy=args.strategy, limit=args.limit):
        print(f"{iso(row['exit_ts'])}  {row['strategy']:<22} {row['market']:<9} {row['pnl']:+9.2f} ({row['pnl_pct']:+.2%})  "
              f"{row['market_phase'] or '-':<10} {row['exit_reason'] or ''}")
    return 0


def watched_services(conn, cfg: Config, only: list[str] | None = None) -> dict[str, float]:
    """Dienste, die der Waechter prueft, mit ihrem erlaubten Hoechstalter in Sekunden.

    Den Handelsprozess ("bot") ausserhalb von dev erst nach der Freigabe des Paper-Betriebs: vorher laeuft er
    nicht, ein Alarm waere Dauerlaerm. ``only`` beschraenkt auf benannte Dienste; ein unbekannter Name ist ein Fehler.
    """
    services = {str(k): float(v) for k, v in cfg.require("monitoring.services").items()}
    if "bot" not in services:
        raise ConfigError("monitoring.services.bot fehlt")
    if any(v <= 0 for v in services.values()):
        raise ConfigError("monitoring.services: Hoechstalter muss positiv sein")
    if cfg.require("general.environment") != "dev" and paper_released(conn) is None:
        services.pop("bot")
    if only:
        unknown = [n for n in only if n not in cfg.require("monitoring.services")]
        if unknown:
            raise ConfigError(f"Unbekannte Dienste: {', '.join(unknown)}")
        services = {n: a for n, a in services.items() if n in only}
    return services


def cmd_watchdog(args, cfg: Config) -> int:
    """Waechter: schlaegt per Telegram Alarm, wenn das Lebenszeichen eines Dienstes ausbleibt."""
    conn = _conn(args, cfg)
    notifier = Notifier.from_env(conn)
    if not (notifier.enabled or args.once or args.no_telegram):
        # Ein Waechter, der niemanden erreicht, taeuscht Sicherheit vor (T2-F01)
        print("Der Waechter braucht Telegram (TELEGRAM_BOT_TOKEN und TELEGRAM_CHAT_ID). Ohne Telegram nur mit "
              "--no-telegram: Alarme stehen dann nur in der Datenbank.")
        return 2

    def tell(kind: str, text: str) -> bool:
        # Ist die Datenbank weg (oft der Grund des Alarms), geht die Meldung direkt an Telegram und ins Log
        if conn.lost:
            return notifier.send_direct(kind, text)
        try:
            return notifier.send(kind, text)
        except Exception:
            if not conn.lost:
                raise
            # Verbindung genau beim Speichern verloren: lieber eine Meldung doppelt als keine
            return notifier.send_direct(kind, text)

    token = os.environ.get("TRADY_HEALTH_TOKEN", "")
    # Eigener Ping-Dienst fuer den Waechter (nicht HEALTHCHECK_URL des Bots: sonst verdeckte er einen Bot-Ausfall).
    # Bleibt der Ping aus, ist der Waechter oder der ganze Server weg.
    ping_url = os.environ.get("WATCHDOG_HEALTHCHECK_URL")
    dogs: dict[str, heartbeat.Watchdog] = {}
    services: dict[str, float] = {}
    while True:
        try:
            services = watched_services(conn, cfg, args.service)
        except Exception:
            if not conn.lost or not services:     # ohne Datenbank gilt die zuletzt gelesene Liste weiter
                raise
        for name, max_age in services.items():
            if name not in dogs:
                if args.url:
                    read = heartbeat.http_age_reader(args.url, token, name)
                elif name == "bot":
                    read = lambda: heartbeat.age_seconds(conn)
                else:
                    read = lambda n=name: heartbeat.service_age(conn, n)
                label = "Der Bot" if name == "bot" else f"Dienst {name}"
                dogs[name] = heartbeat.Watchdog(read, tell, max_age=max_age, name=label)
        results = {name: dogs[name].check() for name in services}
        if conn.lost:
            # Der Waechter ueberlebt einen Ausfall der Datenbank: neu verbinden, sobald sie wieder da ist
            try:
                conn = _conn(args, cfg)
                notifier.conn = conn
            except Exception as exc:
                logging.getLogger("trady").critical("Waechter: Datenbank nicht erreichbar: %s", type(exc).__name__)
        elif ping_url:
            heartbeat.external_ping(conn, heartbeat.url_ping(ping_url), "watchdog_ping_error", "watchdog")
        if args.once:
            for name, alive in results.items():
                print(f"{name}: {'lebt' if alive else 'KEIN LEBENSZEICHEN'}")
            return 0 if all(results.values()) else 1
        time.sleep(args.interval)


def cmd_agents(args, cfg: Config) -> int:
    """Agenten im Schattenmodus: Urteile und API-Kosten pro Tag."""
    conn = _conn(args, cfg)
    for row in conn.execute("SELECT agent, verdict, COUNT(*) AS n FROM agent_evaluations GROUP BY agent, verdict ORDER BY agent, verdict"):
        print(f"{row['agent']:<10} {row['verdict']:<12} {row['n']:>5}")
    for day, cost, calls in daily_costs(conn, args.days):
        print(f"{day}  {cost:8.4f} USD  {calls} Aufrufe")
    return 0


def cmd_dashboard(args, cfg: Config) -> int:
    from trady.apps.dashboard.app import Dashboard, serve

    _connect(args, cfg).close()
    print(f"Dashboard auf http://{args.host}:{args.port} (Anmeldung noetig)")
    serve(Dashboard(db.connect, cfg, secure_cookie=not args.insecure_cookie, synthetic=args.synthetic,
                    health_token=os.environ.get("TRADY_HEALTH_TOKEN") or None), args.host, args.port)
    return 0


def cmd_dashboard_user(args, cfg: Config) -> int:
    """Legt einen Admin an oder setzt sein Passwort neu. Das Passwort kommt aus der Umgebung oder wird abgefragt, nie aus dem Befehl."""
    import getpass

    from trady.apps.dashboard import auth

    password = os.environ.get("TRADY_DASHBOARD_PASSWORD") or getpass.getpass("Passwort (mindestens 12 Zeichen): ")
    conn = _conn(args, cfg)
    try:
        if args.reset:
            auth.set_password(conn, args.username, password)
        else:
            auth.create_user(conn, args.username, password, now=_now_ms())
    except auth.AuthError as exc:
        print(f"Abgelehnt: {exc}")
        return 2
    print(f"Benutzer {args.username} (Rolle admin) {'aktualisiert' if args.reset else 'angelegt'}.")
    return 0


def cmd_proposals(args, cfg: Config) -> int:
    """Vorschlaege des Lernkreislaufs anzeigen, uebernehmen oder verwerfen (nur Menschen)."""
    import json

    from trady.research import proposals as stage2

    conn = _conn(args, cfg)
    if args.action in ("accept", "reject"):
        if args.id is None or not args.actor:
            raise SystemExit("Aufruf: trady proposals accept|reject <nummer> --actor <name>")
        try:
            status = stage2.decide(conn, args.id, accept=args.action == "accept", actor=args.actor, now=_now_ms())
        except (RiskLimitError, ValueError) as exc:
            print(f"Abgelehnt: {exc}")
            return 2
        print(f"Vorschlag {args.id}: {status}. Uebernommene Parameter gelten ab dem naechsten Start des Bots.")
        return 0
    for row in conn.execute("SELECT * FROM proposals ORDER BY id DESC LIMIT 30"):
        result = json.loads(row["result_json"])
        note = result.get("grund") or ("wartet auf Freigabe" if row["status"] == stage2.PASSED else "")
        print(f"{row['id']:>4} {iso(row['ts'])} {row['kind']:<10} {row['strategy']:<22} {row['status']:<12} {row['payload_json'][:90]} {note}")
    return 0


def cmd_reoptimize(args, cfg: Config) -> int:
    from trady.research import proposals as stage2

    conn, store, exchange, markets, cls, guard, common = _setup(args, cfg)
    options: dict[str, list[Any]] = {}
    for item in args.grid:
        key, _, raw = item.partition("=")
        options[key] = [_parse_params([f"{key}={v}"])[key] for v in raw.split(",")]
    dataset = load_dataset(store, exchange, markets, args.timeframe, guard, **_data_args(args, cfg))
    per_day = 86_400_000 // timeframe_ms(args.timeframe)
    pid = stage2.reoptimize(conn, args.strategy, markets, dataset, CostModel.from_config(cfg, args.quote), expand_grid(options),
                            train_bars=args.train_days * per_day, test_bars=args.test_days * per_day, now=_now_ms(),
                            min_trades=common["min_trades"], suspicion=common["suspicion"], ctx=common["ctx"])
    if pid is None:
        print("Kein neuer Vorschlag: die Parameter bleiben, oder ein Vorschlag wird schon geprueft.")
    else:
        row = conn.execute("SELECT status, payload_json FROM proposals WHERE id = ?", (pid,)).fetchone()
        print(f"Vorschlag {pid}: {row['status']} {row['payload_json']}")
    return 0


def cmd_research(args, cfg: Config) -> int:
    """Einfache Research-Funktion: neue Varianten aus vorhandenen Bausteinen rechnen und als Version anmelden."""
    from trady.research import explore

    conn = _connect(args, cfg)
    store, guard = CandleStore(conn), HoldoutGuard(conn, cfg.require("data.holdout_months"))
    area = args.area or cfg.require("research.area")
    limit = min(int(cfg.require("research.max_variants_per_month")), explore.HARD_MAX_PER_MONTH)
    if args.max == 0:
        print(f"Diesen Monat gerechnet: {explore.used_this_month(conn)} von {limit} Varianten.")
        return 0
    quote = cfg.require("venue.quotes")[area]
    args.timeframe = args.timeframe or ("1d" if area == "swing" else "15m")
    exchange = "synthetic" if args.synthetic else (args.exchange or cfg.require("general.exchange"))
    markets = _markets(cfg, quote)
    dataset = load_dataset(store, exchange, markets, args.timeframe, guard, **_data_args(args, cfg))
    fx = _fx(cfg, store, exchange, quote, args.timeframe, dataset.end, dataset.start)
    per_day = 86_400_000 // timeframe_ms(args.timeframe)
    out = explore.explore(
        conn, dataset, CostModel.from_config(cfg, quote), dict(cfg.require("research.blocks")),
        train_bars=(args.train_days or cfg.require("research.train_days")) * per_day,
        test_bars=(args.test_days or cfg.require("research.test_days")) * per_day,
        addons=list(cfg.require("research.addons")), area=area, max_new=args.max, max_per_month=limit, fx=fx,
        initial_capital=cfg.require("backtest.initial_capital_eur"), min_trades=cfg.require(f"backtest.min_trades_{area}"),
        ctx=RunContext.from_config(cfg))
    for o in out:
        print(o.render())
    if not out:
        print("Keine neue Variante: alle Kombinationen aus der Konfiguration sind schon gerechnet.")
    print(f"\nDiesen Monat gerechnet: {explore.used_this_month(conn)} von {limit} Varianten. Jede zaehlt im Versuchszaehler.")
    print("Weiter mit einer Version: trady validate <Version>. Statistische Ergebnisse sind Evidenz, kein Beweis.")
    return 0


def cmd_research_jobs(args, cfg: Config) -> int:
    """Research-Prozess: Abgleich Paper gegen Backtest, Vorwaertstests, Neu-Optimierung. Sendet nie eine Order."""
    from trady.research.jobs import ResearchJobs

    exchange = "synthetic" if args.synthetic else cfg.require("general.exchange")
    jobs = ResearchJobs(_conn(args, cfg), cfg, exchange)
    if args.once:
        jobs.tick()
        return 0
    jobs.run_forever()
    return 0


def _backup_dest(args) -> Path:
    dest = args.dest or os.environ.get("TRADY_BACKUP_DIR")
    if not dest:
        raise ConfigError("Zielordner fehlt: --dest oder TRADY_BACKUP_DIR (Speicher ausserhalb des Servers).")
    return Path(dest)


def cmd_backup(args, cfg: Config) -> int:
    """Taegliche Sicherung: verschluesselt sichern, in eine leere Pruefdatenbank wiederherstellen, vergleichen."""
    conn = _conn(args, cfg)
    notifier = Notifier.from_env(conn)
    environment = cfg.require("general.environment")
    url = db.database_url()
    try:
        key = backup.load_key()
        dest = _backup_dest(args)
        verify_url = backup.reset_verify_db(url, cfg.require("backup.verify_database"))
        res = backup.backup(url, dest, environment, key, now=datetime.now(timezone.utc), verify_url=verify_url,
                            keep=int(cfg.require("backup.keep")))
    except Exception as exc:
        # JEDER Fehler wird gemeldet und protokolliert (T2-F02), auch einer der Datenbank oder eines Hilfsprogramms.
        # Der Text geht nie mit Passwort oder Adresse hinaus.
        known = isinstance(exc, (backup.BackupError, ConfigError, OSError))
        text = backup._scrub(str(exc).splitlines()[0] if str(exc) else type(exc).__name__, url)[:500]
        text = text if known else f"{type(exc).__name__}: {text}"
        try:
            conn.rollback()
            db.audit(conn, "backup_failed", {"error": text})
            notifier.send("alarm", f"Sicherung fehlgeschlagen: {text}")
        except Exception:
            if not conn.lost:
                raise
            notifier.send_direct("alarm", f"Sicherung fehlgeschlagen (Datenbank nicht erreichbar): {text}")
        print(f"FEHLER: Sicherung fehlgeschlagen: {text}", file=sys.stderr)
        return 1
    db.audit(conn, "backup_done", {"file": res.file.name, "size": res.size, "sha256": res.sha256,
                                   "tables": len(res.rows), "removed": [p.name for p in res.removed]})
    heartbeat.beat_service(conn, "backup")
    print(f"Sicherung {res.file.name}: {res.size} Byte, {len(res.rows)} Tabellen, "
          f"Wiederherstellung geprueft. Entfernt: {len(res.removed) // 2} alte Sicherung(en).")
    return 0


def cmd_backup_restore(args, cfg: Config) -> int:
    """Sicherung in eine LEERE Datenbank wiederherstellen (Ziel: TRADY_RESTORE_URL). Ueberschreibt nie."""
    target = os.environ.get("TRADY_RESTORE_URL")
    if not target:
        raise ConfigError("TRADY_RESTORE_URL fehlt: Adresse einer neuen, leeren Datenbank.")
    file = Path(args.file)
    try:
        rows = backup.restore(file, file.with_name(file.name + ".json"), target, backup.load_key())
    except backup.BackupError as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        return 1
    print(f"Wiederhergestellt: {len(rows)} Tabellen, Zeilenzahlen wie im Manifest. Danach die Dienste auf die neue "
          "Datenbank umstellen (TRADY_DATABASE_URL).")
    return 0


def cmd_backup_key(args, cfg: Config) -> int:
    """Neuen Schluessel ausgeben, einmal, zum Eintragen als Secret TRADY_BACKUP_KEY. Wird nirgends gespeichert."""
    print(backup.new_key())
    print("Als Secret TRADY_BACKUP_KEY eintragen UND an einem zweiten Ort sicher aufbewahren: "
          "ohne ihn ist keine Sicherung lesbar.", file=sys.stderr)
    return 0


def cmd_db(args, cfg: Config) -> int:
    """Schema anlegen oder auf den neuesten Stand bringen (Alembic)."""
    if args.action == "upgrade":
        db.upgrade()
    conn = db.connect()
    print(f"Datenbank bereit: Umgebung {conn.environment}, Schema {db.SCHEMA_HEAD}")
    _apply_retired(conn)
    return 0


def _apply_retired(conn) -> None:
    """Versionen stillgelegter Familien (core/retired.py) im Register auf Retired setzen."""
    for vid in registry.apply_retired_families(conn):
        print(f"Version {vid}: Familie stillgelegt, Status jetzt retired ({registry.retired_reason_of(conn, vid)})")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trady", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--synthetic", action="store_true", help="Testdaten statt Boerse (nur Umgebung dev)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("strategies", help="Steckbriefe aller Strategien").set_defaults(func=cmd_strategies)

    p = sub.add_parser("db", help="Datenbank-Schema anlegen/aktualisieren oder pruefen")
    p.add_argument("action", choices=["upgrade", "status"])
    p.set_defaults(func=cmd_db)

    p = sub.add_parser("download", help="Historie laden und pruefen")
    p.add_argument("--timeframes", nargs="*")
    p.add_argument("--quotes", nargs="*")
    p.add_argument("--years", type=float)
    p.add_argument("--refresh-days", type=float, help="so viele letzte Tage erneut laden (verspaetete Kerzen nachtragen)")
    p.set_defaults(func=cmd_download)

    p = sub.add_parser("backtest", help="Strategie auf den Entwicklungsdaten pruefen")
    p.add_argument("strategy")
    p.add_argument("--exchange", choices=["bitvavo", "kraken"], help="Datenquelle; kraken = Forschungsdaten (nur Euro-Paare)")
    p.add_argument("--quote", default="EUR")
    p.add_argument("--timeframe", default="1d")
    p.add_argument("--start", metavar="JJJJ-MM-TT", help="Daten erst ab diesem Tag verwenden (UTC)")
    p.add_argument("--coins", nargs="*")
    p.add_argument("-p", "--param", action="append", default=[], metavar="name=wert")
    p.add_argument("--vol-filter", action="store_true", help="Volatilitaetsfilter dazuschalten")
    p.set_defaults(func=cmd_backtest)

    p = sub.add_parser("walkforward", help="Walk-Forward: nur ungesehene Abschnitte zaehlen")
    p.add_argument("strategy")
    p.add_argument("--exchange", choices=["bitvavo", "kraken"], help="Datenquelle; kraken = Forschungsdaten (nur Euro-Paare)")
    p.add_argument("--quote", default="EUR")
    p.add_argument("--timeframe", default="1d")
    p.add_argument("--start", metavar="JJJJ-MM-TT", help="Daten erst ab diesem Tag verwenden (UTC)")
    p.add_argument("--coins", nargs="*")
    p.add_argument("-g", "--grid", action="append", default=[], metavar="name=w1,w2",
                   help="Werte zur Auswahl je Parameter (insgesamt hoechstens 12 Kombinationen)")
    p.add_argument("--train-days", type=int, default=730)
    p.add_argument("--test-days", type=int, default=180)
    p.add_argument("--vol-filter", action="store_true")
    p.set_defaults(func=cmd_walkforward)

    p = sub.add_parser("register", help="Strategie eines gespeicherten Laufs als Version im Register anmelden")
    p.add_argument("run_id", type=int)
    p.set_defaults(func=cmd_register)

    p = sub.add_parser("versions", help="Strategie-Register: Versionen mit Status")
    p.add_argument("--family")
    p.set_defaults(func=cmd_versions)

    p = sub.add_parser("validate", help="Freigabe-Pruefprogramm: zehn Kriterien fuer Validation -> Challenger")
    p.add_argument("version", type=int)
    p.add_argument("--start", metavar="JJJJ-MM-TT", help="Entwicklungsdaten erst ab diesem Tag (UTC)")
    p.add_argument("--venue-start", metavar="JJJJ-MM-TT", help="Daten des Handelsmarktes erst ab diesem Tag (UTC)")
    p.add_argument("--train-days", type=int, default=730)
    p.add_argument("--test-days", type=int, default=180)
    p.add_argument("--refresh", action="store_true",
                   help="nur die Punkte 9 und 10 nachziehen (nach Abschlusspruefung oder geschlossenen Einwaenden)")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("final-exam", help="Abschlusspruefung einer Version auf dem unberuehrten Datensatz (einmalig)")
    p.add_argument("version", type=int)
    p.add_argument("--confirm-once", action="store_true")
    p.set_defaults(func=cmd_final_exam)

    p = sub.add_parser("status-set", help="Status einer Version setzen (approved und champion nur durch dich)")
    p.add_argument("version", type=int)
    p.add_argument("status", choices=registry.STATUSES)
    p.add_argument("--reason", required=True)
    p.add_argument("--actor", default="system")
    p.add_argument("--approved-by")
    p.add_argument("--confirm-conditions", action="store_true",
                   help="der Nutzer bestaetigt, dass die Auflagen des Pruefprogramms erfuellt sind (nur fuer approved)")
    p.set_defaults(func=cmd_status_set)

    p = sub.add_parser("critic", help="Critic-Berichte einer Version; Einwand schliessen nur mit --actor admin")
    p.add_argument("version", type=int)
    p.add_argument("--close", nargs=2, type=int, metavar=("BERICHT", "NR"))
    p.add_argument("--actor", default="system")
    p.add_argument("--reason")
    p.set_defaults(func=cmd_critic)

    p = sub.add_parser("cost-check", help="Kostenregel (15 %% des Trade-Risikos) je Strategie und Markt nachrechnen")
    p.add_argument("--quotes", nargs="*", default=["EUR", "USDC"])
    p.add_argument("--area", choices=["swing", "daytrading"])
    p.set_defaults(func=cmd_cost_check)

    p = sub.add_parser("rerun", help="Gespeicherten Backtest-Lauf wiederholen und Ergebnis vergleichen")
    p.add_argument("run_id", type=int)
    p.set_defaults(func=cmd_rerun)

    p = sub.add_parser("engine-check", help="Kontrolltests der Backtest-Engine (Pflicht vor jeder Freigabe)")
    p.add_argument("--quote", default="EUR")
    p.add_argument("--runs", type=int, default=200, help="Zahl der Zufallslaeufe")
    p.set_defaults(func=cmd_engine_check)

    p = sub.add_parser("runs", help="Gespeicherte Backtest-Laeufe auflisten")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_runs)

    p = sub.add_parser("kraken-import", help="Krakens Kerzen-Archiv als Forschungsdaten uebernehmen")
    p.add_argument("--zip", required=True, help="zusammengesetztes Archiv (Kraken_OHLCVT_Full.zip)")
    p.add_argument("--sha256", required=True, help="von Kraken veroeffentlichte Pruefsumme des Archivs")
    p.add_argument("--dest", required=True, help="Ordner fuer die unveraenderten Dateien")
    p.set_defaults(func=cmd_kraken_import)

    p = sub.add_parser("research", help="Einfache Research-Funktion: Varianten aus vorhandenen Bausteinen (hoechstens 20 je Monat)")
    p.add_argument("--max", type=int, default=1, help="so viele neue Varianten rechnen (0: nur den Monatsstand zeigen)")
    p.add_argument("--area", choices=["swing", "daytrading"])
    p.add_argument("--exchange", choices=["bitvavo", "kraken"], help="Datenquelle; kraken = Forschungsdaten (nur Euro-Paare)")
    p.add_argument("--timeframe")
    p.add_argument("--start", metavar="JJJJ-MM-TT", help="Daten erst ab diesem Tag verwenden (UTC)")
    p.add_argument("--train-days", type=int)
    p.add_argument("--test-days", type=int)
    p.set_defaults(func=cmd_research)

    p = sub.add_parser("kraken-fetch", help="Krakens Kerzen-Archiv herunterladen und die Teile pruefen")
    p.add_argument("--dest", required=True, help="Ordner fuer Teile und zusammengesetztes Archiv (rund 20 GB frei)")
    p.set_defaults(func=cmd_kraken_fetch)

    p = sub.add_parser("kraken-sample", help="Stichprobe: Archiv gegen Krakens Handelshistorie")
    p.add_argument("--days", type=int, default=3)
    p.add_argument("--seed", type=int, default=1)
    p.set_defaults(func=cmd_kraken_sample)

    p = sub.add_parser("record-spread", help="Spread und Orderbuchtiefe aufzeichnen")
    p.add_argument("--minutes", type=float, default=0, help="Dauer (0 = eine Messung)")
    p.add_argument("--interval", type=float, default=60, help="Sekunden zwischen Messungen")
    p.add_argument("--notional", type=float, default=250.0)
    p.add_argument("--depth", type=int, default=25, help="Zahl der Preisstufen je Seite")
    p.add_argument("--forever", action="store_true", help="Dauerdienst: laeuft, bis er beendet wird")
    p.set_defaults(func=cmd_record_spread)

    p = sub.add_parser("spread-report", help="USDC gegen Euro: Gesamtkosten vergleichen")
    p.add_argument("--notional", type=float, default=250.0)
    p.set_defaults(func=cmd_spread_report)

    p = sub.add_parser("paper", help="Paper Trading als Dauerschleife (virtuelles Geld)")
    p.add_argument("--ticks", type=int, help="nur so viele Durchlaeufe, dann Status ausgeben (zum Testen)")
    p.set_defaults(func=cmd_paper)

    sub.add_parser("status", help="Kapital, Positionen, Stopps, Lebenszeichen").set_defaults(func=cmd_status)

    p = sub.add_parser("kill", help="Notabschaltung: Pause oder Glattstellen (eigenes Programm, unabhaengig vom Bot)")
    p.add_argument("level", nargs="?", choices=["pause", "flatten"], default="flatten")
    p.add_argument("--reason", default="Notabschaltung per Kommandozeile")
    p.add_argument("--actor", default="admin")
    p.add_argument("--attempts", type=int, default=8)
    p.set_defaults(func=cmd_kill)

    p = sub.add_parser("paper-release", help="Paper-Betrieb freigeben (nur Menschen, nach bestandener Vollpruefung)")
    p.add_argument("--actor", required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_paper_release)

    p = sub.add_parser("resume", help="Betrieb nach Notabschaltung oder Halt wieder freigeben (nur Menschen)")
    p.add_argument("--actor", required=True)
    p.add_argument("--reason", default="Freigabe nach Pruefung")
    p.add_argument("--risk-stop", action="store_true", help="auch den Stopp nach 15 %% Drawdown aufheben")
    p.set_defaults(func=cmd_resume)

    p = sub.add_parser("risk", help="Risikogrenzen anzeigen oder aendern (Aenderung nur mit --actor)")
    p.add_argument("action", choices=["show", "set"])
    p.add_argument("pot", nargs="?")
    p.add_argument("name", nargs="?")
    p.add_argument("value", nargs="?")
    p.add_argument("--actor")
    p.set_defaults(func=cmd_risk)

    p = sub.add_parser("risk-config", help="Risikokonfiguration V1.1 (Abschnitt B) anzeigen oder aendern (nur --actor admin, mit Grund)")
    p.add_argument("action", choices=["show", "set"])
    p.add_argument("name", nargs="?")
    p.add_argument("value", nargs="?")
    p.add_argument("--actor")
    p.add_argument("--reason", default="")
    p.set_defaults(func=cmd_risk_config)

    p = sub.add_parser("journal", help="Trade-Tagebuch und Auswertung")
    p.add_argument("--mode", default="paper")
    p.add_argument("--strategy")
    p.add_argument("--group-by", default="strategy", choices=["strategy", "market_phase", "market"])
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_journal)

    p = sub.add_parser("agents", help="Agenten im Schattenmodus: Urteile und API-Kosten")
    p.add_argument("--days", type=int, default=14)
    p.set_defaults(func=cmd_agents)

    p = sub.add_parser("dashboard", help="Dashboard starten (Anmeldung noetig)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--insecure-cookie", action="store_true", help="nur fuer lokale Tests ohne HTTPS")
    p.set_defaults(func=cmd_dashboard)

    p = sub.add_parser("dashboard-user", help="Admin fuer das Dashboard anlegen")
    p.add_argument("username")
    p.add_argument("--reset", action="store_true", help="Passwort eines vorhandenen Benutzers neu setzen")
    p.set_defaults(func=cmd_dashboard_user)

    p = sub.add_parser("proposals", help="Vorschlaege des Lernkreislaufs (Freigabe nur durch Menschen)")
    p.add_argument("action", nargs="?", default="list", choices=["list", "accept", "reject"])
    p.add_argument("id", nargs="?", type=int)
    p.add_argument("--actor")
    p.set_defaults(func=cmd_proposals)

    p = sub.add_parser("reoptimize", help="Parameter per Walk-Forward nachjustieren: erzeugt nur einen Vorschlag")
    p.add_argument("strategy")
    p.add_argument("--quote", default="EUR")
    p.add_argument("--timeframe", default="1d")
    p.add_argument("--start", metavar="JJJJ-MM-TT", help="Daten erst ab diesem Tag verwenden (UTC)")
    p.add_argument("--coins", nargs="*")
    p.add_argument("-g", "--grid", action="append", default=[], metavar="name=w1,w2", required=True)
    p.add_argument("--train-days", type=int, default=730)
    p.add_argument("--test-days", type=int, default=180)
    p.set_defaults(func=cmd_reoptimize)

    p = sub.add_parser("research-jobs", help="Research-Prozess (eigener Dienst neben dem Bot)")
    p.add_argument("--once", action="store_true")
    p.set_defaults(func=cmd_research_jobs)

    p = sub.add_parser("backup", help="Taegliche Sicherung: verschluesseln, wiederherstellen pruefen, alte aufraeumen")
    p.add_argument("--dest", help="Zielordner ausserhalb des Servers (sonst TRADY_BACKUP_DIR)")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("backup-restore", help="Sicherung in eine leere Datenbank (TRADY_RESTORE_URL) wiederherstellen")
    p.add_argument("file", help="Datei trady-<umgebung>-<zeit>.dump.enc (Manifest daneben)")
    p.set_defaults(func=cmd_backup_restore)

    p = sub.add_parser("backup-key", help="Neuen Schluessel fuer TRADY_BACKUP_KEY erzeugen")
    p.set_defaults(func=cmd_backup_key)

    p = sub.add_parser("watchdog", help="Waechter: Alarm, wenn sich ein Dienst nicht mehr meldet")
    p.add_argument("--url", help="/health-Adresse des Dashboards (fuer einen Waechter auf einem anderen Rechner)")
    p.add_argument("--service", action="append", help="nur diesen Dienst pruefen (mehrfach moeglich); ohne: alle")
    p.add_argument("--no-telegram", action="store_true", help="ohne Telegram laufen (Alarme nur in der Datenbank)")
    p.add_argument("--interval", type=float, default=60)
    p.add_argument("--once", action="store_true")
    p.set_defaults(func=cmd_watchdog)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args, load_config())
    except (ConfigError, db.DatabaseError) as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        return 3
    except (DataQualityError, HoldoutError, registry.RegistryError, RiskLimitError, TooLittleData, ExploreError) as exc:
        # kein Backtest auf untauglichen oder gesperrten Daten, kein Statuswechsel gegen die Regeln des Registers
        print(f"ABGELEHNT: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
