"""Runde 3: eigene Versuche zu P3-N01, P3-N02, der Sperre fuer Limit-Strategien und den geaenderten Zeilen.
Aufruf im Checkout: .venv/bin/python -m pytest -p tests.conftest -p no:cacheprovider -s -q <Datei> --rootdir=$PWD
Vergleich mit dem Stand von Runde 2: PYTHONPATH=<base>/src (0fbea96)."""
from decimal import Decimal as D

import pytest

import tests.test_trading as T
from tests.conftest import DAY, HOUR, make_candles
from trady.core import db
from trady.core.models import OrderType, Side, Signal
from trady.trading.exchange.base import MarketInfo
from trady.trading.exchange.venue import VenueTimeout
from trady.trading.osm import OrderSpec

M, E = "BTC/EUR", "ETH/EUR"


def day(engine, c, *, open_=True, close=True):
    if open_:
        engine.clock.t = c.ts / 1000
        engine.on_open("1d", c.ts, {M: c.open})
    if close:
        engine.clock.t = (c.ts + DAY) / 1000
        engine.on_close("1d", c.ts, {M: c})


def daily(script, **kw):
    conn, engine = T.setup(**kw)
    engine.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    return conn, engine


def orders(conn):
    return [(r["id"], r["purpose"], r["state"]) for r in conn.execute("SELECT id, purpose, state FROM osm_orders ORDER BY id")]


def stops(engine, market=M):
    down, engine.venue.down = engine.venue.down, False          # nur ansehen, auch wenn die Boerse "weg" ist
    try:
        return [o for o in engine.venue.open_orders(market) if o.order_type == "stopLoss"]
    finally:
        engine.venue.down = down


def lose_stops(engine, times):
    real, left = engine.venue.place, {"n": times}

    def place(market, side, order_type, **kw):
        if order_type == "stopLoss" and left["n"] > 0:
            left["n"] -= 1
            raise VenueTimeout("Zeitueberschreitung (Anfrage nicht angekommen)")
        return real(market, side, order_type, **kw)

    engine.venue.place = place
    return left


def minutes(engine, c, n, *, every=60):
    """n Abgleiche im Abstand ``every`` Sekunden; wartet eine Order, ruft der Runner on_open (wie in Runde 2)."""
    for _ in range(n):
        engine.clock.t += every
        engine.reconcile()
        if engine.has_pending_market_orders("1d"):
            engine.on_open("1d", c.ts, {M: c.open})


def show(engine, conn, label):
    print(f"  {label}: Orders {orders(conn)} | Positionen {[(p['market'], str(p['qty'])) for p in engine._positions()]}"
          f" | Stops an der Boerse {len(stops(engine))} | Kennzeichen {engine.osm.flags.level()}")


def alerts(engine, start=0):
    for k, t in engine.alerts[start:]:
        if k != "trade":
            print("     ", k, "|", t[:230])


# --- P3-N01 -----------------------------------------------------------------------------------------------------

def test_n01_counter_is_per_position_and_survives_a_replaced_stop():
    """Position 1: zwei verlorene Stops -> Verkauf, Pause. Freigabe. Position 2 im selben Markt: ein verlorener Stop
    -> neu gesetzt (Zaehler beginnt neu). Danach noch ein verlorener Stop nach einem angenommenen: wieder nur 1."""
    cs = make_candles([100] * 12)
    conn, engine = daily({0: [Signal(M, 1.0)], 3: [Signal(M, 0.0)], 4: [Signal(M, 1.0)]})
    day(engine, cs[0])
    left = lose_stops(engine, 2)
    day(engine, cs[1], close=False)
    minutes(engine, cs[1], 5)
    show(engine, conn, "\nPosition 1 nach zwei verlorenen Stops")
    assert engine._positions() == [] and engine.osm.flags.level() == "pause"
    engine.resume("admin", "geprueft")
    day(engine, cs[1], open_=False)
    for c in cs[2:5]:
        day(engine, c)
    left["n"] = 1
    day(engine, cs[5], close=False)                        # Position 2, Stop geht einmal verloren
    show(engine, conn, "Position 2 nach dem Kauf")
    minutes(engine, cs[5], 3)
    show(engine, conn, "Position 2 nach 3 Abgleichen")
    (pos,) = engine._positions()
    assert len(stops(engine)) == 1 and stops(engine)[0].amount == pos["qty"] and engine.osm.flags.level() == "none"
    # der angenommene Stop verschwindet spaeter nicht; ein weiterer Verlust nach einem angenommenen Stop zaehlt wieder 1
    print("  verlorene Stops in Folge laut _lost_stops:", engine._lost_stops(pos))
    assert engine._lost_stops(pos) == 0
    print("  Protokoll stop_resent:", T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'stop_resent'"),
          "| stop_rejected:", T.count(conn, "SELECT COUNT(*) FROM audit_log WHERE event = 'stop_rejected'"))
    alerts(engine)


