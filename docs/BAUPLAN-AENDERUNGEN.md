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
| 09.12.2026 | **Zweite Börse für Forschungsdaten: Krakens Kerzen-Archiv** (Euro-Paare BTC, ETH, XRP, alle Zeitrahmen). Dateien unverändert mit Prüfsumme als eigene Datenversion. Stichprobe: 3 zufällige Tage je Markt zusätzlich aus Krakens öffentlicher Handelshistorie bilden und vergleichen, Abweichungen melden. Übliche Datenprüfungen. Kraken bleibt Forschungsdaten, die abschließende Validierung läuft auf Bitvavo. Fällt die Stichprobe schlecht aus oder ist das Archiv nicht erreichbar: Kerzen aus der Handelshistorie auf dem Server in Phase 4, bis dahin Bitvavo-Euro-Paare | Lese-Test: Krakens Kerzen-Schnittstelle liefert nur die letzten 720 Kerzen | `docs/BITVAVO.md`, Abschnitt Kraken; Entscheidung des Nutzers vom 09.12.2026 | gilt, Bau nach Freigabe der Adresse `assets.kraken.com` |
| 09.12.2026 | **Server früher, zunächst nur für Daten:** Aufzeichnung von Spread, Orderbuchtiefe und Kerzen sowie Ablage der Datensätze (Bitvavo, Kraken) laufen auf dem Server, bevor Phase 4 beginnt. Ohne Handel, ohne Börsenschlüssel | Die Woche Spread-Messung braucht einen Dauerprozess; die Daten sollen nicht nur in einer Sitzung liegen | Etappenbericht Phase 1; Vorgabe des Nutzers vom 09.12.2026 | gilt |
| 09.12.2026 | **Bis 7 Tage Spread gemessen sind:** Backtests rechnen mit vorsichtig geschätztem Spread und weisen jedes Ergebnis zusätzlich mit doppeltem Spread aus. Kein Lauf zählt als Handelsplatz-Validierung. Die Marktwahl (Swing auf Euro, Day Trading auf USDC) bleibt vorläufig | Messung fehlt noch | Vorgabe des Nutzers vom 09.12.2026; DECISIONS #203 | gilt |
| 09.12.2026 | **Bitvavo-Gebühren:** Die Werte aus Bauplan J wurden vom Nutzer am 09.12.2026 an der offiziellen Gebührenseite geprüft und gelten als Kostenmodell | Die Gebührenseite war aus der Arbeitsumgebung nicht erreichbar | Mitteilung des Nutzers vom 09.12.2026 | gilt |

## Offene Vorschläge

Keine offenen Vorschläge.

Die Prüfung von Phase 0 (`REVIEW.md`, `REVIEW-NACHPRUEFUNG.md`) hat keine Änderung am Bauplan nötig
gemacht. Was aus der Prüfung bewusst in spätere Phasen gehört, steht in `docs/OFFENE-PUNKTE.md`.
