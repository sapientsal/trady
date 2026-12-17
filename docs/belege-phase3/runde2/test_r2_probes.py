"""Runde 2, eigene Nachstellungen zu Nebenwirkungen der Korrekturen. Aufruf im Checkout:
.venv/bin/python -m pytest -p tests.conftest -p no:cacheprovider -s -q <diese Datei> --rootdir=$PWD
Die Tests drucken das heutige Verhalten; Zusicherungen halten fest, was beobachtet wurde."""
from decimal import Decimal as D

import pytest

import tests.test_trading as T
from tests.conftest import DAY, HOUR, T0, make_candles
from trady.core.models import Candle, OrderType, Side, Signal
from trady.trading.exchange.base import MarketInfo
from trady.trading.exchange.venue import VenueTimeout

M, E = "BTC/EUR", "ETH/EUR"


def day(engine, c, *, open_=True, close=True, market=M):
    if open_:
        engine.clock.t = c.ts / 1000
        engine.on_open("1d", c.ts, {market: c.open})
    if close:
        engine.clock.t = (c.ts + DAY) / 1000
        engine.on_close("1d", c.ts, {market: c})


def daily(script, **kw):
    conn, engine = T.setup(**kw)
    engine.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    return conn, engine


def orders(conn):
    return [(r["strategy"], r["purpose"], r["state"]) for r in conn.execute("SELECT strategy, purpose, state FROM osm_orders ORDER BY id")]


def stops_at_venue(engine, market=M):
    return [o for o in engine.venue.open_orders(market) if o.order_type == "stopLoss"]


def kinds(engine):
    out = {}
    for k, t in engine.alerts:
        out[k] = out.get(k, 0) + 1
    return out


# --- N01: Zeitueberschreitung beim Setzen des Stops (nie angekommen) ------------------------------------------

def test_n01_stop_placement_times_out_once():
    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])
    real = engine.venue.place
    state = {"n": 0}

    def place(market, side, order_type, **kw):
        if order_type == "stopLoss" and state["n"] == 0:
            state["n"] += 1
            raise VenueTimeout("Zeitueberschreitung (Anfrage nicht angekommen)")
        return real(market, side, order_type, **kw)

    engine.venue.place = place
    day(engine, cs[1], close=False)                 # Kauf; Stop -> Zeitueberschreitung, nie angekommen
    print("\nnach dem Kauf:", orders(conn), "| Stops an der Boerse:", len(stops_at_venue(engine)))
    assert orders(conn)[-1][1:] == ("stop", "unknown")
    for i in range(1, 6):                           # Abgleich alle 60 s
        engine.clock.t += 60
        diffs = engine.reconcile()
        print(f"  +{i} min: Abgleich {diffs} | Orders {orders(conn)} | Kennzeichen {engine.osm.flags.level()} |"
              f" Positionen {len(engine._positions())} | Stops an der Boerse {len(stops_at_venue(engine))} |"
              f" wartet {engine.has_pending_market_orders('1d')}")
        if engine.has_pending_market_orders("1d"):  # der Runner ruft dann on_open
            engine.on_open("1d", cs[1].ts, {M: cs[1].open})
    print("Orders:", orders(conn))
    print("Meldungen:")
    for k, t in engine.alerts:
        print("   ", k, "|", t[:230])
    print("Boerse BTC:", engine.venue.balances().get("BTC", D(0)), "| Positionen:", len(engine._positions()),
          "| Kennzeichen:", engine.osm.flags.level())
    journal = conn.execute("SELECT exit_reason, pnl FROM journal").fetchall()
    print("Tagebuch:", [(r[0], str(r[1])) for r in journal])


# --- F02: Order, die die Boerse erst nach der Wartezeit kennt --------------------------------------------------

