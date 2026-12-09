# Unabhängige Prüfung Phase 2 (Strategien, Statistik, Register)

Stand 09.12.2026. Geprüft: `git diff 10e3817..HEAD` (sieben Commits bis `283bbae`) gegen `docs/BAUPLAN.md`,
Abschnitt „V1.1 final“. Grundlage waren nur Bauplan und Code. Die Belegtests stehen in
`tests/test_review_phase2.py`; alle sechs schlagen mit dem geprüften Stand fehl.

## Kurzfassung

| Stufe | Zahl | Funde |
|---|---|---|
| hoch | 1 | P2-F01 |
| mittel | 5 | P2-F02 bis P2-F06 |
| niedrig | 9 | P2-N01 bis P2-N09 (davon zwei als Vermutung gekennzeichnet) |

- **Kein Fund am Order-Weg und an den Risikogrenzen** (Phase 2 ändert dort nichts). **Geldberechnung:** Die
  Rechnung der Engine stimmt auf den Cent mit meiner Handrechnung überein (117 von 117 Trades eines echten Laufs).
- Der hohe Fund betrifft Punkt 6 des Prüfprogramms: Die „gleiche Exposition“ wird als Zeitanteil statt als
  durchschnittlich investierter Anteil gemessen. Auf den echten Daten sind dadurch **beide** bisher als erfüllt
  ausgewiesenen Punkte 6 (Versionen 2 und 10) falsch erfüllt.
- Die fünf mittleren Funde betreffen das Register und die Abschlussprüfung: Approved ohne die strengere
  DSR-Schwelle, Critic-Einwände verschwinden durch einen zweiten Lauf, ein abgebrochener Prüfungsversuch geht
  verloren und wird später zu „erfüllt“, das Prüfprogramm misst ein fremdes Raster statt der Version, und es
  merkt nicht, wenn sich der Code einer Version geändert hat.
- Was hält: Walk-Forward ohne Zukunftsblick (Stichtagstest auf echten Daten), Kaufen und Halten exakt,
  Statistik (Gruppen, Block-Bootstrap, Deflated Sharpe Ratio, Kostenregel) von mir unabhängig nachgerechnet,
  111 Zufallsstrategien und 12 überangepasste Zufallsstrategien auf echten Kursen: keine besteht.
- Mutationsproben: 40 gezielte Fehler in einer getrennten Kopie des Codes; 28 bemerkt die Testreihe, 12 nicht (P2-N07). Unbemerkt bleibt unter anderem, wenn `approved` auch vom Akteur `system` gesetzt werden darf.

## 1. Abgleich mit dem Bauplan

Getan: Abschnitte D, E, F, K und B (Kostenregel) Zeile für Zeile gegen `gates.py`, `registry.py`, `critic.py`,
`costrule.py`, `stats.py`, `walkforward.py`, `runner.py`, Migration 0007 und die neuen Befehle gelesen;
`DECISIONS.md` 206 bis 225, `docs/OFFENE-PUNKTE.md` und `docs/BAUPLAN-AENDERUNGEN.md` dagegengehalten.

| Vorgabe (V1.1 final) | Befund |
|---|---|
| Status Research … Retired, nur angefügt, nie überschrieben | erfüllt. Sieben Tabellen mit Sperre gegen Ändern und Löschen (Migration 0007) |
| Approved und Champion nur mit Freigabe des Nutzers | erfüllt, auch in der Datenbank (`CHECK`). Es fehlt aber die Schwelle DSR ≥ 0,95: **P2-F02** |
| Validation → Challenger nur mit allen zehn Punkten | erfüllt (`set_status` prüft das letzte Prüfprogramm, auch für `admin`) |
| F1 Kontrolltests | erfüllt (vier Kontrollen der Engine je Prüfprogramm) |
| F2 100 bzw. 30 Gruppen, mehrere Marktphasen | erfüllt. „Mehrere“ = 2 Phasen mit je 3 Gruppen (DECISIONS, in `[gates]`) |
| F3 90-%-Bootstrap, 5.000 Ziehungen, fester Seed, Block ≥ längste Haltedauer | erfüllt, mit Schwäche bei wenigen Blöcken: P2-N02 |
| F4 DSR ≥ 0,90, Versuche = Varianten der Familie, mindestens 10 | erfüllt; Formel von Hand bestätigt. Gezählt wird der Versuchszähler (`experiments`), Wiederholungen derselben Variante zählen einmal |
| F5 besser als 95 % von 1.000 Zufallsstrategien | erfüllt (gleiche Trade-Zahl, Haltedauern, Gewichte je Markt) |
| F6 Kaufen und Halten bei GLEICHER durchschnittlicher Exposition | **weicht ab: P2-F01** |
| F7 Robustheit (vier Teile) | erfüllt. Verschobene Parameter laufen auf dem ganzen Entwicklungszeitraum, nicht auf den ungesehenen Abschnitten (vertretbar) |
| F8 Validierung auf dem Handelsmarkt, USDC in USDC und Euro | erfüllt; zu wenig Historie wird zur Auflage (E). Schwäche: P2-N03 |
| F9 je Version genau einmal, durchgefallen = Retired, Sicherheitsniveau geteilt, nach 5 verbraucht, sonst 12 Wochen Paper | im Normalfall erfüllt (auch Zwillinge mit gleichem Prüfungsschlüssel). Lücke bei Abbruch: **P2-F04**. Die Teilung zählt die laufende Prüfung mit (1., 2., … Prüfung: 5 %, 2,5 %, …), das ist strenger als der Wortlaut und in Ordnung |
| F10 Critic ohne offenen Einwand; schließen nur durch den Menschen | Schließen selbst ist sauber (nur `admin`, mit Grund, unveränderlich). Umgehung durch Wiederholen: **P2-F03** |
| D Version = Code-Stand + Parametersatz + Datenversion | bei der Anmeldung erfüllt, im Prüfprogramm und in der Abschlussprüfung nicht geprüft: **P2-F05**, **P2-F06** |
| D Steckbrief mit Gegenseite; B Stop | erfüllt. Ohne Gegenseite und Stop lässt sich keine Strategie anmelden; alle acht haben beides |
| D Filter als eigener Eintrag gegen „Filter aus“ | erfüllt (Art `filter`, zweiter Walk-Forward ohne Filter). „Zuteilungsregel“ ist als Art `allocation` nur im Datenmodell vorgesehen; es gibt noch keine solche Regel |
| B Kostenregel 15 % | als Bericht erfüllt (`cost-check`), Durchsetzung je Trade gehört zu Phase 3 (so dokumentiert) |
| K Critic: feste Ausgabe, kein Zugriff auf Schlüssel, Orders, Einstellungen | erfüllt. Der Critic bekommt nur Steckbrief und Zahlen aus dem eigenen Code; Schlüssel nur aus der Umgebung; Kosten über das Tageslimit (`MeteredLLM`) |

