# Unabhängiger Prüfbericht Phase 1 („Daten und Backtest-Kern“)

Stand 09.12.2026. Geprüft wurde `git diff 87d969e..HEAD` gegen `docs/BAUPLAN.md` (Abschnitt „V1.1 final“),
`docs/BAUPLAN-AENDERUNGEN.md` und `docs/BITVAVO.md`. Grundlage waren nur Bauplan und Code; Kommentare,
`DECISIONS.md` und Testnamen wurden nicht als Beleg gewertet, sondern nachgeprüft.

## Zusammenfassung

| Stufe | Anzahl | Funde |
|---|---|---|
| hoch | 2 | P1-F01, P1-F05 |
| mittel | 9 | P1-F02, F03, F04, F06, F07, F08, F09, F10, F11 |
| niedrig | 8 | P1-F12 bis P1-F19 |

Kurzurteil:

- Die Rechnung der Engine stimmt. Drei Trades wurden von Hand nachgerechnet (USDC mit Euro-Ausweis, Ausführung in
  einer Handelspause, Euro-Markt) und treffen auf 15 Nachkommastellen. Der Zukunftstest über den ganzen Weg
  (Speicher, Auffüllen, Backtest, Euro-Kurs) hat bei 8 Strategien und 9 Stichtagen nichts gefunden.
- Die Sperre des unberührten Datensatzes hat zwei echte Löcher: `trady rerun` rechnet geänderten Strategie-Code
  erneut auf dem unberührten Datensatz (F01), und jeder Aufrufer bekommt mit dem Wort „rerun“ eine Freigabe (F02).
- Die Regel „keine Kerze = kein Handel“ gilt nach einem Neustart in einer laufenden Handelspause nicht: der Bot
  handelt danach anders als ohne Neustart (F05).
- Zehn Funde haben einen Test, der jetzt fehlschlägt: `tests/test_review_phase1.py`. Alle übrigen 406 Tests sind grün (Gesamtlauf nach der Prüfung: 406 bestanden, 10 rot).

Bekannt und dokumentiert, darum hier nicht als neuer Fund gezählt (`docs/OFFENE-PUNKTE.md`): Punkt 1 (verspätete
Kerze nach schon verarbeiteter Handelspause), Punkt 10 (getrennte Datenbankrechte für Research), Punkt 13
(Vorwärtstest liest gesperrte Kerzen), Punkt 14 (Prüfung je Strategie statt je Version, Teiler noch ungenutzt),
sowie der offene Vorschlag „zweite Börse“.

---

## Funde

### P1-F01 · hoch · `trady rerun` gibt geändertem Strategie-Code einen zweiten Blick auf den unberührten Datensatz

- **Ort:** `src/trady/research/runs.py:236-296` (`rerun`, Freigabe in Zeile 252), `src/trady/apps/cli.py:244` (`cmd_rerun`)
- **Beschreibung:** Ein Prüfungslauf (`kind = holdout`) lässt sich beliebig oft wiederholen. `rerun` baut die Strategie
  aus dem Rezept mit dem **heutigen** Code neu, holt sich selbst eine Freigabe und rechnet auf dem unberührten
  Datensatz. Hat sich der Code geändert, wird das nur als Hinweis ausgegeben („Strategie-Code: seit dem Lauf
  geändert“), zusammen mit den neuen Kennzahlen (Rendite, Drawdown, Sharpe, Trades). Damit kann man eine
  durchgefallene Strategie nachbessern und so oft auf demselben Datensatz prüfen, wie man will. Der Zähler
  (`exams_so_far`) steigt nicht. Der Bauplan (F) verlangt: jede Version genau einmal, keine Nachbesserung auf
  demselben Datensatz.
- **Beleg:** `test_p1_f01_rerun_of_exam_with_changed_strategy_code_is_refused`
  - Eingabe: Abschlussprüfung `sma_trend` (fast 10, slow 40) auf BTC/EUR; danach `on_bar` geändert (Signale umgedreht);
    dann `rerun(conn, run_id, guard=guard)`.
  - Erwartet: Ablehnung (`HoldoutError` oder `ValueError`).
  - Tatsächlich: Lauf rechnet durch, Ausgabe „Rendite damals 0,5299, jetzt 0,0040“; Prüfungszähler bleibt 1.
- **Vorschlag:** Die Wiederholung eines Prüfungslaufs nur zulassen, wenn `strategy_version` und Commit dem
  gespeicherten Lauf entsprechen; sonst ablehnen und protokollieren. Zusätzlich bei Prüfungsläufen nur „identisch /
  weicht ab“ ausgeben, keine neuen Kennzahlen.

### P1-F02 · mittel · Freigabe „rerun“ bekommt jeder, sie ist an nichts gebunden

- **Ort:** `src/trady/intelligence/holdout.py:168-176` (`grant`), `src/trady/intelligence/store.py:29`,
  `src/trady/intelligence/frozen.py:92`
- **Beschreibung:** `HoldoutGuard.grant("rerun", "<beliebiger Text>")` stellt eine Freigabe aus, ohne zu prüfen,
  ob es einen Prüfungslauf gibt, der wiederholt wird. Der Kerzenspeicher prüft nur, ob das Objekt ein
  `HoldoutGrant` ist: nicht für welchen Datensatz, welchen Markt, welchen Zeitraum, und nicht, ob es schon benutzt
  wurde. Eine einmal ausgestellte Freigabe (auch die aus `Dataset.grant` nach einer Prüfung) öffnet alle gesperrten
  Kerzen aller Märkte beliebig oft. Der Zugriff steht im Protokoll, wird aber nicht gezählt. Der vorhandene Test
  `test_only_exam_and_rerun_get_a_grant` schreibt dieses Verhalten sogar fest.
- **Beleg:** `test_p1_f02_grant_for_rerun_needs_an_existing_exam_run`
  - Eingabe: Grenze festgeschrieben, keine einzige Abschlussprüfung; `guard.grant("rerun", "irgendwas")`, dann
    `CandleStore(conn).load("bitvavo", "BTC/EUR", "1d", h_start, None, grant=grant)`.
  - Erwartet: `HoldoutError`.
  - Tatsächlich: 183 gesperrte Kerzen gelesen, Prüfungen bisher: 0.
- **Vorschlag:** `grant("rerun")` nur mit der Kennung eines gespeicherten Prüfungslaufs; die Freigabe trägt
  Datensatz-Generation, Märkte und Zeitraum und der Speicher prüft sie dagegen. Freigabe für die Prüfung erst
  zusammen mit dem Verbrauch (`claim`) ausstellen.

### P1-F03 · mittel · Abschlussprüfung wird verbraucht, obwohl sie gar nicht ausgewertet werden kann

