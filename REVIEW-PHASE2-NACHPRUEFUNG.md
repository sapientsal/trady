# Nachprüfung Phase 2 (zweite und letzte Runde)

Stand 09.12.2026. Geprüft: die Korrekturen aus Commit `f102982` (Stand davor `d41d01f`) zu den Funden P2-F01 bis
P2-F06 aus `REVIEW-PHASE2.md`. Keine neue Vollprüfung. Grundlage: Diff, Code, eigene Versuche in Test-Datenbanken,
dazu in der Entwicklungs-Datenbank nur Lesen und `trady rerun`. Dort wurde nichts registriert, kein Prüfprogramm
und keine Abschlussprüfung ausgeführt (`holdout_usage` und `exam_results` sind leer wie vorher); durch `rerun`
sind die Einträge 79 bis 84 in `backtest_runs` dazugekommen.

## Kurzfassung

| Fund | Urteil | In einem Satz |
|---|---|---|
| P2-F01 hoch | **behoben** | Punkt 6 rechnet mit dem mittleren investierten Anteil; von mir unabhängig aus Ausführungen und Schlusskursen nachgerechnet, auch mit USDC-Quote und über verkettete Abschnitte |
| P2-F02 mittel | **behoben** | Approved aus Challenger verlangt bestandenes letztes Prüfprogramm, strengere DSR-Schwelle und bestätigte Auflagen; kein Umweg über Suspended, Refresh oder einen älteren Lauf gefunden |
| P2-F03 mittel | **teilweise** | Für dieselbe Versionsnummer behoben; für eine zweite Version mit demselben Prüfungsschlüssel (neue Datenversion) verschwindet der offene Einwand weiter: **P2-N10** |
| P2-F04 mittel | **behoben** | Verbrauchter Versuch ohne Ergebnis wird nachgetragen (Retired), nie mehr „erfüllt“; drei Randfälle niedrig (Liste) |
| P2-F05 mittel | **behoben** | Gemessen wird immer genau der Parametersatz der Version; ein fremdes Raster wird abgelehnt |
| P2-F06 mittel | **behoben** | Prüfprogramm und Abschlussprüfung lehnen geänderten Code ab, vor dem Verbrauch, auch mit Hülle und auf dem USDC-Markt |

Neue Funde: **1 mittel (P2-N10)**, kein Fund der Stufe hoch. Dazu sieben Notizen für die Liste (niedrig).
Die Korrekturen haben keine gespeicherten Prüfsummen verändert, und die Code-Prüfung blockiert keinen der
heutigen Abläufe (alle 16 Versionen der Entwicklungs-Datenbank haben heute noch die Code-Prüfsumme ihrer Anmeldung).

## Je Fund: was ich versucht habe

### P2-F01 (hoch): behoben

- Korrektur trifft den Kern: `engine.py:294` hält je Messbalken `Positionswert / Kapital` fest (beides in der
  Quote-Währung, damit unabhängig vom Euro-Kurs), `walkforward.py:142` verkettet die Reihe, `metrics.py:102` bildet
  das Mittel, `gates.py:312` vergleicht damit. Der Zeitanteil bleibt als `time_in_market` daneben.
- Eigene Rechnung (aus `fills` und Schlusskursen, ohne das neue Feld): Teststrategie mit 30 % des Kapitals an 42 %
  der Tage, 10 verkettete Abschnitte, 1.000 Messpunkte. Programm 12,9618 %, eigene Rechnung 12,9620 % (Abweichung
  0,0001 Prozentpunkte), Zeitanteil 42,4 %. Die Reihe ist genau so lang wie die Kapitalkurve.
- Dasselbe mit USDC-Märkten und einem Euro-Kurs, der von 1,0 auf 0,5 fällt: identischer Anteil (12,9618 %), der
  Euro-Ausweis verschiebt ihn nicht.
- Kapital 0 oder leere Reihe: Anteil 0 (gelesen, `engine.py:294`, `metrics.py:102`); keine Division durch null.
- Echte Daten (nur gelesen): Version 10 hat im gespeicherten Prüfprogramm 18 jetzt 33,29 % Exposition (meine
  Rechnung in Runde 1: 33,3 %), Version 2 36,97 % (37,0 %). Punkt 6 ist bei beiden nicht erfüllt.
- Prüfsummen: `result_checksum` enthält das neue Feld nicht. `trady rerun` der Läufe 2 (Backtest), 11 (Walk-Forward
  eines Prüfprogramms) und 40 (15-Minuten-Lauf USDC), alle von vor der Korrektur: „ERGEBNIS IDENTISCH“.
