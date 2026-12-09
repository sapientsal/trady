"""Risk Manager nach Bauplan V1.1 final, Abschnitt B. Zuerst geschrieben, dann der Code (Vorgabe Phase 3).

"Jede Grenze braucht einen Test, der sie ausloest": je Grenze mindestens ein Test unten.
Rechenbeispiel fuer alle Tests: Kapital 1000 EUR, Einstieg 100, Stop 90, Kosten 0,5 % (Kauf und Verkauf).
Verlust je Stueck am Stop = 10 + 0,5 = 10,5. Risiko je Swing-Trade 0,5 % = 5 EUR -> 5 / 10,5 Stueck.
"""

from dataclasses import replace
from decimal import Decimal as D

import pytest

from trady.core.config import load_config
from trady.trading.exchange.venue import VenueStatus
from trady.trading.risk import rules
from trady.trading.risk.config import RiskConfig
from trady.trading.risk.rules import Book, Entry, Exposure, assess_entry, assess_exit, guards, mode

def CFG():
    return RiskConfig.from_config(load_config())


DAY = 86_400_000
MONDAY = 1_796_601_600_000          # Montag, 07.12.2026, 00:00 UTC


def entry(**kw):
    args = dict(strategy="sma_trend", area="swing", market="BTC/EUR", price=D("100"), stop=D("90"), cost_rate=D("0.005"))
    args.update(kw)
    return Entry(**args)


def book(**kw):
    args = dict(equity=D("1000"), peak=D("1000"), day_start=D("1000"), week_start=D("1000"), exposures=())
    args.update(kw)
    return Book(**args)


def pos(qty, price="100", stop="99.9", area="swing", market="ETH/EUR", cost_rate="0", strategy="breakout"):
    return Exposure(strategy, area, market, D(qty), D(price), D(stop), D(cost_rate))


def test_configuration_holds_the_values_of_section_b():
    assert (CFG().risk_per_trade_swing, CFG().risk_per_trade_day, CFG().max_open_risk) == (D("0.005"), D("0.0025"), D("0.015"))
    assert (CFG().max_committed, CFG().max_committed_swing, CFG().max_committed_day) == (D("0.50"), D("0.35"), D("0.15"))
    assert (CFG().daily_loss, CFG().weekly_loss, CFG().drawdown_pause, CFG().drawdown_flatten) == (
        D("0.015"), D("0.04"), D("0.10"), D("0.15"))
    assert CFG().max_cost_share_of_risk == D("0.15") and CFG().risk_block == ("BTC", "ETH", "XRP")


# --- Positionsgroesse ----------------------------------------------------------------

def test_size_is_risk_divided_by_stop_distance_including_costs():
    d = assess_entry(entry(), book(), CFG())
    assert d.approved and d.qty == D("5") / D("10.5")
    assert d.risk == D("5") and d.limited_by == ""


def test_day_trading_risks_a_quarter_percent():
    d = assess_entry(entry(area="daytrading", market="BTC/USDC"), book(usdc_eur=D("1")), CFG())
    assert d.qty == D("2.5") / D("10.5")


def test_entry_needs_a_stop_below_the_price():
    for stop in ("100", "101", "0"):
        d = assess_entry(entry(stop=D(stop)), book(), CFG())
        assert not d.approved and "Stop" in d.reason


# --- Kostenregel ----------------------------------------------------------------------

def test_costs_above_fifteen_percent_of_trade_risk_are_refused():
    d = assess_entry(entry(stop=D("99")), book(), CFG())            # Kosten 0,5 von 1,5 = 33 %
    assert not d.approved and "Kosten" in d.reason
    ok = assess_entry(entry(stop=D("97.5")), book(), CFG())         # 0,5 von 3,0 = 16,7 % -> auch zu viel
    assert not ok.approved
    assert assess_entry(entry(stop=D("96")), book(), CFG()).approved   # 0,5 von 4,5 = 11 %


# --- Offenes Gesamtrisiko --------------------------------------------------------------