- **Ort:** `src/trady/research/runner.py:213-219` (`final_exam`), `src/trady/intelligence/dataset.py:131`
- **Beschreibung:** `load_dataset(segment="holdout")` verbraucht den Versuch (`claim`), danach erst lädt `final_exam`
  den Euro-Kurs. Fehlt er (z. B. USDC/EUR für diesen Zeitrahmen nie geladen), bricht die Prüfung mit
  „Kein Euro-Kurs“ ab. Die Strategie hat ihren einzigen Versuch verloren und der Datensatz eine seiner 5 Prüfungen,
  ohne dass ein Ergebnis existiert. Dasselbe gilt für jeden anderen Fehler nach `claim` (Zukunftsprüfung,
  Datenbankfehler beim Speichern). `load_dataset` selbst nennt die richtige Regel im Kommentar („Scheitert vorher
  die Datenprüfung, bleibt der einmalige Versuch erhalten“), `cmd_final_exam` prüft den Euro-Kurs vorher nicht.
- **Beleg:** `test_p1_f03_exam_that_cannot_be_evaluated_does_not_burn_the_single_attempt`
  - Eingabe: BTC/USDC geladen, USDC/EUR nicht; `final_exam(..., fx_market="USDC/EUR")`.
  - Erwartet: Abbruch, `guard.used_by("sma_trend")` ist falsch, Zähler 0.
  - Tatsächlich: Abbruch mit `ValueError`, kein Lauf gespeichert, aber `used_by` ist wahr und Zähler 1.
- **Vorschlag:** Alles, was fehlen kann (Euro-Kurs, Kostenmodell, Kontext), vor dem Verbrauch prüfen. Verbrauch und
  Speichern des Laufs in eine Transaktion legen oder den Verbrauch erst nach erfolgreichem `record_run` schreiben.

### P1-F04 · mittel · Nach 5 Prüfungen entsteht nie ein neuer unberührter Datensatz (Funktion vorhanden, aber nicht angeschlossen)

- **Ort:** `src/trady/intelligence/holdout.py:112` (`rotate`); kein Aufruf in `src/`
- **Beschreibung:** Der Bauplan (F) verlangt nach 5 Prüfungen einen neuen Datensatz aus neu angefallenen Daten ab
  6 Monaten. `HoldoutGuard.rotate` kann das, wird aber von keinem Programmteil aufgerufen (weder Download, noch
  `load_dataset`, noch `final-exam`, noch ein eigener Befehl). Im Betrieb bleibt der Datensatz nach der fünften
  Prüfung für immer „verbraucht“; alle neuen Daten bleiben gesperrt und sind nie prüfbar. Das ist ein Platzhalter.
  Ebenso ungenutzt: `significance_divisor` (bekannt, offener Punkt 14).
- **Beleg:** `test_p1_f04_after_five_exams_and_enough_new_data_a_new_exam_is_possible`
  - Eingabe: 5 Prüfungen, danach 400 Tage neue Kerzen, dann `final_exam` für eine sechste Strategie.
  - Erwartet: Generation 2 wird angelegt, Prüfung läuft.
  - Tatsächlich: `HoldoutError: ... (Generation 1) ist nach 5 Prüfungen verbraucht`.
- **Vorschlag:** `rotate` an einer festen Stelle aufrufen (nach jedem Download oder vor jeder Abschlussprüfung) und
  das Ergebnis ins Audit schreiben. Test über den Befehlsweg ergänzen.

### P1-F05 · hoch · Neustart in einer laufenden Handelspause: Strategie sieht andere Kerzen und handelt anders

- **Ort:** `src/trady/trading/runner.py:107-131` (`start`, Aufwärmen in Zeile 126), `src/trady/intelligence/quality.py`
  (`fill_small_gaps` füllt nur Lücken zwischen zwei echten Kerzen)
- **Beschreibung:** Im laufenden Betrieb bekommt die Strategie für jede Stunde ohne Handel eine flache Kerze
  (`_fill_no_trade`). Diese Kerzen werden absichtlich nicht gespeichert. Startet der Bot neu, solange die Pause
  noch läuft (es gibt noch keine spätere echte Kerze dieses Marktes), füllt das Aufwärmen die Pause **nicht** auf:
  `fill_small_gaps` kennt nur Lücken mit einer echten Kerze dahinter. Der Strategie fehlen dann genau die Kerzen,
  die sie vor dem Neustart gesehen hat, und auch nach dem Ende der Pause werden sie nicht nachgereicht. Ihre
  Indikatoren laufen ab da versetzt. Der vorhandene Test `test_warmup_after_restart_uses_filled_candles_too` deckt
  nur eine Pause ab, die vor dem Neustart schon beendet war. Auf den USDC-Märkten fehlen laut `docs/BITVAVO.md`
  1 bis 4 % der Stunden, der Fall tritt also bei Neustarts regelmäßig ein. Eingestuft als hoch, weil der Bot danach
  nachweislich andere Orders stellt als die geprüfte Strategie.
- **Beleg:** `test_p1_f05_restart_during_a_no_trade_pause_gives_strategies_the_same_candles`
  - Eingabe: ETH/EUR ohne Handel in den Stunden 3, 4, 5; Bot verarbeitet sie (flach), Neustart, danach Stunde 6.
  - Erwartet: die Strategie sieht beim Aufwärmen wieder ETH-Kerzen für die Stunden 3, 4, 5.
  - Tatsächlich: „nach dem Neustart fehlen der Strategie die ETH-Kerzen der Stunden [3, 4, 5]“.
  - Folge gemessen (Hilfslauf, 400 Stunden, ETH mit 3-Stunden-Pausen, Neustarts am Ende einer Pause): schon der
    zweite Trade weicht ab. Ohne Neustart Kauf ETH um 12:00 zu 2133,22; mit Neustarts Kauf eine Stunde später zu 2163,50.
- **Vorschlag:** Beim Aufwärmen die Pause am Ende der Historie genauso behandeln wie im Durchlauf: bis zur zuletzt
  verarbeiteten Kerze (`_last_processed`) flach auffüllen, solange die Pause die erlaubte Dauer nicht überschreitet.
  Am einfachsten eine gemeinsame Funktion für `start` und `_fill_no_trade`.

### P1-F06 · mittel · Bitvavo-Client merkt sich eine 429-Sperre nicht und fragt sofort wieder an

- **Ort:** `src/trady/intelligence/bitvavo_public.py:92-94`, Aufrufer `src/trady/apps/cli.py:130-140` (`cmd_download`),
  `cmd_record_spread`
- **Beschreibung:** Bei HTTP 429 bricht die einzelne Anfrage richtig ab („nicht weiter anklopfen“). Der Client
  merkt sich die Sperre aber nicht. Die nächste Anfrage geht sofort wieder an die Börse: `trady download` fängt
  den Fehler je Markt ab und macht mit dem nächsten Markt weiter (bis zu 7 Märkte je Zeitrahmen),
  `record-spread --forever` fragt jede Minute jeden Markt. Liefert die 429-Antwort Kopfzeilen, wartet der Client
  nur bis `resetat` (rund eine Minute) und fragt dann erneut, obwohl die Sperre laut Doku 15 Minuten dauert. Der
  eigene Kommentar im Code sagt, dass jede weitere Anfrage die Sperre verlängern würde.
