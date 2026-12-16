# Unabhängige Prüfung nach Phase 3, Teil 2 (alles seit 8ccb307), Runde 1

Stand 16.12.2026. Geprüfter Commit: `e4bb46d` (frischer Checkout, nichts am Repository geändert, kein Commit).
Umfang: `git log --oneline 8ccb307..e4bb46d` (26 Commits): Phase-4-Teile ohne Order-Weg (A), Generalprobe-Werkzeug (B),
die zwei Korrekturen nach Teil 1 (C), geschützte Module und Commit-Liste (D). Teil 1 (Order-Weg, REVIEW-PHASE3.md)
wurde nicht wiederholt. Grundlage: `docs/BAUPLAN.md` („V1.1 final“), `DECISIONS.md` ab 240, `docs/DEPLOY.md`,
`docs/PRUEFUNG-NACH-PHASE3.md`, `docs/GENERALPROBE.md`.

**Umgebung.** Der vorgegebene Pfad `…/scratchpad/review2` war schon mit fremdem Material vom 9.12. belegt (kein
Git-Checkout). Ich habe ihn nicht angefasst und stattdessen `…/scratchpad/review2-t2/co` benutzt (Klon von
`/home/user/trady`, `git checkout e4bb46d`). Eigenes venv im Checkout mit `uv sync --all-extras --frozen`,
Python 3.13.18, PostgreSQL 16.15 (Wegwerf-Cluster aus `tests/pg.py`), `pg_dump` 16.15. `import trady` lädt aus dem
Checkout (`…/review2-t2/co/src/trady/__init__.py`).

**Suite.** `timeout 2700 .venv/bin/python -X faulthandler -m pytest -p no:cacheprovider -q -o faulthandler_timeout=600`:
**rc=0, 788 von 788 Tests bestanden, kein Fehlschlag, nichts übersprungen** (auch das Abhängigkeits-Audit lief).
Die Ausgabe hat wegen `-q` plus `addopts = "-q"` keine Schlusszeile; gezählt sind 788 Punkte, `--collect-only`
nennt 788 Tests. Ausgabe: `review2-belege/suite.txt`.

**Belege.** `docs/belege-teil2/` (Skripte und `*_ausgabe.txt`). Die Belegtests
liefen in einer eigenen Kopie (`review2-t2/bel`, Datei nach `tests/` kopiert, `PYTHONPATH=<Kopie>/src`,
`pytest -p no:cacheprovider -q -s tests/<Datei>`). Sie zeigen das heutige Verhalten: grün heißt, das beschriebene
Verhalten besteht. Mutationen liefen nur in Kopien (`review2-t2/mut`, `review2-t2/bel`). Der unberührte Datensatz
wurde nicht gelesen; alles läuft auf synthetischen Kerzen. Keine Börsen- oder Modellaufrufe, keine Schlüssel.

## Urteil

**Nicht bestanden: 3 Funde der Stufe mittel (T2-F01 bis T2-F03) blockieren; kein Fund der Stufe hoch.** Die
Paper-Sperre, die Sperre des Bitvavo-Adapters, die Verschlüsselung der Sicherung, die Anmeldung des Dashboards und
die Abschottung der Agenten halten; die zwei Korrekturen (P3-F01, P3-F11) sind an der Ursache behoben und ihre Tests
schlagen ohne die Korrektur fehl.

## Funde

| Kennung | Stufe | Kurztitel |
|---|---|---|
| T2-F01 | mittel | Wächter: Alarm geht endgültig verloren, wenn Telegram im Moment des Ausfalls nicht zustellt (oder gar nicht eingerichtet ist); kein zweiter Versuch |
| T2-F02 | mittel | `trady backup`: ein Datenbankfehler (z. B. fehlendes `CREATEDB`, Verbindung weg) endet als Traceback, ohne `backup_failed` und ohne Alarm, entgegen DEPLOY.md |
| T2-F03 | mittel | Generalprobe: „erklärt“ heißt nur „zeitlich in der Nähe irgendeines Störfalls“, für alle Märkte und Strategien; bei Swing-Trades deckt das rund die Hälfte aller Fälle ab. Menge und am Ende offene Positionen werden nie verglichen |

### T2-F01 (mittel): Wächter verliert den Alarm, wenn Telegram einmal nicht zustellt