def test_open_risk_in_the_block_shrinks_the_new_trade():
    open_ = pos("1", price="100", stop="88", market="ETH/EUR")    # Risiko 12 von hoechstens 15
    d = assess_entry(entry(), book(exposures=(open_,)), CFG())
    assert d.approved and d.qty == D("3") / D("10.5") and "offenes Gesamtrisiko" in d.limited_by


def test_open_risk_used_up_refuses():
    full = pos("1", price="100", stop="85", market="XRP/EUR")       # Risiko 15
    d = assess_entry(entry(), book(exposures=(full,)), CFG())
    assert not d.approved and "offenes Gesamtrisiko" in d.reason


def test_risk_of_a_position_counts_its_exit_costs_and_never_below_zero():
    assert pos("2", price="100", stop="90", cost_rate="0.005").risk == D("21")
    assert pos("1", price="100", stop="110").risk == D("0")       # Stop im Gewinn: kein Verlustrisiko


# --- Gebundenes Kapital ----------------------------------------------------------------

def test_swing_pot_may_bind_at_most_35_percent():
    d = assess_entry(entry(), book(exposures=(pos("3.4"),)), CFG())   # 340 gebunden, Rest 10
    assert d.approved and d.qty == D("0.1") and "Swing" in d.limited_by


def test_day_pot_may_bind_at_most_15_percent():
    d = assess_entry(entry(area="daytrading", market="BTC/USDC"),
                     book(exposures=(pos("1.48", area="daytrading", market="ETH/USDC"),), usdc_eur=D("1")), CFG())
    assert d.approved and d.qty == D("0.02") and "Day Trading" in d.limited_by


def test_all_pots_together_at_most_the_total_limit():
    cfg = replace(CFG(), max_committed=D("0.40"))
    d = assess_entry(entry(), book(exposures=(pos("2.5"), pos("1.45", area="daytrading", market="ETH/USDC"))), cfg)
    assert d.approved and d.qty == D("0.05") and "insgesamt" in d.limited_by


def test_too_small_after_the_limits_is_refused():
    d = assess_entry(entry(), book(exposures=(pos("3.4"),)), CFG(), min_notional=D("11"))
    assert not d.approved and "Mindest" in d.reason


# --- Verlustgrenzen und Drawdown --------------------------------------------------------

def test_daily_loss_stops_entries_and_closes_day_positions_swing_stays():
    b = book(equity=D("985"))                                       # -1,5 % seit Tagesbeginn
    m = mode(b, CFG())
    assert not m.entries and m.close_day_positions and not m.flatten and "Tagesverlust" in m.reason
    assert not assess_entry(entry(), b, CFG()).approved
    assert mode(book(equity=D("986")), CFG()).entries


def test_weekly_loss_stops_entries():
    b = book(equity=D("960"), day_start=D("965"))                   # Tag -0,5 %, Woche -4 %
    m = mode(b, CFG())
    assert not m.entries and "Wochenverlust" in m.reason and not m.close_day_positions


def test_drawdown_ten_percent_pauses_only_stops_active():
    b = book(peak=D("1112"), equity=D("1000.8"), day_start=D("1000.8"), week_start=D("1000.8"))   # -10 % vom Hoechststand
    m = mode(b, CFG())
    assert not m.entries and m.pause and not m.flatten and "Drawdown" in m.reason


def test_drawdown_fifteen_percent_flattens():
    b = book(peak=D("1200"), equity=D("1020"), day_start=D("1020"), week_start=D("1020"))         # -15 %
    m = mode(b, CFG())
    assert m.flatten and not m.entries and "15" in m.reason


def test_exits_are_always_allowed():
    for b in (book(equity=D("900")), book(peak=D("2000")), book(venue=VenueStatus(False, False, "Stoerung"))):
        assert assess_exit(b).approved


# --- Waechter ausserhalb der Kapitalbindung ---------------------------------------------

