#!/bin/bash
# Beleg C: Mutationen in einer EIGENEN Kopie des Checkouts (review1-mut), nie im Original.
# Je Mutation: nur eine Seite (Paper ODER Backtest) oder die gemeinsame Funktion wird veraendert; dann laufen
#   (V) die Vergleichstests  und  (R) die uebrigen Tests zu Order-Weg/Backtest.
# Aufruf: bash c_mutationen.sh
set -u
MUT=/tmp/claude-0/s/999930087801/scratchpad/review1-mut
PY=/tmp/claude-0/s/999930087801/scratchpad/review1/.venv/bin/python
cd "$MUT" || exit 1
V="tests/test_trading.py::test_paper_trades_match_the_backtest_exactly tests/test_trading.py::test_exchange_stop_fills_like_the_backtest tests/test_runner.py::test_live_loop_matches_backtest_over_the_same_period tests/test_no_trade.py::test_paper_on_a_thin_market_matches_the_backtest_on_filled_candles tests/test_review_phase0.py::test_backtest_survives_stop_on_entry_candle_and_matches_paper"
R="tests/test_trading.py tests/test_paper_venue.py tests/test_sizing.py tests/test_risk_v11.py tests/test_portfolio.py tests/test_engine.py tests/test_simulated_exchange.py tests/test_costrule.py tests/test_money.py"

run() {  # $1 Name, $2 Datei, $3 python-Ersetzung (alt), $4 (neu)
  git checkout -q -- src
  "$PY" - "$2" "$3" "$4" <<'PYEOF'
import sys
p, old, new = sys.argv[1:4]
s = open(p).read()
assert s.count(old) == 1, (p, old, s.count(old))
open(p, "w").write(s.replace(old, new))
PYEOF
  v=$(PYTHONPATH=$MUT/src "$PY" -m pytest -p no:cacheprovider -q $V 2>&1 | grep -E "^(FAILED|ERROR)" | sed 's/ - .*//' | tr '\n' ' ')
  r=$(PYTHONPATH=$MUT/src "$PY" -m pytest -p no:cacheprovider -q $R 2>&1 | grep -E "^(FAILED|ERROR)" | sed 's/ - .*//' | sed 's/FAILED //' | tr '\n' ' ')
  echo "== $1"
  echo "   Vergleichstests: ${v:-GRUEN (Mutation nicht bemerkt)}"
  echo "   uebrige Tests:   ${r:-GRUEN (Mutation nicht bemerkt)}"
  git checkout -q -- src
}

# Kontrolle: der Vergleich ist empfindlich
run "K1 nur Paper: Stop ohne Kaufgebuehr im Einstand (engine._book)" src/trady/trading/engine.py \
    "stop = cost / bought * (ONE - dist)          # wie im Backtest" "stop = (cost - fee) / bought * (ONE - dist)          # MUTATION"
run "K2 nur Backtest: Market-Preis ohne Slippage (research/engine.py)" src/trady/research/engine.py \
    "price, fee_rate = market_fill_price(bar.open, buy, costs), costs.taker_fee" "price, fee_rate = bar.open, costs.taker_fee"
# Blinde Stellen
run "B1 nur Paper: Stop bei Kursluecke zum Stop-Kurs statt zur schlechteren Eroeffnung (paper_venue.apply_bar)" src/trady/trading/exchange/paper_venue.py \
    "price = stop_fill_price(o.trigger_price, bar, self.costs)" \
    "price = stop_fill_price(o.trigger_price, bar, self.costs)
                    if price is not None and bar.open < o.trigger_price:
                        price = o.trigger_price"
run "B2 nur Paper: Limit gilt schon bei Beruehrung als gefuellt (paper_venue.apply_bar)" src/trady/trading/exchange/paper_venue.py \
    "elif o.order_type == LIMIT and limit_is_filled(o.price, bar, o.side is Side.BUY, self.costs):" \
    "elif o.order_type == LIMIT and (bar.low <= o.price if o.side is Side.BUY else bar.high >= o.price):"
# Gemeinsame Fehlerquelle
run "G1 gemeinsam: Groesse ohne Kosten im Risiko je Stueck (core/sizing.py)" src/trady/core/sizing.py \
    "per_unit = price - stop + cost" "per_unit = price - stop"
run "G2 gemeinsam: Stop fuellt nie zur schlechteren Eroeffnung (core/costs.stop_fill_price)" src/trady/core/costs.py \
    "return market_fill_price(min(stop, bar.open), False, costs)" "return market_fill_price(stop, False, costs)"
run "G3 gemeinsam: offenes Gesamtrisiko wird nicht mehr begrenzt (core/sizing.py)" src/trady/core/sizing.py \
    "room = limits.max_open_risk * capital - sum((e.risk for e in exposures), ZERO)" "room = limits.max_open_risk * capital * 100 - sum((e.risk for e in exposures), ZERO)"
