# Nachprüfung der Korrekturen zu Phase 1 (Commit cfe3d60)

Stand 09.12.2026. Geprüft wurde nur: (1) sind P1-F01 bis P1-F11 und P1-F13 an der Ursache behoben, (2) haben die
Korrekturen neue Fehler erzeugt (`git diff a12ccce..cfe3d60`). Keine neue Vollprüfung.

## Kurzurteil

- Behoben: F01, F03, F04, F07, F08, F10. F13 stimmt für einen einzelnen Backtest (von Hand nachgerechnet).
- Nicht behoben: F02. Die Freigabe ist weiter an nichts gebunden, und die Korrektur von F03 hat einen neuen,
  einfacheren Weg an den unberührten Datensatz geöffnet (`claim=False`).
- Teilweise behoben: F05, F06, F09, F11.
- Neuer Fehler der Stufe hoch: Im Walk-Forward wird die Tauschgebühr je Testabschnitt abgezogen statt einmal (N1).

| Stufe | Anzahl | Funde |
|---|---|---|
| hoch | 1 | N1 |
| mittel | 5 | N2, N3, N4, N5, N6 |
| niedrig | 7 | N7 bis N13 |

Belege: `tests/test_review_phase1_nach.py`, 11 Tests, alle derzeit rot. Die 10 Belegtests des ersten Berichts
(`tests/test_review_phase1.py`) sind grün. Gesamtlauf: 449 Tests, 438 grün, 11 rot (nur die neuen Belege).

## 1. Stand der Funde

| Fund | Urteil | Was versucht wurde |
|---|---|---|
| F01 rerun mit geändertem Code | **behoben** | Geänderter Code (Datei) wird vor der Freigabe abgelehnt; per Monkeypatch geänderter Code rechnet zwar, das Ergebnis wird aber zurückgehalten (nur „weicht ab“). Wiederholung einer Wiederholung: abgelehnt. Identische Wiederholung: läuft. Kein Weg zu neuen Kennzahlen gefunden. |
| F02 Freigabe an nichts gebunden | **nicht behoben** | `grant("exam", strategy="gibt_es_nicht")` liefert eine Freigabe für alle gesperrten Kerzen, Zähler 0. `grant("rerun", run_id=<BTC-Lauf>)` öffnet auch ETH, beliebig oft. Neu: `load_dataset(segment="holdout", claim=False)`. Siehe N2. |
| F03 Versuch ohne Ergebnis verbraucht | **behoben** | Euro-Kurs fehlt, hat eine Lücke in der Mitte, endet zu früh: Abbruch, Versuch bleibt. Kurs beginnt genau am ersten Balken, Kurs endet eine Kerze früher: Prüfung läuft. Rest niedrig (N12). Nebenwirkung: N2. |
| F04 kein Nachfolger nach 5 Prüfungen | **behoben** | Zu früh (100 Tage neue Daten): abgelehnt, Generation bleibt 1. Rotation über einen Entwicklungslauf: genau einmal, Generation 2 beginnt am Ende der alten, Entwicklungsdaten enden dort, Daten dahinter gesperrt, alte Strategie bekommt keinen zweiten Versuch. Randfall N8. |
| F05 Neustart in laufender Pause | **teilweise** | Pause bis zur Grenze (8 Stunden): Strategie sieht dieselben Kerzen. Pause länger als die Grenze: nicht (N3). Erster Start überhaupt: neuer Randfall (N7). |
| F06 429-Sperre nicht gemerkt | **teilweise** | Im selben Client: keine Anfrage bis 15,5 Minuten, danach wieder. Aber die Sperre steht nur im Objekt: `trady download` baut je Zeitrahmen einen neuen Client (N4). |
| F07 veralteter/künftiger Euro-Kurs | **behoben** | Kurs nur am Anfang, nur am Ende, Lücke über 24 Stunden in der Mitte (1h) bzw. über 3 Tage (1d): Fehler statt Ergebnis. Grenzen von Hand geprüft (Alter genau 24 h geht, 24 h + 1 ms nicht). Randfälle N9. |
| F08 „8 Stunden“ = 3 Tageskerzen | **behoben** | `allowed_gap_bars("1d", 8) = 0`. Download: Ende darf 1 Kerze fehlen (`max(1, …)`). Belegtest grün. Laufender Betrieb und Abgleich mit Grenze 0 nur am Code nachvollzogen, nicht ausgeführt: eine fehlende Tageskerze wird zur Datenlücke. Rest niedrig (N10). |
| F09 Kontrollen prüfen Verkauf nicht | **teilweise** | Erkannt: Verkauf oder Kauf 0,01 % zu gut, Stop ohne Spread, Stop löst nie aus, Tauschgebühr fehlt. Nicht erkannt: Limit gilt immer als gefüllt, Limit bei bloßer Berührung, Stop zum Stop-Preis trotz tieferer Eröffnung, Euro-Kurs eine Kerze aus der Zukunft (N5, N13). |
| F10 `trady paper` über ccxt | **behoben** | Kerzen und Kurse kommen über `BitvavoPublic`. `fetch_prices` mit 16 kaputten Antworten (HTML, leer, Liste, Preis fehlt, falscher Markt, `null`, Text, 0, negativ, NaN, Infinity, bool, ungültiges UTF-8): immer `SourceError`. Laut Code fängt der Durchlauf das ab und handelt nicht (nicht ausgeführt). Zwei weitere Antworten werden angenommen (N11). |
| F11 Spread nicht gemessen | **teilweise** | Nur eine Zeile in der Bildschirmausgabe von Backtest und Abschlussprüfung. Gespeichert bleibt „Handelsplatzdaten“, der Lauf zählt weiter für Freigaben (N6). |
| F13 Tauschgebühr im Euro-Ausweis | **behoben für den einzelnen Backtest, falsch im Walk-Forward** | Handrechnung unten. Walk-Forward: N1. |