def test_n01_lost_then_really_rejected_is_reported_as_a_rejection():
    """Erster Stop geht verloren, der zweite wird von der Boerse wirklich abgelehnt (Mindestwert)."""
    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]}, info={M: MarketInfo(M, min_notional="45")})
    day(engine, cs[0])
    lose_stops(engine, 1)
    day(engine, cs[1], close=False)
    minutes(engine, cs[1], 4)
    show(engine, conn, "\nverloren, dann abgelehnt")
    alerts(engine)
    assert engine._positions() == [] and engine.osm.flags.level() == "pause"
    assert [s for _, p, s in orders(conn) if p == "stop"] == ["rejected", "rejected"]
    assert any("von der Boerse abgelehnt" in t for _, t in engine.alerts)


def test_n01_no_loop_and_no_flood_when_everything_keeps_timing_out():
    """Jeder Stop geht verloren, 3 Stunden lang Abgleich jede Minute (Tageskerze): wie viele Stops, Verkaeufe, Meldungen?"""
    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    lose_stops(engine, 10_000)
    day(engine, cs[1], close=False)
    n0 = len(engine.alerts)
    minutes(engine, cs[1], 180)
    kinds = {}
    for _, p, s in orders(conn):
        kinds[(p, s)] = kinds.get((p, s), 0) + 1
    print("\nOrders nach 180 Abgleichen:", kinds)
    texts = {}
    for k, t in engine.alerts[n0:]:
        texts[t[:70]] = texts.get(t[:70], 0) + 1
    print("Meldungen:", texts)
    assert kinds.get(("stop", "rejected")) == 2 and engine._positions() == []


def test_n01_stop_lost_during_flatten_level_and_pause():
    """Geht der Stop in der Pause verloren, wird er trotzdem neu gesetzt (Stops laufen in jeder Pause)."""
    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    lose_stops(engine, 1)
    day(engine, cs[1], close=False)
    engine.osm.flags.set("pause", actor="admin", reason="Test")
    minutes(engine, cs[1], 3)
    show(engine, conn, "\nPause, ein verlorener Stop")
    assert len(stops(engine)) == 1 and len(engine._positions()) == 1


# --- P3-N02 und die Freigabe ---------------------------------------------------------------------------------------

def test_release_keeps_waiting_stop_with_position_and_waiting_exit():
    """StopFlags.set('none'): was bleibt, was geht? Wartender Stop MIT Position, wartender Ausstieg, wartender
    Einstieg; Orders eines zweiten Kontos."""
    cs = make_candles([100] * 8)
    conn, engine = daily({0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]})
    day(engine, cs[0])
    engine.venue.down = True
    day(engine, cs[1], close=False)                        # Kauf nicht sendbar: Einstieg wartet
    show(engine, conn, "\nBoerse weg, Einstieg wartet")
    engine.venue.down = False
    day(engine, cs[1], close=False)                        # Kauf
    engine.venue.fail_next("place", "unavailable")
    # Stop storniert und neu nicht sendbar -> wartender Stop mit Position
    (stop,) = [o for o in orders(conn) if o[1] == "stop"]
    engine.osm.cancel(stop[0])
    engine.clock.t += 60
    engine.reconcile()
    show(engine, conn, "Stop wartet (created) mit Position")
    waiting_stop = [o for o in orders(conn) if o[1:] == ("stop", "created")]
    assert waiting_stop
    # zweites Konto mit einer wartenden flatten-Order
    other = engine.osm.submit(OrderSpec("scripted", E, Side.SELL, "market", "exit", "x1", qty=D("0.1")))
    engine.osm.flags.set("pause", actor="admin", reason="Test")
    engine.resume("admin", "geprueft")
    show(engine, conn, "nach der Freigabe")
    st = dict((i, s) for i, _, s in orders(conn))
    assert st[waiting_stop[0][0]] == "created"             # Stop mit Position bleibt
    assert st[other] == "created"                          # wartender Ausstieg bleibt
    engine.clock.t += 60
    engine.reconcile()
    show(engine, conn, "ein Abgleich spaeter")
    assert len(stops(engine)) == 1


