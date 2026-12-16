# Nachprüfung Teil 2 (zweite und letzte Runde)

Stand 16.12.2026. Geprüfter Commit: `7166013` (frischer Checkout, Stand der ersten Runde: `e4bb46d`, Bericht
`REVIEW-TEIL2.md` in `df61215`). Geprüft sind nur die Korrekturen zu T2-F01 (`7995020`), T2-F02 (`67d0a75`),
T2-F03 (`e093272`), die drei Tests aus `6331793` und der nachgeführte Bericht `docs/GENERALPROBE.md` (`7166013`).
Keine neue Vollprüfung. Am Repository `/home/user/trady` wurde nichts geändert, kein Commit, kein Push.

**Umgebung.** Klon nach `…/scratchpad/review2-r2/co`, `git checkout 7166013`, eigenes venv mit
`uv sync --all-extras --frozen`; `import trady` lädt aus `…/review2-r2/co/src/trady/__init__.py`. Mutationen und
Belegtests liefen nur in zwei weiteren Klonen daneben (`review2-r2/mut`, `review2-r2/bel`, mit
`PYTHONPATH=<Kopie>/src`). Alles auf synthetischen Kerzen; der unberührte Datensatz wurde nicht gelesen, keine
Börsen-, Modell- oder Telegram-Aufrufe. Der Container wurde während der Prüfung einmal neu gestartet; die zwei
davon abgebrochenen Läufe (Beleg C, Mutationen R1 bis R9) habe ich vollständig wiederholt.

**Suite.** `timeout 2700 .venv/bin/python -X faulthandler -m pytest -p no:cacheprovider -q -o faulthandler_timeout=600`:
**rc=0, 801 von 801 Tests bestanden, kein Fehlschlag** (801 Punkte in der Ausgabe, `--collect-only` nennt
801 Tests; Runde 1: 788). Laufzeit rund 10 Minuten. Ausgabe: `belege/suite.txt`.

**Belege.** `docs/belege-teil2/runde2/` (Skripte und Ausgaben, unten je Punkt genannt).

## Urteil

**Bestanden: T2-F01, T2-F02 und T2-F03 sind an der Ursache behoben; kein neuer Fund der Stufe hoch oder mittel.**
Es bleiben sechs Notizen der Stufe niedrig (T2-N01 bis T2-N06). Die wichtigste: Die neuen Tests zu T2-F03 prüfen
nur einen Teil der neuen Regel, und der Test zu M9 trifft die mutierte Stelle nicht.

## Kurzfassung

| Fund | Urteil | Test prüft die Korrektur | Nebenwirkungen |
|---|---|---|---|
| T2-F01 mittel | **behoben** | ja (9 von 11 Rücknahmen rot, eine hängt, eine grün) | keine blockierende; drei Randfälle niedrig (T2-N03) |
| T2-F02 mittel | **behoben** (ein Restfall niedrig: T2-N01) | ja für den Kern (4 von 6 Rücknahmen rot) | keine; Adresse des Servers kann im Text stehen (T2-N04) |
| T2-F03 mittel | **behoben** | **teilweise** (4 von 9 Rücknahmen rot; T2-N05) | keine; ein Einstieg im Ausfall bleibt ganz ungeprüft (T2-N06) |
| Tests `6331793` | M4 rot, M8 rot, **M9 weiter grün** (T2-N02) | | keine |

## Je Fund: was ich versucht habe

### T2-F01 (mittel): behoben

- Ursache getroffen: `Watchdog` hält die Meldung offen, bis `notify` nicht `False` liefert und nicht wirft
  (`core/heartbeat.py:117-130`), wiederholt mit Abstand `retry_every` (300 s) und merkt sich getrennt, ob der
  Nutzer den Ausfall erfahren hat (`told_down`, `heartbeat.py:132-156`). `cmd_watchdog` startet ohne Telegram
  nicht (`apps/cli.py:763-767`, Rückgabe 2), meldet ohne Datenbank direkt (`cli.py:769-779`) und verbindet neu
  (`cli.py:804-810`).