- **Beleg:** `test_p1_f06_client_remembers_a_429_ban_and_sends_nothing_until_it_is_over`
  - Eingabe: Antwort 429 auf BTC/EUR; eine Sekunde später `fetch_candles("ETH/EUR", ...)`.
  - Erwartet: keine zweite Anfrage an die Börse (1 Aufruf).
  - Tatsächlich: 2 Aufrufe.
- **Vorschlag:** Nach 429 einen Zeitpunkt „gesperrt bis“ (jetzt + 15 Minuten, mindestens `resetat`) im Client und
  in der Datenbank (`kv`) ablegen, damit auch andere Prozesse auf derselben IP ihn sehen. Bis dahin sofort
  `SourceError` ohne Anfrage.

### P1-F07 · mittel · Euro-Ausweis rechnet still mit veraltetem oder künftigem USDC/EUR-Kurs

- **Ort:** `src/trady/core/costs.py:102-107` (`FxSeries.rate_at`), `src/trady/apps/cli.py:146-152` (`_fx`),
  `src/trady/research/runner.py:216-220`
- **Beschreibung:** Der Euro-Kurs wird roh geladen, ohne Prüfung, ob er den Zeitraum des Backtests abdeckt.
  `rate_at` nimmt den letzten bekannten Kurs, egal wie alt, und vor der ersten Kurs-Kerze deren Eröffnung, also
  einen Kurs aus der Zukunft. Endet die USDC/EUR-Reihe früher als die Marktdaten (Download dieses einen Marktes
  fehlgeschlagen oder abgebrochen, anderer Zeitrahmen), entsteht ein Euro-Ergebnis mit eingefrorenem Kurs, ohne
  Fehler und ohne Warnung. Das verstößt gegen „keine stillen Standardwerte“ und kann das Euro-Ergebnis eines
  USDC-Laufs verfälschen.
- **Beleg:** `test_p1_f07_euro_result_needs_a_euro_rate_for_the_whole_period`
  - Eingabe: BTC/USDC über 400 Tage; Euro-Kurs nur für die ersten 10 Tage (zweiter Fall: nur für die letzten 10).
  - Erwartet: `ValueError`.
  - Tatsächlich: Backtest läuft durch, 390 Tage mit dem alten Kurs (bzw. 390 Tage mit einem Kurs aus der Zukunft).
- **Vorschlag:** Vor dem Lauf prüfen: erste Kurs-Kerze spätestens am Beginn der Messung, letzte höchstens die
  erlaubte Handelspause vor dem Ende. Sonst ablehnen (`DataQualityError`). `_first` als Rückfall streichen.

### P1-F08 · mittel · „Höchstens 8 Stunden Handelspause“ bedeutet bei Tageskerzen 3 Tage

- **Ort:** `src/trady/intelligence/dataset.py:24-31` (`allowed_gap_bars`, `min_bars = 3`)
- **Beschreibung:** Die Grenze ist als Zeitspanne beschrieben (Konfiguration, `docs/BITVAVO.md`, DECISIONS 183:
  „Pausen bis 8 Stunden werden flach aufgefüllt, längere lehnen den Datensatz ab“). Die Funktion liefert aber
  mindestens 3 Kerzen. Für `1d` (Standard-Zeitrahmen von `trady backtest`) sind das 72 Stunden, für `4h` 12, für
  `12h` 36. Drei fehlende Tageskerzen sind auf Bitvavo kein „kein Handel“, sondern ein Ausfall oder ein
  Datenfehler; sie werden trotzdem flach aufgefüllt und der Backtest läuft. Dieselbe Funktion gilt für den
  laufenden Betrieb, den Abgleich und das „fehlende Ende“ beim Download (Daten dürfen 3 Tage vor dem Ende aufhören).
  Der Test `test_allowed_gap_is_a_time_span_not_a_candle_count` schreibt `("1d", 8) -> 3` fest.
- **Beleg:** `test_p1_f08_three_missing_daily_candles_are_not_a_no_trade_pause_of_eight_hours`
  - Eingabe: Tageskerzen BTC/EUR, 3 Tage fehlen; `max_gap_bars=allowed_gap_bars("1d", 8)`.
  - Erwartet: `DataQualityError`.
  - Tatsächlich: `aufgefuellt: {'BTC/EUR': 3}`, Datensatz wird geliefert.
- **Vorschlag:** Keine Mindestzahl an Kerzen: `int(stunden * 3600000 // kerzenlänge)`, bei Kerzen länger als die
  Grenze also 0. Wenn für große Zeitrahmen bewusst mehr gelten soll, als eigenen Konfigurationswert ausweisen.

### P1-F09 · mittel · Engine-Kontrollen prüfen die Verkaufsseite nicht exakt

- **Ort:** `src/trady/research/controls.py:146-162` (Kaufen und Halten), `:167-201` (Zufallseinstiege, Zeilen 195-198)
- **Beschreibung:** Die Kontrollen sind nicht trivial: 9 von 14 Mutationen der Engine werden erkannt (siehe
  Abschnitt 4). Eine Lücke bleibt: „Kaufen und Halten“ verkauft nie, und die exakte Gleichung der Zufallskontrolle
  vergleicht einen Lauf mit Kosten gegen einen Lauf ohne Kosten **derselben** Engine. Ein Fehler im
  Verkaufspreis steckt in beiden und kürzt sich heraus. Übrig bleibt die Mittelwertprüfung mit ±1,57 %
  Streuung über rund 21 Trades je Lauf, also etwa 0,07 % je Trade. Alles darunter fällt nicht auf. Ebenfalls
  nicht geprüft werden Limit-Ausführung, Stop-Ausführung und die Umrechnung in Euro.
- **Beleg:** `test_p1_f09_engine_controls_catch_a_sell_price_that_is_too_good`
  - Eingabe: jeder Verkauf 0,05 % über dem richtigen Preis; `run_engine_controls(COSTS, runs=200)`.
  - Erwartet: nicht bestanden.
  - Tatsächlich: „ALLE BESTANDEN“ (Mittel ohne Kosten +1,096 %, Streuung ±1,592 %, Buchungsabweichung 5,0E-27).
  - Weitere Mutationen, die bestehen: Verkauf zum Schluss statt zur Eröffnung der Ausführungskerze; Limit gilt immer
    als gefüllt; Stop löst zum Stop-Preis aus, obwohl die Kerze darunter eröffnet; Kapital mit dem Euro-Kurs von
    5 Kerzen später bewertet.