### Handrechnung zu F13 (einzelner Backtest)

Kerzen wie in der Kontrolle, Kosten USDC (Taker 0,0005, Spread 0,0003, Slippage 0,0005), Tauschgebühr 0,001.
Euro-Kurs am Start 0,91, am Ende 0,83. Kauf zur Eröffnung 101, Verkauf zur Eröffnung 107.

| Schritt | Rechnung | Hand | Engine |
|---|---|---|---|
| Start in USDC | 1000 / 0,91 × 0,999 | 1097,802197802198 | gleich |
| Ende in USDC | Start / (101 × 1,0008 × 1,0005) × 107 × 0,9992 × 0,9995 | 1159,998249811143 | gleich |
| Ende in Euro | Ende × 0,83 × 0,999 | 961,835748795905 | gleich (Abweichung 0) |
| Rendite in USDC | | +5,6655 % | gleich |
| Rendite in Euro | | −3,8164 % | gleich |

Mit und ohne Gebühr unterscheidet sich das Endkapital genau um 0,999². Läufe ohne Eintrag „fee“ (alte Läufe)
werden mit Gebühr 0 wiederholt; die Formel ergibt dann bitgenau dieselben Werte wie vor der Änderung.
`fees.EUR.conversion` wird nirgends verlangt (nur wenn die Quote-Währung nicht Euro ist).

`rate_at` wirft im Backtest: betrifft nur Läufe mit Euro-Kurs (`trady backtest`, `walkforward`, `final-exam`,
`rerun`). `research/jobs.py`, `compare.py` und `proposals.py` rechnen ohne Euro-Kurs und sind nicht betroffen.

## 2. Neue Funde

### N1 · hoch · Walk-Forward zieht die Tauschgebühr je Testabschnitt ab, nicht einmal

- **Ort:** `src/trady/research/walkforward.py:219-228`, `src/trady/research/engine.py:241`, `:352`
- **Beschreibung:** Jeder Testabschnitt startet mit dem Euro-Endkapital des vorigen (`capital[key] = run.final_equity`).
  Die Engine tauscht am Beginn mit Gebühr in USDC und bewertet am Ende mit Gebühr zurück. Bei N Abschnitten
  kostet das 0,2 % × N. Die Messlatte Kaufen und Halten läuft als ein Stück und zahlt einmal. Jedes
  Walk-Forward-Ergebnis auf USDC-Märkten ist damit zu schlecht und der Vergleich mit der Messlatte verschoben.
  Auch die „Rendite in USDC“ enthält den Abzug.