- Fall aus Runde 1 nachgestellt (`test_r2_a.py::test_w1`): Telegram stellt dreimal nicht zu, 50 Prüfungen im
  Minutentakt: `W1 Versuche: 4 zu [0, 300, 600, 900] | told_down: True`.
- Trommelfeuer (`test_w2`): Telegram 24 Stunden weg, Prüfung jede Minute: 288 Versuche, also einer je 5 Minuten
  und Dienst. Jeder Versuch schreibt eine Zeile in `notifications`. Kein Dauerfeuer.
- Datenbank echt weg (`test_w7`: Server beendet die Verbindung mit `pg_terminate_backend`, danach drei Runden
  nicht erreichbar, Telegram stellt zugleich zweimal nicht zu): Der Wächter läuft weiter, versucht den Alarm in
  Runde 1, 2, 3 (dritter kommt an), verbindet neu (2 Verbindungen), danach genau eine Entwarnung. Kein Absturz.
- Rückgabe `None` gilt als zugestellt (`test_w5`). Das brauchen die anderen Aufrufer: `apps/rehearsal.py:351`
  (Lambda mit `list.append`) und `tests/test_ops.py:80,96`. Der Test der Generalprobe verlangt weiter Alarm und
  Entwarnung des Wächters und besteht.
- Mutationen (`r2_mutationen_f01_f02_ausgabe.txt`): Ergebnis des Versands ignoriert (A1), kein Abstand (A2),
  nie wiederholt (A3), Entwarnung ohne Alarm (A4), Ausnahme nicht gefangen (A5), `told_down` nach später
  Zustellung (A6), kein direkter Alarm ohne Datenbank (A8), kein Wiederverbinden (A9), neue Verbindung nicht am
  Notifier (A11): alle rot. A7 (Start ohne Telegram erlaubt): Der Test hängt in der Endlosschleife des Wächters,
  statt fehlzuschlagen; ich habe ihn von Hand beendet. A10 (`cli.py:788-792`, Liste der Dienste ohne
  Datenbank): grün, in `dev` liest diese Stelle die Datenbank gar nicht.

### T2-F02 (mittel): behoben, ein Restfall niedrig

- Ursache getroffen: `cmd_backup` fängt jede Ausnahme (`cli.py:971`), schreibt `backup_failed`, meldet, gibt 1
  zurück; der Text ist die erste Zeile, durch `_scrub`, höchstens 500 Zeichen (`cli.py:974-986`).
- Ursprünglicher Fall echt nachgestellt (`test_r2_a.py::test_b3`, Rolle `NOCREATEDB` mit Passwort):
  ```
  B3 rc: 1 | backup_failed: ['{"error": "InsufficientPrivilege: permission denied to create database"}'] | Meldungen: ['Sicherung fehlgeschlagen: InsufficientPrivilege: permission denied to create database'] | Lebenszeichen backup: 0
  ```
  Weder Passwort noch Sicherungsschlüssel in Protokoll, Meldung, stdout oder stderr (im Test geprüft).
- Verbindung stirbt während der Sicherung (`test_b6`): Rückgabe 1, ein Alarm direkt an Telegram.
- Datenbank schon beim Start weg: siehe T2-N01.
- Mutationen: nur drei Fehlerarten (B1), ohne `_scrub` (B2), ganzer Text statt erster Zeile (B3), Rückgabe 0
  (B5): rot. Ohne `rollback` vor dem Protokoll (B4) und ohne direkten Alarm bei verlorener Verbindung (B6): grün,
  beides hat keinen Test.

### T2-F03 (mittel): behoben, Tests nur teilweise

