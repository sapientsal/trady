# Dritte Prüfung Phase 1: Korrekturen zu N1 bis N6 (Commit ad555dc)

Stand 09.12.2026. Geprüft wurde nur, ob N1 bis N6 an der Ursache behoben sind und ob die Korrekturen etwas
anderes beschädigt haben. Keine neue Vollprüfung.

## Kurzurteil

- Behoben: N1, N3, N4, N5, N6.
- Teilweise behoben: N2. Die Freigabe ist jetzt an Börse und Märkte gebunden, aber weiter nicht an den Verbrauch.
  Der unberührte Datensatz lässt sich über drei Wege beliebig oft lesen, ohne dass der Zähler steigt (R3-1).
- Offene Funde: hoch 0, mittel 1 (R3-1, vier Belegtests), niedrig siehe Liste.
- Gesamtlauf: 460 Tests, 456 grün, 4 rot. Rot sind nur die vier neuen Belege zu R3-1 in
  `tests/test_review_phase1_r3.py`. Die 11 Belegtests der Runde 2 sind grün.

## 1. Stand der Funde

Vorher/nachher geprüft so: Stand a6815da als eigener Arbeitsbaum ausgecheckt, dort
`tests/test_review_phase1_nach.py` ausgeführt: 11 von 11 rot. Auf dem aktuellen Stand: 11 von 11 grün.

| Fund | Urteil | Belegtest vorher rot / jetzt grün | Eigene Versuche | Nebenwirkungen |
|---|---|---|---|---|
| N1 Tauschgebühr im Walk-Forward | **behoben** | ja / ja | Handrechnung, siehe Abschnitt 2 | keine gefunden. Walk-Forward-Läufe mit Gebühr, die vor der Korrektur gespeichert wurden, melden bei `rerun` jetzt „weicht ab“ (richtig so, das alte Ergebnis war falsch). |
| N2 Freigabe für gesperrte Daten | **teilweise** | ja / ja (3 Tests) | siehe Abschnitt 3 | Der Belegtest „erfundener Name“ ist nur grün, weil er Börse und Märkte weglässt. Mit beiden Angaben öffnet die Freigabe weiter (R3-1). |
| N3 Neustart in langer Pause | **behoben** | ja / ja | 11 Fälle: Pause 8, 9, 10, 12, 13, 27 Stunden, zwei Pausen hintereinander, Neustart vor, an und nach der Grenze und nach Ende der Pause. Die Strategie sieht vor und nach dem Neustart immer dieselben Kerzen. | keine. `partial` ist nur im laufenden Betrieb gesetzt, Backtest-Datensätze füllen wie bisher. |
| N4 Bitvavo-Sperre über Prozesse | **behoben** | ja / ja | Am Code nachvollzogen: `download`, `record-spread` und `paper` lesen die Sperre vor jeder Anfrage aus der Datenbank und schreiben sie nach 429. | keine. Rest niedrig: gilt je Datenbank, also nicht zwischen den Umgebungen dev und paper (Liste). |
| N5 Kontrolle Handrechnung | **behoben** | ja / ja (2 Fälle) | Sechs Mutationen: Limit immer gefüllt, Stop zum Stop-Preis trotz Kurslücke, Stop immer zur Eröffnung, Stop ohne Spread bei Kurslücke, Stop zum Tief: alle erkannt. Limit bei bloßer Berührung: nicht erkannt (bekannt als N13, niedrig). | keine. Ohne Mutation besteht die Kontrolle (Abweichung 1,6E-24). |
| N6 Lauf mit angenommenem Spread | **behoben** | ja / ja (2 Tests) | Der Grund „Spread und Tiefe nicht gemessen“ steht im gespeicherten Lauf, auch im Walk-Forward (gleiche Funktion). Zwei Proben im Abstand von 8 Tagen zählen als 2 Tage. | keine. Rest niedrig: eine Probe je Tag genügt, das Alter der Messung wird nicht geprüft (Liste). |

## 2. Sonderprüfung 1: Tauschgebühr USDC/EUR genau einmal je Richtung

Eingabe: BTC/USDC, 700 Tageskerzen, Kosten wie im Bestand (Taker 0,25 %, Spread 0,05 %, Slippage 0,03 %),
Euro-Kurs bewegt sich zwischen 0,90 und 0,97, Tauschgebühr 0,10 % je Richtung, Abschnitte 100/30 Tage.
Tests: `test_a1` bis `test_a4` in `tests/test_review_phase1_r3.py`, alle grün.