Sicherheitsregeln in den Änderungen: keine Secrets im Code oder in Ausgaben, kein `except: pass`, keine neuen
Abhängigkeiten, Zeiten UTC, kein TODO oder Platzhalter gefunden. Gleitkommazahlen stehen nur in der Statistik
(Renditen, Kennzahlen), nicht in Geldbeträgen oder Preisen.

Ausdrücklich in Ordnung und darum kein Fund: Punkt 5 gilt bei Version 6 als erfüllt, obwohl sie verliert (im
Bericht erklärt); die Positionsgröße im Backtest folgt Zielgewichten statt Risiko / Stop-Abstand (DECISIONS 208,
kommt mit Phase 3); die beiden Vorschläge in `BAUPLAN-AENDERUNGEN.md` sind nicht umgesetzt, wie dort gesagt.

## 2. Handrechnung

**Lauf.** `breakout` (20/10) auf Kraken BTC, ETH, XRP gegen Euro, Tageskerzen ab 13.01.2018, Startkapital
1.000 €, Stop 10 % aus dem Steckbrief, Kosten: Taker 0,25 %, halber Spread 0,03 %, Slippage 0,05 %. Ohne
Datenbank-Eintrag gerechnet. 117 Trades, 47 davon am Stop beendet, Endkapital 9.375,37 €. Drei Trades mit
festem Seed (4711) zufällig gezogen, dazu ein zweiter Stop-Trade.

| | Trade 62, BTC | Trade 111, XRP | Trade 17, ETH (Stop) |
|---|---|---|---|
| Signal | 08.01.2023, Schluss 16.050,2 über dem 20-Tage-Hoch | 15.03.2026, Schluss 1,26706 | 21.06.2019, Schluss 259,99 |
| Einstieg: nächste Eröffnung × 1,0008 | 16.052,4 → 16.065,24192 | 1,26729 → 1,268303832 | 259,98 → 260,187984 |
| Betrag (ein Drittel des Kapitals von 4.032,74 / 10.703,90 / 1.159,57) | 1.344,247 € | 3.567,966 € | 386,522 € |
| Stück = Betrag / (Preis × 1,0025) | 0,083465602 | 2.756,38666 | 1,481845791 |
| Gebühr Einstieg (0,25 %) | 3,3522 € | 8,7398 € | 0,9639 € |
| Stop = Einstand mit Gebühr × 0,90 | 14.494,86 (nicht erreicht) | 1,14433 (nicht erreicht) | 260,83845 × 0,9 = 234,75461 |
| Ausstieg | Signal 09.02.2023; Eröffnung 20.300,0 × 0,9992 = 20.283,76 | Signal 26.03.2026; 1,17964 × 0,9992 = 1,178696288 | 11.07.2019: Eröffnung 256,54 über, Tief 233,11 unter dem Stop → 234,75461 × 0,9992 = 234,56680 |
| Gebühr Ausstieg | 4,2325 € | 8,1224 € | 0,8690 € |
| Ergebnis | 1.692,996 − 4,232 − 1.344,247 = **+344,52 €** (+25,63 %) | 3.248,933 − 8,122 − 3.567,966 = **−263,86 €** (−7,53 %) | 0,9 × 0,9992 × 0,9975 − 1 = −10,2968 % → **−39,80 €** |
| Engine | +344,516 € | −263,855 € | −39,800 € |

Vierter Trade (47, XRP, Stop am 16.11.2021): Einstand 1,04621323, Stop 0,94159190, Ausführung 0,94083863,
Ergebnis −224,47 €, ebenfalls gleich. Danach habe ich **alle 117 Trades** mit eigenem Code nachgerechnet
(Einstiegspreis, erster Tag mit Tief unter dem Stop, Ausstiegspreis, Ergebnis; kein Stop übersehen): 0
Abweichungen, Summe der Trade-Ergebnisse = Endkapital − 1.000 € (8.375,365064 €).

**Statistik, unabhängig nachgerechnet** (Walk-Forward von Version 10 nachgestellt: 11 Abschnitte, 82 Trades,
1.980 Tage, Nettorendite 480,8 %; identisch mit dem gespeicherten Prüfprogramm 6):

