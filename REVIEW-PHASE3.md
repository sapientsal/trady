# Unabhängige Prüfung Phase 3, Teil 1 (Order-Weg), Runde 1

Stand 16.12.2026. Geprüfter Commit: `3519dc4` (frischer Checkout, nichts am Repository geändert).
Umfang: Order-Weg Strategie → Portfolio Manager → Risk Manager → Order State Manager → Paper-Börse und
Notabschaltung, Stand `8ccb307` plus die erlaubten Änderungen a) und b). Grundlage: `docs/BAUPLAN.md`
(„V1.1 final“ bindend), `docs/BAUPLAN-AENDERUNGEN.md`, `docs/PHASE3-PLAN.md`, `docs/PRUEFUNG-NACH-PHASE3.md`,
`DECISIONS.md` ab 200, `docs/GENERALPROBE.md`.

**Umgebung.** Eigenes venv im Checkout mit `uv sync --all-extras --frozen` (wie README), Python 3.13.18,
PostgreSQL 16.15 (Wegwerf-Cluster aus `tests/pg.py`). `import trady` lädt aus dem Checkout
(`…/review1/src/trady/__init__.py`). Das venv des Originals wurde nicht benutzt.

**Suite.** `timeout 2700 python -X faulthandler -m pytest -p no:cacheprovider -q -o faulthandler_timeout=600`:
**rc=0, 778 von 778 Tests bestanden, kein Fehlschlag, nichts übersprungen.**

**Belege.** Alle Nachstellungen liegen in `docs/belege-phase3/`
(Skripte und ihre Ausgaben `*_ausgabe.txt`). Aufruf der Tests im Checkout:
`.venv/bin/python -m pytest -p tests.conftest -p no:cacheprovider -s -q <Datei>` (für `test_a_orderweg2.py`
zusätzlich `PYTHONPATH=<Belege-Ordner>`). Die Belegtests zeigen das heutige Verhalten: grün heißt, der Fund besteht.
Mutationen liefen nur in einer zweiten Kopie (`review1-mut`). Der unberührte Datensatz wurde nicht gelesen; alle
Nachstellungen laufen auf synthetischen oder von Hand gebauten Kerzen.

## Urteil

**Nicht bestanden: 3 Funde der Stufe hoch (P3-F01 bis P3-F03) und 10 der Stufe mittel (P3-F04 bis P3-F13)
blockieren.** Einer davon (P3-F01) legt den Paper-Betrieb mit der heutigen Verdrahtung lahm. P3-F02 bis P3-F10
brauchen eine Börse, die Zeitüberschreitungen, Ablehnungen, Teilausführungen oder Mindestwerte kennt: Die
Paper-Börse löst sie nicht aus, die simulierte Börse (Maßstab von Phase 3) schon.

## Funde

| Kennung | Stufe | Kurztitel | Trifft Paper heute? |
|---|---|---|---|
| P3-F01 | hoch | Stop in der Einstiegskerze: Paper-Börse bucht den Stop vor den Kauf, Buchung scheitert, Bot steht dauerhaft (Generalprobe Befund 1) | ja |
| P3-F02 | hoch | „Unbekannt“ wird im laufenden Betrieb nie geklärt: nach Zeitüberschreitung beim Verkauf bleibt die Position ohne Stop | nein (keine Zeitüberschreitung) |
| P3-F03 | hoch | Von der Börse abgelehnter Stop (und Einstieg) wird nicht gemeldet; Position bleibt ohne Stop | nein (kein Mindestwert) |
| P3-F04 | mittel | Limit-Einstieg in Teilen: der Stop wächst nicht mit, die halbe Position ist ungeschützt | nein (keine Teilausführung) |
| P3-F05 | mittel | Genehmigter, nicht gesendeter Einstieg geht nach Störung, Pause oder Glattstellung Tage später raus | nur über Kennzeichen im selben Durchlauf |
| P3-F06 | mittel | Stop löst zwischen Entscheidung und Senden des Verkaufs aus: Pause für alles, tote Order bleibt | nein |
| P3-F07 | mittel | Fehlerbremse zählt Sendeversuche, die nie ankamen: Pause nach 45 s Börsenausfall | nein |
| P3-F08 | mittel | Abgleich stuft eine laufende Glattstellung auf Pause herab; weitere Versuche entfallen | selten (braucht unvollständige Glattstellung) |
| P3-F09 | mittel | Glattstellung bleibt in Schritt 3 endlos hängen, ohne Meldung, wenn eine Stornierung nie gelingt | nein |
| P3-F10 | mittel | Noch nicht abgerechnete Ausführung einer schon fertigen Order wird nie nachgeholt | nein |
| P3-F11 | mittel | Neustart wärmt nur mit Vorlauf + 50 Kerzen auf: `rsi_reversion` entscheidet danach anders (Generalprobe Befund 2) | ja |
| P3-F12 | mittel | Vergleichstest Paper gegen Backtest: exakt, aber mit blinden Stellen (Uhr, Daten, Strategien) | ja |
| P3-F13 | mittel | Kurssprung-Schutz ersatzlos entfallen, obwohl Bauplan 7 ihn weiter verlangt | ja |

Ergebnis je Auftragspunkt: **A** siehe P3-F01 bis P3-F10. **B** teilweise: Eintrag, Klarstellung und Code stimmen
für abgelehnte Einstiege und für Ausstiege überein, die Nummer ist falsch (N7, nicht N6), und P3-F05 unterläuft
die Regel. **C** exakt ja, Aussage begrenzt (P3-F12). **D** eine Lücke (P3-F13), drei Grenzen ersetzt. **E** behoben
und abgedeckt. **F** beide Befunde bestätigt (P3-F01 hoch, P3-F11 mittel).

---

## Teil A: Order-Weg

Gelesen: `trading/engine.py`, `runner.py`, `setup.py`, `portfolio.py`, `osm.py`, `killswitch.py`, `ledger.py`,
`journal.py`, `risk/rules.py`, `exchange/simulated.py`, `exchange/paper_venue.py`, `exchange/venue.py`,
`core/sizing.py`, `research/engine.py`, `research/compare.py` und die Tests dazu.

Was hält (gelesen und durch die Suite gedeckt): Geld und Preise durchgehend Decimal (Gleitkomma nur in
`compare.py:90-91` für Kennzahlen und in `performance.py`); Zeiten als UTC-Millisekunden; kein `except: pass`,
kein TODO oder Platzhalter; die eigene Order-ID entsteht aus dem Anlass und wird vor dem Senden gespeichert
(`osm.py:100-102`, `:150-185`), derselbe Anlass gibt keine zweite Order; gesendet wird nur unter der
Datenbanksperre (`osm.py:189-199`); Absturz zwischen Kerzenschluss und Ausführung gibt dieselben Ausführungen
(Test im Repository); kein Verkauf über Bestand (`osm.py:253-280`); abgelehnte Einstiege werden nicht nachgeholt,
auch nicht über einen Neustart (eigene Gegenprobe, `test_a_orderweg2.py::test_b_…`).