@pytest.mark.parametrize("what", ["entry", "exit"])
def test_f02_order_known_to_the_exchange_only_after_the_grace_period(what):
    cs = make_candles([100] * 8)
    script = {0: [Signal(M, 1.0)]} if what == "entry" else {0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]}
    conn, engine = daily(script)
    n = 1 if what == "entry" else 3
    for c in cs[:n]:
        day(engine, c)
    engine.venue.fail_next("place", "timeout_done")             # ausgefuehrt, Antwort verloren
    real_get = engine.venue.get_order
    hidden = {"on": True}
    target = conn.execute("SELECT client_order_id FROM osm_orders WHERE purpose = ? AND state = 'created'", (what,)).fetchone()[0]
    # die Boerse kennt genau diese Order (Kauf bzw. Verkauf) zunaechst nicht; alle anderen wie gewohnt
    engine.venue.get_order = lambda market, cid: None if hidden["on"] and cid == target else real_get(market, cid)
    day(engine, cs[n], close=False)
    print(f"\n[{what}] nach dem Senden:", orders(conn))
    for i in range(1, 4):
        engine.clock.t += 30
        print(f"  +{i * 30}s Abgleich:", engine.reconcile(), orders(conn)[-2:], engine.osm.flags.level())
    hidden["on"] = False                                         # jetzt kennt die Boerse die Order
    engine.clock.t += 30
    print("  Boerse kennt die Order jetzt. Abgleich:", engine.reconcile())
    day(engine, cs[n], open_=False)
    day(engine, cs[n + 1])
    print("  Orders:", orders(conn))
    print("  Positionen im Buch:", [(p["market"], str(p["qty"])) for p in engine._positions()],
          "| Boerse BTC:", engine.venue.balances().get("BTC", D(0)), "| Stops:", len(stops_at_venue(engine)),
          "| Kennzeichen:", engine.osm.flags.level())
    for k, t in engine.alerts:
        print("     ", k, "|", t[:200])


# --- F02: Abfragen an die Boerse, solange etwas unbekannt ist -------------------------------------------------

def test_f02_calls_to_the_exchange_while_an_order_is_unknown_and_the_exchange_is_down():
    cs = make_candles([100] * 8)
    conn, engine = daily({0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]})
    for c in cs[:3]:
        day(engine, c)
    engine.venue.fail_next("place", "timeout_lost")
    day(engine, cs[3], close=False)
    assert orders(conn)[-1][1:] == ("exit", "unknown")
    engine.venue.down = True
    before_calls, before_alerts = len(engine.venue.calls), len(engine.alerts)
    for i in range(40):                                # zehn Minuten Ausfall: Durchlauf alle 15 s, Abgleich alle 60 s
        engine.clock.t += 15
        if engine.has_pending_market_orders("1d"):
            engine.on_open("1d", cs[3].ts, {M: cs[3].open})
        if i % 4 == 3:
            engine.reconcile()
    calls = engine.venue.calls[before_calls:]
    print("\n10 min Ausfall mit unbekanntem Verkauf: Anfragen an die Boerse", len(calls),
          {m: sum(1 for c in calls if c[0] == m) for m in {c[0] for c in calls}},
          "| Meldungen", len(engine.alerts) - before_alerts, "|", orders(conn)[-1])
    assert orders(conn)[-1][1:] == ("exit", "unknown")        # bei Ausfall nicht voreilig 'nie angekommen'
    engine.venue.down = False
    engine.clock.t += 15
    print("Boerse wieder da, Abgleich:", engine.reconcile(), orders(conn)[-2:], "Stops:", len(stops_at_venue(engine)))
    assert len(stops_at_venue(engine)) == 1


# (Glattstellung bei blockiertem Markt: siehe test_r2_flatten_dead_orders.py)


# --- F03: zwei Strategien im selben Markt, nur der Stop der einen wird abgelehnt -------------------------------

def test_f03_two_strategies_same_market_only_one_stop_rejected():
    cs = make_candles([100] * 6)
    conn, engine = T.setup(info={M: MarketInfo(M, min_notional="45")}, ranking=("a", "b"))
    engine.add_strategy(T.Scripted([M], {0: [Signal(M, 1.0)]}, name="a"), timeframe="1d", capital=D(500))
    engine.add_strategy(T.Scripted([M], {0: [Signal(M, 1.0)]}, name="b", stop=0.05), timeframe="1d", capital=D(500))
    engine.set_reserve("EUR", D(0))
    print("\nStop-Abstaende:", engine.slots["a"].strategy.stop_distance(), engine.slots["b"].strategy.stop_distance())
    for c in cs[:4]:
        day(engine, c)
    print("Orders:", orders(conn))
    print("Positionen:", [(p["strategy"], str(p["qty"]), str(p["stop_price"])) for p in engine._positions()])
    print("Boerse BTC:", engine.venue.balances().get("BTC"), "| Stops an der Boerse:",
          [(str(o.amount), str(o.trigger_price)) for o in stops_at_venue(engine)])
    print("Abgleich:", engine.reconcile(), "| Kennzeichen:", engine.osm.flags.level())
    for k, t in engine.alerts:
        print("   ", k, "|", t[:200])