- **Vorschlag:** Eine vierte, exakte Kontrolle: ein fester Kauf und ein fester Verkauf, von Hand gerechnet
  (Preis aus der Eröffnung der Ausführungskerze, Gebühr, Erlös). Dazu je ein exakter Fall für Limit, Stop und einen
  USDC-Lauf mit Euro-Kurs.

### P1-F10 · mittel · Der Handelsprozess (`trady paper`) liest Bitvavo weiter über ccxt, nicht über den neuen Client

- **Ort:** `src/trady/apps/cli.py:343-344`
- **Beschreibung:** Der neue Lese-Client wird nur für `download` und `record-spread` benutzt. `trady paper` baut
  weiterhin `CcxtSource` und `CcxtPrices`. Damit gelten im Handelsprozess die Eigenschaften nicht, die Phase 1 für
  den Bitvavo-Zugang festlegt (Bauplan J, DECISIONS 182): Kurse kommen als `float` in die Kerze
  (`sources.py:70`), es gibt keinen eigenen Zähler mit Reserve, und ein 429 wird wie jeder andere Fehler viermal
  wiederholt (`sources.py:53-61`). Laut DECISIONS 182 kommt ccxt in dieser Umgebung gar nicht durch den Proxy.
  Die Regel „keine Kerze = kein Handel“ im laufenden Betrieb ist darum nur gegen die nachgebaute Quelle der Tests
  geprüft, nicht gegen den Client, der sie liefern soll.
- **Beleg:** `test_p1_f10_paper_process_reads_bitvavo_through_the_own_client`
  - Eingabe: `trady paper --ticks 0` mit Börse bitvavo.
  - Erwartet: Datenquelle ist `BitvavoPublic`.
  - Tatsächlich: „Handelsprozess liest über CcxtSource“.
- **Vorschlag:** `cmd_paper` über `_market_data(...)` bauen und die aktuellen Kurse aus dem Orderbuch oder Ticker
  desselben Clients nehmen. Ein gemeinsamer Zähler für alle Prozesse (siehe F06).

### P1-F11 · mittel · Spread-Messung von einer Woche fehlt; „Handelsplatzdaten“ rechnen mit angenommenem Spread

- **Ort:** `config/default.toml` (`[costs]`, „Annahmen, bis die Spread-Messung echte Werte liefert“),
  `src/trady/research/runs.py:53-59` (`RunContext.level`), `docs/BITVAVO.md`
- **Beschreibung:** Bauplan J verlangt für die USDC-Paare „in Phase 1 eine Woche messen“, Bauplan E zählt Spread
  und Tiefe zu den Handelsplatzdaten. Vorhanden ist der Dauerdienst (`record-spread --forever`) und ein Probelauf
  von 5 Minuten; die Woche steht aus (so steht es auch in `docs/BITVAVO.md`). Das Kostenmodell benutzt für Euro- und
  USDC-Märkte denselben angenommenen halben Spread (0,0003) und dieselbe Slippage. Ein Lauf wird trotzdem als
  „Handelsplatzdaten“ ausgewiesen und zählt für Freigaben, sobald Börse und Quote-Währung passen.
- **Beleg (ohne Test):** `config/default.toml`: `half_spread = 0.0003` ohne Unterschied je Markt;
  `docs/BITVAVO.md`: „Das ist ein Funktionstest, keine Messung. Die verlangte Woche läuft erst auf dem Server.“
  `RunContext.level("bitvavo", ["BTC/USDC"], "daytrading")` liefert `venue`, ohne dass ein gemessener Spread existiert.
- **Vorschlag:** Phase 1 erst als fertig melden, wenn die Woche gemessen ist. Bis dahin Läufe mit angenommenem
  Kostenmodell kennzeichnen (Grund „Spread nicht gemessen“) und nicht als Handelsplatz-Validierung zählen.

### P1-F12 · niedrig · Kaputte Antwort mit Status 200 wird nicht wiederholt und kommt als roher Python-Fehler

- **Ort:** `src/trady/intelligence/bitvavo_public.py:86-90`, `:118-124`, `:130-133`
- **Beschreibung:** Geprüft mit nachgestellten Antworten. HTML oder leerer Text mit Status 200:
  `json.JSONDecodeError`. Text statt Zahl in einer Kerze oder im Orderbuch: `decimal.InvalidOperation`. Kaputte
  Ratenlimit-Kopfzeile: `ValueError`. In allen Fällen kein neuer Versuch und kein `SourceError`. Eine Kerze mit
  negativem Preis wird angenommen (fällt erst in `check_candles` auf; der laufende Betrieb prüft Kerzen nicht).
  Die Aufrufer fangen `Exception`, es geht also nichts still verloren.
- **Vorschlag:** Alles Unlesbare als `SourceError` melden, unlesbaren Text einmal wiederholen, Kerzen mit Preis ≤ 0
  im Client ablehnen.

### P1-F13 · niedrig · Tauschgebühr USDC/EUR (0,10 % je Richtung) fehlt im Euro-Ausweis

- **Ort:** `src/trady/research/engine.py:240`, `:288`
- **Beschreibung:** Das Startkapital wird ohne Gebühr in USDC getauscht und am Ende ohne Gebühr in Euro bewertet.
  Bauplan J nennt die Gebühr. Der Fehler ist einmalig rund 0,2 % zugunsten des Ergebnisses.
- **Vorschlag:** Gebühr im Kostenmodell führen und beim Start- und Endtausch abziehen, oder ausdrücklich
  festhalten, dass das Day-Trading-Kapital dauerhaft in USDC liegt.

### P1-F14 · niedrig · Sperre nur auf Ebene des Kerzenspeichers; `thaw` ohne Grenze frei

- **Ort:** `src/trady/intelligence/frozen.py:91-94`, `tests/test_structure.py`
- **Beschreibung:** Ohne festgeschriebene Grenze verweigert `CandleStore.load` jede Kerze, `thaw` liefert dagegen
  alles. Research hat dieselbe Datenbankverbindung wie alle anderen: ein direktes `SELECT ... FROM candles`, ein
  `INSERT` in `holdout_sets` oder `ALTER TABLE ... DISABLE TRIGGER` (als Anwendungsnutzer erlaubt, ausprobiert)
  umgeht Sperre und Protokoll. Dagegen steht nur ein Strukturtest, der Quelltext nach Mustern durchsucht. Das
  ist als offener Punkt 10 bekannt (getrennte Datenbankrechte, Phase 4).
- **Vorschlag:** `thaw` ohne Grenze ablehnen wie `load`. Datenbankrechte für Research vorziehen, sobald Research
  eigenständig läuft.

### P1-F15 · niedrig · Angaben zu abgelegten Datensätzen können falsch sein