| Wert | Programm | eigene Rechnung |
|---|---|---|
| Trade-Gruppen (eigener Code: Verbund über gleichen Einstiegstag oder Überlappung) | 39 | 39 |
| Block-Bootstrap, untere Grenze (eigener Code, Reihe wirklich aus Blöcken von 165 Tagen zusammengesetzt) | 21,353 % | 21,353 % (Median 449,5 %, oben 3.050,5 %: gleich). Andere Seeds: 14,5 % bis 21,9 % |
| DSR Version 10, von Hand: SR 0,05780 je Tag, T = 1.980, Streuung 1/1.979, erwartetes Maximum von 10 Versuchen 0,02248 × (0,4228 × 1,2816 + 0,5772 × 1,7890) = 0,03539; (0,05780 − 0,03539) × √1.979 / √(1 + 0,1225 × 0,0578 + 13,326/4 × 0,0578²) = 0,9876; Φ = 0,838 | 0,8383 | 0,838 |
| DSR-Formel am Beispiel der Autoren (N = 100, Streuung 0,5 pro Jahr, 250 Tage): erwartetes Maximum 0,1132 | – | 0,1132 (stimmt mit der Veröffentlichung) |
| Kostenregel Euro: Limit/Limit 0,30 % → kleinster Stop 0,30 × 0,85 / 0,15 = 1,70 %; Limit/Market 0,48 % → 2,72 %; Market/Market 0,66 % → 3,74 %; vwap_reversion (Stop 1,5 %): 0,66 / 2,16 = 30,6 % | 1,70 / 2,72 / 3,74 %, 31 % | gleich |
| Exposition Version 10: Anteil der Kerzen mit Position | 50,7 % | 50,7 % |
| Exposition Version 10: durchschnittlich investierter Anteil (aus Ausführungen und Schlusskursen) | – | **33,3 %** → P2-F01 |
| Kaufen und Halten BTC: 1.000 / (11.764,8 × 1,0008 × 1,0025) × 54.711,6 | 4.635,143552 € | 4.635,143552 € (Differenz 0) |

## 3. Zukunftstest

- **Walk-Forward mit Abstand, echte Daten:** `breakout` mit drei Parametersätzen, 12 Abschnitte, Abstand 30
  Kerzen. Alle Kerzen ab dem Beginn des 5. Testabschnitts (28.03.2022) zufällig um bis zu ±30 % verändert. Bis
  zum Stichtag bleiben gleich: gewählte Parameter und Trainings-Sharpe der Abschnitte 1 bis 5, alle 28 Trades,
  alle 720 Punkte der Wertkurve, alle 51 Signale. Der Trainingsabschnitt endet jeweils 30 Kerzen vor dem
  Testabschnitt. Kein Zukunftsblick.
- **Stop aus dem Steckbrief:** fester Anteil unter dem Einstand, ausgelöst erst ab der Einstiegskerze; in der
  Nachrechnung aller 117 Trades kein Stop zu früh oder übersehen.
- **Statistik:** gerechnet wird auf den verketteten ungesehenen Abschnitten. Die Marktphasen kommen aus einem
  Zähler, der Kerze für Kerze fortschreibt (kein Blick voraus). Eine Unschärfe: die Länge des Abstands kommt
  aus einem Vorlauf über alle Daten (P2-N04).
- **Critic und Register:** bekommen nur fertige Zahlen; kein Zugriff auf Kerzen.
- **Unberührter Datensatz:** `validate`, `refresh_gates`, `register`, Wiederholung von `final-exam`, Zwilling
  mit gleichem Prüfungsschlüssel, zweite Prüfung nach bestandener oder nicht bestandener: alles gesperrt oder
  ohne Zugriff (Tests in `tests/test_gates.py`, von mir nachvollzogen). Ein direkter Lesezugriff aus meinem
  Prüfskript auf gesperrte Kerzen wurde abgelehnt und protokolliert (siehe „Nicht geprüft“). Offen sind zwei
  Wege: der abgebrochene Versuch (**P2-F04**) und die geänderte Schreibweise eines Parameters (P2-N01).

## 4. Kontrolltest

Auf echten Kursen (Kraken-Tageskerzen ab 2018, in eine Wegwerf-Datenbank kopiert und dort als gemessener
Handelsmarkt geführt, damit Punkt 8 nicht ohnehin alles aufhält; Critic-Modell ohne Einwand):

| Versuch | Ergebnis |
|---|---|
| 111 Zufallsstrategien (Einstieg mit 8 %, Ausstieg mit 12 % je Kerze und Coin, Stop 10 %) | keine besteht. Je Punkt erfüllt: P3 4-mal (3,6 %), P4 0, P5 3-mal (2,7 %), P6 0, P7 0. Kein Lauf erfüllt mehr als zwei der Punkte 3 bis 7 |
| Kalibrierung von Punkt 5 | Die Zufallsstrategien liegen im Mittel bei „besser als 43,6 %“ der Vergleichsstrategien (erwartet rund 50 %; leicht streng, weil nur die Strategie einen Stop hat) |
| Überanpassung: 12 Läufe, jeder wählt je Abschnitt den besten von 12 Zufalls-Seeds | keine besteht, kein Lauf erfüllt einen der Punkte 3 bis 7 (höchste DSR 0,26) |
| Gewinn der Zufallsstrategien | Über den ganzen Zeitraum mit Stop im Mittel +5 %, 37 % der Läufe im Plus; Kaufen und Halten bei gleicher Exposition lag bei rund +560 %. Der „Gewinn“ ist Marktanstieg, kein Vorteil. Die Kontrolle der Engine auf Kursen ohne Trend („Zufallseinstiege ergeben die negativen Kosten“) ist bei jedem Prüfprogramm grün |
| Kaufen und Halten | exakt (Abschnitt 2) |
| Rückblick im Code: Strategie mit fest einprogrammierter Liste der 85 Wochen, in denen BTC im Nachhinein um mehr als 6 % stieg | **erfüllt die Punkte 1 bis 8** (DSR 1,000, besser als 100 % der Zufallsstrategien). Aufgehalten wird sie nur vom Misstrauens-Alarm des Critic (Jahresrendite, Sharpe) und von der Abschlussprüfung |
| Fremdes Raster | eine für sich wertlose Version bekommt die Punkte 2, 3, 5, 6 und 8 gutgeschrieben: **P2-F05** |

Zum vorletzten Punkt: Das ist kein Fehler des Programms. Wissen, das im Code steckt, kann keine Statistik auf
den Entwicklungsdaten erkennen; dafür gibt es den unberührten Datensatz. Es zeigt aber, dass die
Abschlussprüfung die einzige technische Sperre dagegen ist. Darum wiegen P2-F04 und P2-F06 schwerer, als sie
für sich aussehen.