| Prüfung | Erwartet | Tatsächlich |
|---|---|---|
| Kaufen und Halten, 20 Abschnitte, von Hand: einmal hin tauschen, je Abschnitt Kauf und Verkauf mit Kosten, einmal zurück | Endkapital 2127,477038525117 Euro | gleich, Abweichung unter 1E-15 |
| Endkapital mit Gebühr / ohne Gebühr, Kaufen und Halten (20 Abschnitte) | 0,998001 (0,999²) | 0,998001000000 (alter Stand: 0,960770 = 0,999⁴⁰) |
| dasselbe, sma_trend mit 2 Parametersätzen (18 Abschnitte) | 0,998001 | 0,998001000000 |
| Variante „nur Market-Orders“ | 0,998001 | 0,998001 |
| Variante „doppelte Kosten“ | 0,998001 | 0,998001 |
| Jeder Punkt der Wertkurve (alle drei Varianten) | 0,998001 | größte Abweichung unter 1E-20 |
| Messlatte Kaufen und Halten (BTC und Mischung) im selben Ergebnis | 0,998001, also gleiche Behandlung | 0,998001 |
| Rendite je Abschnitt | ohne Tauschgebühr, unverändert | unverändert |
| „Rendite in USDC“ | enthält keine Tauschgebühr | 106,068 % mit und ohne Gebühr |
| Gewählte Parameter je Abschnitt mit und ohne Gebühr | gleich | gleich |
| `rerun` eines Walk-Forward-Laufs mit Gebühr | gleiche Prüfsumme | identisch |
| Einfacher Backtest (sma_trend) | 0,998001 | 0,998001, Abweichung unter 1E-20 |

Sharpe und größter Rückgang ändern sich durch die Gebühr leicht (Sharpe 1,0726 auf 1,0706), weil der erste
Punkt der Wertkurve beide Gebühren trägt. Das ist beim einfachen Backtest und bei der Messlatte genauso.

## 3. Sonderprüfung 2: unberührter Datensatz mehrfach nutzbar?

Zu (Test `test_b0_closed_paths`, grün):

| Versuch | Ergebnis |
|---|---|
| `rerun` eines Prüfungslaufs mit geändertem Strategie-Code | abgelehnt, protokolliert |
| `rerun` mit anderem Ergebnis (Kosten per Monkeypatch geändert) | Kennzahlen zurückgehalten |
| Geänderte Parameter im gespeicherten Spec | nicht möglich, `backtest_runs` lässt keine Änderung zu |
| Wiederholungslauf als Vorlage für `rerun` oder für `grant("rerun")` | abgelehnt |
| Entwicklungslauf als Anlass für `grant("rerun")` | abgelehnt |
| Freigabe eines BTC-Laufs für ETH oder für eine andere Börse | abgelehnt |
| Zweite offene Prüfungs-Freigabe derselben Strategie, auch als „name+filter“ und umgekehrt | abgelehnt |
| `load_dataset(claim=False)` zweimal | zweiter Aufruf abgelehnt |
| `thaw` eines abgelegten ETH-Datensatzes aus dem gesperrten Bereich ohne Freigabe, mit BTC-Freigabe, mit nachgemachter Freigabe | abgelehnt |

Offen (jeder Schritt steht im Protokoll, aber der Zähler steigt nicht):

| Versuch | Ergebnis |
|---|---|
| `grant("exam")` mit erfundenem Namen plus Börse und Markt, dreimal | je 183 gesperrte Kerzen, Prüfungen bisher 0 |
| `load_dataset(claim=False)`, auswerten, `release`, fünfmal mit fünf Parametersätzen | 5 Ergebnisse (Rendite 0,5299 / 0,2109 / 0,6128 / 0,4146 / 0,4195), Prüfungen bisher 0. Keine Obergrenze. |
| Zurückgegebene Freigabe weiter benutzen | liest weiter 183 Kerzen |
| Dieselbe Freigabe dreimal zurückgeben | danach 3 Freigaben derselben Strategie gleichzeitig offen |
| Nach verbrauchter Prüfung `grant("rerun", run_id=<Prüfungslauf>)` und die Kerzen direkt laden, viermal | 4 neue Ergebnisse der verbrauchten Strategie mit anderen Parametern, Prüfungen bisher 1. Keine Obergrenze. |

## 4. Offene Funde

### R3-1 · mittel · Freigabe ist an Märkte gebunden, aber nicht an den Verbrauch (Rest von N2 / P1-F02)