- **Beleg:** `test_n1_walkforward_charges_the_conversion_fee_once_not_once_per_section`
  - Eingabe: Kaufen und Halten BTC/USDC, Kostenmodell ohne Kosten, Euro-Kurs fest 1,0, 20 Abschnitte, Gebühr 0 gegen 0,001.
  - Erwartet: Faktor 0,998001 (0,999²). Tatsächlich: 0,960770 (0,999⁴⁰), also 3,7 Prozentpunkte zu wenig.
- **Vorschlag:** Zwischen den Abschnitten das Kapital in der Quote-Währung weiterreichen und die Gebühr nur am
  ersten Start und am letzten Ende ansetzen. Dazu ein Test im normalen Bestand.

### N2 · mittel · Unberührter Datensatz ohne Verbrauch lesbar (F02 offen, neuer Weg durch `claim=False`)

- **Ort:** `src/trady/intelligence/dataset.py:79`, `:108`, `:136`; `src/trady/intelligence/holdout.py:179-190`;
  `src/trady/intelligence/store.py:29`; `src/trady/intelligence/frozen.py:92`
- **Beschreibung:** `grant("exam")` prüft nur, dass die genannte Strategie noch nicht verbraucht ist. Verbraucht
  wird getrennt (`claim`). `load_dataset(..., segment="holdout", claim=False)` ist öffentlich und liefert den
  Datensatz beliebig oft. Speicher und Ablage prüfen weiter nur den Typ der Freigabe, nicht Markt, Zeitraum, Lauf
  oder einmalige Benutzung. Die Zugriffe stehen im Protokoll als „erlaubt“, der Zähler bleibt 0.
- **Beleg:**
  - `test_n2_holdout_cannot_be_loaded_without_consuming_the_attempt`: zwei Parametersätze von `sma_trend` auf dem
    unberührten Datensatz ausgewertet (Rendite 0,5299 und 0,5028), Prüfungen bisher 0, Strategie nicht verbraucht.
  - `test_n2_exam_grant_for_an_invented_strategy_name_opens_nothing`: 183 gesperrte Kerzen mit erfundenem Namen.
  - `test_n2_rerun_grant_is_bound_to_the_data_of_its_run`: 183 gesperrte ETH-Kerzen mit der Freigabe für einen BTC-Lauf.
- **Vorschlag:** Kein Schalter `claim`. `final_exam` prüft den Euro-Kurs vor dem Laden (ohne Freigabe geht das
  nicht, darum: Freigabe und Verbrauch in einer Transaktion, bei Fehler vor der Auswertung zurückrollen). Die
  Freigabe trägt Märkte, Zeitraum und Lauf; `CandleStore.load` und `thaw` prüfen dagegen.

### N3 · mittel · Neustart in einer Pause über der Grenze: Strategie sieht andere Kerzen (Rest von F05)

- **Ort:** `src/trady/trading/runner.py:131-133` gegen `:278`; `src/trady/intelligence/quality.py:178-184`
- **Beschreibung:** Im Durchlauf bekommt die Strategie für die ersten 8 Stunden einer Pause flache Kerzen, danach
  keine mehr. Das Aufwärmen füllt eine Pause am Ende nur, wenn sie insgesamt höchstens 8 Kerzen lang ist; ist sie
  länger, füllt es gar nichts. Gleiches gilt nach dem Ende einer zu langen Pause (bestand schon vorher).
- **Beleg:** `test_n3_restart_during_a_pause_longer_than_the_limit_gives_strategies_the_same_candles`
  - Eingabe: ETH/EUR ohne Handel in den Stunden 3 bis 14, Neustart nach Stunde 13.
  - Erwartet: gleiche Kerzen. Tatsächlich: vorher Stunden 3 bis 10, nachher keine.