## 5. Fehlerfälle

| Fall | Ergebnis |
|---|---|
| Datenlücke in den Entwicklungsdaten | abgelehnt vor dem Lauf (`DataQualityError`, Rückgabe 4); ohne Angabe gilt jetzt die Regel der Konfiguration |
| Zu wenig Daten für ein Fenster | `ABGELEHNT: Zu wenig Daten …` mit Zahlen, Rückgabe 4; kein Statuswechsel |
| Euro-Kurs fehlt, endet zu früh oder hat eine Lücke | Backtest, Walk-Forward, `validate`: Abbruch vor dem Lauf. Abschlussprüfung: Abbruch, bevor gesperrte Kerzen gelesen werden, Versuch bleibt erhalten |
| Abbruch mitten in `validate` (nachgestellt: Abbruch im Critic-Schritt) | Zustand stimmig: kein Prüfprogramm gespeichert, Status unverändert, Läufe und Versuche stehen da; Wiederholung zählt die Varianten nicht doppelt (2 im Register vor und nach dem dritten Lauf) |
| Abbruch mitten in `final-exam` nach dem Verbrauch | **P2-F04**: Versuch weg, nichts im Register, später „erfüllt“ |
| Technischer Fehler (Ausnahme) nach dem Verbrauch | als nicht bestanden festgehalten, Version Retired (vorhandener Test) |
| Abgelehnte Statuswechsel über die Kommandozeile | `challenger` ohne Prüfprogramm, `approved` aus Validation, fremder Akteur, Einwand schließen als `system`: jeweils `ABGELEHNT`, Rückgabe 4, kein Eintrag |
| Critic ohne Schlüssel oder nicht erreichbar | Bericht „nicht gelaufen“, Punkt 10 nicht erfüllt, nichts erfunden. Unerwarteter Fehler im Modell-Aufruf: das Prüfprogramm bricht ab, ohne etwas zu speichern |
| Antwort des Modells außerhalb des Formats | kein Urteil (vorhandener Test) |
| `kraken-fetch`: Teil mit falscher Prüfsumme, Prüfsummen-Datei mit fremden Namen, Pfaden oder leer | Abbruch, Teil gelöscht (vorhandene Tests; Mutation „Pfad im Namen erlaubt“ siehe Abschnitt 6). Grenze: P2-N08 |

## 6. Tests prüfen

40 Mutationsproben: je eine gezielte Änderung an einer Stelle von `src/`, danach die Tests der Phase 2
(`test_stats`, `test_costrule`, `test_phase2_profile`, `test_gates`, `test_open_points_phase2` und die Kraken-Tests).
Die Proben liefen in einer getrennten Kopie des Repositorys im Scratch-Verzeichnis; `src/` im Arbeitsverzeichnis
wurde dafür nie angefasst. Die unveränderte Kopie war grün (111 Tests). Ergebnis: **28 erkannt, 12 nicht erkannt**.

Erkannt (Auswahl): Kostenregel ohne Kosten, Gruppen statt Trades, DSR mit zu wenigen Versuchen, Embargo-Minimum,
Schwelle der Abschlussprüfung nicht geteilt, bestanden trotz Grenze ≤ 0, durchgefallen ohne Retired, Bericht
bestanden mit 8 statt 10 Punkten, Abschlussprüfung ohne Punkte 1 bis 8, `approved` ohne Namen, Einwand schließen
ohne Menschen-Prüfung, wirkungslose Lücke im Walk-Forward, Punkt 9 ohne Datensatz ohne Auflage, Blocklänge 1,
Stop aus dem Steckbrief im einfachen Lauf ignoriert, Zufallsstrategien ohne Kosten, neues Prüfprogramm für Retired,
zweite Abschlussprüfung je Version, „Critic nicht gelaufen“ als „kein Einwand“.

Nicht erkannt:

| Nr. | Mutation | Bedeutung |
|---|---|---|
| M07 | Bootstrap: Rand `(1 - level)` statt `(1 - level) / 2`, also 80-%- statt 90-%-Intervall | Punkt 3 wird strenger oder lockerer, ohne dass ein Test es merkt |
| M19 | Punkt 7: „Mehrheit der Fenster“ zu „Hälfte reicht“ (`>` zu `>=`) | Grenzfall ungeprüft |
| M20 | Punkt 7: Bedingung „doppelte Kosten nicht negativ“ fest auf erfüllt | eine der Robustheits-Bedingungen ist ohne Test |
| M23 | **`approved` darf auch der Akteur `system` setzen** (`_is_user(actor)` entfernt) | Freigabe-Schranke; der vorhandene Test prüft nur den fehlenden Namen |
| M24 | Zufallsvergleich `<` zu `<=` | Grenzfall ungeprüft |
| M25 | Prüfsummen-Datei: Pfad im Dateinamen erlaubt | Schutz beim Herunterladen ohne Test |
| M27 | Punkt 8: Datenebene egal (`data_level == "venue"` entfernt) | Punkt 8 würde auf Referenzdaten als erfüllt gelten |
| M29 | Zahl der Versuche: nur Varianten mit Sharpe zählen | DSR wird günstiger |
| M31 | Punkt 7: Bedingung „ohne die besten 5 %“ fest auf erfüllt | Robustheits-Bedingung ohne Test im Prüfprogramm |
| M32 | Punkt 8 mit eigenem Handelsmarkt: Verlust reicht | Punkt 8 ohne Test auf das Ergebnis |
| M35 | Walk-Forward ignoriert den Stop aus dem Steckbrief | das Prüfprogramm rechnet dann ohne Schutz-Stop |
| M40 | Gruppen-Minimum Day Trading (100) fällt auf den Swing-Wert | Punkt 2 für Day Trading ohne Test |