- Ursache getroffen: Erklärt wird nur noch über Zeitpunkte von Ausführungen (`rehearsal.py:718-722`), nicht über
  die Laufzeit. Die verspätete Kerze hat kein Fenster mehr (`rehearsal.py:355-356`). Anderer Einstiegspreis nur,
  wenn der Einstieg des Backtests genau im Ausfall lag (`rehearsal.py:679-681`, ohne Zusatzkerze). Ablehnung nur
  zu genau dieser Kerze (`rehearsal.py:724-734`). Offene Positionen werden verglichen (`rehearsal.py:693-710`),
  mit einer Strategie allein auch die Menge (`rehearsal.py:666-671`, `698`).
- Rechnung aus Runde 1 mit der neuen Regel (`b_erklaerung_r2.py`, Standardplan, 85 gestörte Stunden = 1,0 %):
  ```
  1h, Haltedauer  0.5 Tage: anderer Einstiegspreis 1.0% | anderer Ausstieg 1.1% | fehlt oder nur Paper (ohne Ablehnung) 1.1%
  1d, Haltedauer   10 Tage: anderer Einstiegspreis 2.0% | anderer Ausstieg 3.1% | fehlt oder nur Paper (ohne Ablehnung) 3.1%
  1d, Haltedauer   30 Tage: anderer Einstiegspreis 2.1% | anderer Ausstieg 3.3% | fehlt oder nur Paper (ohne Ablehnung) 3.3%
  1d, Haltedauer   60 Tage: anderer Einstiegspreis 2.3% | anderer Ausstieg 3.0% | fehlt oder nur Paper (ohne Ablehnung) 3.7%
  Beispiel Runde 1: ETH/EUR 1d, Einstieg Tag 40, Ausstieg Tag 75, Preis weicht ab -> None / Ausstieg: None
  ```
  Runde 1: 18 %, 48 %, 62 % bei 1d. Der Anteil hängt nicht mehr an der Haltedauer.
- Mutation aus Runde 1 wiederholt (Kaufpreis nur auf der Paper-Seite mit doppelter Slippage,
  `test_r2_b_mutation_kaufpreis.txt`): 12 Befunde statt 11. Der Trade, der in Runde 1 „erklärt“ blieb, ist jetzt
  ein Befund:
  ```
  BEFUND: rsi_reversion: abweichend: ETH/EUR Einstieg 2024-08-01 15:00 zu 1302.852854091200 (Backtest 2024-08-01 15:00 zu 1301.812236795600), Ausstieg 2024-08-02 08:00 … (unerklaert)
  ```
  `tests/test_rehearsal.py` schlägt mit dieser Mutation in zwei Tests fehl. Ein falscher Preis bleibt noch bei
  genau einem von 14 Trades erklärt (breakout, Einstieg im Ausfall fällig): T2-N06.
- Unverändert (`test_r2_b_unveraendert.txt`): alle Strategien 0 Befunde, 3 erklärte Fälle mit Grund (zweimal
  Ausfall der Börse, einmal Ablehnung „offenes Gesamtrisiko“); rsi_reversion allein 13 von 13 Trades, davon 12
  exakt mit gleicher Menge, einer mit Ausstieg im Ausfall.
- Zu streng? In zwei Läufen mit einer Strategie allein und dem Ausfall genau auf einem fälligen Einstieg
  (`test_r2_c_ausgabe.txt`) fehlt der Trade im Paper mit Grund „abgelehnt: Daten veraltet: kein Einstieg“; die
  12 späteren Trades bleiben exakt, auch in der Menge. Keine Folge eines Störfalls wurde als Befund gemeldet.
- `docs/GENERALPROBE.md` gegen den Code: Regel, Fenster, Lauf-Tabelle und der Aufruf `--strategy` stimmen. Die
  Zahlen von Lauf D sind in sich stimmig (Ablehnungen 31 + 63 + 1 = 95 = 2 + 5 + 88; die 88 bei rsi_reversion
  sind 86 fehlende Trades plus die 2 am Ende nur im Backtest offenen Positionen). Zwei Ungenauigkeiten: T2-N05.
  **Nicht nachprüfbar:** Lauf D selbst (echte Kerzen, 360 Tage, 30 s). Ich habe weder die Zahlen noch „kein
  Trade musste über eine Ausfallzeit erklärt werden“ nachvollziehen können, nur dass der Code solche Zahlen so
  ausgibt.