### P3-F01 (hoch): Stop in der Einstiegskerze legt den Bot dauerhaft lahm

Siehe Teil F, Befund 1. Nachstellung dort.

### P3-F02 (hoch): „Unbekannt“ wird im laufenden Betrieb nie geklärt, Position bleibt ohne Stop

- **Was.** `resolve_unknown` (Nachfragen mit der eigenen ID) wird nur beim Start (`osm.py:353-358`, gerufen aus
  `runner.py:147`) und in der Glattstellung (`killswitch.py:229`) gerufen. Kein Durchlauf und kein regelmäßiger
  Abgleich ruft es: `engine.reconcile` (`engine.py:730-755`) ruft `osm.refresh`, das nur bestätigte Orders
  nachsieht (`osm.py:330-338`).
- **Nachstellung** (`test_a_orderweg.py::test_exit_with_timeout_leaves_the_position_without_stop_until_a_restart`):
  Verkauf nach Signal; der Stop wird unmittelbar vorher storniert (`engine.py:439-450`); der Verkauf läuft in
  eine Zeitüberschreitung und ist nicht angekommen. Danach sieben Tage mit Abgleich:

  ```
  Orders: [('entry','filled'), ('stop','cancelled'), ('exit','unknown')]
  je Tag (Positionen, Stops an der Boerse, Abgleich, Kennzeichen): 7 x (1, 0, [], 'none')
  Boerse haelt: 0.46904315 | Meldungen: eine ("Ergebnis unbekannt, Markt blockiert")
  nach osm.start (nur bei Neustart): ('exit','rejected'), ('stop','acknowledged'), ('exit','created')
  ```

  Zweiter Fall (`…::test_entry_with_lost_answer_is_a_position_without_stop_until_a_restart`): Kauf ausgeführt,
  Antwort verloren. Sechs Tage lang 0 Positionen im Buch, 0 Stops, Coins an der Börse. Der Abgleich meldet die
  Abweichung und pausiert, fragt aber nicht nach.
- **Folge.** Im ersten Fall: Position ohne Stop, der Abgleich meldet „keine Abweichung“, kein Kennzeichen, eine
  einzige Meldung. Der neue Stop wird nicht gesetzt, weil der Verkauf als „unterwegs“ gilt (`engine.py:430`);
  der Verkauf wird nicht wiederholt (`engine.py:581-585`). Erst ein Neustart klärt. Das widerspricht Bauplan H
  („Unbekannt blockiert den Markt bis zum Abgleich. Abgleich regelmäßig“) und Betriebssicherung 1.
- **Vorschlag.** `resolve_unknown` in jedem Durchlauf vor `process` und im regelmäßigen Abgleich rufen. Solange
  ein Verkauf unbekannt ist und die Börse erreichbar ist: nach der Klärung sofort Stop setzen. Test dazu.

### P3-F03 (hoch): Abgelehnter Stop wird nicht gemeldet, Position bleibt ohne Stop

- **Was.** Lehnt die Börse eine Order ab, setzt `_send` den Zustand `rejected` ohne Meldung
  (`osm.py:297-299`). Für Verkäufe meldet die Engine den Fehlschlag selbst (`engine.py:594-601`), für Stops und
  Einstiege nicht. `_ensure_stops` legt bei jeder Kerze zwei neue Stop-Orders an (`engine.py:420-437`), die wieder
  abgelehnt werden.
- **Nachstellung** (`test_a_orderweg2.py::test_rejected_stop_is_not_reported_and_the_position_stays_unprotected`):
  Mindestwert der Börse 45 EUR. Einstieg 46,90 EUR erlaubt; Stop (Menge × Stop-Kurs = 42,35 EUR) abgelehnt.

  ```
  Position 0.46904315 BTC, Stops an der Boerse 0, Stop-Orders im Bot 10 (alle {'rejected'}),
  Grund: BTC/EUR: Wert 42.35… unter Mindestwert 45
  Meldungen dazu: []; alle Meldungen: ['trade']; Kennzeichen none
  ```

  Abgelehnter Einstieg (`…::test_rejected_entry_is_not_reported_either`): Order `rejected`, keine Meldung, kein
  Protokolleintrag außer dem Zustandswechsel.
- **Folge.** Position dauerhaft ohne Stop, niemand erfährt es. Verstößt gegen Betriebssicherung 1 und gegen
  Bauplan 7, Robustheit 7 („jede abgelehnte Order wird protokolliert und gemeldet“). Der Fall mit dem Mindestwert
  entsteht, sobald ein Einstieg durch eine Grenze knapp über den Mindestwert verkleinert wird (der Stop liegt
  6 bis 15 % darunter). Er gilt aber für jede Ablehnung eines Stops, auch durch einen Fehler im künftigen Adapter.
- **Vorschlag.** Jede Ablehnung melden (`osm._send`). Abgelehnter Stop: sofort Alarm, keine neuen Einstiege,
  und entweder die Position zum Markt schließen oder Halt. Mindestwert des Stops schon bei der Größe prüfen
  (`size_entry`: Menge × Stop-Kurs ≥ Mindestwert), damit Backtest und Order-Weg gleich bleiben.

### P3-F04 (mittel): Limit-Einstieg in Teilen, Stop wächst nicht mit

- **Was.** `_ensure_stops` setzt einen Stop nur, wenn keiner aktiv ist (`engine.py:428-429`). Wächst die Position
  durch eine weitere Teilausführung, bleibt der Stop bei der alten Menge.
- **Nachstellung** (`test_a_orderweg.py::test_stop_does_not_grow_when_a_limit_entry_fills_in_two_parts`):
  `Position: 0.469043150 | Stop an der Boerse: [(0.23452157, 90.13500)]`, Abgleich ohne Abweichung.
- **Folge.** Die halbe Position ist ohne Stop. Braucht Limit-Orders mit Teilausführung: die Paper-Börse füllt
  immer ganz, die echte Börse nicht. Bauplan J sieht Swing mit Limit-Orders vor.
- **Vorschlag.** In `_ensure_stops` Menge und Kurs des aktiven Stops mit der Position vergleichen; bei Abweichung
  Stop ersetzen. Test mit `partial_next`.

### P3-F05 (mittel): Liegengebliebener Einstieg geht Tage später raus