- **Ort:** `src/trady/intelligence/frozen.py:69-78`, `src/trady/intelligence/dataset.py:62`
- **Beschreibung:** `freeze` erkennt einen vorhandenen Datensatz an der Prüfsumme und gibt dann dessen gespeicherte
  Datenebene und Zahl der aufgefüllten Kerzen zurück, auch wenn der neue Aufruf andere Werte nennt.
  `Dataset.slice` reicht die Zahl der aufgefüllten Kerzen des ganzen Datensatzes an jeden Ausschnitt weiter. Der
  Inhalt und die Prüfsumme sind richtig, nur diese Begleitangaben nicht.
- **Vorschlag:** `n_no_trade` aus dem Inhalt zählen (Umsatz 0 und flach) statt übergeben; Datenebene nicht am
  Datensatz, sondern nur am Lauf führen.

### P1-F16 · niedrig · Market-Order wird im Backtest in einer Stunde ohne Handel zum alten Kurs ausgeführt (Vermutung zur Wirkung)

- **Ort:** `src/trady/research/engine.py:195-196`, `src/trady/intelligence/quality.py` (`fill_small_gaps`)
- **Beschreibung:** Eine flache Kerze hat Eröffnung = letzter Schlusskurs und Umsatz 0. Die Engine führt darauf
  eine Market-Order zum normalen Spread aus. In der Handrechnung liefen 48 von 280 Trades eines dünnen Marktes so.
  In einer Stunde ohne einzigen Trade ist der Spread vermutlich breiter als angenommen. Ob das die Ergebnisse
  spürbar schönt, ist nicht belegt: **Vermutung**. Die Spread-Messung (F11) kann es klären.
- **Vorschlag:** Nach der Messung entscheiden: höherer Spread auf Kerzen ohne Umsatz oder Ausführung erst auf der
  nächsten echten Kerze.

### P1-F17 · niedrig · Lücken in den neuen Tests (Mutationen, die kein Test bemerkt)

- **Ort:** `tests/test_phase1_model.py`, `tests/test_runs.py`, `tests/test_bitvavo_public.py`, `tests/test_data.py`
- **Beschreibung:** Siehe Abschnitt 6. Nicht bemerkt wurden: `MAX_EXAMS` 5 → 6 (Tests benutzen die Konstante);
  `git status` wird ignoriert, also nie „ungespeicherte Änderungen“ (`test_real_git_state_is_read` prüft nur
  Datentypen); Kerzen außerhalb des angefragten Fensters werden übernommen; Ausführungen und Kapitalkurve in
  Quote-Währung fehlen in der Ergebnis-Prüfsumme; Grenze „Daten enden vor dem Ende“ um 1 daneben; Hinweis auf das
  Ende der letzten zu langen Pause nimmt die erste statt der letzten.
- **Vorschlag:** Je einen Test ergänzen; für den Zähler die Zahl 5 ausschreiben.

### P1-F18 · niedrig · Reserve des Ratenlimits greift nicht, wenn `resetat` in der Vergangenheit liegt

- **Ort:** `src/trady/intelligence/bitvavo_public.py:66-72`
- **Beschreibung:** Ist der Rest unter der Reserve und `resetat` aus Sicht der eigenen Uhr schon vorbei (Uhr geht
  vor), wartet der Client nicht und setzt den Rest auf „unbekannt“. Ausprobiert: 50 Anfragen in Folge bei Rest
  100 → 50, keine Pause. Der Zähler lebt außerdem je Client-Objekt, nicht zentral; da er den Rest von der Börse
  liest, ist das für reine Lesezugriffe hinnehmbar. Für Orders (Phase 3: Vorrang für Stornieren und Stops) reicht es nicht.
- **Vorschlag:** Bei Rest unter der Reserve mindestens kurz warten, auch wenn `resetat` vorbei scheint.

### P1-F19 · niedrig · Kleinere Abweichungen

- `DECISIONS.md` 188 sagt, die Datenbank sei auf long und spot beschränkt. Migration 0005 erlaubt auch `short` und
  `future`; nur der Risk Manager lehnt ab. Der Risk Manager selbst ist in Ordnung (siehe Abschnitt 5).
- Die gespeicherte Risikokonfiguration eines Laufs kommt aus der Konfigurationsdatei (`RunContext.from_config`),
  nicht aus den wirksamen Grenzen in der Datenbank. Der Backtest benutzt keine Risikogrenzen, die Angabe ist also
  eine Beschriftung.
- Die Abschlussprüfung lässt sich auf einem Markt verbrauchen, der nicht der Handelsmarkt ist (Datenebene
  „Forschung“), ohne Rückfrage. Bauplan E verlangt die abschließende Validierung auf dem Handelsmarkt.
- Die Meldung „Letzte zu lange Handelspause endet 2023-12-01 08:00“ nennt eine Uhrzeit, `--start` nimmt nur ein Datum.
- `months_before` schneidet die Uhrzeit ab und begrenzt den Tag auf 28: der Datensatz ist bis zu 4 Tage länger als 6 Monate.

---

## 1. Abgleich mit dem Bauplan

| Abschnitt | Verlangt | Stand |
|---|---|---|
| E | Forschungsdaten inkl. zweiter Börse | Zweite Börse nicht gebaut; als offener Vorschlag dokumentiert. Forschungsdaten = Bitvavo Euro-Paare |
| E | Handelsplatzdaten: Kerzen, Spread, Tiefe, Gebühren des Marktes | Kerzen ja. Spread und Tiefe: Aufzeichnung vorhanden, Messung fehlt, Backtest rechnet mit Annahmen (F11). Gebühren aus Konfiguration, nicht erneut geprüft (dokumentiert) |
| E | USDC-Ergebnisse in USDC und Euro | Vorhanden und nachgerechnet. Schwächen: F07, F13 |
| E | Jedes Ergebnis nennt Datenebene und Markt | Vorhanden in Backtest, Walk-Forward, Abschlussprüfung, `trady runs` |
| E | Abschließende Validierung auf dem Handelsmarkt | Wird ausgewiesen, nicht erzwungen (F19); Erzwingen gehört zum Register (Phase 2) |
| F | Engine-Kontrolltests | Vorhanden (`trady engine-check`), finden die meisten Fehler; Lücke F09. Ergebnis wird nicht gespeichert und ist an keine Freigabe gebunden (Phase 2) |
| F | Unberührter Datensatz technisch gesperrt, jeder Zugriff protokolliert | Sperre im Speicher und für abgelegte Datensätze vorhanden und getestet. Löcher: F01, F02, F14; bekannt: Punkte 10, 13 |
| F | Jede Version genau einmal | Strenger je Strategie (bekannt, Punkt 14). Verbrauch ohne Ergebnis möglich: F03 |
| F | Nach 5 Prüfungen neuer Datensatz | Zähler und Übergang in die Forschungsdaten funktionieren. Nachfolger entsteht nie: F04 |
| F | Sicherheitsniveau durch Zahl der Prüfungen geteilt | Nur der Teiler ist da, benutzt wird er nicht (bekannt, Phase 2) |
| G | Alle Angaben je Lauf | Alle Felder vorhanden: Commit, dirty, Strategie-Version, Parameter, Daten-Prüfsumme, Risiko- und Kostenmodell mit Prüfsumme, Python, Lockfile, Image, Seeds, Zeitraum, Markt, Datenebene, Ergebnis-Prüfsumme |
| G | Ein Befehl wiederholt und vergleicht; Test „zweimal dasselbe“ | Vorhanden und in Ordnung für Entwicklungsläufe. Problem bei Prüfungsläufen: F01 |
| J | Kerzen max 1440, Lücken als „kein Handel“ | Vorhanden. Abweichungen: F05, F08 |
| J | Zentraler Zähler mit Reserve | Je Client-Objekt, liest den Rest der Börse. Lücken: F06, F18; Handelsprozess nutzt den Client nicht: F10 |
| J | Spread und Tiefe dauerhaft aufzeichnen, eine Woche messen | Dienst vorhanden, Woche fehlt: F11 |