def test_release_while_the_protective_sale_waits_leaves_the_position_without_stop_until_the_next_candle():
    """P3-F03 + Freigabe (neu seit bd53114): Stop wirklich abgelehnt, Boerse kurz nicht erreichbar, der Schutzverkauf
    wartet. Der Nutzer folgt der Meldung ('Freigabe mit trady resume') 5 Minuten nach Kerzenbeginn. Boerse wieder da.
    Was passiert bis zum Kerzenschluss (Tageskerze)?"""
    cs = make_candles([100, 100, 100, 70, 70, 70])
    conn, engine = daily({0: [Signal(M, 1.0)]}, info={M: MarketInfo(M, min_notional="45")})
    day(engine, cs[0])
    day(engine, cs[1], close=False)                        # Kauf; Stop abgelehnt (Mindestwert)
    engine.venue.down = True
    minutes(engine, cs[1], 2)                              # Schutzverkauf angelegt, nicht sendbar
    show(engine, conn, "\n+2 min, Boerse nicht erreichbar")
    alerts(engine)
    n0 = len(engine.alerts)
    engine.clock.t += 180
    engine.resume("admin", "geprueft")                     # +5 min: Freigabe
    show(engine, conn, "+5 min, nach der Freigabe")
    engine.venue.down = False                              # Boerse wieder da
    minutes(engine, cs[1], 60)                             # eine Stunde Abgleich jede Minute
    show(engine, conn, "+65 min, Boerse laengst wieder da")
    minutes(engine, cs[1], 22, every=3600)                 # bis kurz vor Kerzenschluss
    show(engine, conn, "+23 h")
    print("  Meldungen seit der Freigabe:")
    alerts(engine, n0)
    unprotected = bool(engine._positions()) and not stops(engine) and not [o for o in orders(conn) if o[2] == "created"]
    print("  Position ohne Stop und ohne wartenden Verkauf, Kennzeichen none:", unprotected)
    day(engine, cs[1], open_=False)
    day(engine, cs[2])
    day(engine, cs[3], close=False)
    show(engine, conn, "naechste Kerzen")
    print("  Tagebuch:", [(r["exit_reason"], str(r["exit_price"]), str(round(r["pnl"], 4))) for r in conn.execute("SELECT * FROM journal ORDER BY id")])


def test_no_release_the_protective_sale_goes_out_when_the_exchange_is_back():
    """Gegenprobe ohne Freigabe: derselbe Ablauf."""
    cs = make_candles([100, 100, 100, 70, 70, 70])
    conn, engine = daily({0: [Signal(M, 1.0)]}, info={M: MarketInfo(M, min_notional="45")})
    day(engine, cs[0])
    day(engine, cs[1], close=False)
    engine.venue.down = True
    minutes(engine, cs[1], 2)
    engine.clock.t += 180
    engine.venue.down = False
    minutes(engine, cs[1], 2)
    show(engine, conn, "\nohne Freigabe, 2 Abgleiche nach Rueckkehr der Boerse")
    assert engine._positions() == []


