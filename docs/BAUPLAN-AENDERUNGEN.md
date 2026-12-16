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
| 09.12.2026 | **Abschlussprüfung als Konsistenzprüfung (Bauplan F):** Die Abschlussprüfung auf dem unberührten Datensatz ist kein eigener Signifikanztest. Bestanden, wenn das Nettoergebnis nach Kosten über null liegt UND nicht unter dem 5. Perzentil der Verteilung, die aus der Validation für diesen Zeitraum zu erwarten war. Die strengen Schwellen (Bootstrap, Deflated Sharpe, Zufallsvergleich) gelten weiter nur in der Validation. „Sicherheitsniveau durch Zahl der Prüfungen teilen“ entfällt für die Abschlussprüfung; die Grenze von 5 Prüfungen je Datensatz und der Versuchszähler bleiben | Rechnung: 6 Monate reichen statistisch nicht, um allein Sicherheit zu zeigen (eine Strategie mit wahrer Sharpe Ratio 1,5 bestünde die strenge Lesart nur in etwa 28 % der Fälle) | Vorschlag unten; Entscheidung des Nutzers vom 09.12.2026 | gilt |
| 09.12.2026 | **Kriterium 7 (Robustheit) um verschobenen Starttag ergänzt:** Das Ergebnis muss positiv bleiben, wenn der Beginn der Daten um 1 bis 6 Kerzen verschoben wird. Der Test zählt nicht als neuer Versuch. Alle anderen Freigabekriterien bleiben unverändert | Testergebnis: `momentum_rotation` ergibt je nach Starttag −34,9 % bis +657,1 % | `docs/PHASE2-ERGEBNISSE.md`; Entscheidung des Nutzers vom 09.12.2026 | gilt |
| 09.12.2026 | **Day Trading pausiert:** Die vier Day-Trading-Strategien sind Retired, der Day-Trading-Topf im Portfolio Manager ist 0, keine Day-Trading-spezifische Arbeit in Phase 3. Die Aufzeichnung von Spread und Tiefe der USDC-Paare läuft weiter, sobald der Server steht. Neue Day-Trading-Ideen nur über die Research-Funktion mit Versuchsbudget | Ergebnis Phase 2: alle vier verlieren nach Kosten auf USDC; auf Euro-Paaren ist die Kostenregel praktisch nicht erfüllbar | `docs/PHASE2-ERGEBNISSE.md`; Entscheidung des Nutzers vom 09.12.2026 | gilt |
| 09.12.2026 | **`momentum_rotation` Retired** wegen Abhängigkeit vom Starttag | wie oben | wie oben | gilt |
| 10.12.2026 | **Höchstanteile im Portfolio Manager (Bauplan C):** höchstens 20 % des Kapitals je Coin und 20 % je Strategie, gemessen am Positionswert (Menge × aktueller Kurs, wartende Einstiege eingerechnet) | Bauplan C nennt Obergrenzen, aber keine Werte | Entscheidung des Nutzers vom 10.12.2026; `config/default.toml` `[portfolio]`; `trading/portfolio.py`; `tests/test_portfolio.py` | gilt |
| 10.12.2026 | **Fester Betrag für Approved:** 100 €, vorläufig. Endgültig entscheidet der Nutzer in Phase 6 | Bauplan C/D nennt keinen Betrag | Entscheidung des Nutzers vom 10.12.2026; `config/default.toml` `approved_amount_eur` | gilt vorläufig bis Phase 6 |
| 10.12.2026 | **Swing-Topf bleibt bei 70 %,** die 30 % des pausierten Day-Trading-Topfs bleiben Reserve | Frage nach dem Pausieren des Day Tradings (offener Punkt 49) | Entscheidung des Nutzers vom 10.12.2026; `config/default.toml` `[risk.swing]` `capital_share`; `tests/test_retired.py` | gilt, Punkt 49 geschlossen |
| 10.12.2026 | **Klarstellung zu Nachprüfung Phase 0, N7** (Nummer am 16.12.2026 berichtigt, vorher irrtümlich N6; Beleg: REVIEW-PHASE3.md, Teil B)**:** Ein Einstieg, der während eines Halts (Pause, Glattstellung, Stopp des Risk Managers, veraltete Daten, gestörte Börse) abgelehnt wurde, wird nach der Freigabe **nicht** nachgeholt; er wäre so veraltet wie ein Einstieg auf alten Daten. Ein Ausstieg wird nachgeholt, auch über einen Neustart hinweg. Das ändert die Korrektur N6, die beides nachholte | Umstellung auf den Order-Weg V1.1 (DECISIONS.md 236) | Entscheidung des Nutzers vom 10.12.2026; Tests `test_refused_entry_is_not_caught_up_after_release` und `test_exit_is_caught_up_after_release_even_across_a_restart` in `tests/test_review_phase0.py` | gilt |
| 10.12.2026 | **Fehlerbremse im Order State Manager (Bauplan H):** höchstens 10 gesendete Orders in 60 Sekunden (`[orders] max_per_minute`, nur über das Repository änderbar, Agenten haben keinen Zugriff). Darüber: Pause und Meldung. Stops und Orders der Glattstellung zählen mit und lösen die Bremse aus, werden aber nie blockiert; eine laufende Glattstellung wird nicht auf Pause herabgestuft. Keine Risikogrenze, sondern Schutz gegen eine Order-Schleife durch einen Programmfehler. Dazu zwei Regeln: höchstens ein aktiver Stop je Position (Strategie und Markt); offene Verkaufsorders plus neue Verkaufsorder übersteigen nie die gehaltene Menge (je Strategie die eigene Position, bei der Glattstellung der Bestand an der Börse), sonst wird nicht gesendet: Pause und Meldung | Mit dem alten Risk Manager entfiel „Orders je Minute“; der neue Weg hatte keine gleichwertige Bremse gegen neue Orders mit neuen IDs | Entscheidung des Nutzers vom 10.12.2026; `trading/osm.py`; Tests in `tests/test_osm.py` (Abschnitt Fehlerbremsen) | gilt |
| 10.12.2026 | **Börsenkonto nur für Trady:** Das Bitvavo-Konto (und im Paper-Betrieb die Paper-Börse) gehört ausschließlich Trady. Keine eigenen Bestände, keine Käufe von Hand, kein zweites Programm auf demselben Konto: die Glattstellung verkauft alles, was auf dem Konto liegt (Bauplan H, Schritt 4) | Glattstellung liest den Bestand von der Börse, nicht aus der Datenbank | Vorgabe des Nutzers vom 10.12.2026; `docs/NOTFALL.md`; `docs/DEPLOY.md` | gilt |
| 10.12.2026 | **Gemeinsame Größenfunktion, Engine-Version 2 (Rechenkern):** Backtest und Order-Weg rufen dieselbe Funktion `core/sizing.py` `size_entry` auf: Kostenregel, Risiko je Trade ÷ Verlust je Stück bis zum Stop, offenes Gesamtrisiko, gebundenes Kapital (Topf und gesamt), Höchstanteile je Coin und je Strategie, Abrundung auf die Nachkommastellen der Börse, Mindestwert. Keine zweite Kopie der Formel. Wie im Order-Weg handelt der Backtest nur den Wechsel des Ziels von 0 auf über 0 und zurück; eine Gewichtsänderung bei offener Position handelt nicht. Ohne Stop (nur Messlatte und Kontrollen) gilt weiter das Zielgewicht. Gespeicherte Läufe tragen die Engine-Version; alte Läufe (Version 1) bleiben gespeichert, `trady rerun` wiederholt sie nicht mit dem neuen Code. Vergleich Paper gegen Backtest: Zeit, Menge, Preis und Ergebnis exakt; nur nach einer verspäteten Kerze darf die Zeit um höchstens die Wartefrist plus eine Sekunde später liegen | Vergleich Paper gegen Backtest war nur je Trade in Prozent möglich, weil der Backtest nach Zielgewicht rechnete (DECISIONS.md 236) | Entscheidung des Nutzers vom 10.12.2026 („Weg A“); `core/sizing.py`, `trading/risk/rules.py`, `trading/portfolio.py`, `research/engine.py`; Tests `test_paper_trades_match_the_backtest_exactly`, `test_exchange_stop_fills_like_the_backtest` (`tests/test_trading.py`), `test_live_loop_matches_backtest_over_the_same_period`, Ende-zu-Ende-Neustart (`tests/test_runner.py`), verspätete Kerze `test_catch_up_after_downtime_does_not_buy_on_stale_data` (`tests/test_no_trade.py`), `tests/test_sizing.py`; Neurechnung in `docs/PHASE2-ERGEBNISSE.md` | gilt; kommt auf die Liste der Vollprüfung |