Eigener Lese-Test gegen die echte Schnittstelle (eine Anfrage, BTC-EUR 1h, `limit=2`, Fenster 2 Stunden): Antwort
enthält genau die beiden Kerzen `start` und `start + 1h`, jüngste zuerst. Das Ende ist also ausschließend, wie der
Client es annimmt; es geht an der Seitengrenze keine Kerze verloren.

## 2. Handrechnung

Aufbau: Stundenkerzen in der Datenbank unter „bitvavo“, BTC/USDC mit 2-Stunden-Pausen alle 11 Stunden und einer
8-Stunden-Pause, ETH/USDC mit einer fehlenden Stunde alle 13, dazu USDC/EUR mit schwankendem Kurs. Geladen über
`load_dataset` (Auffüllen bis 8 Stunden), gerechnet über `evaluate_strategy` mit `sma_trend` (5/20), Kosten aus
`config/default.toml`. Nachgerechnet nur aus den **Rohkerzen** (vor dem Auffüllen), dem Kostenmodell und dem
selbst nachgebuchten Kontostand. Zufallsauswahl mit festem Seed. Skript:
`/tmp/claude-0/s/999930087801/scratchpad/review/hand_calc_test.py`.

Kosten USDC: Taker 0,0005, halber Spread 0,0003, Slippage 0,0005. Kosten Euro: Taker 0,0025, sonst gleich.

**Trade 1, ETH/USDC (zufällig gewählt, Nr. 147 von 280), Kauf in einer Stunde ohne Handel**

| Schritt | Rechnung | Ergebnis |
|---|---|---|
| Signal Kauf | Kerze 22.02.2024 18:00, Schluss | 1891,6590 |
| Betrag | Kapital 981,943602 × 0,5 = 490,971801; Cash nur 486,789635 | eingesetzt 486,789635 USDC |
| Kauf | Kerze 19:00 fehlt bei der Börse → flach, Eröffnung = letzter Schluss 1891,6590 | |
| Kaufpreis | 1891,6590 × (1 + 0,0003 + 0,0005) | 1893,172351 |
| Menge | 486,789635 / (1893,172351 × 1,0005) | 0,2570005637 ETH |
| Gebühr Kauf | Menge × Preis × 0,0005 | 0,243273 USDC |
| Signal Verkauf | Kerze 23.02.2024 17:00, Schluss | 1951,2929 |
| Verkaufspreis | Eröffnung 18:00 = 1951,2929 × (1 − 0,0008) | 1949,731910 |
| Gebühr Verkauf | | 0,250541 USDC |
| Erlös | Menge × Preis − Gebühr | 500,831659 USDC |
| Ergebnis | 500,831659 − 486,789635 | **+14,042024 USDC = +2,884619 %** |
| Engine | | +14,042024 USDC = +2,884619 % |
| Euro | Kurs beim Kauf 0,87818, beim Verkauf 0,87776: 427,4889 € → 439,6100 € | +12,1211 € = +2,8354 % |

**Trade 2, BTC/USDC (zufällig aus den 48 Trades mit Ausführung auf einer aufgefüllten Kerze, Nr. 255)**

| Schritt | Rechnung | Ergebnis |
|---|---|---|
| Signal Kauf | Kerze 04.05.2024 18:00, Schluss | 16169,6553 |
| Betrag | Kapital 935,838515 × 0,5 | 467,919257 USDC |
| Kaufpreis | Kerze 19:00 flach, 16169,6553 × 1,0008 | 16182,591051 |
| Menge | 467,919257 / (16182,591051 × 1,0005) | 0,0289005273 BTC |
| Gebühr Kauf | | 0,233843 USDC |
| Verkaufspreis | Signal 05.05. 09:00; Eröffnung 10:00 = 16073,4020 × 0,9992 | 16060,543321 |
| Gebühr Verkauf | | 0,232079 USDC |
| Erlös | | 463,926092 USDC |
| Ergebnis | | **−3,993166 USDC = −0,853388 %** |
| Engine | | −3,993166 USDC = −0,853388 % |
| Euro | Kurs 0,87745 → 0,87679: 410,5758 € → 406,7658 € | −3,8100 € = −0,9280 % |

**Trade 3, BTC/EUR (zufällig, Nr. 191 von 294, Datenebene Handelsplatz)**

| Schritt | Rechnung | Ergebnis |
|---|---|---|
| Signal Kauf | Kerze 13.03.2024 22:00, Schluss | 19766,9167 |
| Betrag | Kapital 387,653196 × 0,5 = 193,826598; Cash nur 189,891189 | eingesetzt 189,891189 € |
| Kaufpreis | Eröffnung 23:00 = 19766,9167 × 1,0008 | 19782,730272 |
| Menge | 189,891189 / (19782,730272 × 1,0025) | 0,0095748990 BTC |
| Gebühr Kauf | | 0,473544 € |
| Verkaufspreis | Signal 15.03. 08:00; Eröffnung 09:00 = 20159,5045 × 0,9992 | 20143,376934 |
| Gebühr Verkauf | | 0,482177 € |
| Erlös | | 192,388624 € |
| Ergebnis | | **+2,497434 € = +1,315192 %** |
| Engine | | +2,497434 € = +1,315192 % |

**Gesamtkonto des USDC-Laufs:** Start 1000 € / Kurs 0,90044 = 1110,568167 USDC. Alle 560 Ausführungen selbst
nachgebucht: Schlusskapital 918,259058 USDC; mal Kurs 0,88815 = 815,551782 €. Rendite −17,3163 % in USDC,
−18,4448 % in Euro. Die Engine nennt dieselben Zahlen.