- Mutationen (`r2_mutationen_f03_ausgabe.txt`): siehe T2-N05.

### Tests aus `6331793` (M4, M8, M9)

`c_mutationen_r2_ausgabe.txt`, dieselben zehn Mutationen wie in Runde 1: M1 bis M8 und M10 rot. **M4 jetzt rot**
(`test_p3_f01_nothing_is_booked_ahead_of_an_unbookable_fill_of_the_same_position`), **M8 jetzt rot**
(`test_p3_f11_a_restart_does_not_fetch_old_candles_again`), **M9 weiter grün**: T2-N02.

## Neue Funde

Keiner der Stufe hoch oder mittel.

## Niedrig (blockiert nicht)

- **T2-N01 Sicherung, Datenbank beim Start nicht erreichbar.** `conn = _conn(args, cfg)` steht vor dem `try`
  (`cli.py:961`), `main` fängt psycopg-Fehler nicht (`cli.py:1279-1287`). Beleg `test_b5`:
  `B5 Ausnahme bis nach oben: OperationalError connection failed: connection to server at "127.0.0.1", port 1 failed: Connection refused | Telegram: []`.
  Kein Alarm aus der Sicherung, entgegen `docs/DEPLOY.md:98` („Jeder Fehler: Alarm per Telegram …“); ein Eintrag
  `backup_failed` ist ohne Datenbank ohnehin nicht möglich. Niedrig, weil der Wächter denselben Ausfall binnen
  einer Minute meldet (`test_w7`) und das Passwort nicht im Fehlertext steht. Vorschlag: Verbindungsaufbau in das
  `try`, Meldung mit `send_direct`.
- **T2-N02 Test zu M9 trifft die Stelle nicht.** `test_p3_f11_each_strategy_warms_up_from_its_own_anchor` ruft
  `engine.warm_up(…, {"a": …, "b": …})` direkt auf. Die Mutation nimmt dem Runner die Übergabe
  (`trading/runner.py:153`, `since` weggelassen): `tests/test_review_phase3.py` und `tests/test_runner.py`
  bleiben grün. Kein Test fährt zwei Strategien desselben Zeitrahmens mit verschiedenen Startpunkten durch den
  Runner.
- **T2-N03 Wächter, Randfälle.**
  - Tot (zugestellt), lebt (Entwarnung scheitert), tot (Alarm scheitert), lebt: danach ist nichts mehr offen, und
    der Nutzer hat zuletzt „meldet sich nicht“ gelesen, obwohl der Dienst lebt (`test_w3`). Fehlalarm, kein
    stiller Ausfall.
  - Eine später zugestellte Meldung trägt den alten Text: nach 10 weiteren Minuten noch „letztes Lebenszeichen
    vor 7 Minuten“ (`test_w4`).
  - `--no-telegram`: `send` liefert immer `False`, die Meldung gilt nie als zugestellt. Zwei Stunden Ausfall
    ergeben 24 gleiche Zeilen in `notifications`, und nach der Rückkehr gibt es keine Entwarnung
    (`test_w6`: `[('Der Bot meldet sich nicht (kein Lebenszeichen). Bitte pruefen.', 24)]`).
  - Fällt die Datenbank aus, meldet jeder überwachte Dienst einzeln „kein Lebenszeichen“ (bis zu fünf Meldungen,
    später fünf Entwarnungen); gelesen, `cli.py:793-803`.