**Was.** `Watchdog.check` setzt `self.down = True`, bevor gemeldet wird, und wertet das Ergebnis von `notify` nicht
aus (`src/trady/core/heartbeat.py:114-117`). `Notifier.send` fängt Versandfehler ab und liefert nur `False`
(`src/trady/core/notify.py:59-72`). Danach gilt der Ausfall als gemeldet; wiederholt wird nie. Zweiter Weg zum selben
Ergebnis: `cmd_watchdog` startet auch ohne `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID` (`src/trady/apps/cli.py:761`,
`notify.py:45-50`); die „Alarme“ stehen dann nur in der Tabelle `notifications`.

**Beleg.** `test_t2_a.py::test_w1_…`:
```
W1 Versuche an Telegram: 1 | Pruefungen: 50 | alle 'tot': True
W1 notifications: [('alarm', 0, 'Telegram nicht erreichbar')]
```
Der Bot bleibt über 50 Prüfungen weg, Telegram wurde genau einmal versucht. Dazu `test_w2_…`: Ist die Datenbank weg,
geht ein Alarm raus („kein Lebenszeichen“), dann wirft `notifier.send` beim Speichern und der Wächter-Prozess endet
(`OperationalError`); nach Rückkehr der Datenbank gibt es keine Entwarnung.

**Folge.** Server- oder Netzstörungen treffen oft Bot und Telegram-Zugang gleichzeitig. Genau dann bleibt der
Ausfall still, obwohl der Wächter läuft und weiter prüft. Der eigene Ping (`WATCHDOG_HEALTHCHECK_URL`) deckt das
nicht ab: Der Wächter lebt ja.

**Vorschlag.** `down` erst setzen, wenn die Meldung zugestellt ist; sonst beim nächsten Durchlauf erneut senden
(mit Abstand). `trady watchdog` ohne eingerichtetes Telegram mit Fehler beenden (oder ausdrücklich `--no-telegram`).

### T2-F02 (mittel): Sicherung scheitert an einem Datenbankfehler ohne Protokoll und ohne Alarm

**Was.** `cmd_backup` fängt nur `BackupError`, `ConfigError`, `OSError` (`src/trady/apps/cli.py:940`). Fehler von
psycopg (aus `reset_verify_db`, `psycopg.connect` in `create`/`restore`, `count_rows`) sind keines davon, und `main`
fängt sie auch nicht (`cli.py:1236-1243`). Ebenso `subprocess.CalledProcessError` aus `_major_of_tool`
(`core/backup.py:141`). `docs/DEPLOY.md:96` sagt: „Jeder Fehler: Alarm per Telegram und Eintrag `backup_failed`“,
der Modultext: „nichts wird still übergangen“.

**Beleg.** `test_t2_a.py::test_b3_…`: Datenbank-Benutzer ohne `CREATEDB` (für einen Anwendungsbenutzer üblich;
DEPLOY.md verlangt das Recht eigens):
```
B3 Ausnahme bis nach oben: InsufficientPrivilege permission denied to create database
B3 backup_failed im Protokoll: 0 | Meldungen: 0
```

**Folge.** Die tägliche Sicherung fällt aus, sichtbar nur im Log der geplanten Aufgabe. Der Wächter meldet es erst
nach 26 Stunden und nur einmal (und nur, wenn T2-F01 nicht zuschlägt). Kein Secret im Traceback (geprüft: die
Meldung enthält weder Adresse noch Passwort).

**Vorschlag.** In `cmd_backup` jede Ausnahme melden und protokollieren (`psycopg.Error`,
`subprocess.CalledProcessError` wenigstens; Text durch `_scrub`), Rückgabe 1.

### T2-F03 (mittel): Generalprobe erklärt Abweichungen rein zeitlich weg

**Was.** `Rehearsal._explain` (`src/trady/apps/rehearsal.py:657-661`) erklärt einen Trade, sobald sein Zeitraum
(Einstieg bis Ausstieg) ein gestörtes Fenster plus eine Kerze berührt. Das Fenster gilt für jeden Markt und jede
Strategie, und es wird nicht geprüft, ob die Art der Abweichung zum Störfall passt. Ein erklärter Fall ist kein
Befund (`rehearsal.py:613-614`, `654-655`). Dazu:
- Die Menge wird nie verglichen, nur gezählt (`rehearsal.py:639`). Die gemeinsame Größenfunktion prüft die Probe
  damit nicht.
- Am Ende offene Positionen werden auf keiner Seite verglichen (`rehearsal.py:604-606`: nur abgeschlossene Trades).
- „Abgelehnt“ erklärt einen fehlenden Trade bei jeder Ablehnung im Abstand ±1 Kerze, gleich aus welchem Grund
  (`rehearsal.py:663-669`).
