# Nachprüfung Phase 3, Teil 1 (Order-Weg): zweite und letzte Runde

Stand 17.12.2026. Geprüfter Commit: `0fbea96` (frischer Checkout). Stand der ersten Runde: `3519dc4`, Bericht
`REVIEW-PHASE3.md`. Geprüft sind die Korrekturen `ec4c456` bis `041b678` (je Fund ein Commit), die Entscheidungen
zu Befund 3 (`3d1f12c`) und Befund 4 (`2fd62a7`), der Schutztest und der offene Punkt „Limit-Ausstieg“.
Keine neue Vollprüfung. Am Repository `/home/user/trady` wurde nichts geändert, kein Commit, kein Push.

**Umgebung.** Klon nach `…/scratchpad/review1-r2/co`, `git checkout 0fbea96`, eigenes venv mit
`uv sync --all-extras --frozen`, Python 3.13.18, PostgreSQL 16.15 (Wegwerf-Cluster aus `tests/pg.py`).
`import trady` lädt aus `…/review1-r2/co/src/trady/__init__.py`. Mutationen liefen nur im Klon `review1-r2/mut`,
der Vergleich mit dem Stand vor den Korrekturen im Klon `review1-r2/base` (`38539c8`), beide mit
`PYTHONPATH=<Klon>/src`. Alles auf synthetischen oder von Hand gebauten Kerzen. Der unberührte Datensatz wurde
nicht gelesen, keine Börsen-, Modell- oder Telegram-Aufrufe.

**Suite.** `timeout 2700 .venv/bin/python -X faulthandler -m pytest -p no:cacheprovider -q -o faulthandler_timeout=600`:
**rc=0, 842 von 842 Tests bestanden, kein Fehlschlag, nichts übersprungen** (842 Punkte in der Ausgabe;
`--collect-only` nennt in diesem Projekt nur Zahlen je Datei). Runde 1: 778. Laufzeit rund 25 Minuten.
Ausgabe: `belege/suite.txt`.

**Belege.** `docs/belege-phase3/runde2/` (Skripte und Ausgaben, unten je Punkt
genannt). Aufruf der Belegtests im Checkout:
`.venv/bin/python -m pytest -p tests.conftest -p no:cacheprovider -s -q <Datei> --rootdir=$PWD`.

## Urteil

**Nicht bestanden. Alle 13 Funde der ersten Runde sind an der Ursache behoben, aber zwei neue Funde sind offen:
P3-N02 (hoch) und P3-N01 (mittel). Dazu kommt der vom Entwickler selbst gemeldete Limit-Ausstieg (mittel, ruhend).**

- **P3-N02 (hoch)** bestand schon vor den Korrekturen (auf `38539c8` gleich nachgestellt). Ich habe ihn in Runde 1
  übersehen. Gefunden bei der Frage „Verhalten während Glattstellung“ zu P3-F02.
- **P3-N01 (mittel)** ist durch das Zusammenspiel der Korrekturen P3-F02 und P3-F03 neu entstanden.
- Beide brauchen eine Börse mit Zeitüberschreitungen. Die Paper-Börse löst sie nicht aus (wie P3-F02 bis F10 in
  Runde 1).

Nach der Regel entscheidet jetzt der Nutzer.

## Kurzfassung

| Fund | Urteil | Test prüft die Korrektur | Nebenwirkungen |
|---|---|---|---|
| P3-F01 hoch | **behoben** (unverändert seit Teil 2) | ja (Tests grün, Beleg aus Runde 1 schlägt fehl) | keine |
| P3-F02 hoch | **behoben** | ja für den Abgleich (3 von 5 Rücknahmen rot); die Aufrufe im Durchlauf und zum Kerzenschluss prüft kein Test (L1) | **P3-N01**; keine Dauerabfragen |
| P3-F03 hoch | **behoben** | ja (5 von 5 Rücknahmen rot) | **P3-N01**; bei dauerhaft abgelehntem Verkauf eine Meldung je Kerze (L3) |
| P3-F04 mittel | **behoben** | ja | keine: nie zwei Stops, keine Schleife |
| P3-F05 mittel | **behoben** | ja (4 von 4 Rücknahmen rot) | keine; Frist zwei Kerzenlängen wie bei veralteten Daten |
| P3-F06 mittel | **behoben** | ja (3 von 3 Rücknahmen rot) | keine belegte |
| P3-F07 mittel | **behoben** | ja | keine |
| P3-F08 mittel | **behoben** | ja | keine |
| P3-F09 mittel | **behoben** | ja | keine; hängende Order wird später sauber aufgefangen |
| P3-F10 mittel | **behoben** | ja | keine belegte |
| P3-F11 mittel | **behoben** (unverändert seit Teil 2) | ja (Beleg aus Runde 1 schlägt fehl) | keine |
| P3-F12 mittel | **behoben** für Market-Strategien | ja: B1 und B2 jetzt rot in einem Vergleichstest | Rest: Limit-Ausstieg (eigener Abschnitt) |
| P3-F13 mittel | **behoben** | ja (6 von 6 Rücknahmen rot) | keine: beide Seiten gleich, auch nach Neustart |