Der Code ist an allen zwölf Stellen heute richtig; es fehlt nur der Test, der eine spätere falsche Änderung
auffangen würde. Am wichtigsten sind M23 (Freigabe), M35 (Stop) und M27/M32 (Punkt 8).

Abhängigkeit von Zustand, Uhrzeit, Reihenfolge:

- Keiner der neuen Tests liest die Uhr; Seeds sind fest.
- `tests/test_gates.py` meldet zwei Teststrategien dauerhaft in der Strategie-Liste des Prozesses an (wie mein
  Belegtest auch). Das ist eine echte Abhängigkeit vom Zustand: `tests/test_phase2_profile.py::
  test_every_strategy_names_its_counterparty_and_has_a_stop_except_the_benchmark` prüft ALLE angemeldeten Strategien
  und überspringt nur Namen mit dem Anfang `test_`. Mein Belegtest hatte zuerst Namen ohne diesen Anfang und hat
  damit genau diesen Test im Gesamtlauf rot gemacht; ich habe meine Strategien deshalb in `test_review_p2_*`
  umbenannt. Die vorhandenen Tests halten sich an die Regel, sie steht aber nirgends (zu P2-N06).
- `test_git_status_output_marks_the_run_as_dirty` setzt voraus, dass das Verzeichnis `.git` existiert (P2-N06).

Gesamtlauf der ganzen Testreihe mit meinem Belegtest (`pytest -q` ohne Dateiangabe, nach der Umbenennung): 570 Tests, 564 bestanden, 6 fehlgeschlagen. Die sechs sind genau `test_p2_f01` bis `test_p2_f06` in `tests/test_review_phase2.py`, jeder aus dem im Fund genannten Grund; kein vorhandener Test schlägt fehl.

## Funde

### P2-F01 (hoch): Punkt 6 vergleicht nicht bei gleicher durchschnittlicher Exposition

- **Ort:** `src/trady/research/gates.py:304` (`wf.metrics.exposure`), Herkunft `src/trady/research/metrics.py:100`
  und `src/trady/research/engine.py:291` (`res.invested.append(position_value > DUST)`).
- **Beschreibung:** Der Bauplan (F6) und DECISIONS 214 verlangen Kaufen und Halten bei gleicher
  DURCHSCHNITTLICHER Exposition. Verwendet wird der Anteil der Kerzen, an denen irgendeine Position bestand.
  Bei mehreren Coins mit je einem Drittel Gewicht (alle Swing-Strategien) ist das deutlich mehr als der
  durchschnittlich investierte Anteil. Die Messlatte bekommt dadurch zu viel Risiko: ihr Drawdown ist der
  Maßstab für „ähnliches Risiko“ (höchstens das 1,2-Fache) und für „deutlich geringerer Drawdown“. Eine
  Strategie mit mehr Drawdown, als ihr bei ihrer wirklichen Exposition zusteht, besteht so Punkt 6.
- **Beleg auf echten Daten** (eigene Rechnung aus Ausführungen und Schlusskursen, Skript
  `/tmp/claude-0/s/999930087801/scratchpad/review2/wf10.py` und
  `/tmp/claude-0/s/999930087801/scratchpad/review2/alltrades.py`):

  | Version | Exposition im Programm | wirklich investiert | Messlatte im Programm | Messlatte bei wirklicher Exposition | Strategie | Punkt 6 im Programm | Punkt 6 richtig |
  |---|---|---|---|---|---|---|---|
  | 10 breakout, Kraken | 50,7 % | 33,3 % | +358,4 %, Drawdown 47,9 % | +193,6 %, Drawdown 34,1 % | +480,8 %, Drawdown 53,7 % | erfüllt | **nicht erfüllt** (53,7 % > 1,2 × 34,1 %) |
  | 2 breakout, Bitvavo | 52,2 % | 37,0 % | +35,1 %, Drawdown 36,9 % | +26,8 %, Drawdown 27,4 % | +60,0 %, Drawdown 37,9 % | erfüllt | **nicht erfüllt** (37,9 % > 1,2 × 27,4 %) |

  Das sind die beiden einzigen Versionen, bei denen Punkt 6 bisher als erfüllt gilt. Version 10 hätte damit 4
  statt 5 von 10 Punkten (`docs/PHASE2-ERGEBNISSE.md` nennt 5). In die andere Richtung wirkt der Fehler auch:
  bei steigender Messlatte muss eine teilinvestierte Strategie mehr Rendite schlagen als nötig.
- **Test:** `test_p2_f01_gate_six_uses_average_invested_share_not_share_of_time`. Eingabe: Strategie, die an 3
  bis 4 von 7 Tagen mit 10 % des Kapitals investiert ist. Erwartet: Exposition höchstens 15 %. Tatsächlich: 42,4 %.
- **Vorschlag:** In der Engine je Kerze den investierten Anteil (Positionswert / Kapital) festhalten und in
  Punkt 6 dessen Mittel verwenden; „im Markt“ (Zeitanteil) als eigene Kennzahl daneben lassen. Danach die
  Prüfprogramme der Versionen 2 und 10 neu rechnen und den Bericht berichtigen.
- Einordnung: hoch, weil ein Freigabekriterium auf echten Daten falsch als erfüllt ausgewiesen wird (verfälschtes
  Prüfergebnis). Kein Geld- oder Order-Weg betroffen; beide Versionen fallen an anderen Punkten durch.

### P2-F02 (mittel): Approved ohne die strengere DSR-Schwelle und ohne die Auflagen

- **Ort:** `src/trady/research/registry.py:207-211` (`set_status`), `src/trady/research/gates.py:283`
  (`approved_level` wird nur gespeichert).