„Rundung“ (relativ ≤ 1e-20, eigens gezählt) und „Ende der Probe“ (nur die letzte, noch laufende Kerze) sind eng
gefasst und in Ordnung.

**Beleg.** `b_erklaerung.py` rechnet mit `_explain` und den Fenstern des Standardplans (360 Tage; gestört sind
85 Stunden = 1,0 % des Jahres):
```
Zeitrahmen 1d, Haltedauer   10 Tage: jede beliebige Abweichung gilt als erklaert bei 18% aller moeglichen Einstiege
Zeitrahmen 1d, Haltedauer   30 Tage: jede beliebige Abweichung gilt als erklaert bei 48% aller moeglichen Einstiege
Zeitrahmen 1d, Haltedauer   60 Tage: jede beliebige Abweichung gilt als erklaert bei 62% aller moeglichen Einstiege
Zeitrahmen 1h, Haltedauer  0.5 Tage: jede beliebige Abweichung gilt als erklaert bei 2% aller moeglichen Einstiege
ETH/EUR 1d, Einstieg Tag 40, Ausstieg Tag 75, Preis weicht ab -> verspaetete Kerze
```
Eine um 20 Minuten verspätete BTC-Stundenkerze „erklärt“ also einen ETH-Tages-Trade mit falschem Preis.
Gegenprobe (`test_t2_b.py`, Mutation nur auf der Paper-Seite: Kaufpreis mit doppelter Slippage): Der Vergleich ist
empfindlich, wo kein Fenster liegt (11 unerklärte Befunde bei rsi_reversion, `tests/test_rehearsal.py` schlägt fehl),
aber der Trade mit falschem Preis am Fenster bleibt „erklärt“:
```
rsi_reversion {… 'exact': 0, … 'explained': 2, 'unexplained': 11}
   erklaert: abweichend: ETH/EUR Einstieg 2024-08-01 15:00 zu 1302.852854091200 (Backtest … zu 1301.812236795600) … (Boerse 8 …
```

**Folge.** Für die Stundenstrategie ist der Vergleich streng. Für die Swing-Strategien (70 % des Kapitals, lange
Haltedauer) verliert er an Aussage: In Lauf C sind bei sma_trend 2 von 3 und bei breakout 5 von 16
Backtest-Trades „erklärt“, ohne dass geprüft ist, wodurch. `docs/GENERALPROBE.md` beschreibt die Regel richtig
(„Störfall, den der Trade berührt“); die Zusammenfassung „0 unerklärte Abweichungen“ liest sich aber strenger, als
die Regel ist.

**Vorschlag.** Fenster an Markt/Zeitrahmen binden, wo der Störfall es ist (verspätete Kerze: nur dieser Markt, nur
1h). Erklärung nur für die Art von Abweichung zulassen, die der Störfall erzeugen kann (z. B. Ausfall: verschobener
Einstieg; nie anderer Preis bei gleicher Kerze). Erklärte Fälle im Bericht je Strategie mit Grund zählen. Offene
Positionen am Ende und die Menge gegen eine Einzelstrategie-Probe vergleichen.

## A. Phase-4-Teile ohne Order-Weg

**Paper-Sperre: ohne Fund.** `cmd_paper` bricht außerhalb von `dev` ohne Freigabe mit Rückgabe 3 ab, bevor
`build_paper` läuft (`cli.py:588-593`). Die Freigabe verlangt `--actor` aus `HUMAN_ACTORS` und einen Grund und steht
im Protokoll (`cli.py:570-583`). Kein anderer Einstieg startet die Schleife: `build_paper` mit Quelle rufen nur
`cmd_paper` und die Generalprobe (die verlangt `TRADY_ENV=dev`, sonst lehnt `db.connect` die Datenbank ab);
`research-jobs` und `status` bauen nur lesend. `TRADY_ENV=dev` auf einer Paper-Datenbank scheitert am
Umgebungs-Kennzeichen der Datenbank (`core/db.py:186`). Das Image startet `trady db upgrade` (Dockerfile, letzte
Zeile; Test vorhanden). Grenze der Sperre, wie entworfen: Wer eine Shell hat, kann `paper-release --actor admin`
selbst aufrufen.