| Weiteres | Urteil |
|---|---|
| Befund 3 (Pausen) | stimmt mit der Vorgabe überein; Auslegung des Entwicklers ist richtig; eine falsche Meldung (L5) |
| Befund 4 (Börsenlimit) | stimmt mit der Vorgabe überein; ein Hinweis für den Live-Betrieb (L6) |
| Schutztest | passt genau auf den Stand; geschützte Dateien nur für die genannten Punkte geändert |
| Limit-Ausstieg | bestätigt, Stufe mittel, ruhend (keine der drei Paper-Strategien betroffen) |

## Neue Funde

### P3-N02 (hoch): Glattstellung bei blockiertem Markt lässt Verkaufsorders liegen, die nach der Freigabe die nächste Position verkaufen

- **Was.** Jeder Durchlauf der Glattstellung legt je Markt und Strategie eine neue Verkaufsorder an
  (`killswitch.py:248-249`, Kennung `run{run_id}-…`). Kann sie nicht gesendet werden, weil der Markt durch eine
  Order mit unbekanntem Ergebnis blockiert ist (`osm.py:237`), bleibt sie im Zustand `created`. Der Runner
  wiederholt die Glattstellung in jedem Durchlauf (`runner.py:189-194`), `trady kill` ebenso
  (`killswitch.py:276`). So entstehen mehrere wartende Verkaufsorders über die volle Menge. Ist der Markt wieder
  frei, verkauft die erste. Die übrigen storniert niemand, auch `resume` nicht (`engine.py:970-976`).
  Eine Order der Glattstellung prüft ihre Deckung am Bestand der Börse, nicht an der Position der Strategie
  (`osm.py:279-281`). Sobald wieder genug Coins frei auf dem Konto liegen, geht sie raus.
- **Nachstellung** (`test_r2_flatten_dead_orders.py::test_flatten_while_the_market_is_blocked_…`, Ausgabe
  `test_r2_flatten_dead_orders_ausgabe_co.txt`): Verkauf läuft in eine Zeitüberschreitung, danach `/stop`.
  Durchlauf alle 15 s, Abgleich alle 60 s.

  ```
  Glattstellungen: incomplete, incomplete, incomplete, incomplete, incomplete, confirmed
  Orders danach:   … (4,'flatten','filled'), (5,'flatten','created'), (6,…'created'), (7,…'created'), (8,…'created'), (10,…'created')
  Boerse BTC: 0 | Positionen: 0                      -> „Glattstellung bestaetigt“, der Nutzer gibt frei
  neuer Einstieg:  buy 0.520998 BTC zu 90.07
  sofort danach:   sell 0.469043 BTC zu 89.93 - Notabschaltung        (Order 5 aus der alten Glattstellung)
  Meldung:         Verkauf … nicht gesendet: offene Verkaeufe 0 plus 0.52099772 uebersteigen den Bestand 0.05195457. Handel pausiert.
  Position im Buch 0.05195457 BTC | Stops an der Boerse: 0 | Kennzeichen: pause | noch 4 wartende Verkaufsorders
  ```

  Auf `38539c8` (vor den Korrekturen) dasselbe Ergebnis (`…_ausgabe_base.txt`).
- **Folge.** Nach einer Notabschaltung und der Freigabe durch den Nutzer wird der nächste Kauf in diesem Markt
  sofort wieder verkauft, ohne Signal und ohne Stop-Auslösung. Der Rest der Position liegt ohne Stop an der
  Börse, weil der neue Stop größer ist als der Bestand. Weitere alte Verkaufsorders warten. Das ist eine falsche
  Order mit Geldverlust (Kosten des Hin und Her, hier 0,31 EUR auf 47 EUR, dazu Kursrisiko des Rests).
  Auslöser ist eine Zeitüberschreitung kurz vor oder während der Notabschaltung, also genau die Lage, in der man
  `/stop` drückt. Ist die neue Menge kleiner als die alte, wird nicht verkauft, aber pausiert und gemeldet.