## Offene Vorschläge

Keine offenen Vorschläge.

Die Prüfung von Phase 0 (`REVIEW.md`, `REVIEW-NACHPRUEFUNG.md`) hat keine Änderung am Bauplan nötig
gemacht. Was aus der Prüfung bewusst in spätere Phasen gehört, steht in `docs/OFFENE-PUNKTE.md`.

## 09.12.2026: Vorschlag (angenommen am 09.12.2026, in der Fassung des Nutzers, siehe Tabelle): Maßstab der Abschlussprüfung

**Anlass.** Der Bauplan (F) verlangt „Abschlussprüfung bestanden“ und „Das Sicherheitsniveau wird durch die
Zahl bisheriger Prüfungen geteilt“, nennt aber nicht, was „bestanden“ heißt.

**Umgesetzt ist die wörtliche Lesart** (DECISIONS 218): bestanden, wenn die untere Grenze der Nettorendite im
Block-Bootstrap zur Irrtumsschwelle 5 % / k über null liegt.

**Erkenntnis (Rechnung).** Sechs Monate sind dafür sehr wenig Daten. Eine Strategie mit einer wahren Sharpe
Ratio von 1,5 erreicht in einem halben Jahr im Mittel nur etwa 1,06 Standardfehler Abstand zur Null, nötig sind
1,645. Sie besteht die erste Prüfung nur in etwa 28 % der Fälle, die fünfte (Schwelle 1 %) in etwa 10 %. Eine
gute Swing-Strategie fiele also meist durch und wäre danach Retired.