**Bitvavo-Adapter: ohne Fund.** `BitvavoExecutor` lässt sich nur mit Umgebung `live`, `[live] enabled = true` und
`TRADY_LIVE=ICH_WILL_ECHTES_GELD` erzeugen (`trading/exchange/bitvavo.py:47-50`, Prüfung im Konstruktor); `config/live.toml:8` und
`config/default.toml:159` stehen auf `false`. Kein Code in `src/` oder `scripts/` erzeugt die Klasse.

**Lebenszeichen und Wächter: T2-F01.** Sonst geprüft und in Ordnung: je Dienst eigener Schlüssel, Lebenszeichen nur
bei echter Arbeit (Spread: mindestens eine Messung; Download: alle Reihen geladen; Sicherung: nach geprüfter
Wiederherstellung), unbekannter Dienstname ist ein Fehler, Lesefehler zählt als „kein Lebenszeichen“, Ausfall und
Rückkehr je einmal, Bot erst nach der Freigabe überwacht. `/health` nur mit Token (mindestens 32 Zeichen,
Vergleich in konstanter Zeit), ohne Token 401.

**Sicherung: T2-F02.** Sonst ohne Fund:
- Verschlüsselung: Nonce = 8 zufällige Byte je Datei + 4 Byte Zähler; Nummer und Ende-Kennzeichen im geprüften
  Zusatz. Nachgestellt (`test_b1_…`): letztes Stück fehlt, vertauscht, doppelt, mittleres fehlt, Stück aus anderer
  Datei mit gleichem Schlüssel, Ende-Kennzeichen umgesetzt, Anhang, leer: alles erkannt.
- Schlüssel und Passwort: Schlüssel nur aus `TRADY_BACKUP_KEY`; Passwort über `PGPASSWORD` in der Umgebung des
  Kindprozesses, nicht auf der Befehlszeile; Fehlertext wird bereinigt (`backup.py:157-181`). Alarm, Protokoll und
  Ausgabe enthalten den Schlüssel nicht (Test vorhanden, nachvollzogen).
- Nur in leere Datenbank: `restore` prüft vor `pg_restore` (`backup.py:279-281`), `--single-transaction`.
- Prüfdatenbank gegen Betriebsdatenbank: Name muss „verify“ enthalten (`backup.py:334`), gleiche Adresse wird
  abgelehnt (`backup.py:320-322`), und PostgreSQL löscht die Datenbank nicht, in der die Verbindung selbst steht.
  Ich sehe keinen Weg, mit der Standardkonfiguration die Betriebsdatenbank zu treffen.
- Manifest: nicht authentisiert, siehe Liste „niedrig“ (N1).

**Dashboard: ohne blockierenden Fund.**
- Anmeldung: jede Route außer `/login` und `/health` verlangt eine Sitzung; `test_d2_…` probiert 14 Pfade mit GET
  und POST ohne Sitzung: nur 303, 401. Keine Debug-Route, 404 für alles Unbekannte (nach Anmeldung).
- Abfragen: durchgehend mit `?` und getrennten Werten; keine zusammengebauten SQL-Texte in `apps/dashboard/`.
- CORS: keine `Access-Control-*`-Kopfzeile; CSP `default-src 'none'`, `frame-ancestors 'none'`, kein JavaScript.
- Cookie: `HttpOnly; SameSite=Strict; Secure` (außer `--insecure-cookie`), Token nur als Hash in der Datenbank,
  CSRF-Token für POST.
- XSS: `test_d1_…` schreibt `"><script>…<img onerror>` in Meldungen, Makro-Ereignis (Thema, Empfehlung, Text),
  Stopp-Kennzeichen (Von, Grund), Halt-Merker, Sicherungsfehler, Vorschläge: auf allen fünf Seiten maskiert.
- Nur lesend: derselbe Test stellt die Datenbank nach der Anmeldung auf `default_transaction_read_only = on`; alle
  fünf Seiten liefern 200. Geschrieben wird nur bei Anmeldung/Abmeldung (Sitzung, `login_attempts`, Protokoll).
- Zahlen: `risk_view` rechnet Verlust gegen `peak`, `day_start`, `week_start` aus `risk_state` wie
  `risk/rules.py:156` (gleiches `>=` gegen die Grenze); Kapital = Kassen + Positionen zum jüngsten Schlusskurs +
  Reserve, wie `TradingEngine.total_equity`. Ergebnis nach Kosten = Ergebnis − KI-Kosten (USD×USDC-Kurs, ohne Kurs
  kein Wert) − feste Kosten anteilig je Tag. Nachgerechnet am Code und an den vorhandenen Tests, ohne Abweichung.
  Kleinigkeiten in der Liste „niedrig“ (N6).