- **Herkunft.** Nicht durch die Korrekturen entstanden und in Runde 1 nicht gefunden. P3-F06 hat denselben
  Fehlertyp (tote Order in `created`) nur für Ausstiege behoben.
- **Verwandter Fall, heute ohne Schaden** (`…::test_flatten_with_one_failed_send_…`): Nimmt die Börse den Verkauf
  der Glattstellung einmal nicht an, bleibt eine tote Stop-Order liegen. Seit P3-F04 wird sie beim nächsten
  Einstieg ersetzt. Vor den Korrekturen lag danach ein Stop mit alter Menge und altem Kurs an der Börse
  (0,469 BTC bei 90,30 für eine Position von 0,494 BTC, Stop-Kurs 85,78). Es bleibt eine falsche Meldung
  „Glattstellung unvollständig: Rest 0.469“, obwohl alles verkauft ist (L4).
- **Vorschlag.** Je Markt und Strategie höchstens eine wartende Verkaufsorder der Glattstellung: vor dem Anlegen
  ältere Orders der Glattstellung in `created` stornieren. Am Ende jedes Laufs und bei `resume` alle Orders in
  `created` mit Zweck `flatten` und alle Stops ohne Position verwerfen, mit Protokoll. Test mit
  `timeout_lost` vor `/stop`, Freigabe und neuem Einstieg.

### P3-N01 (mittel): Zeitüberschreitung beim Setzen des Stops verkauft die Position und pausiert den Handel

- **Was.** Kommt die Stop-Order nicht an (Zeitüberschreitung), heißt sie `unknown`. Seit P3-F02 fragt der Bot im
  Betrieb nach und nennt sie nach 60 s `rejected` mit dem Vermerk „nie angekommen“ (`osm.py:392-394`). Seit
  P3-F03 behandelt `_ensure_stops` jeden Stop im Zustand `rejected` wie eine Ablehnung durch die Börse
  (`engine.py:503-505`: „kein neuer Versuch: die Boerse nimmt diesen Stop nicht an“). Das stimmt hier nicht:
  die Börse hat den Stop nie gesehen.
- **Nachstellung** (`test_r2_probes.py::test_n01_stop_placement_times_out_once`, Ausgabe
  `test_r2_probes_ausgabe.txt`): Kauf ausgeführt, das Setzen des Stops läuft einmal in eine Zeitüberschreitung.

  ```
  nach dem Kauf: ('entry','filled'), ('stop','unknown') | Stops an der Boerse: 0
  +1 min: ('stop','rejected'), ('flatten','created') | Kennzeichen pause
  +2 min: ('flatten','filled') | Positionen 0
  Meldung: Stop fuer scripted BTC/EUR von der Boerse abgelehnt: nie angekommen. Keine Position ohne Stop: sie wird jetzt zum Markt verkauft, neue Einstiege sind pausiert. Freigabe mit trady resume.
  Tagebuch: ('Notabschaltung', -0.3096 EUR)
  ```

- **Folge.** Eine einzige Zeitüberschreitung beim Stop schließt die Position zum Markt, pausiert alle
  Strategien bis zur Freigabe durch den Nutzer und meldet eine Ablehnung, die es nicht gab. Derselbe Weg greift
  nach einem Absturz zwischen Speichern und Senden des Stops (Zustand `sent`). Vor den Korrekturen wurde nach
  dem Neustart ein neuer Stop gesetzt (Ausgabe zu P3-F02 in Runde 1). Die sichere Seite ist gewahrt, darum
  mittel und nicht hoch: kein Zustand ohne Stop bleibt, aber ein gewollter Trade geht verloren und der Bot steht.
- **Vorschlag.** „Nie angekommen“ ist keine Ablehnung: in diesem Fall sofort einen neuen Stop mit neuer Kennung
  setzen. Verkaufen und pausieren nur, wenn die Börse den Stop wirklich abgelehnt hat (`VenueRejected`) oder
  ein zweiter Versuch ebenfalls scheitert. Test mit `timeout_lost` beim Stop.

## Je Fund: was ich versucht habe

Die Belege aus Runde 1 (`docs/belege-phase3/`, dort „grün = Fund besteht“) liefen unverändert gegen den neuen
Stand: alle 14 Tests zu P3-F02 bis F10 und F13 schlagen jetzt fehl, jeweils an der Zusicherung des alten
Verhaltens (Ausgaben `r1_*_neu.txt`). Mutationen: `mutate.py`, Ausgaben `mutationen_ausgabe.txt`,
`mutationen_b1_b2_ausgabe.txt`, `mutationen_g_ausgabe.txt`.