- **Beschreibung:** F4 verlangt für Approved eine Deflated Sharpe Ratio ≥ 0,95. Das Prüfprogramm rechnet und
  speichert `approved_level`, aber der Wechsel Challenger → Approved prüft nur Akteur und Namen. Ebenso wenig
  werden die Auflagen des Prüfprogramms geprüft („mindestens 12 Wochen Paper“ statt Abschlussprüfung,
  „Paper-Phase verlängert sich“ bei zu kurzer Historie des Handelsmarktes).
- **Test:** `test_p2_f02_approved_needs_the_stricter_deflated_sharpe_level`. Eingabe: Version regulär bis
  Challenger, `approved_level` = False; `set_status(approved, actor="admin", approved_by=…)`. Erwartet:
  abgelehnt. Tatsächlich: Status Approved.
- **Vorschlag:** In `set_status` für Approved das letzte Prüfprogramm lesen: `approved_level` muss wahr sein,
  offene Auflagen werden genannt und müssen vom Nutzer ausdrücklich bestätigt sein. Der Rest der
  Approved-Bedingungen (Mikro-Live) gehört zu Phase 5/6.

### P2-F03 (mittel): Offene Critic-Einwände verschwinden, wenn das Prüfprogramm noch einmal läuft

- **Ort:** `src/trady/research/gates.py:395-397` (gewertet werden nur die Berichte dieses Laufs),
  `src/trady/research/critic.py:166`.
- **Beschreibung:** Einen Einwand schließen darf nur der Nutzer. Läuft `trady validate` für dieselbe Version
  ein zweites Mal, entstehen neue Berichte, und nur diese zählen für Punkt 10. Ein offener Einwand des
  Sprachmodells aus dem ersten Lauf bleibt in der Datenbank offen, wird aber nicht mehr gewertet. Das Modell
  antwortet nicht jedes Mal gleich: wer wiederholt, würfelt neu. Die festen Regeln sind nicht betroffen (sie
  liefern bei gleichen Zahlen dieselben Einwände, die dann erneut zu schließen sind).
- **Test:** `test_p2_f03_open_critic_objection_survives_a_second_gate_run`. Eingabe: Lauf 1 mit Einwand „hoch“
  vom Modell, nicht geschlossen; Lauf 2, Modell ohne Einwand. Erwartet: Punkt 10 nennt den offenen Einwand
  weiter. Tatsächlich: er fehlt in der Bewertung.
- **Vorschlag:** `verdict` wertet alle Berichte des Modells zu dieser Version (oder zu diesem Prüfungsschlüssel)
  mit offenen Einwänden, nicht nur die des letzten Laufs.

### P2-F04 (mittel): Abgebrochene Abschlussprüfung geht verloren und wird später zu „erfüllt“

- **Ort:** `src/trady/research/gates.py:532-542` (`except Exception` fängt keinen Abbruch),
  `src/trady/research/gates.py:557-567` (`_exam_criterion`).
- **Beschreibung:** Der Versuch wird in `load_dataset` verbraucht, das Ergebnis erst nach der Auswertung ins
  Register geschrieben. Bricht der Prozess dazwischen ab (Strg+C, beendeter Prozess, Stromausfall, Fehler beim
  Schreiben des Ergebnisses), steht der Verbrauch in `holdout_usage`, aber nichts in `exam_results`. Folgen:
  (1) die Version ist nicht Retired und Punkt 9 meldet „noch nicht abgelegt“; (2) eine Wiederholung ist
  gesperrt („bereits verbraucht“), der Versuch ist also still verloren, entgegen DECISIONS 218 und Punkt 26 der
  Liste; (3) sobald der Datensatz nach fünf Prüfungen verbraucht ist, gilt Punkt 9 für diese Version als
  erfüllt („kein unberührter Datensatz verfügbar“, Auflage 12 Wochen Paper). War der Lauf schon gespeichert
  (`backtest_runs`, Abschnitt `holdout`), kennt man das Ergebnis und bricht bei schlechtem Ausgang einfach ab.
- **Test:** `test_p2_f04_interrupted_exam_is_not_lost_and_never_turns_into_a_pass`. Eingabe: `KeyboardInterrupt`
  in der Auswertung nach dem Verbrauch, danach vier fremde Prüfungen. Erwartet: Punkt 9 nicht erfüllt, Versuch
  als nicht bestanden im Register, Version Retired. Tatsächlich: Punkt 9 erfüllt mit Auflage, kein Eintrag,
  Status unverändert.
- **Vorschlag:** `_exam_criterion` und `run_exam` fragen zusätzlich `guard.used_by(exam_name(version))`:
  verbraucht ohne Ergebnis heißt nicht bestanden (Eintrag nachtragen, Retired). Zusätzlich `BaseException`
  abfangen, festhalten und weiterreichen.

### P2-F05 (mittel): Das Prüfprogramm misst ein Raster, nicht die angemeldete Version

- **Ort:** `src/trady/research/gates.py:217` (`grid = … if grid else [dict(params)]`), Befehl
  `trady validate <Version> -g name=w1,w2`.
- **Beschreibung:** Mit einem Raster wählt der Walk-Forward je Abschnitt den besten Parametersatz daraus. Der
  Parametersatz der Version muss im Raster nicht einmal vorkommen. Die Punkte 2 bis 6 und (ohne getrennten
  Handelsmarkt) 8 werden dann mit fremden Parametern gerechnet und der Version gutgeschrieben; nur Punkt 7
  (verschobene Parameter) und die Abschlussprüfung benutzen ihren eigenen Satz. Auch wenn der Satz im Raster
  steht, beschreiben die Punkte 2 bis 6 das Auswahlverfahren und nicht die feste Version, die später handelt.
- **Test:** `test_p2_f05_gates_measure_the_registered_parameters_not_a_foreign_grid`. Eingabe: Version mit
  `period=6` (für sich: Punkte 3, 5, 6 nicht erfüllt), Raster `[{"hold": 3, "period": 7}]`. Erwartet: abgelehnt
  oder 3, 5, 6 nicht erfüllt. Tatsächlich: 2, 3, 5, 6 und 8 erfüllt.