- **Was.** Eine genehmigte Einstiegs-Order im Zustand `created` hat kein Verfallsdatum. Scheitert das Senden
  („nicht erreichbar“, Anfragesperre: `osm.py:294-296`) oder steht ein Kennzeichen, wartet sie und wird später
  gesendet, ohne neue Prüfung durch Portfolio und Risk Manager. Pause durch den Abgleich, durch die Fehlerbremse
  und die Glattstellung stornieren wartende Einstiege nicht (nur `KillSwitch.pause` tut das,
  `killswitch.py:62-75`).
- **Nachstellung** (`test_a_orderweg.py`, drei Tests):

  ```
  Einstieg entschieden bei 100, ausgefuehrt 5 Tage spaeter zu 116.09 (+16.1%); Entscheidungen des Portfolio Managers: 1
  Pause durch Abgleich: vor der Freigabe [('entry','created')], danach [('entry','filled'), ('stop','acknowledged')];
     Kauf 4 Tage nach dem geplanten Zeitpunkt zu 112.09 statt ~100
  Glattstellung /stop: dasselbe
  ```

- **Folge.** Ein Einstieg auf alten Daten, genau das, was die Klarstellung vom 10.12.2026 ausschließt. Nach
  `/stop` und `trady resume` kauft der Bot ohne neues Signal. Risiko und Positionswert wachsen mit dem Kurs
  (Stop = Einstand × (1 − Abstand)). Im Paper-Betrieb nur erreichbar, wenn das Kennzeichen innerhalb desselben
  Durchlaufs gesetzt wird (Fehlerbremse, Verkauf über Bestand); gegen eine echte Börse bei jedem Ausfall.
- **Vorschlag.** Einstiegs-Orders in `created` verfallen, wenn sie nicht zur Eröffnung der Folgekerze gesendet
  sind (Grenze wie `max_data_age_candles`), mit Eintrag in `portfolio_decisions`. Jedes Setzen eines Kennzeichens
  storniert wartende Einstiege.

### P3-F06 (mittel): Stop löst zwischen Entscheidung und Senden aus

- **Was.** An einer echten Börse kann der Stop in den Sekunden zwischen Kerzenschluss (Ausstieg entschieden)
  und Senden auslösen. Dann ist die Position weg, die Verkaufsorder aber noch da. `_sell_covered` hält sie
  zurück, setzt Pause und meldet einen Programmfehler (`osm.py:253-280`). Die Order bleibt für immer `created`.
- **Nachstellung** (`test_a_orderweg.py::test_stop_filled_between_exit_decision_and_send_…`):

  ```
  Orders: [('entry','filled'), ('stop','filled'), ('exit','created')] | Kennzeichen: pause | Positionen: 0
  Meldung: Verkauf … nicht gesendet: offene Verkaeufe 0 plus 0.4690… uebersteigen den Bestand
  wartende Market-Order fuer immer: True
  ```

- **Folge.** Handel für alle Strategien pausiert, bis ein Mensch freigibt, obwohl nichts falsch lief. Die tote
  Order bleibt liegen: der Runner ruft deshalb in jedem Durchlauf `on_open` (`runner.py:230-234`), und beim
  nächsten Trade derselben Strategie im selben Markt wird die alte Order vor der neuen gesendet.
- **Vorschlag.** Vor dem Senden eines Verkaufs den Stop stornieren und dessen Endzustand lesen; ist er ausgeführt,
  die Verkaufsorder mit Grund stornieren statt zu pausieren. Pause nur bei echter Überdeckung.

### P3-F07 (mittel): Fehlerbremse zählt Versuche, die nie ankamen

- **Was.** `_sent_last_minute` zählt Ereignisse `sent` (`osm.py:235-238`). Ein Versuch, der nicht ankommt,
  schreibt `sent` und danach `created` (`osm.py:283`, `:294-296`). Bei wartenden Orders ruft der Runner in jedem
  Durchlauf `on_open` (`runner.py:230-234`), `on_open` ruft `process` zweimal (`engine.py:455`, `:458`).
- **Nachstellung** (`test_a_orderweg.py::test_outage_with_two_waiting_orders_trips_the_order_brake`):
  `Pause nach 3 Durchlaeufen (45 s); Ausfuehrungen: 0; Orders: [('entry','created'), ('entry','created')]`,
  Meldung „Fehlerbremse: 10 Orders in 60 Sekunden erreicht. Vermutlich ein Programmfehler“.
- **Folge.** Jeder Börsenausfall ab 45 Sekunden mit zwei wartenden Orders endet in einer Pause, die ein Mensch
  aufheben muss. Danach greift P3-F05.
- **Vorschlag.** Nur Orders zählen, die die Börse erreicht haben (Übergang nach `acknowledged`, `filled`,
  `rejected`, `unknown`), oder je Order einmal. Wiederholungen nach „nicht erreichbar“ mit wachsendem Abstand.

### P3-F08 (mittel): Abgleich stuft eine laufende Glattstellung auf Pause herab

- **Was.** `osm.reconcile` und `engine.reconcile` setzen bei Abweichung `pause`, ohne das geltende Kennzeichen
  zu lesen (`osm.py:420-423`, `engine.py:751`). Die Fehlerbremse und `_sell_covered` prüfen das (`osm.py:248`,
  `:274`), und die Änderung vom 10.12.2026 verlangt: „eine laufende Glattstellung wird nicht auf Pause
  herabgestuft“.
- **Nachstellung** (`test_a_orderweg2.py::test_reconcile_downgrades_an_incomplete_flatten_to_pause`):
  `Glattstellung incomplete; Abgleich: ['XRP: Bot 0, Boerse 1']; Kennzeichen danach: pause; Runner versucht
  weiter glattzustellen: False; Positionen: 1`.
- **Folge.** Nach einer unvollständigen Glattstellung genügt eine Abweichung im Abgleich (alle 60 Sekunden), und
  der Runner stellt nicht weiter glatt (`runner.py:185`). Bauplan H verlangt „weitere Versuche, Alarm bis zur
  Bestätigung durch den Nutzer“. Abweichung und Notabschaltung treten typischerweise zusammen auf.
- **Vorschlag.** Ein Kennzeichen nur anheben, nie senken (`StopFlags.set` lehnt `pause` ab, solange `flatten`
  gilt; senken nur durch `resume` eines Menschen).

### P3-F09 (mittel): Glattstellung hängt endlos in Schritt 3

- **Was.** `_cancel_until_quiet` (`killswitch.py:173-197`) wiederholt ohne Obergrenze und ohne Meldung, solange
  eine offene Order (außer Stops) an der Börse liegt. Lehnt die Börse die Stornierung ab oder läuft sie in eine
  Zeitüberschreitung, bleibt die Order offen (`osm.py:365-376`).