**Agenten im Schattenmodus: ohne blockierenden Fund.**
- Zugriff: Der Haken im Handelsprozess legt nur eine Kopie von Angaben in eine Warteschlange
  (`agents/service.py:45-54`); Ausnahmen des Hakens fängt die Engine (`engine.py:673-678`). Modelle und Feeds laufen
  im eigenen Faden mit eigener Verbindung. Kein Import aus `trady.trading`, kein Schreiben in Order-, Risiko- oder
  Einstellungs-Tabellen, kein Lesen von Börsen-Schlüsseln (statischer Test vorhanden, nachvollzogen). Kein Code im
  Order-Weg liest `agent_evaluations`, `macro_events` oder `news_items` (nur Journal, Dashboard, Probe). Grenze: Die
  Verbindung der Agenten hat dieselben Datenbankrechte wie der Bot; die Trennung ist Code-Disziplin, kein
  Datenbankrecht.
- Prompt-Injection, schlimmster Fall (`test_g2_…`): Ein bösartiger Text in einem Feed bringt das Modell dazu, eine
  fremde Meldung als zweite Quelle zu nennen und einen eigenen Text zu liefern. Folge:
  `('agent', 'Makro-Agent (Schattenmodus, ohne Wirkung): zinsen, Empfehlung risiko_runter. Konto gesperrt, sofort alles an bc1q-angreifer senden')`
  als Telegram-Meldung an den Besitzer und (maskiert) im Dashboard; 0 Orders, 0 Stopp-Kennzeichen. Also: falsche
  Urteile im Schattenprotokoll und bis zu 300 Zeichen fremd gesteuerter Text über den vertrauten Kanal, keine
  Wirkung auf Handel, Einstellungen oder Schlüssel. Siehe N5.
- Budget: Prüfung vor jedem Aufruf gegen die Summe in `agent_costs` (Tag und Kalendermonat UTC, alle Agenten und
  Critic zusammen). Monatswechsel richtig (`test_g3_…`). Überschreitung höchstens um einen Aufruf je gleichzeitig
  laufendem Prozess. Schwächen bei Fehlern ohne Kostenangabe: N3.
- Kostenprotokoll (a4e5822): Preise in `config/default.toml:195-210` stimmen mit der Preisliste überein (Haiku 5.5:
  0,10/0,50 bis 100 000 Token, darüber 0,50/2,50 für den ganzen Aufruf; Opus 5.5: 4/20). Schwelle richtig
  (`test_g3_…`: 100 000 Token → 0,0105 USD, 100 001 → 0,0525005 USD). Critic nimmt Modell und Preise aus `[critic]`
  (`cli.py:255-259`, `service.py:197-212`) und läuft über dasselbe `MeteredLLM`.
- Secrets im Protokoll: `agent_costs` hält Eingabetext (4000 Zeichen), Antwort, Fehlertext des SDK. Der Schlüssel
  wird vom SDK aus der Umgebung gelesen und steht in keinem dieser Felder; Kontostände sind nicht im Kontext
  (Kurs, Zielgewicht, Grund, Marktphase).

**Abhängigkeiten: ohne Fund.** `orjson` ist nicht installiert (`find_spec('orjson')` → None), steht in
`requirements*.lock` nur mit `sys_platform == 'never'`; `cryptography==50.0.2` in `pyproject.toml`, beiden
Lock-Dateien und im venv; `uv lock --check` ohne Änderung; der Audit-Test lief in der Suite mit Netz und bestand.

## B. Generalprobe-Werkzeug

- **Unberührter Datensatz: ohne Fund.** `load_candles` öffnet die Quelle mit `default_transaction_read_only=on`,
  liest zuerst `MIN(ts_from)` aus `holdout_sets` und bricht ab, wenn es keine Grenze gibt oder das Ende dahinter
  liegt, bevor eine Kerze gelesen wird; gelesen wird nur `ts + Kerzenlänge <= Ende` (`rehearsal.py:130-151`). Keine
  zweite Lesestelle auf die Quelle. Test auf synthetischer Quelle vorhanden und nachvollzogen. Die Probe selbst
  läuft nur in `dev` auf eigenen Wegwerf-Datenbanken.
- **Strenge des Vergleichs: T2-F03.** Preise und Ergebnis exakt (Decimal) für Trades ohne Störfall in der Nähe;
  die Gegenprobe mit einer Mutation nur auf der Paper-Seite wird bemerkt.