- **Vorschlag:** Mindestens: Raster ohne den Parametersatz der Version ablehnen. Besser: Die Punkte 2 bis 7
  immer mit dem festen Parametersatz der Version auf den ungesehenen Abschnitten rechnen; ein Raster dient nur
  dazu, vorher eine Version auszuwählen (und zählt dabei als Versuche).

### P2-F06 (mittel): Prüfprogramm und Abschlussprüfung merken nicht, wenn sich der Code der Version geändert hat

- **Ort:** `src/trady/research/gates.py:214-225` und `:525` (verglichen wird nur `variant_key`);
  Gegenstück mit Prüfung: `src/trady/research/runs.py:262` und `:315` (`rerun`).
- **Beschreibung:** Eine Version ist Code-Stand + Parametersatz + Datenversion (Bauplan D); `code_version` und
  `data_version` stehen im Register. `run_gates` und `run_exam` vergleichen aber weder die Prüfsumme des
  heutigen Strategie-Codes noch die Datenversion mit der Version. Wer nach einem schlechten Prüfprogramm die
  Regeln der Strategie ändert und `revision` nicht hochzählt, prüft den neuen Code unter der alten Version
  weiter, bis hin zur Abschlussprüfung. Im Register steht dann „Version N (Code A) hat bestanden“, gerechnet
  wurde Code B. Das ist die Nachbesserung, die der Prüfungsschlüssel sonst verhindern soll, und sie fällt
  nirgends auf.
- **Test:** `test_p2_f06_gates_refuse_a_version_whose_code_has_changed_since_registration`. Eingabe: Version
  angemeldet, danach andere Code-Prüfsumme. Erwartet: abgelehnt (wie bei `rerun`). Tatsächlich: Prüfprogramm 1
  hängt an Version 1 (Code `9f2ce1db38e4`), gerechnet wurde Code `ffffffffffff`.
- **Vorschlag:** In `run_gates` und `run_exam` `strategy_version(probe)` mit `version.code_version` vergleichen
  und bei Abweichung ablehnen („Code geändert: neue Version anmelden“). Für die Daten: abweichende Datenversion
  mindestens am Prüfprogramm vermerken.

### Niedrige Funde

| Nr. | Ort | Punkt | Vorschlag |
|---|---|---|---|
| P2-N01 | `core/strategies/base.py:93` (`variant_key`), `research/registry.py:87` | Der Prüfungsschlüssel hängt an der Schreibweise der Parameter: `fast=50` und `fast=50.0` (`trady backtest sma_trend -p fast=50.0` läuft und handelt gleich) ergeben zwei Versionen mit zwei Prüfungsschlüsseln. Das ist die kosmetische Änderung, die DECISIONS 217 ausschließen will. Der Nutzen ist klein (die Prüfung ist dieselbe Rechnung und kostet einen der fünf Versuche); nach einem technischen Fehler oder auf dem Nachfolge-Datensatz gibt es so aber eine zweite Prüfung für eine Retired-Version | Zahlen vor dem Schlüssel normieren (ganzzahlige Gleitkommazahl → ganze Zahl) oder Typen gegen `default_params` prüfen |
| P2-N02 | `research/gates.py:239` und `:264`, `research/stats.py:147` | Bootstrap mit wenigen Blöcken: Version 1 hatte Blöcke von 289 bei 360 Tagen, Version 9 von 628 bei 1.440. Ist der Block so lang wie die Reihe, sind alle Ziehungen nur Drehungen derselben Reihe und die untere Grenze ist die Rendite selbst (ein vorhandener Test hält das als Verhalten fest). Außerdem zählt eine am Ende des Vorlaufs noch offene Position nicht als Haltedauer (Immer-investiert-Strategie: Block 99 Tage statt der ganzen Historie) | Punkt 3 als nicht erfüllt werten, wenn weniger als etwa fünf Blöcke in die Reihe passen; offene Positionen in die Haltedauer einrechnen |
| P2-N03 | `apps/cli.py` (`--start`, `--venue-start`), `research/gates.py:374` | Vermutung, nicht als Test belegt: Startdatum der Entwicklungsdaten und des Handelsmarktes sind frei wählbar und zählen nicht als Versuch (gleicher Variantenschlüssel). Punkt 8 verlangt auf dem Handelsmarkt nur „Rendite positiv“ in einem einzelnen Lauf; ein günstig gewähltes `--venue-start` genügt. Die Wirkung des Starttags ist für `momentum_rotation` im Bericht selbst gezeigt | Zeitraum in den Variantenschlüssel des Versuchszählers aufnehmen oder `--venue-start` nur als „ab Beginn brauchbarer Historie“ fest in der Konfiguration führen |
| P2-N04 | `research/gates.py:237-240` | Die Länge des Abstands (und damit die Lage aller Abschnitte) kommt aus einem Vorlauf über den ganzen Entwicklungszeitraum. Neue Daten können so frühere Abschnitte verschieben. Kein Signal sieht dadurch die Zukunft | Abstand je Abschnitt aus den Daten davor bestimmen oder als feste Angabe der Version führen |
| P2-N05 | `apps/cli.py` (`cmd_critic`) | `trady critic N --close B I --actor admin` ohne `--reason` endet mit einem Fehlerprotokoll (`ValueError`) statt mit `ABGELEHNT` | `ValueError` hier abfangen oder `--reason` zur Pflicht machen, wenn `--close` gesetzt ist |
| P2-N06 | `tests/test_open_points_phase2.py:49` | `test_git_status_output_marks_the_run_as_dirty` schlägt fehl, wenn das Verzeichnis `.git` fehlt (etwa in einer Kopie oder im Docker-Image): der Test hängt am Zustand des Arbeitsverzeichnisses. Dazu: `tests/test_phase2_profile.py:30` prüft alle im Prozess angemeldeten Strategien und verlässt sich still darauf, dass Teststrategien mit `test_` beginnen (im Gesamtlauf beobachtet, siehe Abschnitt 6) | im Test `ROOT` auf ein Verzeichnis mit leerem `.git` umbiegen |
| P2-N07 | Tests | Mutationen, die kein Test bemerkt: M07 (Bootstrap 80 statt 90 %), M19, M20, M31 (Punkt 7), M23 (`approved` durch `system`), M24, M25, M27, M32 (Punkt 8), M29 (Zahl der Versuche), M35 (Stop im Walk-Forward), M40 (Gruppen-Minimum Day Trading); Tabelle in Abschnitt 6 | je Mutation ein Test mit einem Wert genau an der Grenze |
| P2-N08 | `intelligence/kraken_archive.py:101` | Prüfsummen-Datei und Teile kommen vom selben Server: wer beide austauscht, besteht `kraken-fetch`. Schutz ist erst der Vergleich des ganzen Archivs in `kraken-import` mit einem Wert aus anderer Quelle; `kraken-fetch` sagt das, nennt aber keine Quelle. Nennt die Datei einen Namen zweimal, gilt still die letzte Zeile | doppelte Namen ablehnen; die erwartete Prüfsumme des ganzen Archivs im Repository führen (`docs/KRAKEN.md`) und schon in `kraken-fetch` vergleichen |
| P2-N09 | `research/runner.py:220` (`final_exam`) | Vermutung: Die frühere Abschlussprüfung über den Strategienamen ist als Befehl entfernt, als Funktion aber weiter aufrufbar und verbraucht dann einen Versuch am Register vorbei (unter dem Namen der Strategie, ohne Eintrag in `exam_results`). Über die Kommandozeile nicht erreichbar | `final_exam` nur noch mit `exam_name` zulassen |

