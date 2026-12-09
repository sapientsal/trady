# Änderungen am Bauplan

Der Bauplan (`docs/BAUPLAN.md`, Abschnitt „V1.1 final“) ändert sich nur durch eine konkrete
technische Erkenntnis, ein Testergebnis, eine nachgewiesene Schwachstelle oder eine
geänderte äußere Tatsache. Jede Änderung steht hier mit Datum, Anlass und Beleg.
Abweichungen werden vorgeschlagen und erst nach Zustimmung umgesetzt.

| Datum | Änderung | Anlass | Beleg | Status |
|---|---|---|---|---|
| 09.12.2026 | „V1.1 final“ als verbindliche Grundlage übernommen | Vorgabe des Nutzers nach unabhängiger Prüfung | `docs/BAUPLAN.md`, Abschnitt „V1.1 final“ | gilt |
| 09.12.2026 | **Eine Schreibfunktion im Dashboard:** Verwaltung der Nachrichtenquellen (hinzufügen, pausieren, entfernen), nur Rolle admin, jede Änderung unveränderlich protokolliert. Der Bauplan sah das Dashboard als reine Leseansicht vor. Es bleibt die einzige Schreibfunktion: Risikogrenzen, Kapital, Strategie-Status und Schlüssel bleiben außerhalb | Vorgabe des Nutzers: Quellen müssen in der Testphase ohne Code-Änderung pflegbar sein | Nachricht des Nutzers vom 09.12.2026; Vermerk in `docs/OFFENE-PUNKTE.md`; Datenmodell in Migration 0005 | gilt, Bau in Phase 4 |
| 09.12.2026 | **Richtung und Instrumentart im Datenmodell:** Orders und Positionen tragen `direction` (long/short) und `instrument` (spot/future). Erlaubt ist nur long und spot, der Risk Manager lehnt alles andere ab. Keine Short- oder Futures-Logik | Vorgabe des Nutzers (Datenmodell, keine neue Funktion) | Migration 0005, `tests/test_phase1_model.py` | gilt |
| 09.12.2026 | **Paper-Frist:** Die 6 Wochen Paper Trading der Go/No-Go-Kriterien beginnen erst mit den neuen Risikogrenzen und dem neuen Order-Weg (Phase 3) | Vorgabe des Nutzers | `docs/OFFENE-PUNKTE.md`, Punkt 11 | gilt |

## Offene Vorschläge

### Zweite Börse für Forschungsdaten (09.12.2026) – wartet auf Entscheidung

- **Anlass:** Der Bauplan (E) verlangt als Forschungsdaten die lange Historie „einer zweiten Börse“. Gedacht
  war Kraken.
- **Beleg:** Lese-Test vom 09.12.2026: Krakens Kerzen-Schnittstelle liefert nur die letzten 720 Kerzen
  (1h: 30 Tage, 1d: zwei Jahre, 1m: 12 Stunden), egal welcher Startzeitpunkt angefragt wird. Siehe
  `docs/BITVAVO.md`.
- **Vorschlag A (empfohlen):** Kerzen aus Krakens öffentlicher Handelshistorie (`/0/public/Trades`) selbst
  bilden. Reicht bis 2019 zurück, kein Schlüssel, keine neue Adresse. Dauert einmalig mehrere Stunden je
  Markt und läuft deshalb auf dem Server.
- **Vorschlag B:** Krakens herunterladbares Kerzen-Archiv. Schneller, braucht aber die Freigabe einer
  weiteren Adresse und liegt als Datei außerhalb der Schnittstelle.
- **Vorschlag C:** Vorerst ohne zweite Börse. Bitvavo selbst liefert die Euro-Paare seit 2019 bis zur
  Minutenkerze. Die zweite Börse wäre nur eine Gegenprobe.
- **Stand:** Nichts davon ist gebaut. Bis zur Entscheidung sind Forschungsdaten = Bitvavo Euro-Paare.

Die Prüfung von Phase 0 (`REVIEW.md`, `REVIEW-NACHPRUEFUNG.md`) hat keine Änderung am Bauplan nötig
gemacht. Was aus der Prüfung bewusst in spätere Phasen gehört, steht in `docs/OFFENE-PUNKTE.md`.