### P3-F01 und P3-F11: nicht wieder kaputt

- P3-F01: `test_f1_stop_same_candle.py` mit 30 s Abstand wirft nicht mehr (`DID NOT RAISE CheckViolation`). Die
  vier Tests `test_p3_f01_*` sind grün.
- P3-F11: `test_f2_restart_runner.py`: mit Neustart dieselben Trades wie ohne (die Zusicherung „weicht ab“
  schlägt fehl). Die Tests `test_p3_f11_*` sind grün.

### P3-F02 (hoch): behoben

- Ursache getroffen: `resolve_unknown` läuft in `_execute` (`engine.py:591`), zum Kerzenschluss (`:640`) und im
  Abgleich (`:943`); der Abgleich setzt danach den Stop (`:946-949`).
- Fall aus Runde 1: Verkauf `unknown` wird nach 60 s geklärt, die Position hat sofort wieder ihren Stop.
- **Dauerabfragen:** keine. Zehn Minuten Börsenausfall mit einem unbekannten Verkauf: 10 Anfragen
  (`get_order`, eine je Abgleich), 10 Meldungen „Abgleich nicht möglich“ wie schon vorher bei jeder offenen
  Order. Der Verkauf bleibt im Ausfall `unknown` und wird nicht voreilig „nie angekommen“
  (`test_f02_calls_to_the_exchange_…`).
- **Order, die die Börse erst nach der Wartezeit kennt** (`test_f02_order_known_…`): Der Bot nennt sie nach 60 s
  „nie angekommen“ und fragt nie wieder nach. Kauf: Coins an der Börse, keine Position, kein Stop, Abgleich
  pausiert und meldet jede Minute. Verkauf: Position im Buch, Börse hat 0; der Schutzverkauf geht nicht raus,
  weil der Bestand fehlt, also kein doppelter Verkauf. Das ist die Regel aus Bauplan H („nach der Wartezeit nie
  angekommen“) und war beim Neustart schon so. Liste niedrig (L2), wichtig für den Bitvavo-Adapter.
- **Während der Glattstellung:** siehe P3-N02.
- Mutationen: alle drei Aufrufe entfernt: rot. Stop nach dem Abgleich entfernt: rot. Nur der Aufruf im Abgleich
  entfernt (G3): rot. Nur der Aufruf in `_execute` (G1) oder nur der zum Kerzenschluss (G2) entfernt: die Tests
  zu Order-Weg, Runner und Order State Manager bleiben grün (L1).

### P3-F03 (hoch): behoben

- Ursache getroffen: `_send` meldet und protokolliert jede Ablehnung (`osm.py:330-337`). Abgelehnter Stop:
  `_stop_rejected` (`engine.py:513-548`) mit Alarm, Pause, Verkauf als `flatten`, je Kerze ein neuer Versuch.
- Fall aus Runde 1 (Mindestwert 45 EUR): ein abgelehnter Stop statt zehn, Meldung, Pause, Position verkauft.
- **Zwei Strategien im selben Markt** (`test_f03_two_strategies_…`): Stop von `a` abgelehnt, Stop von `b`
  angenommen. Verkauft wird genau die Menge von `a` (0,46904315). Position und Stop von `b` bleiben
  (0,88339222), Abgleich ohne Abweichung.
- **Meldungsflut** (`test_f03_messages_…`, Stundenkerzen, 24 h, jeder Verkauf abgelehnt, Abgleich jede Minute):
  1 Stop-Order, 26 Schutzverkäufe (einer je Kerze), Meldungen: 1 × Stop abgelehnt, 1 × „Schutzverkauf
  gescheitert“, 26 × „Börse lehnt Order ab (flatten …)“. Keine Flut je Durchlauf, aber eine Meldung je Kerze (L3).
- **Falsche Menge / `_sell_covered`:** nicht gefunden. Die Menge ist die abgerundete Position; die Deckung prüft
  der Order State Manager am Bestand der Börse einschließlich der Stops anderer Strategien.
- Offengelegt und nicht umgesetzt: Mindestwert schon bei der Größe prüfen (`core/sizing.py` war nicht
  freigegeben). Folge: Ein Einstieg knapp über dem Mindestwert wird gekauft, sofort verkauft, und der Handel
  pausiert. Bei Bitvavo (Mindestwert 5 EUR, Positionen ab rund 45 EUR) praktisch nicht erreichbar. Liste niedrig.