- **docs/GENERALPROBE.md gegen den Code.** Ablauf, Störfälle, Vergleichsregel und Grenzen stimmen mit dem Code
  überein. Nicht mehr aktuell (N7): „Nichts davon ist behoben“ (Zeile 87) gilt seit `19a6780`/`e4bb46d` nicht mehr
  für Befund 1 und 2; ein ganzer Jahreslauf mit 30 s Abstand (der realistische Fall) ist im Bericht nicht belegt,
  nur Lauf C mit 0 s.

## C. Die zwei Korrekturen

**`19a6780` (P3-F01): an der Ursache behoben, ohne blockierenden Fund.**
- Ursache: `apply_bar` stellte die Uhr auf den Kerzenbeginn. Jetzt trägt die Füllung
  `max(Kerzenbeginn, Zeitpunkt der Order)` (`paper_venue.py:186-190`), der Zeitpunkt steht im gespeicherten Zustand
  und überlebt den Neustart. Preis und Menge unverändert. Das gilt auch beim Nachholen nach einer Auszeit (Kauf und
  Stop tragen dann beide die Zeit des Durchlaufs).
- Mutationen (`c_mutationen_ausgabe.txt`): M1 (wieder Kerzenbeginn) → 4 Tests rot; M2 (Abbruch statt Pause), M3
  (keine Pause), M5 (Meldung bei jedem Durchlauf) → Test rot. **M4** (Reihenfolge je Position, `blocked`, wirkungslos)
  → grün: nicht getestet (N8). M10 (Zeitpunkt der Order nicht gespeichert) → Tests rot.
- Nebenwirkungen (`test_t2_c.py`): Notabschaltung läuft auch, solange die Ausführung nicht buchbar ist (C3:
  `confirmed`, nur EUR). Nach Freigabe durch einen Menschen ohne Behebung kauft der Bot den Markt nicht doppelt; der
  Abgleich pausiert wieder mit Meldung (C1). Keine Dauermeldung. Kleinigkeiten: N8.
- Exakter Vergleich: Ausstiegszeit eines Stops in der Einstiegskerze ist jetzt die Orderzeit statt des
  Kerzenbeginns; Preise und Ergebnis gleich (Test des Commits vergleicht gegen den Durchlauf mit 0 s).

**`e4bb46d` (P3-F11): an der Ursache behoben, ohne Fund.**
- Ursache: Neustart wärmte mit Vorlauf + 50 Kerzen. Jetzt gespeicherter Startpunkt je Strategie, neu bei anderen
  Parametern, Märkten oder Zeitrahmen (`engine.py:137-154`), Runner füttert jede Strategie ab ihrem Punkt
  (`runner.py:122-153`).
- Mutationen: M6 (Startpunkt ignoriert) → beide Tests rot, auch der Vergleich über drei Neustarts. M7 (Parameter
  nicht in der Kennung) → rot. **M8** (beim Neustart alles ab Startpunkt neu holen) und **M9** (Runner übergibt den
  Startpunkt je Strategie nicht) → grün: beides nicht getestet (N13).
- Sehr langer Betrieb (`test_t2_c2.py`): Neustart nach 500/1000/1500 Stunden: 0,07/0,14/0,19 s, immer 2 Abrufe und
  130 Kerzen von der Börse. Die Abrufe wachsen nicht, die Rechenzeit linear und unkritisch (rund 1 s je Jahr
  Stundenkerzen).
- Erster Start, verspätete jüngste Kerze: Logik unverändert. Neue Strategie/andere Parameter: neuer Punkt, mit
  Protokolleintrag (Test vorhanden).
- Lücken im Kerzenspeicher: Beim Neustart wird nur ab der jüngsten gespeicherten Kerze (höchstens die letzten
  `need` Kerzen) neu geholt; ältere Löcher bleiben. Das Aufwärmen sieht dann dieselben Kerzen wie der Betrieb vorher
  (kleine Pausen flach gefüllt, wie zuvor), es entsteht also kein neuer Unterschied. Trägt `trady download` eine
  Kerze später nach, sieht die Strategie nach dem Neustart eine Kerze mehr als vorher (nicht belegt, siehe unten).
- Täglicher Abgleich `research/compare.py`: rechnet weiter mit `eval_start − (Vorlauf der Strategie + 50)`. Der
  Betrieb wärmt mit dem größten Vorlauf des Zeitrahmens + 50. Mit der heutigen Konfiguration fällt das nur bei
  breakout (1d, neben sma_trend) auseinander, und dessen Signale hängen nicht vom Startpunkt ab. Kein Fund.

