#!/bin/bash
# Mutationen zu 19a6780 (P3-F01) und e4bb46d (P3-F11) in einer zweiten Kopie (review2-t2/mut), nie im Original.
set -u
MUT=/tmp/claude-0/s/999930087801/scratchpad/review2-t2/mut
PY=/tmp/claude-0/s/999930087801/scratchpad/review2-t2/co/.venv/bin/python
cd "$MUT" || exit 1
run() {  # $1 Name, $2 Datei, $3 alt, $4 neu, $5 Tests
  git checkout -q -- src
  "$PY" - "$2" "$3" "$4" <<'PYEOF' || { echo "== $1: ERSETZUNG FEHLGESCHLAGEN"; return; }
import sys
p, old, new = sys.argv[1:4]
s = open(p).read()
assert s.count(old) == 1, (p, old, s.count(old))
open(p, "w").write(s.replace(old, new))
PYEOF
  out=$(PYTHONPATH=$MUT/src "$PY" -m pytest -p no:cacheprovider -q $5 2>&1)
  f=$(echo "$out" | grep -E "^(FAILED|ERROR)" | sed 's/ - .*//' | tr '\n' ' ')
  echo "== $1"
  echo "   $(echo "$out" | tail -1)"
  echo "   ${f:-GRUEN (Mutation nicht bemerkt)}"
  git checkout -q -- src
}
P3=tests/test_review_phase3.py
echo "Kontrolle ohne Mutation:"; PYTHONPATH=$MUT/src "$PY" -c "import trady; print(trady.__file__)"
PYTHONPATH=$MUT/src "$PY" -m pytest -p no:cacheprovider -q $P3 2>&1 | tail -1
run "M1 F01 Ursache: Fuellung wieder zum Kerzenbeginn" src/trady/trading/exchange/paper_venue.py \
 "when = bar.ts if rec.placed_ts is None else max(bar.ts, rec.placed_ts)" "when = bar.ts" "$P3"
run "M2 F01: nicht buchbare Ausfuehrung bricht wieder ab" src/trady/trading/engine.py \
 "                blocked.add(key)
                self._booking_failed(row, exc)" "                raise" "$P3"
run "M3 F01: keine Pause bei nicht buchbarer Ausfuehrung" src/trady/trading/engine.py \
 'if self.osm.flags.level() == "none":       # eine laufende' 'if False:       # eine laufende' "$P3"
run "M4 F01: Reihenfolge je Position nicht mehr gehalten (blocked wirkungslos)" src/trady/trading/engine.py \
 "            if key in blocked:" "            if False and key in blocked:" "$P3 tests/test_trading.py tests/test_engine.py"
run "M5 F01: Meldung bei jedem Durchlauf (kein Merker)" src/trady/trading/engine.py \
 "        if self._get(key) is not None:
            return
        reason = str(exc)" "        reason = str(exc)" "$P3"
run "M6 F11 Ursache: gespeicherter Startpunkt wird ignoriert" src/trady/trading/engine.py \
 'if saved["mark"] == mark:' 'if False:' "$P3"
run "M7 F11: Parameter gehen nicht in die Kennung ein" src/trady/trading/engine.py \
 '{"params": slot.strategy.params, "markets": slot.strategy.markets, "timeframe": slot.timeframe}' '{"timeframe": slot.timeframe}' "$P3"
run "M8 F11: beim Neustart alles ab Startpunkt neu holen (Speicher ueberschrieben)" src/trady/trading/runner.py \
 "cursor = start if span is None or span[0] > start else max(start, min(span[1] + step, end - need * step))" "cursor = start" "$P3 tests/test_runner.py"
run "M9 F11: Runner uebergibt since nicht (alle Strategien ab fruehestem Punkt)" src/trady/trading/runner.py \
 "for m, cs in history.items()}, since)" "for m, cs in history.items()})" "$P3 tests/test_runner.py"
run "M10 F01: Zeitpunkt der Order wird nicht gespeichert (Neustart verliert ihn)" src/trady/trading/exchange/paper_venue.py \
 '"placed_ts": rec.placed_ts})' '"placed_ts": None})' "$P3 tests/test_paper_venue.py"