**Vorschlag zur Entscheidung durch den Nutzer** (eine der beiden Varianten, bis dahin gilt die strenge):
1. Die Prüfung fragt, ob das Ergebnis dem Backtest widerspricht, statt ob es für sich allein signifikant ist:
   bestanden, wenn die Nettorendite nach Kosten positiv ist UND nicht unter der unteren Grenze des
   Bootstrap-Intervalls liegt, das der Walk-Forward für sechs Monate erwarten lässt (Schwelle geteilt durch k).
2. Die strenge Lesart bleibt, aber durchgefallen heißt nur dann Retired, wenn die Nettorendite negativ ist.
   Bei positiver, aber nicht signifikanter Rendite bleibt die Version Challenger mit mindestens 12 Wochen Paper.

Bis zur ersten Prüfung vergeht ohnehin Zeit: Punkt 8 (gemessener Spread) ist vorher nicht erfüllbar.

## 09.12.2026: Vorschlag (angenommen am 09.12.2026, siehe Tabelle): Robustheit gegen verschobenen Starttag

**Anlass (Testergebnis).** `momentum_rotation` schichtet alle 7 Tage um. Auf den Kraken-Daten ergibt derselbe Lauf
je nach Starttag zwischen −34,9 % und +657,1 % (Start 13. bis 18.01.2018, Tabelle in `docs/PHASE2-ERGEBNISSE.md`).

**Vorschlag.** Punkt 7 des Freigabe-Prüfprogramms (Robustheit) um eine Bedingung ergänzen: Das Ergebnis bleibt
positiv, wenn der Beginn der Auswertung um 1 bis 6 Kerzen verschoben wird (bei Strategien mit festem Rhythmus).

**Stand.** Nicht umgesetzt, weil der Bauplan (F) die Bedingungen von Punkt 7 abschließend nennt. Das Prüfprogramm
lässt die betroffene Strategie auch ohne diese Bedingung nicht durch.