- Rest: Notiz L1 (Prüfprogramme der Versionen 5 bis 8 nicht neu gerechnet).

### P2-F02 (mittel): behoben

Version regulär bis Challenger gebracht, mit `approved_level = False`. Versucht:

- Umweg über Suspended (`challenger → suspended → approved`): abgelehnt („höchstens zurück nach challenger“).
- `refresh_gates` mit lockerer Konfiguration (Schwelle 0,95 statt 1,01): Punkt 4 wird unverändert übernommen,
  Approved bleibt abgelehnt.
- Älterer bestandener Lauf, danach ein neueres, nicht bestandenes Prüfprogramm: Approved abgelehnt (es zählt das
  letzte). Der Status bleibt dabei Challenger; eine automatische Rückstufung gibt es nicht (Notiz L6).
- Auflage (Punkt 9 ohne Datensatz, „12 Wochen Paper“): ohne `conditions_confirmed` abgelehnt, mit Bestätigung
  steht die Auflage im Grund des Statuswechsels.
- Approved ist nur aus Challenger, Champion und Suspended erreichbar (`TRANSITIONS`); aus Suspended nur, wenn die
  Version vorher schon Approved war.

### P2-F03 (mittel): teilweise

- Gleiche Version: behoben. Lauf 1 mit Einwand des Modells, Lauf 2 ohne Schlüssel, Lauf 3 ohne Einwand,
  danach `refresh_gates`: der offene Einwand aus Bericht 2 steht jedes Mal in Punkt 10. Nach dem Schließen durch
  `admin` verschwindet er, wie vorgesehen.
- Nicht verfügbare Berichte: bleiben „nicht gelaufen“ und blockieren; ein früherer offener Einwand wird zusätzlich
  genannt.
- Einwände der festen Regeln: werden bei jedem Lauf neu erzeugt und sind neu zu schließen (unverändert, in Ordnung).
- **Zweite Version mit demselben Prüfungsschlüssel: nicht behoben, siehe P2-N10.**

### P2-F04 (mittel): behoben

- Abbruch zwischen Auswertung und Speichern (Strg+C im Bootstrap, nach `final_exam`): zunächst kein Eintrag und
  Status unverändert, der Lauf auf dem unberührten Datensatz steht aber schon in `backtest_runs`. Beim nächsten
  `run_exam`, `validate` oder `validate --refresh` wird „nicht bestanden“ nachgetragen, Version Retired. Punkt 9
  kann für diese Version nicht mehr „erfüllt“ werden.
- Abbruch vor dem Verbrauch (Strg+C in `claim`): nichts verbraucht (`exams_so_far` 0), kein Eintrag, nicht Retired.
  Aber: siehe Notiz L3 (offene Freigabe sperrt die Wiederholung).
- Älterer Weg, der den Namen der Strategie verbraucht hat (`runner.final_exam` ohne `exam_name`): die Version wird
  dadurch NICHT zu Unrecht Retired; der Schlüssel der Version (`Familie@Prüfungsschlüssel`) ist ein anderer Name.
  Ihre eigene Prüfung läuft danach normal als zweite Prüfung des Datensatzes.
- Zweite Version mit gleichem Prüfungsschlüssel: Nachtrag und Retired gelten für beide; das ist richtig, es ist
  dieselbe Prüfung.
- Datensatz gewechselt: der Nachtrag nimmt den Datensatz aus `holdout_usage` (`used_set`), nicht den aktuellen
  (gelesen; je Name gibt es höchstens einen Verbrauch).
- Zu Unrecht Retired ist in einem Fall möglich: gleichzeitiger zweiter Prozess, Notiz L2.

### P2-F05 (mittel): behoben

- Version mit `{"hold": 3, "period": 6}`. Raster `[{"hold": 3, "period": 6.0}]` und `[{"period": 6, "hold": 3}]`
  (gleicher Inhalt, andere Schreibweise): angenommen, gerechnet und gespeichert wird der Satz der Version.
  Raster mit zwei Sätzen oder nur `[{"period": 6}]`: abgelehnt. Leeres Raster: Satz der Version.
- Version mit `order_type = limit`: der Walk-Forward des Prüfprogramms trägt denselben Variantenschlüssel wie die
  Version; ein Raster mit `order_type = market` wird abgelehnt.
- `trady validate` kennt `-g` nicht mehr. Kein anderer Aufrufer von `run_gates` im Code.

