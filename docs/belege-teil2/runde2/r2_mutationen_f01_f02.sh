#!/bin/bash
# Runde 2: Korrekturen T2-F01/T2-F02 einzeln zuruecknehmen (nur in der Kopie review2-r2/bel) -> wird tests/test_review_teil2.py rot?
set -u
MUT=/tmp/claude-0/s/999930087801/scratchpad/review2-r2/bel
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
  out=$(PYTHONPATH=$MUT/src "$PY" -m pytest -p no:cacheprovider -q $5 2>&1)
  f=$(echo "$out" | grep -E "^(FAILED|ERROR)" | sed 's/ - .*//' | sort -u | tr '\n' ' ')
  echo "== $1"
  echo "   ${f:-GRUEN (Mutation nicht bemerkt)}"
  git checkout -q -- src
}
T="tests/test_review_teil2.py tests/test_ops.py tests/test_monitoring.py"
H=src/trady/core/heartbeat.py; C=src/trady/apps/cli.py
echo "Kontrolle:"; PYTHONPATH=$MUT/src "$PY" -m pytest -p no:cacheprovider -q $T 2>&1 | tail -1
run "A1 Ergebnis des Versands wird nicht ausgewertet" $H 'delivered = self.notify("alarm", self._pending) is not False' 'delivered = (self.notify("alarm", self._pending), True)[1]' "$T"
run "A2 kein Abstand zwischen den Versuchen" $H 'if self._last_try is not None and now - self._last_try < self.retry_every:' 'if False:' "$T"
run "A3 offene Meldung wird nie wiederholt" $H '        elif self._pending is not None:
            delivered = self._deliver()' '        elif False:
            delivered = self._deliver()' "$T"
run "A4 Entwarnung auch ohne zugestellten Alarm" $H '            if self.told_down:
                self._pending' '            if True:
                self._pending' "$T"
run "A5 Ausnahme des Versands nicht gefangen" $H '        except Exception:                 # Versand selbst gestoert: bleibt offen und wird wiederholt
            delivered = False' '        except ZeroDivisionError:
            delivered = False' "$T"
run "A6 nach spaeter Zustellung told_down nicht gesetzt" $H '            if delivered and self.down:
                self.told_down = True' '            pass' "$T"
run "A7 Start ohne Telegram erlaubt" $C 'if not (notifier.enabled or args.once or args.no_telegram):' 'if False:' "$T"
run "A8 Meldung ohne Datenbank nicht direkt" $C '        if conn.lost:
            return notifier.send_direct(kind, text)
        try:' '        try:' "$T"
run "A9 kein Wiederverbinden" $C '                conn = _conn(args, cfg)
                notifier.conn = conn' '                pass' "$T"
run "A10 Liste der Dienste: Fehler ohne Datenbank beendet den Waechter" $C '            if not conn.lost or not services:     # ohne' '            if True:     # ohne' "$T"
run "A11 neue Verbindung nicht an den Notifier gegeben" $C '                notifier.conn = conn' '                pass' "$T"
run "B1 wieder nur drei Fehlerarten" $C '    except Exception as exc:
        # JEDER Fehler' '    except (backup.BackupError, ConfigError, OSError) as exc:
        # JEDER Fehler' "$T"
run "B2 Text nicht bereinigt" $C 'text = backup._scrub(str(exc).splitlines()[0] if str(exc) else type(exc).__name__, url)[:500]' 'text = (str(exc).splitlines()[0] if str(exc) else type(exc).__name__)[:500]' "$T"
run "B3 ganzer Text statt erster Zeile" $C 'text = backup._scrub(str(exc).splitlines()[0] if str(exc) else type(exc).__name__, url)[:500]' 'text = backup._scrub(str(exc), url)[:500]' "$T"
run "B4 kein rollback vor dem Protokoll" $C '            conn.rollback()
            db.audit(conn, "backup_failed", {"error": text})' '            db.audit(conn, "backup_failed", {"error": text})' "$T"
run "B5 Rueckgabe 0 statt 1" $C '        print(f"FEHLER: Sicherung fehlgeschlagen: {text}", file=sys.stderr)
        return 1' '        print(f"FEHLER: Sicherung fehlgeschlagen: {text}", file=sys.stderr)
        return 0' "$T"
run "B6 ohne Datenbank kein direkter Alarm" $C '            notifier.send_direct("alarm", f"Sicherung fehlgeschlagen (Datenbank nicht erreichbar): {text}")' '            pass' "$T tests/test_backup.py"