- **Vorschlag:** Eine gemeinsame Funktion für Durchlauf und Aufwärmen: bis zu `limit` Kerzen nach der letzten
  echten flach, danach Lücke. Auch für Pausen in der Mitte der Historie.

### N4 · mittel · 429-Sperre gilt nur im Client-Objekt (Rest von F06)

- **Ort:** `src/trady/intelligence/bitvavo_public.py:64`, `:103`; `src/trady/apps/cli.py:126`
- **Beschreibung:** `trady download` baut je Zeitrahmen einen neuen Client. Nach 429 im ersten Zeitrahmen fragt der
  zweite sofort wieder an. Ebenso jeder andere Prozess auf derselben IP (`paper`, `record-spread`) und jeder
  Neustart. Stürzt `trady paper` beim Start an der Sperre ab und Docker startet neu, fragt er bei jedem Neustart
  wieder an (Vermutung zur Wirkung: die Sperre verlängert sich).
- **Beleg:** `test_n4_download_sends_nothing_more_after_a_429_ban`: erwartet 1 Anfrage, tatsächlich 2
  (BTC-USDC 1h, dann BTC-USDC 1d).
- **Vorschlag:** „Gesperrt bis“ in der Datenbank (`kv`) ablegen und in jedem Client vor der Anfrage lesen, wie im
  ersten Bericht vorgeschlagen. Mindestens: ein Client je Befehl.

### N5 · mittel · Kontrolle „Handrechnung“ erkennt falsche Limit- und Stop-Ausführung nicht (Rest von F09)

- **Ort:** `src/trady/research/controls.py:232-276`
- **Beschreibung:** Die Kontrollkerzen enthalten keine Limit-Order, die nicht gefüllt werden darf, und keine
  Kerze, die unter dem Stop eröffnet. Zwei der im ersten Bericht genannten Mutationen bestehen weiter.
- **Beleg:** `test_n5_hand_calculation_control_catches_wrong_limit_and_stop_fills` (zwei Fälle): „Limit gilt immer
  als gefüllt“ und „Stop zum Stop-Preis trotz tieferer Eröffnung“. Erwartet: nicht bestanden. Tatsächlich:
  „stimmen mit der Handrechnung“.
- **Vorschlag:** Zwei Fälle ergänzen: Limit-Kauf, den die Kerze nur berührt (erwartet: keine Ausführung), und
  eine Kerze mit Eröffnung unter dem Stop (erwartet: Verkauf zur Eröffnung minus Spread).

### N6 · mittel · Lauf mit angenommenem Spread bleibt gespeichert „Handelsplatzdaten“ und zählt (Rest von F11)

- **Ort:** `src/trady/research/runner.py:185-190`, `src/trady/intelligence/spread.py:144-148`
- **Beschreibung:** Der Hinweis steht nur in `Evaluation.data_notes` (Bildschirm). In `backtest_runs` bleibt
  `data_level = venue`, `eligible` und der Grund ändern sich nicht. Walk-Forward gibt keinen Hinweis.
  `measured_days` misst nur den Abstand zwischen erster und letzter Messung. Die Funktion hat keinen Test.
- **Beleg:**
  - `test_n6_run_with_assumed_spread_is_not_stored_as_venue_validation`: gespeichert `venue`, kein Grund zum Spread.
  - `test_n6_two_spread_samples_are_not_a_week_of_measurement`: zwei Messungen im Abstand von 8 Tagen gelten als 8 Tage gemessen.
- **Vorschlag:** Grund „Spread nicht gemessen“ in `record_run` aufnehmen (zählt nicht für Freigaben), auch im
  Walk-Forward. Messdauer als Zahl der Tage mit genügend Messungen.

### Niedrig

- **N7 · Erster Start ersetzt eine verspätete Kerze durch eine flache** (`src/trady/trading/runner.py:117`, neu
  durch F05). Ohne verarbeitete Kerze gilt `until=end`. Liefert die Börse die eben geschlossene Kerze beim Start
  noch nicht, wird sie flach aufgefüllt und als verarbeitet gemerkt; die echte wird nie geholt. Im Durchlauf gibt
  es dafür 60 Sekunden Frist. Beleg: `test_n7_first_start_does_not_replace_a_late_candle_by_a_flat_one`
  (0 von 2 Kerzen geholt). Vorschlag: beim ersten Start nicht bis `end` auffüllen.