- **Nachstellung** (`test_a_orderweg2.py::test_flatten_never_reaches_the_sale_…`): Position BTC, offene
  Limit-Order ETH, Börse lehnt jede Stornierung ab.
  `nach 600 Runden (10 Minuten): Verkaufsorders der Glattstellung 0, BTC an der Boerse 0.46904315, Meldungen [],
  Schritte (Schritt, ok, Anzahl) [(1,True,1), (2,True,1), (3,True,600)]`.
- **Folge.** Der Verkauf beginnt nie, kein Alarm, `trady kill flatten` kehrt nicht zurück; im Bot blockiert
  derselbe Aufruf die ganze Schleife samt Lebenszeichen (gelesen: `runner.py:160-179`). Die Stops bleiben an der Börse. Das Protokoll
  nennt jede Runde „storniert“ mit `ok = true`, obwohl nichts storniert wurde. Stufe mittel, weil es eine Börse
  braucht, die Stornierungen dauerhaft nicht ausführt; als „Notabschaltung blockierbar“ ließe es sich auch hoch
  einstufen.
- **Vorschlag.** Nach einer festen Zahl Runden: Alarm mit Markt und Order, dann trotzdem weiter zu Schritt 4
  bis 6 (Verkauf der Bestände) und Ergebnis „unvollständig“. Schritt nur dann `ok`, wenn die Order wirklich
  storniert ist.

### P3-F10 (mittel): Nicht abgerechnete Ausführung wird nie nachgeholt

- **Was.** `_apply` überspringt Ausführungen ohne Gebühr („erst abgerechnete zählen“, `osm.py:306-308`), setzt
  die Order aber nach dem Status der Börse auf `filled` (`osm.py:320-321`). `refresh` fragt nur offene Orders
  (`osm.py:332`), `resolve_unknown` nur `unknown` und `sent`.
- **Nachstellung** (`test_a_orderweg2.py::test_unsettled_fill_of_a_finished_order_is_never_booked`):
  `Order ('filled', 0); Position laut Bot 0, Boerse 1; Abgleich: ['BTC: Bot 0, Boerse 1']; Kennzeichen pause`.
- **Folge.** Die Ausführung fehlt für immer im Buch: keine Position, kein Stop, Abgleich weicht dauerhaft ab,
  auch nach Neustart. Lösen lässt es sich nur in der Datenbank. Die simulierte Börse liefert nie eine
  Ausführung ohne Gebühr, darum deckt kein Test den Zweig. Ob Bitvavo Market-Orders so meldet, gehört in den
  Lese-Test (nicht belegt).
- **Vorschlag.** Eine Order erst `filled` nennen, wenn die Summe der gebuchten Ausführungen die ausgeführte
  Menge der Börse erreicht; bis dahin weiter nachfragen. Test mit einer Ausführung ohne Gebühr.

---

## Teil B: DECISIONS.md 236 gegen „N6“

**Ergebnis: teilweise.**

1. **Die Nummer ist falsch.** In `REVIEW-NACHPRUEFUNG.md` ist N6 „Börsenfehler bei der Limit-Prüfung: falsche
   Meldung, Order läuft nie ab“ (Zeile 79). Der Fund, um den es geht, ist **N7** „Zieländerung während der
   Notabschaltung: Verhalten hängt vom Neustart ab“ (Zeile 85). Dessen Korrektur steht in DECISIONS 174
   („Während der Notabschaltung merkt sich der Bot kein neues Ziel“) und im früheren Test
   `test_target_changed_during_kill_switch_is_applied_after_release_without_restart` (Stand `397ff8f`). Falsch
   benannt sind `docs/BAUPLAN-AENDERUNGEN.md:25`, `DECISIONS.md:512`, `tests/test_review_phase0.py:695` und
   `:715`, `docs/PRUEFUNG-NACH-PHASE3.md:39`.
2. **Inhalt von Eintrag und Klarstellung:** stimmen überein (Einstieg nicht nachholen, Ausstieg nachholen, auch
   über einen Neustart).
3. **Code für abgelehnte Einstiege:** stimmt. Das Signal wird auch im Halt gespeichert (`engine.py:545-547`), das
   Ziel nach dem Neustart daraus wiederhergestellt (`engine.py:128-135`), der Einstieg mit Grund abgelehnt
   (`engine.py:527-535`). Belegt durch `test_refused_entry_is_not_caught_up_after_release` (Repository) und meine
   Gegenprobe mit Neustart vor der Freigabe (`test_a_orderweg2.py::test_b_…`: 0 Positionen, 0 Orders). N7 selbst
   ist damit behoben: mit und ohne Neustart dasselbe Verhalten.
4. **Code für Ausstiege:** stimmt (`test_exit_is_caught_up_after_release_even_across_a_restart`).
5. **Lücke:** Ein Einstieg, der vor dem Halt genehmigt, aber nicht gesendet wurde, wird nach der Freigabe
   nachgeholt (P3-F05). Die Begründung der Klarstellung („so veraltet wie ein Einstieg auf alten Daten“) trifft
   ihn genauso; die Liste der Halte dort nennt „gestörte Börse“ ausdrücklich.

---

## Teil C: Vergleichstest Paper gegen Backtest

**Ergebnis: Der Vergleich ist exakt (Decimal, keine Toleranz), die Zeittoleranz gibt es nur im Test zur
verspäteten Kerze. Der Test kann aber grün sein, obwohl Paper und Backtest abweichen: P3-F12.**

Geprüft: `tests/test_trading.py:120-134` (`assert_same_trades`) und alle Aufrufer
(`test_trading.py:155`, `:175`, `test_runner.py:128`, `:259`, `test_no_trade.py:161`,
`test_review_phase0.py:110`), `research/compare.py`.

- **Exakt:** Markt, Menge, Einstands- und Ausstiegspreis, Ergebnis und Ergebnis in Prozent werden als Decimal
  mit `==` verglichen. Zeiten ebenfalls; `late_ms` ist nur in `test_no_trade.py:160-161` gesetzt (Wartefrist
  plus eine Sekunde), dort muss der Fall mindestens einmal vorkommen. Die Zahl der Trades muss gleich sein.
- **Kontrolle per Mutation** (nur in der Kopie, `c_mutationen.sh`, Ausgabe `c_mutationen_ausgabe.txt`):
  siehe Tabelle unten.

### P3-F12 (mittel): blinde Stellen des Vergleichs