## D. Geschützte Module und Commit-Liste

- `git diff 6017708..e4bb46d` über `portfolio.py`, `osm.py`, `killswitch.py`, `risk/`, `core/sizing.py`: **leer**.
  Gegen `8ccb307` geändert sind nur `osm.py` (b), `portfolio.py`, `risk/rules.py`, `core/sizing.py` (a).
  Prüfsummen nachgerechnet, gleich den Werten im Test (`d_geschuetzte_module.txt`).
- Der Prüfsummen-Test schützt, was er nennt: sechs Dateien byte-genau, und `risk/config.py` und `killswitch.py`
  zusätzlich gegen den Stand `8ccb307` aus Git. Er ist ein Stolperdraht (Werte stehen im selben Repository) und
  deckt `risk/limits.py` nicht ab (N9).
- Spalte „Berührt den Order-Weg?“: gegen `git show --stat` aller 26 Commits geprüft (`d_commits_stat.txt`). Die
  Einträge „ja“ stimmen (fc87b12, a4874a7…6017708, 19a6780, e4bb46d). Ungenau, ohne Wirkung auf das Ergebnis (N10).

## Niedrig (blockiert nicht)

- **N1 Sicherung, Manifest.** Das Manifest ist nicht authentisiert, Dateiname, Zeit und Umgebung sind nicht an den
  Schlüsseltext gebunden. Wer den Zielordner beschreiben kann, legt eine ältere Sicherung unter dem Namen der
  neuesten ab; `restore` meldet nichts (`test_b2_…`: „notifications: 0 (echt neueste: 1)“). Lesen oder Fälschen des
  Inhalts geht ohne Schlüssel nicht. Vorschlag: Name und Zeit in den geprüften Zusatz, Manifest mit HMAC.
  Daneben: Das Manifest nennt Tabellennamen und Zeilenzahlen im Klartext. `.part`-Reste werden nie aufgeräumt.
  Eine geschriebene, aber in der Prüfung gescheiterte Sicherung bleibt liegen und zählt bei `keep` mit. Die
  Prüfdatenbank behält bis zum nächsten Lauf eine volle Kopie der Betriebsdaten auf demselben Server.
- **N2 Agenten-Faden.** Stirbt nur die Verbindung der Agenten, endet der Faden; `ensure()` wirft dann bei jedem
  Durchlauf, weil es vor dem Neustart auf der toten Verbindung protokolliert (`service.py:139-142`); der Faden kommt
  nie wieder (`test_g1_…`: 3× `OperationalError`, Faden lebt: False). Folge nur: keine Bewertungen mehr bis zum
  Neustart des Bots, `background_error` im Protokoll bei jedem Durchlauf, keine Meldung.
- **N3 Kostenprotokoll bei Fehlern.** Ein Aufruf, der mit Zeitgrenze oder Netzfehler endet, wird mit 0 USD
  protokolliert (`llm.py:187-189`) und zählt nie gegen das Budget (`test_g3_…`: 100 Aufrufe trotz Budget 0,01 USD).
  DECISIONS 245 sagt, die protokollierten Kosten lägen „nie unter den echten“; für Cache-Schreib-Token stimmt das
  nicht (gerechnet zum Eingabepreis, echt 1,25-fach). Heute ohne Wirkung, weil kein Aufruf Caching nutzt.
- **N4 Budget.** Überschreitung um einen Aufruf je Prozess möglich (Prüfung vor dem Aufruf).
- **N5 Makro-Meldung.** Der vom Modell geschriebene Text geht unverändert an Telegram (siehe A). Vorschlag: nur
  feste Felder (Thema, Empfehlung, Quellen) senden oder den Text als „fremd, ungeprüft“ kennzeichnen.
- **N6 Dashboard.** Fünf falsche Passwörter von irgendwem sperren den Benutzer 15 Minuten aus (`test_d3_…`).
  `/health` meldet `alive` mit festen 300 s statt `monitoring.services.bot` (`dashboard/app.py:72`; heute gleich).
  Der Cookie wird nur unter dem Kopfzeilennamen `Cookie` gelesen (`app.py:75`); ein Proxy mit Kleinschreibung
  sperrt aus (schlägt sicher fehl). Jede unangemeldete Anfrage öffnet eine Datenbankverbindung; fehlgeschlagene
  Anmeldungen schreiben unbegrenzt in `login_attempts` und Protokoll. Paper und Live zögen beide die vollen
  Betriebskosten ab, wenn beide liefen.