- Mutationen: Meldung entfernt, `_stop_rejected` entfernt, Wiederholung entfernt, Pause entfernt, Schutzverkauf
  zum Kerzenschluss nicht gesendet (G4): alle fünf rot.
- Nebenwirkung: **P3-N01**.

### P3-F04 (mittel): behoben

- Fall aus Runde 1: Stop über die ganze Position.
- Eigener Versuch (`test_f04_stop_replacement_…`): Limit-Einstieg in drei Teilen, krumme Kurse, fünf
  Nachkommastellen, dazwischen Abgleiche. Ergebnis: 3 Teilausführungen, 3 Stop-Orders im Bot (2 storniert,
  1 aktiv), an jedem der 55 Prüfpunkte höchstens ein Stop an der Börse, am Ende Menge und Kurs gleich der Position.
  Keine Schleife. Das Fenster ohne Stop ist ein Durchlauf (stornieren, dann im selben Durchlauf neu senden).
- Mutation „Stop wird nie ersetzt“: rot.
- Nicht belegt: Verhalten bei einem Stop, der an der echten Börse gerade in Teilen ausgeführt wird (die
  simulierte Börse füllt Stops immer ganz).

### P3-F05 (mittel): behoben

- Fälle aus Runde 1: Einstieg verfällt nach dem Ausfall; jedes Stopp-Kennzeichen verwirft wartende Einstiege,
  nach der Freigabe kein Kauf.
- **Zu früh?** (`test_f05_entry_after_a_delay`, Tageskerzen): Einstieg 0,5 h, 30 h und 47 h nach Kerzenschluss
  wird gesendet, 49 h danach verfällt er. Die Frist ist `max_data_age_candles` (2 Kerzenlängen) ab dem
  Kerzenschluss der Entscheidung (`engine.py:559-565`), dieselbe wie für veraltete Daten. Ein Absturz zwischen
  Kerzenschluss und Ausführung mit schnellem Neustart verliert den Einstieg nicht.
- Mutationen: verfällt nie, Kennzeichen verwirft nicht, Frist 0, Verfall ohne Eintrag in `portfolio_decisions`
  (G6): alle vier rot.
- Notiz (L7): Der Verfall steht in `portfolio_decisions`, das Verwerfen durch ein Kennzeichen nur im
  `audit_log` (`osm.py:227-230`).

### P3-F06 (mittel): behoben

- Fall aus Runde 1: Order entfällt, keine Pause, keine tote Order.
- Kann die Ausnahme einen echten Fehlverkauf verdecken? Nein, soweit geprüft: Sie gilt nur, wenn die Position
  laut Ausführungen 0 ist, kein anderer Verkauf offen ist und ein Stop derselben Position nach dem Anlegen des
  Verkaufs ausgeführt wurde (`osm.py:291-294`). Dann gibt es nichts zu verkaufen. Der echte Überverkauf pausiert
  weiter (Test im Repository, Mutation F06b rot).
- Mutationen „Ausnahme entfernt“, „Ausnahme gilt immer“ und „Ausnahme auch ohne ausgeführten Stop“ (G5): alle rot.
- Nicht belegt: Stop nur zum Teil ausgeführt, während der Verkauf wartet (dann weiter Pause).

### P3-F07 bis P3-F10: behoben

- **F07:** gezählt werden Übergänge aus `sent` außer zurück nach `created` (`osm.py:257-259`). 10 Minuten Ausfall
  mit zwei wartenden Orders: keine Bremse. Zehn Orders, die die Börse erreichten: Bremse greift. Mutation rot.
- **F08:** `StopFlags.set` lehnt `pause` ab, solange `flatten` gilt (`osm.py:94-99`). Fall aus Runde 1: Kennzeichen
  bleibt `flatten`. Mutation rot.
- **F09:** nach 20 Runden Alarm, weiter zum Verkauf, Ergebnis „unvollständig“ (`killswitch.py:195-202`). Fall aus
  Runde 1 kehrt zurück, BTC verkauft. Eigener Versuch (`test_f09_stuck_order_fills_…`): Die hängende Kauforder
  wird später ausgeführt, die Position bekommt einen Stop, der nächste Durchlauf der Glattstellung verkauft sie
  („confirmed“). Drei Mutationen rot.
- **F10:** Order bleibt offen, bis jede Ausführung abgerechnet ist (`osm.py:354-358`). Fall aus Runde 1: gebucht,
  sobald die Börse abrechnet. Mutation rot. Nicht belegt: Rechnet die Börse nie ab, bleibt die Order ohne
  Meldung offen.

