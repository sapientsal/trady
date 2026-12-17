"""Neurechnung der Swing-Strategien aus Phase 2: Engine-Version 2 gegen Version 3 (Kurssprung-Schutz, P3-F13,
BAUPLAN-AENDERUNGEN 17.12.2026). Ergebnis in docs/PHASE2-ERGEBNISSE.md.

Aufruf (Datenbank mit den Tageskerzen VOR dem unberuehrten Datensatz, eigene Wegwerf-Datenbank empfohlen):

    git show 39d1940:src/trady/research/engine.py > /tmp/engine_v2.py      # letzter Stand der Version 2
    TRADY_ENV=dev TRADY_DATABASE_URL=... python scripts/phase2_engine3_vergleich.py /tmp/engine_v2.py

Dieselbe Rechnung wie ``phase2_engine2_vergleich.py``: nichts wird gespeichert (keine Experimente, keine Laeufe),
die Neurechnung zaehlt nicht im Versuchszaehler und aendert keinen Status. Gelesen wird nur das
Entwicklungssegment; der unberuehrte Datensatz bleibt unberuehrt. Die Spalte ``refused`` zaehlt die abgelehnten
Einstiege; in Version 3 gehoeren dazu die Ablehnungen durch den Kurssprung-Schutz.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from phase2_engine2_vergleich import main  # noqa: E402

if __name__ == "__main__":
    main(sys.argv[1])