1. **Die Zeitgleichheit ist ein Artefakt der Testuhr.** `replay` stellt die Uhr genau auf Kerzenbeginn und
   Kerzenschluss (`trading/replay.py:39-43`); die Runner-Tests ticken genau zur vollen Stunde
   (`tests/test_runner.py:114-116`). Im Betrieb läuft der Durchlauf Sekunden danach. Nachstellung
   (`test_c_uhr.py`, derselbe Aufbau wie `test_paper_trades_match_the_backtest_exactly`, Breakout):

   ```
   Abstand 0 s:  Trades 28/28; Menge, Preis, Ergebnis gleich: 28; Zeiten gleich: 28
   Abstand 30 s: Trades 28/28; Menge, Preis, Ergebnis gleich: 28; Zeiten gleich: 0   -> assert_same_trades schlägt fehl
   ```

   Die Aussage „Zeit exakt“ in `docs/BAUPLAN-AENDERUNGEN.md` (10.12.2026) gilt also nur für einen Durchlauf genau
   zum Kerzenschluss. Mit derselben Uhr bleibt P3-F01 unsichtbar: kein Test läuft mit Abstand.
2. **Fälle, die in den Vergleichsdaten nicht vorkommen** (`test_c_coverage_of_compare.py`):

   ```
   SmaTrend 10/30, 1d: Trades 23, Stops 3, Stop in der Einstiegskerze 0, Stop mit Kursluecke 0, Limit 0, Ablehnungen 3
   Breakout 15/7, 1d:  Trades 28, Stops 5, … 0, 0, 0, Ablehnungen 4
   Breakout, Seed 5:   Trades 28, Stops 9, … 0, 0, 0, Ablehnungen 0
   SmaTrend 5/20, 1h:  Trades 19, Stops 0, … 0, 0, 0, Ablehnungen 0
   ```

   Kein einziger Stop mit Kurslücke und keine Limit-Order in allen Vergleichen; ein Stop in der Einstiegskerze nur
   im Einzeltest `test_review_phase0.py:99` (ein Trade, Uhr auf Kerzenbeginn). Alle Ablehnungen haben denselben
   Grund (offenes Gesamtrisiko); gebundenes Kapital, Höchstanteile und Mindestwert greifen im Vergleich nie.
3. **Strategien.** Verglichen werden nur `sma_trend` und `breakout`. `rsi_reversion`, die dritte Strategie des
   Paper-Betriebs (233 von 245 Paper-Trades in Lauf C der Generalprobe), steht in keinem Vergleichstest. Der
   Neustart-Test (`test_runner.py:223`) nutzt `SmaTrend`, dessen Zustand nach 20 Kerzen vollständig neu ist;
   darum sieht er P3-F11 nicht.
4. **Eine Strategie je Lauf.** Das Zusammenspiel mehrerer Strategien (geteiltes Kapital, Rangfolge,
   Gegensignale) wird nicht exakt verglichen. Die Generalprobe tut es, lässt aber die Menge frei.
5. **Gleiche Fehlerquelle** ist für die Größe gewollt (`core/sizing.py`) und trifft auch die Ausführungsregeln für
   Stop und Limit (`core/costs.py:76-90`, von Backtest und Paper-Börse benutzt). Ein Fehler dort bleibt im
   Vergleich unsichtbar; ob andere Tests ihn finden, zeigt die Tabelle.
6. **Zeittoleranz.** In `test_no_trade.py:161` gilt `late_ms` für jeden Trade des Tests, nicht nur für die nach der
   verspäteten Kerze. `docs/BAUPLAN-AENDERUNGEN.md:28` nennt dafür den falschen Test
   (`test_catch_up_after_downtime_does_not_buy_on_stale_data` steht in `tests/test_runner.py:136` und vergleicht
   keine Trades).
7. **Betrieb.** Der tägliche Abgleich (`research/compare.py`) ist nicht exakt: Mittel des Ergebnisses je Trade,
   Gleitkomma, Toleranz 2 Prozentpunkte (`:56`, `:90-95`), die Zahl der Trades wird nicht verglichen, das Kapital
   des Backtests ist der Anteil der Strategie (`:84`), der Order-Weg rechnet mit dem Gesamtkapital. Der fehlende
   Trade aus P3-F11 (+2,16 % von 29) fiele dort nicht auf.

**Mutationen** (V = die fünf Vergleichstests, R = übrige Tests zu Order-Weg, Paper-Börse, Größe, Backtest):

| Nr. | Mutation | Seite | Vergleichstests (V) | Übrige Tests (R) |
|---|---|---|---|---|
| K1 | Stop ohne Kaufgebühr im Einstand (`engine._book`) | nur Paper | **rot** (4 Tests) | rot |
| K2 | Market-Preis ohne Slippage (`research/engine.py`) | nur Backtest | **rot** (6 Tests) | rot |
| B1 | Stop bei Kurslücke zum Stop-Kurs statt zur schlechteren Eröffnung (`paper_venue.apply_bar`) | nur Paper | **grün** | rot: 1 Test (`test_paper_venue.py::test_stop_fills_like_the_backtest_including_gap`) |
| B2 | Limit gilt schon bei Berührung als gefüllt (`paper_venue.apply_bar`) | nur Paper | **grün** | rot: 1 Test (`test_paper_venue.py::test_limit_needs_to_trade_through`) |
| G1 | Größe ohne Kosten im Risiko je Stück (`core/sizing.py`) | gemeinsam | grün (so gebaut) | rot: 8 Tests |
| G2 | Stop füllt nie zur schlechteren Eröffnung (`core/costs.py`) | gemeinsam | grün (so gebaut) | rot: 2 Tests |
| G3 | Offenes Gesamtrisiko nicht mehr begrenzt (`core/sizing.py`) | gemeinsam | rot (2 Tests, weil der Test Eingriffe der Grenzen verlangt) | rot: 5 weitere |

Lesart: Die Kontrollen K1 und K2 zeigen, dass der Vergleich empfindlich ist. B1 und B2 zeigen den Fund: Die
Paper-Börse weicht nur auf ihrer Seite vom Backtest ab (Stop bei Kurslücke, Limit), und alle Vergleichstests
bleiben grün. Bemerkt wird es jeweils von genau einem Einzeltest der Paper-Börse. Keine der sieben Mutationen
blieb in der ganzen Auswahl unbemerkt.

**Vorschlag.** Vergleichstests zusätzlich mit Abstand zum Kerzenschluss (z. B. 30 s; Zeit dann „in derselben
Kerze“); Daten mit Kurslücke unter den Stop, Stop in der Einstiegskerze und Limit-Orders; `rsi_reversion` in den
Vergleich und in den Neustart-Test; im täglichen Abgleich Zahl und Zeitpunkt der Trades vergleichen.

---

## Teil D: Entfallene Grenzen

Alter Code: `trading/risk/manager.py` (wird vom Handelsprozess nicht mehr benutzt). Bauplan B (V1.1 final):
„Ersetzen alle bisherigen Werte.“ Bauplan 7 gilt weiter, wo V1.1 final nicht widerspricht.