- **Ort:** `src/trady/intelligence/holdout.py` (`grant`, `_pending`, `release`), `src/trady/intelligence/store.py`
  (`_check_lock`), `src/trady/intelligence/frozen.py` (`thaw`)
- **Beschreibung:** Speicher und Ablage prüfen nur, ob die Freigabe den Markt deckt. Sie prüfen nicht, ob sie
  zurückgegeben wurde, wofür sie ausgestellt wurde und wie oft sie schon benutzt wurde.
  1. `grant("exam")` nimmt jeden Namen. Je Name eine Freigabe, Namen gibt es beliebig viele.
  2. `release` gibt den Versuch zurück, auch wenn mit der Freigabe schon Kerzen gelesen und ausgewertet wurden.
     Das geht beliebig oft. Die zurückgegebene Freigabe bleibt gültig. Mehrfaches Zurückgeben derselben Freigabe
     verschiebt die Zählung in `_pending` (ausgestellt gegen zurückgegeben), sodass mehrere gleichzeitig offen sind.
  3. `grant("rerun")` ist öffentlich und gilt für `CandleStore.load`. Wer einen Prüfungslauf kennt, lädt damit
     dessen gesperrte Kerzen direkt und wertet darauf beliebig aus.
- **Belege (alle jetzt rot):** `test_b1_exam_grant_for_invented_names_opens_the_locked_candles_without_consuming`,
  `test_b2_release_lets_the_same_strategy_see_the_holdout_again_and_again`,
  `test_b3_a_released_grant_no_longer_opens_anything_and_cannot_be_released_twice`,
  `test_b4_rerun_grant_is_only_usable_for_the_rerun_itself`. Eingabe, erwartet und tatsächlich stehen im Test.
- **Einordnung:** Kein Weg führt über die Befehle `trady final-exam` und `trady rerun`; dort ist der Datensatz
  einmal nutzbar. Offen sind direkte Aufrufe aus Research-Code. Gegen böswilligen Code im selben Prozess gibt es
  ohnehin keinen Schutz (`CandleStore(conn, full_access="ingest")` liest alles). Der Fund betrifft den Anspruch
  aus Bauplan F „technisch gesperrt für Research, jede Version genau einmal“.
- **Vorschlag:**
  - `_check_lock` und `thaw` lehnen eine Freigabe ab, zu der es einen Eintrag `exam_released` gibt; `release`
    geht je Freigabe einmal.
  - Zurückgeben je Strategie und Datensatz begrenzen (z. B. zweimal), danach gilt der Versuch als verbraucht.
  - `grant("exam")` nur für eine registrierte Strategie (`get_strategy`).
  - Freigabe „rerun“ gilt nur für `thaw` und nur für die Datensätze aus dem Spec des Laufs, nicht für
    `CandleStore.load`.

## 5. Liste für später (niedrig)

- N2: Stirbt der Prozess zwischen Laden und Verbrauchen, bleibt die Freigabe offen und die Strategie ist auf
  diesem Datensatz gesperrt. Es gibt keinen Befehl zum Zurückgeben.
- N2/N6: Die Abschlussprüfung verbraucht den Versuch auch dann, wenn der Lauf danach nicht zählt (Spread nicht
  gemessen, ungespeicherte Änderungen im Code). Besser vor dem Verbrauchen prüfen und abbrechen.
- N4: Die Sperre steht in der Datenbank der Umgebung. Ein Download in dev und der Bot in paper teilen sie nicht;
  je Umgebung geht noch eine Anfrage hinaus, bevor auch dort die Sperre steht.
- N6: `measured_days` zählt Tage mit mindestens einer Probe, egal wie alt. Sieben einzelne Proben von vor einem
  Jahr gelten als eine Woche Messung.
- N5: „Limit bei bloßer Berührung gefüllt“ erkennt die Kontrolle weiter nicht (N13).
- N3: Liegt die letzte echte Kerze vor dem Aufwärmfenster, füllt das Aufwärmen die Pause nicht (nur am Code
  gesehen, nicht ausgeführt).
- Belegtest `test_n2_exam_grant_for_an_invented_strategy_name_opens_nothing` um Börse und Märkte ergänzen, sonst
  prüft er den Fund nicht.

## Nachtrag: Bestätigung R3-1 (Commit 10e3817)

Geprüft wurde nur die Korrektur zu R3-1. Urteil: **behoben.** Offene Funde: hoch 0, mittel 0.