def test_two_lost_stops_then_release_while_sale_waits():
    """Dasselbe nach zwei verlorenen Stops (P3-N01): Verkauf wartet (Markt nicht erreichbar), Freigabe."""
    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    lose_stops(engine, 2)
    day(engine, cs[1], close=False)
    minutes(engine, cs[1], 1)                              # erster Stop: nie angekommen, zweiter gesendet -> unbekannt
    engine.venue.down_for_sales = True
    real = engine.venue.place

    def place(market, side, order_type, **kw):
        from trady.trading.exchange.venue import VenueUnavailable
        if order_type == "market" and side is Side.SELL and engine.venue.down_for_sales:
            raise VenueUnavailable("nicht erreichbar")
        return real(market, side, order_type, **kw)

    engine.venue.place = place
    minutes(engine, cs[1], 3)
    show(engine, conn, "\nzwei verlorene Stops, Verkauf wartet")
    engine.resume("admin", "geprueft")
    engine.venue.down_for_sales = False
    minutes(engine, cs[1], 30)
    show(engine, conn, "30 min nach Freigabe und Rueckkehr")
    alerts(engine)


def test_flatten_does_not_discard_what_it_needs():
    """Glattstellung mit zwei Strategien im selben Markt und einem wartenden Schutzverkauf: wird alles verkauft,
    bleibt nichts liegen? Und: Glattstellung unvollstaendig (Verkauf scheitert) -> Stop wieder da, bleibt er?"""
    cs = make_candles([100] * 6)
    conn, engine = T.setup()
    engine.add_strategy(T.Scripted([M], {0: [Signal(M, 0.5)]}, name="a"), timeframe="1d", capital=D(500))
    engine.add_strategy(T.Scripted([M], {0: [Signal(M, 0.5)]}, name="b"), timeframe="1d", capital=D(500))
    engine.set_reserve("EUR", D(0))
    day(engine, cs[0])
    day(engine, cs[1])
    show(engine, conn, "\nzwei Strategien")
    engine.venue.fail_next("place", "reject")              # Verkauf der Glattstellung scheitert einmal
    r1 = engine.flatten("Test", actor="admin")
    show(engine, conn, f"Glattstellung 1: {r1}")
    assert len(engine._positions()) >= 1 and len(stops(engine)) >= 1      # Restposition hat einen Stop
    engine.clock.t += 15
    r2 = engine.flatten("Test 2", actor="admin")
    show(engine, conn, f"Glattstellung 2: {r2}")
    assert r2 == "confirmed" and engine._positions() == []
    assert not [o for o in orders(conn) if o[2] == "created"]


def test_reconcile_never_sends_flatten_orders_of_a_running_flatten_and_readonly_sends_nothing():
    """Abgleich waehrend Kennzeichen flatten: eine wartende flatten-Order bleibt liegen. read_only: _ensure_stops und
    process laufen nicht."""
    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    day(engine, cs[1])
    engine.osm.flags.set("flatten", actor="admin", reason="Test")
    oid = engine.osm.submit(OrderSpec("scripted", M, Side.SELL, "market", "flatten", "run99-scripted", qty=D("0.1")))
    engine.clock.t += 60
    engine.reconcile()
    state = conn.execute("SELECT state FROM osm_orders WHERE id = ?", (oid,)).fetchone()[0]
    print("\nflatten-Order waehrend Kennzeichen flatten nach dem Abgleich:", state)
    assert state == "created"
    ro = T.build(db.connect())
    ro.read_only = True
    ro.slots = engine.slots
    before = orders(conn)
    ro.reconcile()
    assert orders(conn) == before
    print("read_only-Abgleich: nichts gesendet")


# --- Sperre fuer Limit-Strategien --------------------------------------------------------------------------------

def test_limit_lock_every_way_in(conn):
    from trady.core.strategies.regime_gate import RegimeGate
    from trady.core.strategies.vol_filter import VolatilityFilter

    engine = T.build(conn)
    cases = {
        "direkt": lambda: T.SmaTrend(T.MARKETS, order_type="limit"),
        "RegimeGate": lambda: RegimeGate(T.Breakout(T.MARKETS, order_type="limit")),
        "VolatilityFilter": lambda: VolatilityFilter(T.SmaTrend(T.MARKETS, order_type="limit")),
        "RegimeGate(VolatilityFilter)": lambda: RegimeGate(VolatilityFilter(T.SmaTrend(T.MARKETS, order_type="limit"))),
        "VolatilityFilter(RegimeGate)": lambda: VolatilityFilter(RegimeGate(T.SmaTrend(T.MARKETS, order_type="limit"))),
    }
    print()
    for name, make in cases.items():
        with pytest.raises(ValueError, match="Limit-Orders"):
            engine.add_strategy(make(), timeframe="1d", capital=D(500))
        print("  abgelehnt:", name)
    ro = T.build(db.connect())
    ro.read_only = True
    with pytest.raises(ValueError, match="Limit-Orders"):
        ro.add_strategy(T.SmaTrend(T.MARKETS, order_type="limit"), timeframe="1d", capital=D(500))
    print("  abgelehnt: read_only")
    assert engine.slots == {}