| Alte Grenze | Alt (Ort) | Ersatz im neuen Weg | Lücke? |
|---|---|---|---|
| Kurssprung-Schutz: Kerzenrendite über 15 % → kein Kauf in dem Markt | `manager.py:220`, `[risk] max_price_jump` | **nichts.** `last_return` wird noch gerechnet (`engine.py:245`), geht aber nur an die Agenten (`:618`) | **ja: P3-F13** |
| Volatilitätsziel: Obergrenze der Position sinkt bei hoher ATR | `manager.py:227-231` | Größe = Risiko ÷ Abstand zum Stop (B, `core/sizing.py:119-124`), offenes Risiko 1,5 %, gebundenes Kapital, Höchstanteile | nein, mit Hinweis (Liste, L6) |
| Orders je Minute (alt): Notabschaltung ab 10 Orders | `manager.py:185-191` | Fehlerbremse im OSM, 10 gesendete Orders in 60 s → Pause und Meldung (`osm.py:223-251`), Tests in `tests/test_osm.py:338-380` | nein; Schwäche P3-F07 |
| Gesamtverlust 30 % auf das Startkapital → alles stoppen | `manager.py:194-197` | Drawdown 15 % vom Höchststand → glattstellen, Stopp, Neustart nur durch den Nutzer (`rules.py:157`, `:268-273`). Der Höchststand ist nie kleiner als der erste Kontostand, 15 % vom Höchststand greifen also immer vor 30 % vom Start | nein, mit Hinweis (Liste, L7) |

### P3-F13 (mittel): Kurssprung-Schutz ersatzlos entfallen

- **Was.** Bauplan 7 verlangt „Technische Sicherungen: keine Trades bei veralteten Daten, Verbindungsfehlern
  oder ungewöhnlich großen Kurssprüngen“. V1.1 final B ersetzt die Werte der Risikogrenzen, nicht diese
  Sicherung, und nennt keinen Ersatz. Veraltete Daten und Verbindungsfehler sind im neuen Weg umgesetzt
  (`engine.py:518`, `:529-535`), der Kurssprung nicht. DECISIONS 236 nennt ihn „durch die Regeln von B ersetzt“;
  in `docs/BAUPLAN-AENDERUNGEN.md` steht dazu nichts.
- **Nachstellung** (`test_d_kurssprung.py`): Signalkerze schließt 50 % tiefer (Ausreißer oder Absturz), nächste
  Eröffnung wieder beim alten Kurs.

  ```
  Kerzenrendite der Signalkerze -50 %; Entscheidung: freigegeben (Risiko 5.00 EUR (0.50% von 1000.00))
  gekauft 0.93808630 zu 100.08; Verlust bis zum Stop 9.41 EUR = 0.94% des Kapitals (Grenze je Trade 0,50 %)
  ```

- **Folge.** Nach einer fehlerhaften oder extremen Kerze kauft der Bot. Die Größe wird zum Schlusskurs der
  Signalkerze gerechnet und zur nächsten Eröffnung ohne neue Prüfung gekauft; springt der Kurs zurück, sind
  Risiko je Trade, offenes Risiko und Höchstanteile um den Sprung überschritten (hier das 1,9-Fache). In der
  Generalprobe (Kurssturz −30 %) kaufte `rsi_reversion` direkt danach; der alte Schutz hätte das abgelehnt.
- **Vorschlag.** Entscheidung des Nutzers, mit Eintrag in `docs/BAUPLAN-AENDERUNGEN.md`: entweder den Schutz als
  technische Sicherung wieder einsetzen (im Backtest gleich, damit der Vergleich hält) oder ausdrücklich streichen.

---

## Teil E: P2-N10

**Ergebnis: an der Ursache behoben und mit Test abgedeckt.**

- **Korrektur.** `research/critic.py:166-191`: `verdict` sucht offene Einwände des Sprachmodells über den
  Prüfungsschlüssel (`strategy_versions.exam_key`), nicht mehr über die Versionsnummer. Beide Aufrufer übergeben
  die Version (`research/gates.py:417`, `:681`). Das ist der Vorschlag aus `REVIEW-PHASE2-NACHPRUEFUNG.md`.
- **Test im Repository.** `tests/test_review_phase2_nach.py::test_p2_n10_…` ist grün (Teil der Suite).
- **Mutation** (Kopie): Abfrage zurück auf `v.id = ?` → derselbe Test schlägt fehl („Regelmaessigkeit der Daten“
  fehlt in Punkt 10 der Zwillings-Version). Der Test prüft also die Korrektur.
- **Eigene Gegenproben** (`test_e_p2_n10.py`, beide grün):
  - umgekehrte Reihenfolge: Einwand an der jüngeren Version, geprüft wird die ältere → Punkt 10 nennt ihn;
  - der Nutzer schließt den Einwand mit Grund → er verschwindet auch für die Zwillings-Version, vorher nicht.
- Rest ohne Fund: Eine Version mit anderem Prüfungsschlüssel (andere Parameter, andere `revision`) erbt den
  Einwand nicht. Das ist eine andere Strategie und zählt im Versuchszähler.

---

## Teil F: Generalprobe, Befund 1 und 2

### Befund 1 = P3-F01 (hoch): bestätigt

- **Ursache am Code.** `PaperVenue.apply_bar` stellt die Uhr für Stop- und Limit-Ausführungen auf den
  Kerzenbeginn (`exchange/paper_venue.py:170`). Der Kauf zur Eröffnung trägt die Zeit des Durchlaufs (Kerzenbeginn
  plus einige Sekunden). Löst der Stop in derselben Kerze aus, liegt seine Ausführung vor dem Kauf.
  `ledger._match` schreibt den Posten mit `disposed_ts < acquired_ts` (`ledger.py:93-97`), die Datenbank lehnt ab
  (`migrations/versions/0002…:64`). `_sync` rollt zurück und wirft (`engine.py:301-306`); `on_close` fängt nur
  `ExecutionError` (`engine.py:505`). Die Kerze gilt als nicht verarbeitet (`engine.py:543` wird nicht erreicht).
- **Nachstellung 1** (`test_f1_stop_same_candle.py`): Kauf zur Eröffnung, Tief unter dem Stop.

  ```
  OFFSET 0:    journal [(…800000, …800000, 'Stop-Loss an der Boerse')]            -> läuft
  OFFSET 30 s: Abbruch in on_close: new row for relation "transaction_lots" violates check constraint
  Ausfuehrungen (Zweck, ms nach T0): [('entry', 3630000, …), ('stop', 3600000, …)]
  Boerse: {'EUR': 995.15…}   Buch: Positionen [('scripted','BTC/EUR', 0.46904315, 90.29…)]   offene Orders: []
  ```

  Danach brechen jeder weitere Durchlauf, `engine.reconcile()` und der Start-Abgleich nach einem Neustart mit
  demselben Fehler ab.