### P3-F12 (mittel): behoben für Market-Strategien

- Neue Vergleichstests: 30 s Abstand für `sma_trend`, `breakout` und `rsi_reversion`; ein Lauf mit Kurslücke
  unter den Stop, Stop in der Einstiegskerze und Limit-Einstieg. Geld exakt, Zeit höchstens 30 s später.
- **Mutationen B1 und B2 aus Runde 1 wiederholt:** beide jetzt **rot** in
  `test_p3_f12_gap_stop_stop_in_entry_candle_and_limit_orders_match_the_backtest` (Runde 1: alle Vergleichstests
  grün). Die erste Zeile zu B1/B2 in `mutationen_ausgabe.txt` ist ungültig (meine Testauswahl schloss den Test
  aus), gültig ist `mutationen_b1_b2_ausgabe.txt`.
- Täglicher Abgleich vergleicht die Zahl der Trades (`research/compare.py`); Mutation rot. Die Toleranz ist
  weit: erlaubt ist eine Abweichung bis „Ablehnungen + 1“ (L8).
- Offen bleibt der Limit-Ausstieg, siehe eigener Abschnitt.

### P3-F13 (mittel): behoben

- Eine Funktion `core/sizing.py` `price_jump_refusal`, aufgerufen in `trading/engine.py:669` und
  `research/engine.py:418`. Beide rechnen die Bewegung gleich: Schluss der Signalkerze gegen den letzten gesehenen
  Schluss desselben Marktes (`engine.py:270-272`, `research/engine.py:370`).
- Fall aus Runde 1 (−50 %): abgelehnt.
- Eigene Versuche (`test_f13_*` in `test_r2_probes.py`): nach einem Neustart mit Aufwärmen wird der Sprung
  weiter erkannt, derselbe Grund wie im Backtest. Signal in der allerersten Kerze: beide Seiten kaufen (keine
  Kerze davor). Markt fehlt in einer Kerze: beide messen gegen den letzten gesehenen Schluss, beide lehnen ab,
  gleicher Text.
- Der exakte Vergleich bleibt gültig: alle Vergleichstests grün, mit dem Schutz auf beiden Seiten.
- Mutationen: Schutz aus, nur Order-Weg ohne, nur Backtest ohne, nur nach unten, falsche Kerzenbewegung,
  Pflichtwert in `Sizing` durch Standardwert ersetzt (G7): alle sechs rot.
- Die Neurechnung in `docs/PHASE2-ERGEBNISSE.md` habe ich gelesen, nicht nachgerechnet.

## Befund 3 (Pausen, `3d1f12c`)

Vorgabe gegen Code:

| Vorgabe | Code | Ergebnis |
|---|---|---|
| Jede Pause sendet eine Meldung mit Grund und Stand | `engine.py:839-862`, Texte aus `rules.py:242-252` | ja: Drawdown mit Prozent, Höchststand, Stand; Tag und Woche mit Beginn, Stand, Grenze |
| Pause bei 10 % endet nur durch `trady resume` | `rules.py:295-305` (gespeichert), `:319-330` (nur Mensch, mit Grund), `cli.py:676-679`, `engine.py:974-975` | ja: Erholung hebt nicht auf; Telegram kennt nur `/stop` und `/status` |
| Einmal täglich eine Erinnerung | `engine.py:858-862` | ja, je UTC-Tag, bei der ersten verarbeiteten Kerze des Tages |
| Tag und Woche enden automatisch (UTC), mit Meldung | `rules.py:287-292`, `engine.py:853-857` | ja |
| Ausstiege und Stops laufen in jeder Pause weiter | `osm.py:232-236`, `engine.py:575-587` | ja, für Pause des Risk Managers und Kennzeichen `pause` |

- **Umgehen:** nicht gefunden. Die Pause steht in `risk_state` und überlebt Neustarts. Aufheben kann nur ein
  Akteur aus `HUMAN_ACTORS` mit Grund. Einstiege lehnt `mode` ab, solange `paused` gesetzt ist (`rules.py:164`).
- **Stopp bei 15 %:** wird nicht aufgeweicht (`test_b3_release_does_not_move_…`). Hoch 1000, Pause bei 899,
  dann fünf Freigaben bei 899, 880, 870, 860, 851: Einstiege jeweils erlaubt, bei 849 Glattstellen und Stopp.
  Der Höchststand bleibt 1000.