def test_stablecoin_guard_pauses_usdc_entries_only():
    b = book(usdc_eur=D("0.985"))                                   # 1,5 % unter dem Sollwert
    d = assess_entry(entry(market="BTC/USDC"), b, CFG())
    assert not d.approved and "Stablecoin" in d.reason
    assert assess_entry(entry(), b, CFG()).approved
    assert any(g.guard == "stablecoin" and g.triggered for g in guards(b, CFG()))
    assert not assess_entry(entry(market="BTC/USDC"), book(), CFG()).approved      # Kurs unbekannt: nicht handeln


@pytest.mark.parametrize("status", [VenueStatus(False, True, "halted"), VenueStatus(True, False, "Auszahlungen gesperrt")])
def test_exchange_guard_pauses_entries(status):
    b = book(venue=status)
    assert not assess_entry(entry(), b, CFG()).approved
    assert any(g.guard == "exchange_status" and g.triggered for g in guards(b, CFG()))


def test_exchange_limit_caps_the_capital_and_reports_the_amount():
    b = book(equity=D("2000"), peak=D("2000"), day_start=D("2000"), week_start=D("2000"), on_exchange_eur=D("2000"))
    d = assess_entry(entry(), b, CFG())
    assert d.qty == D("5") / D("10.5")                              # gerechnet wird mit hoechstens 1000
    g = [g for g in guards(b, CFG()) if g.guard == "exchange_limit"][0]
    assert g.triggered and g.detail["amount_over_eur"] == "1000"


def test_idle_usdc_at_most_the_day_pot():
    over = [g for g in guards(book(usdc_idle_eur=D("10"), day_pot_eur=D("0")), CFG()) if g.guard == "usdc_idle"][0]
    assert over.triggered and over.detail["idle_eur"] == "10"
    ok = [g for g in guards(book(usdc_idle_eur=D("10"), day_pot_eur=D("150")), CFG()) if g.guard == "usdc_idle"][0]
    assert not ok.triggered


# --- Zustand: Hoechststand, Tages- und Wochenbeginn, Glattstellung ------------------------

def test_state_tracks_peak_day_and_week_in_utc(conn):
    st = rules.RiskState(conn, CFG())
    b = st.update(D("1000"), MONDAY + 3600_000)
    assert (b.peak, b.day_start, b.week_start) == (D("1000"), D("1000"), D("1000"))
    b = st.update(D("1100"), MONDAY + 5 * 3600_000)
    assert (b.peak, b.day_start) == (D("1100"), D("1000"))
    b = st.update(D("1050"), MONDAY + DAY + 60_000)                 # neuer UTC-Tag
    assert (b.peak, b.day_start, b.week_start) == (D("1100"), D("1050"), D("1000"))
    b = st.update(D("990"), MONDAY + 7 * DAY + 1)                   # neue Woche (Montag 00:00 UTC)
    assert (b.day_start, b.week_start) == (D("990"), D("990"))
    again = rules.RiskState(conn, CFG()).update(D("990"), MONDAY + 7 * DAY + 2)    # ueberlebt einen Neustart
    assert again.peak == D("1100")


def test_flatten_latches_until_a_human_resets(conn):
    st = rules.RiskState(conn, CFG())
    st.update(D("1000"), MONDAY)
    st.update(D("850"), MONDAY + 1000)
    assert mode(st.update(D("850"), MONDAY + 2000), CFG()).flatten
    b = st.update(D("990"), MONDAY + 3000)          # Kurs erholt sich: Stopp bleibt trotzdem
    assert st.stopped and not mode(b, CFG()).entries
    with pytest.raises(PermissionError):
        st.reset(actor="system", reason="weiter")
    st.reset(actor="admin", reason="geprueft")
    assert not st.stopped
    assert mode(st.update(D("990"), MONDAY + 4000), CFG()).entries    # Hoechststand neu ab Neustart


def test_every_decision_carries_a_reason():
    for d in (assess_entry(entry(), book(), CFG()), assess_entry(entry(stop=D("99")), book(), CFG())):
        assert d.reason