- **N8 · Ende des Nachfolge-Datensatzes hängt vom auslösenden Aufruf ab** (`src/trady/intelligence/dataset.py:99-100`).
  Die Rotation nimmt das Datenende der Märkte des gerade ladenden Aufrufs. Ausprobiert: BTC-Daten bis Tag 2000,
  ein Entwicklungslauf auf ETH (Daten bis Tag 1500) löst aus, Generation 2 endet bei Tag 1500. Kein Fehler in der
  Sperre, aber der Datensatz ist kürzer als nötig. Vorschlag: eigener Befehl oder Datenende über alle Märkte.
- **N9 · Euro-Kurs wird nur in der Abschlussprüfung vorab geprüft** (`src/trady/core/costs.py:112-131`). Bei
  `trady backtest` und `walkforward` kommt der Fehler mitten im Lauf als `ValueError` mit Traceback (kein falsches
  Ergebnis). `require_coverage` ist eine Kerze strenger als `rate_at` und prüft auch den Vorlauf vor dem
  Messbeginn. Bei Tageskerzen darf der Kurs 3 Tage alt sein, während bei Marktkerzen schon ein fehlender Tag zu viel ist.
- **N10 · Standardwert 3 Kerzen besteht weiter** in `load_dataset`, `final_exam`, `download_history`
  (`max_gap_bars`/`max_tail_bars = 3`). Alle Aufrufer im Befehlsweg übergeben den richtigen Wert; ein neuer
  Aufrufer ohne Angabe hätte wieder F08.
- **N11 · `fetch_prices` nimmt `" 5 "` und `"1_000"` als Kurs an** (`src/trady/intelligence/bitvavo_public.py:150`,
  `Decimal` erlaubt Leerraum und Unterstriche). Fällt ein Markt aus, gibt es für keinen Markt Kurse (vorsichtig, aber
  anders als bisher).
- **N12 · Fehler nach dem Verbrauch kostet weiter den Versuch** (`src/trady/research/runner.py:234-235`): Verbrauch
  und Speichern des Laufs liegen nicht in einer Transaktion (Zukunftsprüfung schlägt an, Datenbankfehler).
- **N13 · Die neue Kontrolle vergleicht nur das Endkapital.** Ein Euro-Kurs, der eine Kerze aus der Zukunft kommt,
  ändert Zwischenwerte (Drawdown, Sharpe) und wird nicht erkannt (ausprobiert).

## 3. Zustand des Repos

Kein Produktivcode geändert. Mutationen liefen nur im Prozess (Monkeypatch), keine Datei wurde angefasst. Neu von
mir: `REVIEW-PHASE1-NACHPRUEFUNG.md` und `tests/test_review_phase1_nach.py`. Ich habe nichts committet. Während
der Prüfung sind von anderer Seite zwei Commits dazugekommen (b611889 Kraken-Archiv, a6815da mit dem Zwischenstand
meiner Testdatei); die Testdatei ist seither unverändert.

Derzeit rot (alle in `tests/test_review_phase1_nach.py`):
`test_n1_walkforward_charges_the_conversion_fee_once_not_once_per_section`,
`test_n2_holdout_cannot_be_loaded_without_consuming_the_attempt`,
`test_n2_exam_grant_for_an_invented_strategy_name_opens_nothing`,
`test_n2_rerun_grant_is_bound_to_the_data_of_its_run`,
`test_n3_restart_during_a_pause_longer_than_the_limit_gives_strategies_the_same_candles`,
`test_n4_download_sends_nothing_more_after_a_429_ban`,
`test_n5_hand_calculation_control_catches_wrong_limit_and_stop_fills` (2 Fälle),
`test_n6_run_with_assumed_spread_is_not_stored_as_venue_validation`,
`test_n6_two_spread_samples_are_not_a_week_of_measurement`,
`test_n7_first_start_does_not_replace_a_late_candle_by_a_flat_one`.