def test_limit_lock_via_build_paper_and_adopted_parameters(conn):
    """Uebernommener Vorschlag des Lernkreislaufs mit order_type=limit (active_params): startet der Handel?"""
    import json
    from trady.core.config import load_config
    from trady.research.proposals import validate_spec
    from trady.trading.setup import build_paper, strategy_factories

    cfg = load_config()
    try:
        validate_spec({"base": "sma_trend", "params": {"order_type": "limit"}})
        print("\nvalidate_spec nimmt order_type an")
    except ValueError as exc:
        print("\nvalidate_spec lehnt ab:", exc)
    build_paper(conn, cfg, agents=False)                   # erster Start: Market, geht
    conn.close()
    conn = db.connect()
    conn.execute("INSERT INTO proposals (account_id, ts, kind, strategy, payload_json, status, result_json, decided_ts, decided_by)"
                 " VALUES (1, 1, 'parameter', 'sma_trend', ?, 'uebernommen', '{}', 2, 'admin')",
                 (json.dumps({"base": "sma_trend", "params": {"order_type": "limit"}}),))
    conn.commit()
    print("Fabrik liefert:", strategy_factories(cfg, conn)["sma_trend"][1]().order_type)
    for ro in (False, True):
        c = db.connect()
        try:
            build_paper(c, cfg, agents=False, read_only=ro)
            print(f"build_paper(read_only={ro}): GEBAUT")
        except ValueError as exc:
            print(f"build_paper(read_only={ro}): ValueError: {str(exc)[:110]}")
        finally:
            c.close()


class OwnLimit(T.Scripted):
    """Market-Strategie (order_type = market), die von sich aus Limit-Signale sendet."""


def test_market_strategy_that_sends_limit_signals_itself_is_not_covered(conn):
    engine = T.build(conn)
    s = OwnLimit([M], {0: [Signal(M, 1.0, "rein", OrderType.LIMIT, 100.0)]})
    engine.add_strategy(s, timeframe="1d", capital=D(1000))
    print("\nangenommen:", list(engine.slots), "| order_type der Strategie:", s.order_type)
    for name in ("sma_trend", "breakout", "rsi_reversion"):
        import inspect
        from trady.core.strategies.base import get_strategy
        src = inspect.getsource(get_strategy(name))
        print(f"  {name}: 'OrderType' im Quelltext: {'OrderType' in src} | 'Signal(' direkt: {'Signal(' in src} | self.signal(: {'self.signal(' in src}")


def test_release_only_touches_the_own_account(conn):
    """discard_stale_orders filtert nach Konto, nicht nach Modus."""
    from trady.trading.osm import StopFlags
    for acc, mode, key in ((1, "paper", "a"), (1, "live", "b"), (2, "paper", "c")):
        if acc != 1:
            conn.execute("INSERT INTO accounts (id, name, created_ts) SELECT ?, 'zwei', 1 WHERE NOT EXISTS (SELECT 1 FROM accounts WHERE id = ?)", (acc, acc))
        conn.execute("INSERT INTO osm_orders (account_id, mode, client_order_id, strategy, market, side, order_type, purpose, qty,"
                     " state, created_ts, updated_ts) VALUES (?, ?, ?, 's', 'BTC/EUR', 'sell', 'market', 'flatten', 1, 'created', 1, 1)",
                     (acc, mode, str(__import__("uuid").uuid4())))
    conn.commit()
    StopFlags(conn, 1).set("none", actor="admin", reason="Test")
    print("\nnach Freigabe auf Konto 1:", [(r["account_id"], r["mode"], r["state"]) for r in conn.execute("SELECT * FROM osm_orders ORDER BY id")])