- **Auslegung des Entwicklers** (nach der Freigabe misst die Pause ab dem Stand bei der Freigabe, der Stopp weiter
  ab dem Höchststand): richtig und nötig. Ohne sie wäre die Pause nach der Freigabe sofort wieder aktiv
  (Mutation B3h: rot), und mit einem neuen Höchststand ließe sich der Stopp verschieben (Mutation B3b: rot).
  Nach einer Freigabe folgt als Nächstes der Stopp bei 15 % vom alten Höchststand, nicht eine zweite Pause.
  Das sollte der Nutzer wissen; es steht in DECISIONS 247 und in der Ausgabe von `trady resume`.
- **Eine falsche Meldung (L5):** Folgt auf die Pause der Stopp bei 15 %, sendet der Bot „Drawdown-Pause
  aufgehoben. Einstiege sind wieder erlaubt.“, obwohl gestoppt ist (`rules.py:247`, `engine.py:853-857`;
  `test_b3_message_when_the_15_percent_stop_follows_the_pause`). Der Stopp-Alarm kommt daneben.
- Erinnerung und Meldungen entstehen nur, wenn eine Kerze verarbeitet wird (offengelegt in DECISIONS 247).
- Mutationen B3a bis B3h: alle acht rot.

## Befund 4 (Börsenlimit, `2fd62a7`)

- Vorgabe: „einmal täglich eine Info mit dem Betrag zum Abheben, keine Pause, kein Alarm, das Limit bleibt“.
  Code: `engine.py:811-825`, Kategorie `info`, einmal je UTC-Tag, Betrag = Stand minus Limit. Der Wächter
  `exchange_limit` alarmiert nicht mehr (`engine.py:805`), schreibt aber weiter nach `guard_events`. Kein
  Kennzeichen, Einstiege bleiben erlaubt, `trading_capital_eur` unverändert. **Stimmt überein.**
- Mutationen B4a (weiter Alarm) und B4b (Info je Kerze): rot.
- **Hinweis für den Live-Betrieb (L6):** Der Bot kennt keine Auszahlung. Hebt der Nutzer den gemeldeten Betrag
  ab, weicht der Abgleich ab und pausiert (`test_b4_after_withdrawing_…`: „EUR: Bot 1013.72, Boerse 1000.00“,
  Kennzeichen `pause`). Im Paper-Betrieb ohne Wirkung. Vor Phase 5 braucht es einen Weg, eine Abhebung zu buchen.

## Schutztest (`tests/test_cli.py`, `PROTECTED`)

- Die sechs Prüfsummen stimmen mit dem Stand überein (Test grün; von Hand nachgerechnet).
- `trading/portfolio.py` und `trading/risk/config.py`: seit `38539c8` unverändert.
- `trading/osm.py`: nur P3-F03, F05, F06, F07, F08, F10 und „Ausstiege in der Pause“ (Befund 3).
- `trading/killswitch.py`: nur P3-F09, dazu das Abfangen einer abgelehnten Stornierung fremder Orders in
  derselben Funktion (stand in Runde 1 unter „nicht belegt“).
- `trading/risk/rules.py`: nur Befund 3. `core/sizing.py`: nur P3-F13.
- Notizen (niedrig): Die Beschreibung im Test nennt noch nur „1, 3, a) und b)“. Der letzte Commit `0fbea96`
  („Generalprobe Lauf E“) ändert in `core/sizing.py` das Zahlenformat der Meldung; das steht im Commit-Text, ist
  aber kein eigener Commit zum Fund. Die meisten Korrekturen liegen in `trading/engine.py`, das der Test nicht schützt.

## Limit-Ausstieg (`docs/OFFENE-PUNKTE.md`)

- **Bestätigt** (`test_limit_exit_differs_between_order_path_and_backtest`): Ausstieg mit Limit 106.
  Order-Weg: Verkauf zur nächsten Eröffnung als Market-Order, Ausstieg 101,66, Ergebnis +0,63 EUR. Backtest:
  wartet auf das Limit, Ausstieg 105,84, Ergebnis +2,58 EUR. Ursache: `engine.py:711` (Ausstieg ohne Limit).
- **Stufe mittel, ruhend.** Der Backtest ist für Strategien mit Limit-Orders günstiger als der Order-Weg, und der
  exakte Vergleich gilt für sie nicht. Bauplan J sieht für Swing Limit-Orders vor. Keine der drei
  Paper-Strategien handelt mit Limit-Orders, für sie gibt es keine Abweichung.
- Es gibt keine technische Sperre: Eine Strategie mit `order_type = "limit"` ließe sich heute in den
  Paper-Betrieb nehmen. Kleinster Schritt bis zur Entscheidung: `add_strategy` lehnt Limit-Strategien ab. Damit
  wäre der Punkt für den Paper-Start mit den drei Strategien erledigt.