### P2-F06 (mittel): behoben

- Abschlussprüfung bei geänderter Code-Prüfsumme: abgelehnt, bevor etwas verbraucht wird (`exams_so_far` 0).
- Abschlussprüfung auf USDC-Märkten für eine auf Euro angemeldete Version (mit `USDC/EUR` als Euro-Kurs): läuft
  durch. Verglichen wird die Strategie mit den Märkten der Version, nicht mit denen der Prüfung; das ist richtig,
  weil die Märkte im Variantenschlüssel und damit in der Prüfsumme stecken.
- Version mit Volatilitätsfilter: Prüfprogramm läuft; eine Änderung nur am Code der Hülle wird abgelehnt.
- `validate --refresh` prüft den Code nicht. Das ist in Ordnung: es rechnet nichts neu.
- Legitime Abläufe: für alle 16 Versionen der Entwicklungs-Datenbank ergibt der heutige Code die Prüfsumme der
  Anmeldung; `validate` wäre für keine blockiert.
- Grenze (wie bei `rerun`, nicht neu): Notiz L5.

## Neuer Fund

### P2-N10 (mittel): Offener Einwand des Sprachmodells gilt nicht für die Zwillings-Version (zu P2-F03)

- **Ort:** `src/trady/research/critic.py:175-177` (`WHERE version_id = ?`), Aufrufe in
  `src/trady/research/gates.py:405` und `:625`.
- **Beschreibung:** Die Korrektur wertet frühere Berichte nur zur selben Versionsnummer. Eine Version ist aber
  Code-Stand + Parameter + Datenversion: jeder neue Download (ein Tag mehr Daten) und jede kosmetische Änderung am
  Code ergibt beim nächsten `trady backtest` + `trady register` (oder `trady research`) eine neue Versionsnummer mit
  DEMSELBEN Prüfungsschlüssel. Für sie läuft der Critic neu, und der offene Einwand der Vorgängerin zählt nicht
  mehr. Das ist der Kern von P2-F03 („wer wiederholt, würfelt neu“) mit einem Befehl mehr. DECISIONS 220 sagt: ein
  Einwand blockiert, bis der Nutzer ihn mit Grund schließt; DECISIONS 217 behandelt neue Daten und kosmetische
  Änderungen ausdrücklich als dieselbe Strategie. Der Vorschlag der ersten Prüfung nannte den Prüfungsschlüssel als
  Alternative.
- **Einordnung:** mittel wie P2-F03. Gegenargument, ehrlich genannt: die neue Version hat andere Zahlen, ein neues
  Urteil ist also nötig. Das stimmt, es ersetzt aber nicht das Schließen des alten Einwands durch den Nutzer.
  Kein Geld- oder Order-Weg betroffen; Abschlussprüfung und Freigabe des Nutzers bleiben davor.
- **Test:** `tests/test_review_phase2_nach.py::test_p2_n10_open_llm_objection_also_counts_for_a_version_with_the_same_exam_key`.
  Eingabe: Version 1 mit offenem Einwand „hoch“ des Modells; gleiche Strategie auf Daten mit einem Tag weniger
  angemeldet (Version 2, gleicher Prüfungsschlüssel); Prüfprogramm für Version 2, Modell ohne Einwand. Erwartet:
  Punkt 10 von Version 2 nennt den offenen Einwand. Tatsächlich: er fehlt.
- **Vorschlag:** In `verdict` nicht nach `version_id` suchen, sondern nach allen Versionen mit demselben
  `exam_key` (`critic_reports` über `strategy_versions` verbinden).

## Notizen für die Liste (niedrig, ohne Belegtest im Repository)