Ergebnis: nichts gefunden. Alle Werte stimmen auf mindestens 15 Nachkommastellen. Jede Ausführung liegt genau eine
Kerze nach ihrem Signal. Aufgefallen ist nur, dass Market-Orders auf Kerzen ohne Umsatz zum alten Kurs laufen (F16)
und dass der Tausch Euro/USDC nichts kostet (F13).

## 3. Zukunftstest

Geprüft über den ganzen Weg, nicht nur die Engine: Rohkerzen mit Pausen im Speicher → `load_dataset` (Auffüllen) →
Backtest mit USDC/EUR-Kurs. Für jeden Stichtag wurde eine zweite Fassung der Daten gespeichert, in der ab dem
Stichtag alles anders ist: Kurse mal 3 bis 5, andere Pausen, früher fehlende Kerzen vorhanden, Euro-Kurs 2,2 statt
0,9. Verglichen wurden vor dem Stichtag: die aufgefüllten Kerzen, alle Signale, alle Ausführungen, die Kapitalkurve
in USDC und in Euro. Skript: `/tmp/claude-0/s/999930087801/scratchpad/review/future_test.py`.

- Stichtage (9): mitten in einer Pause, erste Stunde nach einer Pause, in der 8-Stunden-Pause, an deren Ende, an
  einer Pause des zweiten Marktes, zwei gewöhnliche.
- Strategien (8): `sma_trend`, `breakout`, `intraday_momentum`, `momentum_rotation`, `opening_range_breakout`,
  `rsi_reversion`, `volatility_squeeze`, `vwap_reversion`.
- Ergebnis: 72 von 72 Fällen ohne Unterschied vor dem Stichtag. `fill_small_gaps` benutzt nur den vorigen
  Schlusskurs; die Mutation „mit der nächsten Eröffnung auffüllen“ wird von den vorhandenen Tests erkannt.

Nichts gefunden. Eine Einschränkung steht in F07: Liegt der Euro-Kurs erst nach dem Beginn der Marktdaten vor,
wird rückwirkend sein erster Wert benutzt.

## 4. Kontrolltest

`trady engine-check` (Kosten Euro, 200 Läufe) auf der unveränderten Engine: alle drei Kontrollen bestanden.
Zufallseinstiege: Mittel ohne Kosten +0,070 % (Streuung ±1,572 %), mit Kosten −12,509 %, erwarteter Kostenabzug
−12,579 %. Die Zufallsstrategie zeigt nach Kosten keinen Gewinn. Kaufen und Halten: Abweichung von der Handrechnung 0.

Mutationen der Engine (Code geändert, Kontrollen gelaufen, Änderung zurückgenommen;
Skript `/tmp/claude-0/s/999930087801/scratchpad/review/mutate_controls.py`):

| Mutation | Erkannt durch |
|---|---|
| Verkaufsgebühr fehlt | Zufallseinstiege |
| Kein Spread/Slippage beim Kauf | Kaufen und Halten, Zufallseinstiege |
| Market-Order zum Schluss statt zur Eröffnung der Ausführungskerze | Kaufen und Halten |
| Kauf zum Tief der Kerze | Kaufen und Halten, Zufallseinstiege |
| Alle Gebühren null | Kaufen und Halten, Zufallseinstiege |
| Bewertung zum Hoch statt zum Schluss | Kaufen und Halten |
| Strategie bekommt die nächste Kerze | Zukunftstest |
| Glattstellen am Ende ohne Kosten | Zufallseinstiege |
| Kaufgebühr nicht vom Konto abgezogen | Kaufen und Halten, Zufallseinstiege |
| Verkauf 0,1 % zu gut / Verkauf zum Hoch | Zufallseinstiege (nur über den Mittelwert) |
| Verkauf 0,01 % oder 0,05 % zu gut | **nicht erkannt** |
| Verkauf zum Schluss der Ausführungskerze | **nicht erkannt** |
| Limit gilt immer als gefüllt | **nicht erkannt** |
| Stop löst zum Stop-Preis aus, obwohl die Kerze darunter eröffnet | **nicht erkannt** |
| Kapital mit künftigem Euro-Kurs bewertet | **nicht erkannt** |

Urteil: Die Kontrollen bestehen nicht trivial und prüfen Kauf, Gebühren, Bewertung und Zukunftsdaten wirklich.
Die Verkaufsseite, Limit, Stop und Euro-Umrechnung sind nicht exakt abgedeckt (F09).

## 5. Fehlerfälle

**Datenlücken**

- Kurz (bis 8 Stunden bei 1h): wird im Datensatz, im Betrieb und im Abgleich flach aufgefüllt. In Ordnung.
- Lang: Download meldet sie als Angabe, `load_dataset` lehnt ab und nennt das Ende der Pause. In Ordnung, mit der
  Ausnahme großer Zeitrahmen (F08).
- Am Ende: Download meldet „Daten enden N Kerzen vor dem angeforderten Ende“ als Fehler. In Ordnung (Grenze: F08).
- Laufender Betrieb: Frist von 60 Sekunden, flache Kerze, Meldung erst über der erlaubten Dauer, Kerze fehlt für
  alle Märkte. Die vorhandenen Tests prüfen das wirklich (Mutationen erkannt). Verspätete Kerze: bekannt (Punkt 1).
  Neustart in der Pause: F05.

**Bitvavo-Client**

- HTTP 5xx und Verbindungsabbruch (auch Timeout, DNS): wachsender Abstand, nach 4 Versuchen `SourceError`. In Ordnung.
- 4xx: sofort `SourceError`. In Ordnung.
- 429: kein neuer Versuch in derselben Anfrage, aber die nächste Anfrage geht raus (F06).
- Kaputte Antwort: falsche Form wird erkannt; unlesbarer Text und Text statt Zahl nicht sauber (F12).
- Ratenlimit: Reserve 200 greift im Normalfall (Test und Mutation bestätigen es). Randfall F18.
- Offene Kerze wird nie geliefert, Kerzen außerhalb des Fensters werden verworfen. In Ordnung.

**Umgehung der Sperre des unberührten Datensatzes**