- **Nachstellung 2** (`test_f1_run_forever.py`, echter `LiveRunner.run_forever`, 30 s nach Kerzenschluss):

  ```
  10 Minuten im Fehlerzustand: 40 Meldungen 'Fehler im Durchlauf' (eine je Durchlauf)
  Meldungen nach /stop: 20 x '[stopp] Glattstellung bestaetigt.'
  Kennzeichen: flatten | Boerse BTC: 0 | Position im Buch: [('BTC/EUR','0.46904315')] | letzte verarbeitete Kerze: 52
  Neustart: runner.start() bricht ab (CheckViolation)
  ```

- **Abweichung vom Bericht der Generalprobe.** Der laufende Prozess gerät nicht in eine Neustart-Schleife,
  sondern in eine Fehlerschleife: `run_forever` fängt die Ausnahme und läuft weiter (`runner.py:325-334`), mit
  einer Meldung alle 15 Sekunden. `/stop` kommt in diesem Zustand an und stellt die übrigen Positionen glatt,
  die Rückmeldung „Notabschaltung ausgeführt“ bleibt aus, dafür kommt bei jedem Durchlauf „Glattstellung
  bestätigt“. Die Neustart-Schleife entsteht erst nach dem ersten Neustart (`runner.py:147-148`); dann kommt
  `/stop` nicht mehr an. `trady kill` (eigenes Programm) geht weiter.
- **Reichweite.** Nicht nur `rsi_reversion`: jeder Stop in der Einstiegskerze, auch bei Tageskerzen. In meinen
  synthetischen Vergleichsdaten kommt der Fall nicht vor (P3-F12), darum ist die Suite grün.
- **Stufe hoch:** Der Bot handelt nicht mehr, die Paper-Börse hat verkauft, das Buch führt die Position ohne Stop
  weiter, Abhilfe nur durch Eingriff in die Datenbank.
- **Zum Vorschlag** („Füllung trägt die spätere von Kerzenbeginn und Zeitpunkt der Order“): **richtig an der
  Ursache.** Ein Stop kann nicht ausgeführt sein, bevor es ihn gab. Nebenwirkungen:
  - Vergleich mit dem Backtest: Preis, Menge und Ergebnis ändern sich nicht. Bei einem Durchlauf genau zum
    Kerzenschluss bleibt auch die Zeit gleich (alle heutigen Tests). Mit Abstand liegt die Zeit in derselben Kerze,
    wie beim Kauf schon heute; exakte Zeitgleichheit gibt es dann ohnehin nicht (P3-F12, Punkt 1).
  - Die Paper-Börse kennt den Zeitpunkt einer Order bisher nicht (`VenueOrder` hat kein Zeitfeld). Er muss in
    den gespeicherten Zustand (`sim_venue_state`); ein Zustand ohne das Feld braucht einen festen Umgang (z. B.
    Kerzenbeginn), kein stiller Standardwert an anderer Stelle.
  - Limit-Ausführungen bekommen dieselbe Regel; das ist folgerichtig.
- **Zusätzlich nötig (andere Ursache dahinter).** Eine einzige nicht buchbare Ausführung legt den Bot ohne
  Kennzeichen lahm. Das trifft jede Ausnahme in `_book`, die kein `ExecutionError` ist, auch `LedgerError`
  (`ledger.py:58-59`: Gebühr nicht in der Quote-Währung; `:39-42`: kein USDC-Kurs), also auch die echte Börse.
  Vorschlag: scheitert die Buchung, Pause setzen, einmal melden, die übrigen Ausführungen weiter buchen; Start
  und Notabschaltung dürfen daran nicht scheitern. Dazu ein Test mit Abstand zum Kerzenschluss (nicht nur der
  vorgeschlagene Einzelfall).

### Befund 2 = P3-F11 (mittel): bestätigt

- **Ursache am Code.** Beim Start wärmt der Runner je Zeitrahmen mit `max(Vorlauf) + 50` Kerzen auf
  (`runner.py:116`, `warmup_extra = 50` in `:83`); für `rsi_reversion` sind das 65 Stunden. Der RSI nach Wilder
  hat ein unbegrenztes Gedächtnis (`core/strategies/indicators.py:102-107`), und die Strategie führt einen
  eigenen Zustand „in Position seit n Kerzen“ (`core/strategies/mean_reversion.py:49-56`), der vom Startpunkt
  abhängt. Nach dem Neustart gilt das zuletzt gespeicherte Ziel (`engine.py:128-135`); weicht das neu gerechnete
  ab, entsteht ein „neues“ Signal und damit ein Trade (`engine.py:522`).
- **Nachstellung 1** (`f2_restart_warmup.py`, nur Strategie, synthetische Kerzen):

  ```
  rsi_reversion 1h: Vorlauf 65 Kerzen, 146 Neustart-Zeitpunkte, davon 14 mit anderem Ziel in den 48 Kerzen danach
     Neustart bei Kerze 611: erste Abweichung 0 Kerzen spaeter, (durchgehend, nach Neustart) = {'BTC/EUR': (0.0, 0.33)}
     Neustart bei Kerze 1314: erste Abweichung 7 Kerzen spaeter = {'XRP/EUR': (0.33, 0.0)}
  sma_trend 1d: 158 Neustart-Zeitpunkte, davon 0      breakout 1d: 158, davon 0
  ```

- **Nachstellung 2** (`test_f2_restart_runner.py`, echter Runner, 1500 Stunden):

  ```
  ohne Neustart: Trades 29 | Backtest 29 | gleich: True
  mit Neustart in Stunde 87: Trades 28
     nur ohne Neustart (= Backtest): [('ETH/EUR', 89, 98, 2.16)]      nur mit Neustart: []
  ```

- **Stufe mittel:** Jeder Neustart kann bei `rsi_reversion` einen Trade auslassen, vorziehen oder neu auslösen
  (auch einen Kauf, den es ohne Neustart nicht gäbe). Die Größe bleibt in den Risikogrenzen. Der Vergleich mit dem
  Backtest verliert an diesen Stellen seine Aussage. `sma_trend` und `breakout` sind nicht betroffen (endliches
  Fenster), darum sieht der Neustart-Test des Repositorys nichts.