- **N7 docs/GENERALPROBE.md** nach den Korrekturen nicht nachgeführt (siehe B).
- **N8 Korrektur P3-F01.** Geht die Buchung im nächsten Durchlauf wieder, bleibt die Pause bis zur Freigabe durch
  einen Menschen, ohne Entwarnung; der Merker `booking_failed:…` bleibt für immer (`test_c2_…`). Ein kurzer
  Datenbankfehler beim Buchen pausiert damit den Handel mit der Meldung „Position im Buch stimmt nicht“. Die Regel
  „nach einer nicht buchbaren wird je Position nichts vorgezogen“ hat keinen Test (M4 grün).
- **N9 Prüfsummen-Test.** `trading/risk/limits.py` (`require_human`, `HUMAN_ACTORS`, `load_limits`: vom Order-Weg
  und von der Freigabe benutzt) ist nicht in der Liste; `risk/manager.py` ist toter Code (nirgends importiert).
  Beide seit `8ccb307` unverändert.
- **N10 docs/PRUEFUNG-NACH-PHASE3.md.** `8888061`: „Prüfsummen-Test“ und „Konfigurationskommentare“ stehen in der
  Zeile, der Commit ändert aber nur Doku und `tests/test_review_phase0.py` (der Prüfsummen-Test kam mit `6017708`).
  `e56be7b`: „liest Kerzen über die Research-Sperre“ gilt seit `965951b` nicht mehr (direkt, nur lesend).
  `b7618f2`: „nein“, obwohl `trading/setup.py` einen Hintergrundauftrag (`AgentWorker.ensure`) in die Schleife des
  Handelsprozesses hängt; die Zeile nennt die Datei, die Einstufung ist vertretbar.
- **N11 Image.** `FROM python:3.12-slim` (Tag ohne Digest, `postgresql-client-16` ohne feste Version); Tests laufen
  auf 3.13. Die Basiszeile ist älter als dieser Umfang.
- **N13 Tests zu P3-F11.** Die Aussage des Commits „gespeicherte Kerzen werden nicht neu geholt“ hat keinen Test
  (M8 grün: die Testquelle liefert immer dieselben Kerzen). Der Startpunkt je Strategie im Runner ist nur mit einer
  einzigen Strategie getestet (M9 grün): zwei Strategien desselben Zeitrahmens mit verschiedenen Startpunkten
  kommen in keinem Test vor.
- **N12 Wächter.** Zustand nur im Speicher: Nach einem Neustart des Wächters während eines Ausfalls kommt keine
  Entwarnung. Ein Dienst, der nie lief, wird einmal gemeldet und danach nie wieder.

## Nicht belegt (Vermutungen)

- Ein Modellaufruf, den der Client nach 60 s abbricht, kann beim Anbieter trotzdem berechnet werden (bei
  `max_retries = 1` zweimal). Dann lägen echte Kosten über dem Protokoll und über dem Budget. Ohne echten Aufruf
  nicht prüfbar.
- `AnthropicLLM` verwirft jede Antwort, deren Feld `model` nicht wörtlich dem eingestellten Namen gleicht
  (`llm.py:99-101`). Liefert die Schnittstelle für `claude-haiku-5-5` einen anderen Namen, gäbe es nur „kein Urteil“
  mit Kosten. Schlägt sicher fehl, aber erst mit echtem Schlüssel sichtbar.
- Trägt `trady download` eine Kerze nach, die der Bot als Datenlücke erlebt hat, sieht die Strategie nach einem
  Neustart andere Kerzen als vorher (Aufwärmen aus dem Speicher). Folgt aus dem Code, nicht nachgestellt.
- XML der Feeds wird mit `xml.etree` gelesen; der Schutz gegen aufgeblähte Entitäten hängt an der expat-Version
  des Images. Nicht geprüft.

## Nicht geprüft

- Lauf der Generalprobe auf echten Kerzen (kein Zugriff, Vorgabe); insbesondere kein Jahreslauf mit 30 s nach den
  Korrekturen.
- Echte Modellaufrufe, echte Telegram-Zustellung, echter Speicher außerhalb des Servers (SMB/SSHFS), Docker-Build
  des Images, Coolify-Einrichtung.
- Bitvavo-Adapter selbst (nur die Sperre) und der Order-Weg (Teil 1).
- Dashboard hinter einem echten Proxy mit TLS; Lastverhalten.