| Weg | Ergebnis |
|---|---|
| `CandleStore(conn).load` ohne Freigabe, mit `end` hinter der Grenze oder ohne `end` | abgelehnt und protokolliert. In Ordnung |
| `load` vor Festschreiben der Grenze | abgelehnt. In Ordnung |
| Nachgemachte Freigabe (kein `HoldoutGrant`) | abgelehnt. In Ordnung |
| `thaw` eines abgelegten Datensatzes im gesperrten Bereich | abgelehnt und protokolliert. In Ordnung |
| `thaw` ohne festgeschriebene Grenze | liefert alles (F14) |
| Euro-Kurs (USDC/EUR) über den Speicher | gleiche Sperre wie alle Kerzen. In Ordnung |
| Abgelegter Euro-Kurs eines Prüfungslaufs | gesperrt. In Ordnung |
| `load_dataset(segment="holdout")` ohne Strategie und Variante | abgelehnt. In Ordnung |
| Zweite Prüfung derselben Strategie, auch mit Filter oder anderen Parametern | abgelehnt und protokolliert. In Ordnung |
| `guard.grant("research", ...)` | abgelehnt. In Ordnung |
| `guard.grant("rerun", ...)` ohne Prüfungslauf | **Freigabe für alles (F02)** |
| `trady rerun <Prüfungslauf>` nach Code-Änderung | **neues Ergebnis auf dem unberührten Datensatz (F01)** |
| `CandleStore(conn, full_access="trading")` in Research | nur an zwei Stellen, vom Strukturtest gezählt; bekannt (Punkt 13) |
| Direktes SQL, Trigger abschalten | möglich (F14, bekannt als Punkt 10) |

**Zähler und Rotation:** Zähler steigt je Prüfung, sechste Prüfung wird abgelehnt, verbrauchter Datensatz wird
für Research frei, Daten danach bleiben gesperrt. In Ordnung. Rotation ist nicht angeschlossen (F04). Verbrauch
ohne Ergebnis (F03).

**Unveränderlichkeit:** `datasets`, `backtest_runs`, `holdout_sets`, `holdout_access_log`, `holdout_usage`
lehnen UPDATE, DELETE und TRUNCATE ab (selbst ausprobiert und von den Tests mit echten Zeilen geprüft). Ein
beschädigter Inhalt fällt beim Lesen über die Prüfsumme auf. In Ordnung, bis auf F14.

**rerun:** Geänderte Kerzentabelle: Lauf wird aus dem abgelegten Datensatz identisch wiederholt. Geänderter Code:
„ERGEBNIS WEICHT AB“, Rückgabewert 1, Umgebungsänderungen genannt. Wiederholungen zählen nie für Freigaben.
In Ordnung, bis auf F01.

**Dirty-Markierung:** Funktioniert in echt: während dieser Prüfung lag eine nicht eingecheckte Datei im Repo, und
der Lauf der Handrechnung wurde mit „zählt NICHT für Freigaben (ungespeicherte Änderungen im Code)“ gespeichert.
Ohne Git und ohne `TRADY_COMMIT`: „Commit unbekannt“, zählt nicht. Der echte Weg über `git status` hat aber
keinen Test (F17).

**Risk Manager:** `direction=short`, `instrument=future`, leere und unbekannte Werte werden als Erstes abgelehnt,
auch beim Notverkauf. Zwei Mutationen (Ausnahme für Notverkauf, Instrument nicht geprüft) werden von den Tests
erkannt. Nichts gefunden (Hinweis zur Doku in F19).

## 6. Tests

Gesamtlauf vor der Prüfung: alle 406 Tests grün. Stichprobe mit 41 Mutationen am Produktivcode, jeweils die
zugehörigen Testdateien gelaufen, danach `git checkout -- <datei>`
(Skript `/tmp/claude-0/s/999930087801/scratchpad/review/mutate_tests.py`).

**Erkannt (31):** Sperre um 1 ms verschoben; `thaw` ohne Sperre; dirty zählt trotzdem; Short bei Notverkauf
erlaubt; Instrument nicht geprüft; keine Frist für verspätete Kerze; `refresh_bars` ignoriert; 429 wird
wiederholt; Auffüllen mit der nächsten Eröffnung; Filter-Variante bekommt zweiten Versuch; rerun meldet immer
identisch; verbrauchter Datensatz bleibt gesperrt; Abgleich ohne Auffüllen; Verbrauch vor der Datenprüfung; jeder
Zweck bekommt eine Freigabe; Datenebene ohne Blick auf die Quote; abgelehnter Zugriff nicht protokolliert;
Grenze „kein Handel“ um 1 daneben; Lockfile-Prüfsumme konstant; Testdaten zählen für Freigaben; flache Kerze wird
gespeichert; Reserve ignoriert; offene Kerze geliefert; Wiederholung zählt für Freigaben; Rendite in Quote =
Rendite in Euro; Datensatz-Prüfsumme nicht geprüft; rerun einer Prüfung ohne Protokoll; Risikokonfiguration nicht
gespeichert; `rotate` ohne Mindestdauer; CLI fängt `HoldoutError` nicht ab.

**Nicht erkannt (10):**

| Mutation | Bewertung |
|---|---|
| `MAX_EXAMS` 5 → 6 | echte Lücke: die Tests rechnen mit der Konstante |
| `git status` ignoriert (nie dirty) | echte Lücke: der echte Weg ist ungetestet |
| Kerzen außerhalb des Fensters übernommen | echte Lücke: die nachgestellte Börse hält das Fenster immer ein |
| Ausführungen nicht in der Ergebnis-Prüfsumme | echte Lücke: Test prüft nur 5 der 11 Teile |
| Kapitalkurve in Quote nicht in der Prüfsumme | wie oben |
| „Daten enden vor dem Ende“ um 1 daneben | echte Lücke: nur 3 und 20 fehlende Kerzen getestet |
| Hinweis nimmt die erste statt der letzten zu langen Pause | echte Lücke: der Test hat nur eine zu lange Pause |
| Kaufen-und-Halten-Kontrolle ohne Gebührenvergleich | keine Lücke: die Bedingung ist doppelt abgesichert |
| Zufallskontrolle ohne exakte Buchung | keine Lücke: `costs_only` prüft dasselbe |
| Zufallskontrolle ohne Mittelwertprüfung | keine Lücke: `costs_only` prüft dasselbe |

Urteil: Die neuen Tests prüfen Verhalten, nicht nur Durchlauf. Zwei Tests schreiben allerdings ein Verhalten fest,
das dieser Bericht als Fund führt: `test_only_exam_and_rerun_get_a_grant` (F02) und
`test_allowed_gap_is_a_time_span_not_a_candle_count` mit `("1d", 8, 3)` (F08). Und
`test_warmup_after_restart_uses_filled_candles_too` deckt den Fall aus F05 nicht ab.

## Zustand des Repos nach der Prüfung

Kein Produktivcode geändert (alle Mutationen zurückgenommen). Neu sind nur `REVIEW-PHASE1.md` und
`tests/test_review_phase1.py`. Nichts committet. Ein einzelner Lesezugriff auf die echte Bitvavo-API.

Derzeit rot in `tests/test_review_phase1.py` (alle 10, jeweils der Beleg zu einem Fund):
`test_p1_f01_...`, `test_p1_f02_...`, `test_p1_f03_...`, `test_p1_f04_...`, `test_p1_f05_...`, `test_p1_f06_...`,
`test_p1_f07_...`, `test_p1_f08_...`, `test_p1_f09_...`, `test_p1_f10_...`.