## Nicht geprüft

- **Abschlussprüfung auf den echten Daten:** bewusst nicht ausgeführt (einmaliger Versuch). Verbrauch, Teilung
  der Schwelle und Retired sind nur in Test-Datenbanken geprüft.
- **Critic mit dem echten Sprachmodell:** kein Schlüssel. Format, Fehlerfälle und Kosten-Erfassung nur mit
  Ersatz-Modell.
- **`kraken-fetch` gegen den echten Server** (rund 20 GB) und die Herkunft der Kraken-Daten in der
  Entwicklungs-Datenbank.
- **Punkt 8 auf echten Daten:** ohne gemessenen Spread bei allen Versionen offen; der Weg „erfüllt“ ist nur mit
  nachgestellter Messung in Test-Datenbanken gelaufen.
- **Day-Trading-Läufe (15-Minuten-Kerzen)** habe ich nicht nachgestellt; Handrechnung, Statistik und
  Kontrolltest liefen auf Tageskerzen. Die gespeicherten Prüfprogramme 9 bis 12 habe ich nur gelesen.
- **Filter-Versionen** (`kind = filter`, Vergleich gegen „Filter aus“) nur gelesen, nicht mit eigenem Lauf geprüft.
- **Gleichzeitigkeit** (zwei Prozesse starten dieselbe Abschlussprüfung) nicht geprüft.

**Hinweis zur Entwicklungs-Datenbank:** Ich habe dort nichts registriert, kein Prüfprogramm und keine
Abschlussprüfung ausgeführt; `holdout_usage` und `exam_results` sind leer wie vorher. Ein Prüfskript von mir hat
einmal Kerzen ohne Endzeit angefragt; der Kerzenspeicher hat das abgelehnt und als verweigerten Zugriff
protokolliert (`holdout_access_log`, Eintrag 1, Zweck `research`, nicht erlaubt). Es wurden keine gesperrten
Daten gelesen.

## Korrekturen (nach der Prüfung, vom Erbauer)

| Fund | Stand | Korrektur |
|---|---|---|
| P2-F01 hoch | behoben | Die Engine hält je Kerze den investierten Anteil fest (`invested_share`); Punkt 6 vergleicht mit dessen Mittel. „Im Markt“ (Zeitanteil) bleibt als eigene Angabe. Prüfprogramme der Versionen 1 bis 4 und 9 bis 12 neu gerechnet: Version 10 hat 33 % Exposition, Messlatte +193,6 % bei 34,1 %, Punkt 6 nicht erfüllt (wie vom Prüfer nachgerechnet). `docs/PHASE2-ERGEBNISSE.md` berichtigt |
| P2-F02 mittel | behoben | `set_status(approved)` aus Challenger verlangt ein bestandenes Prüfprogramm, `approved_level` in Punkt 4 und die ausdrückliche Bestätigung offener Auflagen (`--confirm-conditions`); die Auflagen stehen dann im Grund des Statuswechsels |
| P2-F03 mittel | behoben | `verdict` wertet zusätzlich alle früheren Berichte des Sprachmodells zur Version, in denen ein Einwand offen ist |
| P2-F04 mittel | behoben | Verbrauchter Versuch ohne Ergebnis wird als nicht bestanden nachgetragen (Retired), in Punkt 9 und beim nächsten `run_exam`; `run_exam` hält auch bei Strg+C und Prozessende das Ergebnis fest |
| P2-F05 mittel | behoben | Das Prüfprogramm misst nur den Parametersatz der Version; ein anderes Raster wird abgelehnt, `trady validate -g` gibt es nicht mehr |
| P2-F06 mittel | behoben | `run_gates` und `run_exam` vergleichen die Code-Prüfsumme mit der der Version und lehnen bei Abweichung ab |
| P2-N05 niedrig | behoben | `trady critic --close` ohne Grund: `ABGELEHNT` |
| P2-N01 bis N04, N06 bis N09 | Liste | `docs/OFFENE-PUNKTE.md`, Punkte 33 bis 41 |

Alle sechs Belegtests bestehen, die ganze Testreihe ist grün.