- **Zu den Vorschlägen.**
  - „Ab demselben Startpunkt aufwärmen wie beim ersten Start“: **richtig an der Ursache**, der Neustart rechnet
    dann dieselbe Folge wie der durchgehende Lauf und wie `compare.py` (`:74`, gleicher Vorlauf). Bedingungen: der
    Startpunkt muss je Strategie gespeichert sein (heute nur `orderpath_v11_start` für alle); die Kerzen müssen aus
    dem eigenen Speicher kommen, mit denselben flach aufgefüllten Pausen; übernommene Parameter aus dem
    Lernkreislauf (`setup.py:30-36`) setzen einen neuen Startpunkt.
  - „Fester, langer Vorlauf“: **nicht an der Ursache.** Der RSI nähert sich an, der Zähler der Haltedauer hängt
    aber weiter vom Startpunkt ab; die Abweichung wird seltener, nicht null.
  - Alternative: den Zustand der Strategie nach jeder Kerze speichern und beim Neustart laden. Genauer, aber ein
    größerer Eingriff; nur nötig, wenn das Nachrechnen ab Startpunkt zu langsam wird (ein Jahr Stundenkerzen sind
    8760 Kerzen je Markt).
  - In jedem Fall: Neustart-Test mit `rsi_reversion`, und eine Regel für neue Strategien (Zustand entweder
    endlich oder aus dem Startpunkt reproduzierbar).

---

## Liste „niedrig“

| Nr. | Ort | Punkt |
|---|---|---|
| L1 | `docs/BAUPLAN-AENDERUNGEN.md:25`, `DECISIONS.md:512`, `tests/test_review_phase0.py:695`, `:715`, `docs/PRUEFUNG-NACH-PHASE3.md:39` | Gemeint ist N7 der Nachprüfung Phase 0, nicht N6 (Teil B) |
| L2 | `docs/BAUPLAN-AENDERUNGEN.md:28` | Test zur verspäteten Kerze falsch benannt: richtig ist `test_paper_on_a_thin_market_matches_the_backtest_on_filled_candles` in `tests/test_no_trade.py:119` |
| L3 | `tests/test_no_trade.py:161` | Zeittoleranz gilt für alle Trades des Tests, nicht nur nach der verspäteten Kerze |
| L4 | `research/compare.py:56`, `:84`, `:90-95` | Täglicher Abgleich: Mittelwert mit 2 Punkten Toleranz, Zahl der Trades nicht verglichen, anderes Kapital als der Order-Weg |
| L5 | `trading/setup.py:81`, `exchange/base.py:29-35` | Paper-Börse ohne Mindestmenge und Mindestwert (Standard 0): sie nimmt Orders an, die Bitvavo ablehnen würde; P3-F03 bleibt so im Paper-Betrieb unsichtbar |
| L6 | `core/sizing.py:119-124`, Stops der Strategien 6/10/15 % fest | Betriebssicherung 5 („bei hoher Volatilität kleinere Positionen“, Pflicht vor echtem Geld): Risiko ÷ Stop-Abstand passt die Größe nur an, wenn der Stop von der Schwankung abhängt. Vor Phase 5 klären |
| L7 | `risk/rules.py:277-287` | Nach dem Stopp bei 15 % beginnt der Höchststand neu. Nach mehreren Freigaben gibt es keine feste Untergrenze mehr (0,85³ ≈ 61 % des Starts). Jede Freigabe braucht einen Menschen mit Grund |
| L8 | `killswitch.py:196` | Schritt 3 protokolliert „storniert“ mit `ok = true`, auch wenn die Börse die Stornierung abgelehnt hat (Ausgabe zu P3-F09) |
| L9 | `runner.py:182-188`, `:325-334`, `core/notify.py:59-72` | Im Zustand von P3-F01: „Fehler im Durchlauf“ und „Glattstellung bestätigt“ bei jedem Durchlauf, ohne Begrenzung |
| L10 | `osm.py:420-423` | Solange eine Abweichung besteht, setzt jeder Abgleich ein neues Kennzeichen und meldet erneut (gelesen; in der Ausgabe zu P3-F02 bleibt das Kennzeichen `pause`) |
| L11 | `engine.py:655`, `risk/rules.py:179-181` | Die Meldung des Wächters `exchange_limit` enthält den Kontostand und steht in `notifications` (Generalprobe Befund 4; gelesen) |
| L12 | `risk/rules.py:163-164`, `engine.py:637-656` | Drawdown-Pause bei 10 % meldet sich nicht (gemeldet werden nur die Wächter) und `resume` hebt sie nicht auf (Generalprobe Befund 3; am Code gelesen, nicht nachgestellt, Entscheidung des Nutzers) |

## Nicht belegt (Vermutungen, nicht nachgestellt)

- **Tages- und Wochenbeginn beim Nachholen.** Der Runner verarbeitet die Zeitrahmen nacheinander
  (`runner.py:167-168`). Holt er über Mitternacht nach, kommt erst die Tageskerze (Schluss 00:00 des neuen
  Tages), dann Stundenkerzen des alten Tages. `RiskState.update` (`rules.py:258-266`) würde den Tagesbeginn dann
  zweimal neu setzen und einen laufenden Tagesstopp aufheben.
- **Kerze doppelt nach Absturz.** Stürzt der Prozess in `on_close` nach `_ensure_stops` ab, läuft `apply_bar`
  beim nächsten Mal noch einmal über dieselbe Kerze; ein eben neu gesetzter Stop könnte rückwirkend auslösen.
- **Bitvavo.** Ob der Mindestwert für Stop-Orders gilt (P3-F03), ob Ausführungen zuerst ohne Gebühr kommen
  (P3-F10) und in welcher Währung Gebühren anfallen (`ledger.py:58-59`): gehört in den Lese-Test, bevor der
  Adapter entsteht.
- **Fremde Order in der Glattstellung.** `killswitch.py:195` storniert unbekannte Orders direkt; eine Ablehnung
  (`VenueRejected`) wird dort nicht gefangen und bräche die Glattstellung mit einer Ausnahme ab.
- **Ausführungs-IDs der Paper-Börse.** Sie zählen im gespeicherten Zustand (`paper_venue.py:70-71`). Nach einer
  Wiederherstellung auf einen älteren Zustand könnten IDs doppelt vergeben werden; `osm_fills` verwirft
  doppelte IDs still (`osm.py:309-312`).
- **Stop in `created` während der Glattstellung.** Er würde vor der Verkaufsorder gesendet und bände die Coins;
  der erste Versuch endete dann „unvollständig“.

## Nicht geprüft

- Teil 2 (Dashboard, Sicherung, Agenten, Generalprobe-Werkzeug). Das Werkzeug `apps/rehearsal.py` habe ich nicht
  ausgeführt; die Befunde 1 und 2 sind unabhängig davon nachgestellt.
- Echte Börse, echte Kerzen, der unberührte Datensatz, Docker.
- Wettläufe mit zwei echten Prozessen (Bot und `trady kill` gleichzeitig).