## Liste „niedrig“

| Nr. | Ort | Punkt |
|---|---|---|
| L1 | `engine.py:591`, `:640` | Die Aufrufe von `resolve_unknown` im Durchlauf und zum Kerzenschluss prüft kein Test: einzeln entfernt bleiben `tests/test_review_phase3.py`, `test_trading.py`, `test_runner.py` und `test_osm.py` grün (G1, G2). Der Aufruf im Abgleich ist geprüft |
| L2 | `osm.py:392-394` | Kennt die Börse eine Order erst nach 60 s, bleibt sie für den Bot „nie angekommen“. Der Abgleich pausiert und meldet jede Minute. Wartezeit beim Bitvavo-Adapter prüfen |
| L3 | `engine.py:546-548`, `osm.py:336` | Lehnt die Börse auch den Schutzverkauf dauerhaft ab, kommt je Kerze eine Meldung (bei Stundenkerzen 24 am Tag). Im Tagebuch heißt der Schutzverkauf „Notabschaltung“ |
| L4 | `killswitch.py:250-266` | Nimmt die Börse den Verkauf der Glattstellung beim ersten Versuch nicht an, meldet der Lauf „unvollständig: Rest …“ und „Verkauf nicht gesendet … Handel pausiert“, obwohl im selben Lauf alles verkauft wurde. Eine tote Stop-Order bleibt bis zum nächsten Einstieg |
| L5 | `rules.py:247`, `engine.py:853-857` | Beim Übergang von der Pause in den Stopp bei 15 % kommt die Meldung „Einstiege sind wieder erlaubt“ |
| L6 | `engine.py:957-965` | Nach einer Abhebung des gemeldeten Überschusses pausiert der Abgleich; eine Auszahlung lässt sich nicht buchen |
| L7 | `osm.py:227-230` | Ein durch ein Kennzeichen verworfener Einstieg steht nur im `audit_log`, nicht in `portfolio_decisions` |
| L8 | `research/compare.py` (`count_off`) | Täglicher Abgleich: Abweichung der Zahl der Trades bis „Ablehnungen + 1“ erlaubt; in einer langen Pause prüft das wenig |
| L9 | `tests/test_cli.py:201-203` | Beschreibung des Schutztests nennt die neuen erlaubten Punkte nicht |
| L10 | `osm.py:416-418` | Findet die Börse eine Order direkt nach dem Stornieren nicht, wirft `cancel` einen `OsmError`, den `_execute` nicht fängt (gesehen in einem eigenen Versuch, bestand schon vorher) |

Die Liste L1 bis L12 aus Runde 1 gilt weiter, soweit nicht durch die Korrekturen erledigt (erledigt: L8, L11, L12).

## Nicht belegt (Vermutungen, nicht nachgestellt)

- Stop wird an der echten Börse in Teilen ausgeführt: `_ensure_stops` würde den Rest stornieren und neu setzen
  (P3-F04), `_sell_covered` würde einen wartenden Ausstieg pausieren (P3-F06).
- Rechnet die Börse eine Ausführung nie ab, bleibt die Order dauerhaft `partially_filled`, ohne Meldung (P3-F10).
- Tages- und Wochenbeginn beim Nachholen über Mitternacht (aus Runde 1): seit Befund 3 kämen dabei zusätzlich
  Meldungen „Tagesverlustgrenze beendet“. Einstiege sind beim Nachholen wegen veralteter Daten ohnehin gesperrt.
- Eine Strategie wird aus der Konfiguration genommen, während ihr Einstieg wartet: `_expire_entries` überspringt
  Orders ohne Strategie (`engine.py:556-558`).

## Nicht geprüft

- Der Beleg `test_f1_run_forever.py` aus Runde 1 (echter `run_forever`) endet nicht mehr von selbst: Sein
  Abbruchkriterium war der Fehlerzustand, und der tritt nicht mehr ein. Nach 20 Minuten an der Zeitgrenze beendet
  (rc=124). P3-F01 ist über `test_f1_stop_same_candle.py` und die Tests im Repository belegt.
- Neurechnung der Swing-Strategien (Zahlen in `docs/PHASE2-ERGEBNISSE.md`), Generalprobe Lauf E.
- Echte Börse, echte Kerzen, der unberührte Datensatz, Docker, zwei echte Prozesse gleichzeitig.
- Teil 2 (Dashboard, Sicherung, Agenten).