| Nr. | Ort | Punkt | Vorschlag |
|---|---|---|---|
| L1 | Entwicklungs-Datenbank, Prüfprogramme 9 bis 12 | Die Versionen 5 bis 8 (Day Trading, USDC) wurden nach der Korrektur von F01 nicht neu gerechnet (die Korrekturtabelle sagt das auch: „1 bis 4 und 9 bis 12“). Ihr gespeicherter Punkt 6 nennt weiter den Zeitanteil als Exposition (21 %, 18 %, 31 %, 16 %, kein `time_in_market`). Am Urteil ändert das nichts: alle vier verlieren, und wer nichts verdient, besteht Punkt 6 nie | bei Gelegenheit neu rechnen oder im Bericht vermerken |
| L2 | `gates.py:583-591` (`settle_lost_exam`), neu durch die Korrektur | Läuft während einer Abschlussprüfung (nach dem Verbrauch, vor dem Speichern) in einem zweiten Prozess `validate` oder `validate --refresh` für dieselbe Version oder ihren Zwilling, trägt dieser „nicht bestanden“ nach und setzt Retired. Die laufende Prüfung endet dann mit einem Datenbankfehler (`exam_results_exam_key_key`), ihr Ergebnis ist verloren. Nachgestellt mit zweiter Verbindung: eine Prüfung, die bestanden hätte, endet Retired. Braucht zwei gleichzeitige Befehle; einen Zeitplaner, der das Prüfprogramm aufruft, gibt es nicht | vor der ersten echten Abschlussprüfung: Sperre je Prüfungsschlüssel (`pg_advisory_lock`) in `run_exam` und in `settle_lost_exam`, oder den Beginn der Prüfung festhalten und nur nachtragen, wenn kein Prozess die Sperre hält |
| L3 | `intelligence/holdout.py:217-224` (`_pending`), `dataset.py:122-175`; nicht durch die Korrektur entstanden | Abbruch (Strg+C, Prozessende) zwischen Freigabe und Verbrauch, also während Kerzen und Euro-Kurs der Prüfung geladen und geprüft werden: nichts ist verbraucht und nichts wird nachgetragen, aber jeder weitere Versuch endet mit „bereits eine Freigabe offen … Keine zweite“. Die Version kann ihre Prüfung nie ablegen und ist auch nicht Retired. Nachgestellt (Abbruch in `claim`). Das Fenster ist kurz und der Ausgang vorsichtig; gesperrte Kerzen können in dem Moment schon geladen sein | entscheiden und festhalten: entweder zählt eine offene Freigabe nach einem Abbruch wie ein verbrauchter Versuch (dann nachtragen wie in F04), oder `load_dataset` gibt sie bei jedem Abbruch vor dem Lesen der gesperrten Kerzen zurück |
| L4 | `registry.py:240-248` | `set_status(approved)` trägt einen verlorenen Versuch nicht nach. Kette: Punkt 9 mit Auflage erfüllt (Datensatz verbraucht), Challenger, später Nachfolge-Datensatz, Abschlussprüfung gestartet und hart beendet (Ergebnis nicht gespeichert), danach Approved ohne erneutes `validate`: geht durch (nachgestellt), obwohl eine zu Ende gelaufene, nicht bestandene Prüfung Retired bedeutet hätte. Lange Kette, darum niedrig | in `set_status` für Approved vorher `settle_lost_exam` aufrufen oder `holdout_usage` ohne `exam_results` als Hindernis werten |
| L5 | `runs.py:123-132` (`strategy_version`) | Die Code-Prüfsumme deckt das Modul der Strategie, Hüllen, `base.py` und `indicators.py`. Nicht gedeckt: `trady/core/regimes.py` (von `regime_gate.py` benutzt) und alles andere, was eine Strategie künftig importiert. Heute ohne Wirkung, weil das Register als Hülle nur den Volatilitätsfilter kennt | importierte `trady`-Module der Strategie mit einrechnen |
| L6 | `registry.py`, `gates.py:466-473` | Fällt ein neueres Prüfprogramm einer Challenger-Version durch, bleibt sie Challenger (Approved ist dann gesperrt, das ist geprüft). Außerdem liest Approved die DSR aus dem letzten Prüfprogramm; Versuche der Familie, die danach dazukommen, senken sie erst beim nächsten `validate` | vor Phase 5 festlegen, ob ein nicht bestandenes Prüfprogramm zurückstuft; für Approved ein frisches Prüfprogramm verlangen |
| L7 | `runs.py:86-93` (`result_checksum`), Kraken-Kerzen; nicht durch die Korrektur entstanden | `trady rerun` meldet für Kraken-Läufe „ACHTUNG: ERGEBNIS WEICHT AB“, obwohl alle Kennzahlen gleich sind (Läufe 31, 32 von vor der Korrektur und 78). Ursache an Lauf 78 nachvollzogen: nur die Schreibweise von Dezimalzahlen. Mit Kerzen aus dem Kerzenspeicher steht ein Ausführungspreis als `8736.98400` im Ergebnis, mit denselben Kerzen aus dem abgelegten Datensatz als `8736.9840` (dieselbe Eröffnung kommt aus dem Speicher als `8730.0`, aus dem abgelegten Datensatz als `8730`); die Prüfsumme rechnet über den Text. Einzige Abweichung von 15 Bestandteilen des Ergebnisses. Bitvavo-Läufe (2, 11, 40) sind identisch. Der Weg des ursprünglichen Laufs ergibt für Lauf 78 auch heute die gespeicherte Prüfsumme; das Ergebnis ist also reproduzierbar, der Vergleich schlägt falsch an. Für 31 und 32 habe ich die Ursache nicht einzeln zerlegt | Dezimalzahlen vor der Prüfsumme normieren (oder beim Auftauen die Stellenzahl des Speichers wiederherstellen); Test mit Kerzen wie `8730.0` |