# --- F03: Meldungen, wenn Stop und Schutzverkauf dauerhaft abgelehnt werden (Stundenkerzen) ---------------------

def test_f03_messages_when_stop_and_protective_sale_stay_rejected():
    conn, engine = T.setup(info={M: MarketInfo(M, min_notional="45")})
    engine.add_strategy(T.Scripted([M], {0: [Signal(M, 1.0)]}), timeframe="1h", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    cs = [Candle(T0 + i * HOUR, D(100), D(101), D(99), D(100), 10) for i in range(30)]
    real = engine.venue.place
    block = {"on": False}

    def place(market, side, order_type, **kw):
        if block["on"] and side is Side.SELL:
            from trady.trading.exchange.venue import VenueRejected
            raise VenueRejected("Abgelehnt (Test: Verkauf gesperrt)")
        return real(market, side, order_type, **kw)

    engine.venue.place = place
    for i, c in enumerate(cs[:26]):
        engine.clock.t = c.ts / 1000
        engine.on_open("1h", c.ts, {M: c.open})
        if i == 1:
            block["on"] = True                          # ab jetzt lehnt die Boerse jeden Verkauf ab
        for q in range(1, 60):                          # Abgleich jede Minute, Durchlauf bei wartender Order
            engine.clock.t = (c.ts + q * 60_000) / 1000
            engine.reconcile()
            if engine.has_pending_market_orders("1h"):
                engine.on_open("1h", c.ts, {M: c.open})
        engine.clock.t = (c.ts + HOUR) / 1000
        engine.on_close("1h", c.ts, {M: c})
    by_state = {}
    for s, p, st in orders(conn):
        by_state[(p, st)] = by_state.get((p, st), 0) + 1
    print("\n24 h, Stop abgelehnt und jeder Verkauf abgelehnt:", by_state)
    texts = {}
    for k, t in engine.alerts:
        key = (k, t[:45])
        texts[key] = texts.get(key, 0) + 1
    for key, n in texts.items():
        print("   ", n, "x", key)
    print("Position:", len(engine._positions()), "| Kennzeichen:", engine.osm.flags.level())


# --- F04: Limit-Einstieg in drei Teilen, krumme Zahlen ---------------------------------------------------------

def test_f04_stop_replacement_does_not_loop_and_never_two_stops():
    lim = Signal(M, 1.0, order_type=OrderType.LIMIT, limit_price=D("97.13"))
    cs = [Candle(T0 + i * DAY, D("98.37"), D("99.11"), D("96.01"), D("98.37"), 10) for i in range(12)]
    conn, engine = daily({0: [lim]}, limit_ttl_bars=8, info={M: MarketInfo(M, qty_decimals=5)})
    day(engine, cs[0])
    engine.venue.partial_next("0.3")
    engine.venue.partial_next("0.5")
    seen = []
    for c in cs[1:]:
        day(engine, c, close=False)
        seen.append(len(stops_at_venue(engine)))
        for q in range(3):
            engine.clock.t += 60
            engine.reconcile()
            seen.append(len(stops_at_venue(engine)))
        day(engine, c, open_=False)
        seen.append(len(stops_at_venue(engine)))
    pos = engine._positions()[0]
    stops = stops_at_venue(engine)
    n_stop = conn.execute("SELECT state, COUNT(*) FROM osm_orders WHERE purpose = 'stop' GROUP BY state").fetchall()
    fills = T.count(conn, "SELECT COUNT(*) FROM osm_fills f JOIN osm_orders o ON o.id = f.order_id WHERE o.purpose = 'entry'")
    print("\nTeilausfuehrungen:", fills, "| Position", pos["qty"], "Stop-Kurs", pos["stop_price"],
          "| Stop an der Boerse:", [(str(o.amount), str(o.trigger_price)) for o in stops],
          "| Stop-Orders im Bot:", [tuple(r) for r in n_stop], "| Stops an der Boerse je Pruefpunkt, max:", max(seen))
    assert len(stops) == 1 and stops[0].amount == pos["qty"] and stops[0].trigger_price == pos["stop_price"]
    assert max(seen) == 1
    assert sum(r[1] for r in n_stop) <= fills        # hoechstens ein Stop je Teilausfuehrung: keine Schleife
    assert engine.reconcile() == [] and engine.osm.flags.level() == "none"


# --- F05: Absturz zwischen Kerzenschluss und Ausfuehrung -------------------------------------------------------

@pytest.mark.parametrize("delay_h, sent", [(0.5, True), (30, True), (47, True), (49, False)])
def test_f05_entry_after_a_delay(delay_h, sent):
    cs = make_candles([100] * 6)
    conn, engine = daily({0: [Signal(M, 1.0)]})
    day(engine, cs[0])                                   # Kerzenschluss: Einstieg genehmigt, wartet
    engine.clock.t = (cs[0].ts + DAY) / 1000 + delay_h * 3600
    engine.on_open("1d", cs[1].ts, {M: D(100)})
    print(f"\nEinstieg {delay_h} h nach Kerzenschluss:", orders(conn))
    assert (orders(conn)[0][2] == "filled") is sent


# --- F09: nicht stornierbare Order wird spaeter doch ausgefuehrt -----------------------------------------------

def test_f09_stuck_order_fills_after_the_flatten():
    from trady.trading.killswitch import KillSwitch
    conn, engine = T.setup(limit_ttl_bars=50)
    lim = Signal(E, 0.5, order_type=OrderType.LIMIT, limit_price=D(40))
    engine.add_strategy(T.Scripted([M, E], {0: [Signal(M, 0.5), lim]}), timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    btc, eth = make_candles([100] * 6), make_candles([50] * 6)
    for i in range(3):
        engine.clock.t = btc[i].ts / 1000
        engine.on_open("1d", btc[i].ts, {M: btc[i].open, E: eth[i].open})
        engine.clock.t = (btc[i].ts + DAY) / 1000
        engine.on_close("1d", btc[i].ts, {M: btc[i], E: eth[i]})
    engine.venue.fail_next("cancel", "reject", times=20)
    alerts = []
    ks = KillSwitch(engine.osm, quote="EUR", actor="admin (cli)", alert=alerts.append, sleep=lambda s: None, price=engine.venue.price)
    print("\nGlattstellung:", ks.flatten("Notfall").status, "| offene ETH-Orders:", len(engine.venue.open_orders(E)))
    engine._sync()
    # naechste Kerze: ETH faellt durch das Limit, die haengende Kauforder wird ausgefuehrt
    c = Candle(btc[3].ts, D(50), D(50), D(38), D(39), 10)
    engine.clock.t = btc[3].ts / 1000
    engine.on_open("1d", btc[3].ts, {M: D(100), E: D(50)})
    engine.clock.t = (btc[3].ts + DAY) / 1000
    engine.on_close("1d", btc[3].ts, {M: btc[3], E: c})
    print("nach der Kerze: Positionen", [(p["market"], str(p["qty"])) for p in engine._positions()],
          "| Kennzeichen", engine.osm.flags.level(), "| Stops ETH", len(stops_at_venue(engine, E)))
    # der Runner stellt weiter glatt, solange Kennzeichen flatten und Positionen offen (runner._enforce_kill)
    status = engine.flatten("Stopp-Kennzeichen Glattstellen")
    print("erneute Glattstellung:", status, "| ETH an der Boerse:", engine.venue.balances().get("ETH", D(0)),
          "| Positionen", len(engine._positions()))
    assert engine.venue.balances().get("ETH", D(0)) == 0 and engine._positions() == []


# --- F13: Kurssprung nach Neustart und bei erster Kerze --------------------------------------------------------

def _jump(change):
    close = D(100) * (1 + D(change))
    return [Candle(T0, D(100), D(101), D(99), D(100), 10),
            Candle(T0 + DAY, D(100), D(101), D(99), D(100), 10),
            Candle(T0 + 2 * DAY, D(100), max(D(100), close), min(D(100), close), close, 10),
            Candle(T0 + 3 * DAY, D(100), D(101), D(99), D(100), 10),
            Candle(T0 + 4 * DAY, D(100), D(101), D(99), D(100), 10)]


def test_f13_jump_guard_after_a_restart_and_on_the_first_candle():
    from trady.core import db
    from trady.intelligence.dataset import Dataset
    from trady.research.engine import run_backtest
    cs = _jump("-0.30")
    script = {2: [Signal(M, 1.0, "Kauf nach der Kerze")]}
    conn, engine = T.setup()
    engine.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    engine.set_reserve("EUR", D(0))
    for c in cs[:2]:
        day(engine, c)
    # Neustart: neue Engine auf derselben Datenbank, aufgewaermt mit den verarbeiteten Kerzen (wie runner.start)
    conn2 = db.connect()
    again = T.build(conn2)
    again.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    again.warm_up("1d", {M: cs[:2]})
    for c in cs[2:]:
        day(again, c)
    d = conn2.execute("SELECT approved, reason FROM portfolio_decisions WHERE action = 'entry'").fetchone()
    print("\nnach Neustart:", bool(d[0]), d[1])
    assert not d[0] and "Kurssprung" in d[1]
    bt = run_backtest(T.Scripted([M], script), Dataset("s", "1d", {M: cs}, "dev"), T.COSTS, initial_capital=1000,
                      protective_stop=D("0.1"), sizing=T.sizing_of(again))
    assert [r[2] for r in bt.refusals] == [d[1]] and not bt.fills


def test_f13_signal_on_the_very_first_candle_and_after_a_missing_candle(new_database):
    from trady.intelligence.dataset import Dataset
    from trady.research.engine import run_backtest
    # (a) Signal in der allerersten Kerze: keine Kerze davor -> auf beiden Seiten kein Schutz, beide kaufen
    cs = _jump("-0.30")[2:]
    script = {0: [Signal(M, 1.0)]}
    conn, engine = T.setup()
    engine.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    T.run(engine, {M: cs})
    bt = run_backtest(T.Scripted([M], script), Dataset("s", "1d", {M: cs}, "dev"), T.COSTS, initial_capital=1000,
                      protective_stop=D("0.1"), sizing=T.sizing_of(engine))
    paper = bool(conn.execute("SELECT approved FROM portfolio_decisions WHERE action = 'entry'").fetchone()[0])
    print("\nerste Kerze: Paper kauft", paper, "| Backtest kauft", bool(bt.fills))
    assert paper == bool(bt.fills)
    # (b) der Markt fehlt in einer Kerze (Datenluecke): Bewegung gegen den letzten gesehenen Schluss, beide gleich
    new_database()
    a = [Candle(T0 + i * DAY, D(100), D(101), D(99), D(100), 10) for i in range(6)]
    b = [Candle(T0 + i * DAY, D(50), D(51), D(49), D(50), 10) for i in range(6)]
    b[3] = Candle(T0 + 3 * DAY, D(50), D(60), D(50), D(59), 10)      # +18 %
    del b[2]                                                         # ETH fehlt in Kerze 2
    script = {3: [Signal(E, 1.0)]}
    conn, engine = T.setup()
    engine.add_strategy(T.Scripted([M, E], script), timeframe="1d", capital=D(1000))
    T.run(engine, {M: a, E: b})
    bt = run_backtest(T.Scripted([M, E], script), Dataset("s", "1d", {M: a, E: b}, "dev"), T.COSTS, initial_capital=1000,
                      protective_stop=D("0.1"), sizing=T.sizing_of(engine))
    d = conn.execute("SELECT approved, reason FROM portfolio_decisions WHERE action = 'entry'").fetchone()
    print("fehlende Kerze: Paper", bool(d[0]), d[1][:80], "| Backtest Ablehnungen", [r[2][:60] for r in bt.refusals])
    assert (not d[0]) == bool(bt.refusals) and (not bt.refusals or bt.refusals[0][2] == d[1])


# --- Befund 3: Meldung beim Uebergang von der Pause in den Stopp bei 15 % ----------------------------------------

def test_b3_message_when_the_15_percent_stop_follows_the_pause(conn):
    import tests.test_pauses as P
    engine, level = P.engine_at(conn)
    engine._book_state(P.MONDAY)
    level["equity"] = D(899)
    engine._book_state(P.MONDAY + 3600_000)
    level["equity"] = D(849)                                  # 15,1 % unter dem Hoechststand: Stopp
    n = len(engine.alerts)
    book = engine._book_state(P.MONDAY + 2 * 3600_000)
    print("\nStopp gesetzt:", bool(book.stopped), "| Pause gespeichert:", bool(engine.risk.paused))
    for k, t in engine.alerts[n:]:
        print("   ", k, "|", t)
    from trady.trading.risk.rules import mode
    print("Einstiege erlaubt:", mode(book, engine.risk.cfg).entries)
    assert any("Einstiege sind wieder erlaubt" in t for k, t in engine.alerts[n:]) and not mode(book, engine.risk.cfg).entries


def test_b3_release_does_not_move_the_15_percent_stop_and_resume_without_pause_changes_nothing(conn):
    import tests.test_pauses as P
    from trady.trading.risk.rules import mode
    cfg, rs = P.state(conn)
    rs.update(1000, P.MONDAY)
    rs.update(899, P.MONDAY + 1000)
    seq = []
    for i, eq in enumerate([899, 880, 870, 860, 851]):         # der Nutzer gibt nach jedem Rueckgang wieder frei
        if rs.paused:
            rs.release_pause(actor="admin", reason="geprueft")
        m = mode(rs.update(eq, P.MONDAY + (14 + 7 * i) * DAY), cfg)
        seq.append((eq, m.entries, m.flatten))
    m = mode(rs.update(849, P.MONDAY + 60 * DAY), cfg)
    seq.append((849, m.entries, m.flatten))
    print("\nStand, Einstiege, Glattstellen:", seq, "| Hoechststand:", rs._get("peak"))
    assert seq[-1] == (849, False, True) and rs._get("peak") == "1000"
    with pytest.raises(PermissionError):
        rs.release_pause(actor="research", reason="x")


# --- Befund 4: der Nutzer hebt den gemeldeten Betrag ab ---------------------------------------------------------

def test_b4_after_withdrawing_the_surplus_the_reconcile_pauses():
    cs = make_candles([100, 100, 130, 130, 130, 130])
    conn, engine = daily({0: [Signal(M, 1.0)], 2: [Signal(M, 0.0)]})
    for c in cs[:5]:
        day(engine, c)
    info = [t for k, t in engine.alerts if "Boersenlimit" in t]
    print("\nInfo:", info[-1] if info else None, "| Kennzeichen:", engine.osm.flags.level())
    over = engine.total_equity() - engine.risk.cfg.trading_capital_eur
    engine.venue.deposit("EUR", -over)                        # Abhebung an der Boerse
    engine.clock.t += 60
    print("Abgleich nach der Abhebung:", engine.reconcile(), "| Kennzeichen:", engine.osm.flags.level())


# --- Offener Punkt "Limit-Ausstieg" -----------------------------------------------------------------------------

def test_limit_exit_differs_between_order_path_and_backtest():
    from trady.intelligence.dataset import Dataset
    from trady.research.engine import run_backtest

    def c(i, o, h, l, cl):
        return Candle(T0 + i * DAY, D(o), D(h), D(l), D(cl), 10)

    candles = {M: [c(0, 100, 101, 99, 100), c(1, 100, 101, 99, 100), c(2, 100, 103, 99, 102),
                   c(3, 102, 110, 101, 108),      # Limit-Ausstieg bei 106 wird durchhandelt
                   c(4, 108, 109, 107, 108), c(5, 108, 109, 107, 108)]}
    script = {0: [Signal(M, 1.0, "rein")],
              2: [Signal(M, 0.0, "raus mit Limit", order_type=OrderType.LIMIT, limit_price=D(106))]}
    conn, engine = T.setup(limit_ttl_bars=5)
    engine.add_strategy(T.Scripted([M], script), timeframe="1d", capital=D(1000))
    T.run(engine, candles)
    bt = run_backtest(T.Scripted([M], script), Dataset("s", "1d", candles, "dev"), T.COSTS, initial_capital=1000,
                      protective_stop=D("0.1"), sizing=T.sizing_of(engine), limit_ttl_bars=5)
    paper = conn.execute("SELECT * FROM journal").fetchall()
    print("\nPaper:   Ausstieg", [(str(round(e["exit_price"], 4)), str(round(e["pnl"], 4))) for e in paper])
    print("Backtest: Ausstieg", [(str(round(t.exit_price, 4)), str(round(t.pnl, 4))) for t in bt.trades])
    assert paper and bt.trades and paper[0]["exit_price"] != bt.trades[0].exit_price