- **T2-N04 Sicherung, Text der Meldung.** Der Kommentar `cli.py:973` sagt „nie mit Passwort oder Adresse“.
  `_scrub` entfernt nur das Passwort (`core/backup.py:179-181`); Rechner und Port stehen in Telegram und stderr
  (`test_b6`: `… connection to server at "10.1.2.3", port 5432 failed …`). Dazu kennt `_scrub` nur das entschlüsselte
  Passwort: Steht es in der Adresse kodiert (`hunter%402hunter`), bleibt ein Text, der die Adresse wörtlich
  trägt, unbereinigt (`test_b7`, künstlicher Fehlertext; einen echten Fehler, der die Adresse wörtlich trägt,
  kenne ich nicht).
- **T2-N05 Tests und Bericht zu T2-F03.** Rot nur: Spanne statt Zeitpunkte (R1), Fenster für die verspätete
  Kerze (R2), falsches Kapital im Einzellauf (R7), Ausfallzeit um 30 Kerzen verlängert (R9). **Grün**, also ohne
  Test:
  - R3: anderer Einstiegspreis durch jede Ausführung in einer Ausfallzeit erklärt (`rehearsal.py:680`). Das ist
    genau der Fall aus Runde 1.
  - R4: Menge im Einzellauf nicht verglichen (`rehearsal.py:669`). Der Test prüft nur, dass sie gleich ist.
  - R5: offene Positionen nicht verglichen (`rehearsal.py:696`).
  - R6: Ablehnung wieder ±1 Kerze (`rehearsal.py:728-730`).
  - R8: „nur Paper“ auch durch den Ausstieg in einer Ausfallzeit erklärt (`rehearsal.py:654`).
  Der Code tut heute das Richtige (Mutation des Kaufpreises oben, R7 rot); eine spätere Lockerung bliebe aber
  unbemerkt. `docs/GENERALPROBE.md`: Die Regel „Trade nur im Paper: Einstieg in einer Ausfallzeit“ steht im Code
  (`rehearsal.py:605`, `654`), nicht im Bericht. „Mit dem zugeteilten Kapital“ gilt im Einzellauf nicht
  (`rehearsal.py:627`: ganzes Kapital).
- **T2-N06 Generalprobe, was weiter ungeprüft bleibt.**
  - War der Einstieg im Ausfall fällig und wurde in derselben Kerze nachgeholt, ist der ganze Trade erklärt,
    auch Ausstiegspreis und Ergebnis. Mit dem verfälschten Kaufpreis: breakout BTC/EUR Einstieg zu 16636,47 statt
    16623,18, weiter „erklärt“ (`test_r2_b_mutation_kaufpreis.txt`). Betrifft rund 1 bis 2 % der möglichen
    Einstiege (Rechnung oben). Der nachgeholte Preis wird nicht gegen den Kurs zum Zeitpunkt des Nachholens
    geprüft.
  - Ist eine Position am Ende auf beiden Seiten offen, werden Einstiegszeit und Einstiegspreis nicht verglichen,
    die Menge nur im Einzellauf (`rehearsal.py:697-701`; der Backtest liefert dort nur die Menge).
  - Eine Ablehnung erklärt den fehlenden Trade bei jedem Grund; der Grund wird gezählt und steht im Bericht.

## Nicht belegt (Vermutungen)

- Außerhalb von `dev` liest `watched_services` die Freigabe aus der Datenbank; der Zweig „ohne Datenbank gilt die
  zuletzt gelesene Liste“ (`cli.py:788-792`) ist nur gelesen, nicht nachgestellt (Tests laufen in `dev`).
- Wirft das Speichern der Meldung, während die Verbindung noch steht, ist die Telegram-Nachricht schon gesendet;
  der Wächter wertet das als nicht zugestellt und sendet alle 5 Minuten erneut (`notify.py:59-72`,
  `cli.py:773-779`). Folgt aus dem Code, nicht nachgestellt.
- Im Einzellauf könnte ein erklärter Trade mit anderem Ergebnis das Kapital und damit spätere Mengen verschieben;
  dann wären Folgen eines Störfalls Befunde. In zwei Läufen nicht aufgetreten.
- Lauf D (echte Kerzen) ist nicht nachgeprüft, siehe oben.