## Mutationsproben zu den Korrekturen

In einer getrennten Kopie (`git archive HEAD` im Scratch-Verzeichnis), dort `tests/test_gates.py` und
`tests/test_review_phase2.py`. `src/` im Repository wurde nicht angefasst.

Die unveränderte Kopie war grün (29 Tests). Ergebnis: **5 erkannt, 6 nicht erkannt**.

| Nr. | Mutation | Ergebnis |
|---|---|---|
| M01 | `run_exam` ohne Code-Prüfung (`_same_code` entfernt) | **nicht erkannt**: der Belegtest zu F06 prüft nur `run_gates` |
| M02 | `except BaseException` zurück zu `except Exception` | nicht erkannt: der spätere Nachtrag fängt den Fall auf (doppelte Absicherung) |
| M03 | `run_exam` trägt nicht nach | nicht erkannt: Punkt 9 trägt nach, die Wiederholung scheitert am Verbrauch |
| M04 | Punkt 9 (`_exam_criterion`) trägt nicht nach | nicht erkannt: im Test hat `run_exam` vorher schon nachgetragen |
| M05 | `refresh_gates` wertet frühere Einwände nicht | **nicht erkannt**: der Belegtest zu F03 prüft nur `run_gates` |
| M07 | Approved trotz nicht bestandenem letzten Prüfprogramm (nur „fehlt“ wird geprüft) | **nicht erkannt** |
| M06 | Auflagen ohne Bestätigung | erkannt |
| M08 | Verkettung ohne `invested_share` | erkannt |
| M09 | Punkt 6 wieder mit Zeitanteil | erkannt |
| M10 | `run_gates` ohne Code-Prüfung | erkannt |
| M11 | `approved_level` nicht geprüft | erkannt |

Der Code ist an allen sechs Stellen heute richtig (M01, M05 und M07 habe ich oben mit eigenen Versuchen geprüft); es
fehlt je ein Test. Für die Liste, zu Punkt 39: Abschlussprüfung bei geändertem Code, `--refresh` mit altem offenen
Einwand, Approved nach nicht bestandenem neueren Prüfprogramm, je einzeln Abbruch mit und ohne späteren Nachtrag.

## Nicht geprüft

- Abschlussprüfung, Prüfprogramm und Statuswechsel auf den echten Daten (bewusst nicht ausgeführt).
- Critic mit dem echten Sprachmodell (kein Schlüssel).
- Der neue Commit `531f0b0` (Befehl `trady research`), der während der Nachprüfung dazukam, gehört nicht zum
  Auftrag. Berührt habe ich ihn nur bei Notiz L7 (Lauf 78 stammt aus diesem Befehl).
- Die niedrigen Funde der ersten Prüfung (P2-N01 bis N09) habe ich nicht erneut geprüft; sie stehen auf der Liste.

## Testlauf

Ganze Testreihe am Stand `531f0b0` mit meinem Belegtest (`pytest -q` ohne Dateiangabe): genau ein Test schlägt
fehl, `tests/test_review_phase2_nach.py::test_p2_n10_open_llm_objection_also_counts_for_a_version_with_the_same_exam_key`,
aus dem im Fund genannten Grund. Kein vorhandener Test schlägt fehl; die sechs Belegtests der ersten Prüfung sind grün.
(Die Zeile mit der Gesamtzahl habe ich nicht mitgeschnitten.)

## Korrektur nach der Nachprüfung (vom Erbauer)

- **P2-N10 mittel: behoben.** `verdict` sucht frühere Berichte des Sprachmodells jetzt über den Prüfungsschlüssel
  statt über die Versionsnummer. Der Belegtest besteht. Diese Korrektur hat kein unabhängiger Prüfer mehr gesehen
  (zwei Runden sind die Grenze).
- L1 bis L7 und die sechs unbemerkten Mutationen stehen in `docs/OFFENE-PUNKTE.md`, Punkte 42 bis 48.
