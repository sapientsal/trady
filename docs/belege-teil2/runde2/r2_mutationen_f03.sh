#!/bin/bash
# Runde 2: Teile der Korrektur T2-F03 einzeln zuruecknehmen (nur in der Kopie review2-r2/mut) -> wird tests/test_rehearsal.py rot?
set -u
MUT=/tmp/claude-0/s/999930087801/scratchpad/review2-r2/mut
PY=/tmp/claude-0/s/999930087801/scratchpad/review2-r2/co/.venv/bin/python
cd "$MUT" || exit 1
run() {
  git checkout -q -- src
  "$PY" - "$2" "$3" "$4" <<'PYEOF' || { echo "== $1: ERSETZUNG FEHLGESCHLAGEN"; return; }
import sys
p, old, new = sys.argv[1:4]
s = open(p).read()
assert s.count(old) == 1, (p, old, s.count(old))
open(p, "w").write(s.replace(old, new))
PYEOF
  out=$(PYTHONPATH=$MUT/src timeout 900 "$PY" -m pytest -p no:cacheprovider -q $5 2>&1)
  f=$(echo "$out" | grep -E "^(FAILED|ERROR)" | sed 's/ - .*//' | sort -u | tr '\n' ' ')
  echo "== $1"
  echo "   ${f:-GRUEN (Mutation nicht bemerkt)}"
  git checkout -q -- src
}
T="tests/test_rehearsal.py"; R=src/trady/apps/rehearsal.py
run "R1 Ausfallzeit wieder ueber die Laufzeit (Spanne statt Zeitpunkte)" $R 'if any(a <= p <= b + step for p in points)]' 'if min(points) <= b + step and max(points) >= a]' "$T"
run "R2 verspaetete Kerze bekommt wieder ein Fenster" $R '        done = set()
        t = self.start + self.tick_offset_ms' '        self.windows.append((late_ts + HOUR, late_ts + HOUR + p.late_minutes * 60_000, "verspaetete Kerze"))
        done = set()
        t = self.start + self.tick_offset_ms' "$T"
run "R3 anderer Einstiegspreis: jede Ausfuehrung in Ausfallzeit erklaert" $R 'why = self._downtime_at([t.entry_ts], 0)' 'why = self._downtime_at([t.entry_ts, t.exit_ts, e["exit_ts"]], step)' "$T"
run "R4 Menge wird auch allein nicht verglichen" $R '                        if self.single:        # allein' '                        if False:        # allein' "$T"
run "R5 offene Positionen werden nicht verglichen" $R 'for market in sorted(set(held) | set(bt.open_positions)):' 'for market in []:' "$T"
run "R6 Ablehnung wieder +-1 Kerze" $R '" AND action = '"'"'entry'"'"' AND ts > ? AND ts <= ? ORDER BY ts DESC LIMIT 1",
                                (name, market, ts - step, ts)).fetchone()' '" AND action = '"'"'entry'"'"' AND ts BETWEEN ? AND ? ORDER BY ts LIMIT 1",
                                (name, market, ts - step, ts + step)).fetchone()' "$T"
run "R7 allein: Backtest rechnet mit dem Anteil statt dem ganzen Kapital" $R 'capital = dec(self.cfg.require("paper.capital_eur")) if self.single else' 'capital = dec(self.cfg.require("paper.capital_eur")) if False else' "$T"
run "R8 nur Paper: auch Ausstieg in Ausfallzeit erklaert" $R '                         self._downtime_at([e["entry_ts"]], step))' '                         self._downtime_at([e["entry_ts"], e["exit_ts"]], step))' "$T"
run "R9 Ausfallzeit um 30 Kerzen verlaengert" $R 'if any(a <= p <= b + step for p in points)]' 'if any(a <= p <= b + 30 * step for p in points)]' "$T"