Gesamtlauf: 463 Tests, 463 grün, 0 rot. Darin die vier Belege `test_b1` bis `test_b4` (vorher rot, jetzt grün) und
drei neue Kontrolltests `test_c1` bis `test_c3` in `tests/test_review_phase1_r3.py`. Der Lauf enthielt fremde,
noch nicht gespeicherte Änderungen im Arbeitsverzeichnis (`core/costs.py`, `research/runner.py`,
`research/walkforward.py` und drei Testdateien); sie gehören nicht zu dieser Prüfung.

### Frage 1: b1 bis b4 an der Ursache behoben?

Ja, über die öffentliche Schnittstelle. Die Ursache war, dass Speicher und Ablage nur den Markt der Freigabe
prüften. Jetzt gilt:

| Versuch | Ergebnis |
|---|---|
| b1: `grant("exam")` mit erfundenem Namen, dann direkt lesen | Freigabe wird ausgestellt, öffnet aber nichts: abgelehnt und protokolliert |
| b2: `load_dataset(claim=False)` | abgelehnt. Wer den Datensatz bekommt, hat verbraucht. |
| b3: zurückgegebene Freigabe benutzen, zweimal zurückgeben | beides abgelehnt, höchstens eine offene Freigabe |
| b4: `grant("rerun")`, dann Kerzen aus dem Speicher laden | abgelehnt |
| Freigabe einer fertigen Prüfung (`dataset.grant`) direkt benutzen oder zurückgeben | beides abgelehnt, Zähler bleibt 1 |
| `thaw` mit Wiederholungs-Freigabe auf einen anderen abgelegten Datensatz desselben Marktes | abgelehnt |
| `thaw` mit Prüfungs-Freigabe | abgelehnt |
| Zweite Prüfung derselben Strategie, anderer Parameter, als „name+filter“ | abgelehnt |
| Offene Freigabe ohne Laden zurückgeben, danach Prüfung | geht genau einmal, Zähler steigt um 1 |
| `final_exam` auf BTC/USDC: Euro-Kurs fehlt, endet 50 Tage zu früh, hat 10 Tage Lücke | dreimal Abbruch, Zähler 0, Strategie nicht verbraucht, Protokoll je Versuch „exam“ und „exam_released“ |
| danach mit vollständigem Kurs | Prüfung läuft, Zähler 1. Jeder weitere Versuch (gleiche und andere Parameter) abgelehnt. |

Die Anpassung an `test_b0_closed_paths` erhält den Sinn: die offene Freigabe entsteht jetzt direkt am Guard statt
über `claim=False`, geprüft wird weiter, dass keine zweite ausgestellt wird (auch für „name+filter“).

Einstufung der verbleibenden Grenzen, beide niedrig:

- `thaw` mit Wiederholungs-Freigabe gibt die Kerzen des Prüfungslaufs an Python-Code heraus (bekannt, DECISIONS 205).
  Jeder Zugriff ist protokolliert. Schutz erst mit getrennten Datenbank-Rollen.
- Gleiche Klasse, neu gesehen: `load_dataset` lädt erst die Kerzen und prüft danach den Euro-Kurs. Übergibt man
  einen eigenen Speicher (Unterklasse von `CandleStore`, die mitliest) und einen Euro-Markt, den es nicht gibt,
  bricht die Prüfung ab und gibt die Freigabe zurück, die Unterklasse hat die Kerzen aber gesehen. Ausprobiert:
  dreimal je 183 gesperrte Kerzen, Zähler 0, jeder Schritt im Protokoll. Das braucht absichtlich dafür gebauten
  Code. Einfache Abhilfe: Rückgaben je Strategie und Datensatz begrenzen (z. B. drei), oder den Euro-Kurs vor den
  Kerzen laden und prüfen.

### Frage 2: Hat die Korrektur etwas beschädigt?

Nein, nichts gefunden.

| Prüfung | Ergebnis |
|---|---|
| `final_exam` BTC/USDC mit Tauschgebühr 0,10 % gegen eigene Rechnung auf denselben Kerzen | Endkapital bitgleich; mit/ohne Gebühr Faktor 0,998001 |
| `rerun` dieses Prüfungslaufs (mit Euro-Kurs), zweimal | beide identisch, Zähler bleibt 1 |
| Rotation: 5 Prüfungen, sechste abgelehnt, alter Datensatz danach in den Entwicklungsdaten, nach 300 Tagen neuer Daten Generation 2 ab dem Ende der alten | funktioniert. Neue Daten gesperrt, Prüfung auf Generation 2 läuft und zählt 1, alte Strategie bekommt keinen zweiten Versuch. |
| Übriger Bestand | grün |
