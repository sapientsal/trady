# REVIEW – Phase 0: Migration

Geprüft am 2026-12-09 gegen `docs/BAUPLAN.md` (Abschnitt „V1.1 final", Arbeits- und Sicherheitsregeln) und
`docs/V1.1-MIGRATION.md`. Prüfer: unabhängiger Prüf-Agent. Kein Produktiv- oder Testcode wurde dauerhaft geändert.
Prüfskripte liegen ausserhalb des Repositorys unter `/tmp/claude-0/s/999930087801/scratchpad/review/`
(Aufruf jeweils `cd /home/user/trady && .venv/bin/python <Skript>`).

## Kurzfassung

- Die Testsuite ist grün (`.venv/bin/python -m pytest -p no:cacheprovider`, Exit 0, eine Warnung in `tests/test_runner.py:104`).
- Der Backtest-Kern rechnet korrekt: Handrechnung von drei Trades und des Endkapitals stimmt auf alle Stellen, Zukunftstest
  ohne Abweichung, Zufallsstrategie verliert im Mittel die Kosten, Buy-and-Hold stimmt exakt.
- Zwei Funde der Schwere **hoch**: Ein fehlgeschlagener Verkauf wird im Paper-/Live-Pfad nie wiederholt (F1), und der
  Backtest bricht mit `LookaheadError` ab, sobald der Schutz-Stop auf der Einstiegskerze auslöst (F2).
- Sechs Funde **mittel**: Risikokonfiguration B ist angelegt, aber nicht angeschlossen, die README behauptet das Gegenteil (F3);
  `db upgrade` migriert vor der Umgebungsprüfung (F4); Limit-Orders werden nur in der DB storniert (F5); Paper-Limit-Käufe
  überziehen das Sleeve (F6); Staubreste lösen nach vielen Trades einen Halt aus (F7); Konto-ID-Filter sind ungetestet (F8).
- Zwölf Funde **niedrig**, davon einer als Vermutung markiert (F20).
- Mutationsproben: 42 Mutationen, 35 erkannt, 7 nicht erkannt (auch nicht von der ganzen Suite).

---

## 1. Abgleich mit dem Bauplan

**Geprüft:** `docs/BAUPLAN.md` Zeilen 648–948, `docs/V1.1-MIGRATION.md`, `README.md`, `DECISIONS.md` (#129–#153),
`docs/DEPLOY.md`, `docs/BAUPLAN-AENDERUNGEN.md` (keine offenen Vorschläge), `config/*.toml`, `.env.example`,
`pyproject.toml`, `Dockerfile`, `.githooks/pre-commit`, der gesamte Code unter `src/trady`.

**In Ordnung:**

- Vier Pakete core/trading/intelligence/research plus apps; Abhängigkeitsregel per AST-Test und Laufzeitprobe geprüft
  (Mutation M41 wird erkannt).
- PostgreSQL mit Alembic (0001, 0002), Umgebungen dev/paper/live über `TRADY_ENV`, Markierung in `meta`; `connect()` verweigert
  die falsche Datenbank (M19 erkannt).
- Unveränderliche Tabellen per Trigger (UPDATE/DELETE/TRUNCATE), `transactions`, `transaction_lots`, `risk_config_versions`,
  `guard_events` vorhanden.
- Sicherheitsregeln einzeln:
  - Secrets: kein Schlüssel im Repository, gitleaks-Test und Pre-commit-Hook vorhanden; kein Bitvavo-Schlüssel wird
    irgendwo gelesen, `BitvavoExecutor` wird nirgends instanziert. OK.
  - Logs ohne Schlüssel/Kontostände: kein `logging`/`print` ausserhalb der CLI. OK.
  - Decimal: Geldpfad in Decimal, `dec()` weist float-Rauschen und NaN ab (M21–M23 erkannt). Ausnahmen siehe F13.
  - UTC: Zeitstempel durchgehend als UTC-Millisekunden. OK.
  - Kein stilles Verschlucken/Defaults: Abweichungen siehe F9, F12, F14, F15.
  - Gepinnte Abhängigkeiten, Lockfile, Audit: `uv.lock`/`requirements.lock` vorhanden, Tests dazu grün. `requirements.lock`
    enthält keine Hashes (F20).
  - Parametrisierte Abfragen: f-Strings in SQL nur mit internen Konstanten/Whitelist. OK.
  - Dashboard-Anmeldung auf jedem Endpunkt, nur lesend: Abweichungen siehe F12.
  - Telegram nur von hinterlegter Chat-ID, nur Stop/Status: OK (M24 erkannt).
  - Agenten ohne Zugriff auf Schlüssel/Orders/Einstellungen: per Importregel getrennt, aber nicht technisch (F16).
  - Eine Order-Warteschlange: Orders entstehen nur in `TradingEngine._insert_order`. OK.
  - Nichts als fertig gemeldet, was Platzhalter enthält: verletzt durch F3.

**Funde:** F3, F4, F8, F12, F13, F14, F16 (Beschreibung unten).

## 2. Handrechnung

**Backtest** (`p2_handcalc.py`): Breakout N=20/X=10, BTC/EUR synthetisch (Seed 11, 2022–2024, 1d), Taker 0,25 %, Maker 0,15 %,
Slippage 0,05 %, halber Spread 0,03 %. Ergebnis: 9 Trades, 19 Fills, Endkapital 1278.485055762668553845190877.
Eigene unabhängige Nachrechnung: identisch (Differenz 0E-24). Zufällig gewählt (Seed 20261209) die Trades 3, 4, 5.
Kaufkurs = Eröffnung × 1,0008, Verkaufskurs = Eröffnung × 0,9992, Gebühr = Menge × Kurs × 0,0025.

| Trade | Seite | Datum (Eröffnung der Folgekerze) | Eröffnung | Ausführungskurs | Menge | Gebühr | Betrag |
|---|---|---|---|---|---|---|---|
| 3 | Kauf | 2022-10-16 | 42719.579881709775 | 42753.7555456151428200 | 0.03063650578035458077658550632 | 3.274564197262762591259416535 | Kosten 1313.100243102367799095026031 |
| 3 | Verkauf | 2022-10-26 | 39125.09029334934 | 39093.790221114660528 | wie Kauf | 2.994242825212871704512708902 | Erlös 1194.702887259935810100570852 |
| 4 | Kauf | 2022-11-14 | 44253.860318212865 | 44289.2634064674352920 | 0.02690773082805722223934115732 | 2.979308945785376085038830055 | Kosten 1194.702887259935810100570852 |
| 4 | Verkauf | 2022-11-24 | 40821.04694256346 | 40788.390105009409232 | wie Kauf | 2.743807554638464602607208862 | Erlös 1094.779214300747376440276336 |
| 5 | Kauf | 2023-02-04 | 37110.50603816074 | 37140.194442991268592 | 0.02940342957137906347715595210 | 2.730122728929544579651561935 | Kosten 1094.779214300747376440276336 |
| 5 | Verkauf | 2023-03-11 | 41151.29078073669 | 41118.369748112100648 | wie Kauf | 3.022552722446344084570087362 | Erlös 1205.998536256091289743464858 |

Rechenweg am Beispiel Trade 3: Menge = Kasse / (Kurs × 1,0025) = 1313.1002431… / (42753.7555456… × 1,0025) = 0.0306365057…;
Erlös = Menge × 39093.7902211… − Gebühr = 1197.6971300… − 2.9942428… = 1194.7028872…;
Ergebnis = 1194.7028872… − 1313.1002431… = **−118.397355842431988994455179**. Trade 4: **−99.923672959188433660294516**.
Trade 5: **+111.219321955343913303188522**. Alle drei stimmen mit der Engine überein; das Signal liegt jeweils genau eine
Kerze vor der Ausführung.

**Limit-Orders** (`p2_stop_limit.py`): Limit 100, Tief 99,99 und 99,98 → nicht gefüllt; Tief 99,97 → Fill zu 100,
Menge 9.985022466300549176235646530, Maker-Gebühr 1.497753369945082376435346980 (Handrechnung gleich). Gap unter das Limit
füllt zum Limit (vorsichtig). OK.

**Paper-Trade** (`p2_paper.py`, `src/trady/trading`): Signal 1,0 bei Schluss 30400, Risk Manager kürzt auf 20 % des Topfs (200 EUR).
Kauf 30450 × 1,0008 = 30474,36; Menge 0.006546527864171487685265879324; Gebühr 0.4987531172069825436408977555 (stimmt).
Verkauf 31750 × 0,9992 = 31724,60; Menge auf 8 Stellen abgerundet 0,00654652; Gebühr 0.51921432098.
Journal-Ergebnis 7.16651407102, Handrechnung mit voller Menge 7.1667629349955; die Differenz ist der Rest von 7,86e-9 BTC,
der auf dem Paper-Konto liegen bleibt (siehe F7).

**Funde:** F2 (beim Aufsetzen der Stop-Variante gefunden), F7.

## 3. Zukunftstest

**Geprüft** (`p3_future.py`, eigene Verfälschungsfunktion, nicht die des Repositorys): Daten ab einem Stichtag verändert,
verglichen wurden Signale, Fills, Equity und Trades vor dem Stichtag.

- Alle 9 registrierten Strategien, je Markt- und Limit-Ausführung, 1d, 1h und 15m, 3 Märkte: 0 Abweichungen.
- Wrapper `+volfilter`, `+regime_gate`, beide zusammen, mit `eval_start`: 0 Abweichungen.
- Marktphasen-Erkennung: Labels vor dem Stichtag unverändert.
- `FxSeries`: Kurs erst nach Kerzenschluss bekannt (M08 erkannt).
- Walk-Forward (sma_trend, 6 Parameterkombinationen, Train 250/Test 90, 4 Folds): Verfälschung ab Testbeginn ändert weder
  die Parameterwahl noch frühere Folds (M37 erkannt).

**Einschränkung:** `intraday_momentum` erzeugt auf den synthetischen Daten kein einziges Signal. Der Zukunftstest ist für diese
Strategie daher leer, ebenso der Repository-Test `tests/test_strategies_more.py:222` (siehe F19).

**Funde:** keine Zukunftsbezüge gefunden. F2 trat hier erneut auf (Lauf mit Schutz-Stop bricht ab).

## 4. Kontrolltest

**Geprüft** (`p4_control.py`):

- Zufallsstrategie, 600 Seeds, Martingal-Kurse, im Mittel 59,8 Fills: Brutto-Mittel −1,46 % (Standardfehler 1,71 %, also nicht
  von 0 unterscheidbar), Netto-Mittel −19,08 % (SE 1,40 %). Erwartete Kosten 17,73 %, gemessener Kosteneffekt −17,62 %
  (SE 0,32 %). 24,2 % der Seeds im Plus. Ergebnis wie erwartet: kein Gewinn nach Kosten.
- Buy-and-Hold, 1 Markt: 1959.946362830976809996619474 = 1000 / (Eröffnung₂ × 1,0008 × 1,0025) × Schluss_n, Differenz 0E-24.
  Ohne Kosten exakt Kursänderung. 3 Märkte: 1191.531340760684142699130426 exakt. Mit `eval_start` und FX 0,9 exakt.
- Hinweis, kein Fund: Buy-and-Hold kauft zur Eröffnung der zweiten Kerze (Signal am Schluss der ersten).

**Funde:** keine. Ein Kontrolltest mit Zufallsstrategie fehlt in der Testsuite (laut Plan Phase 1, daher kein Fund).

## 5. Fehlerfälle

**Geprüft** (`p5_engine.py`, `p5_runner.py`, `p5_misc.py`, jeweils gegen eine Wegwerf-PostgreSQL-Instanz):

In Ordnung:

- Doppelte Kerze / doppeltes `on_open`: 1 Order, 1 Trade, 1 Signal.
- Fehlendes oder ungültiges `TRADY_ENV`, falsche Umgebungs-DB bei `connect()`, fehlende URL, SQLite-URL, DB ohne Schema,
  fehlende oder falsch markierte Konfigurationsdatei: jeweils Abbruch mit klarer Meldung.
- Ungültige Gebühr `'abc'`: `InvalidOperation`, laut.
- Risikokonfiguration B: fehlender Schlüssel, widersprüchliche Werte, NaN abgewiesen; Änderung durch `agent`/`Admin`
  abgewiesen; UPDATE per Trigger blockiert; beschädigte neueste Zeile → `RiskConfigError`.
- Neustart mit offener Position: Position wird weitergeführt.
- Ausfall der Datenquelle: einmal gemeldet, `data_ok = False`, kein Kauf.
- Abgelehnte Kauf-Order: als `rejected` protokolliert und gemeldet (M42 erkannt).

**Funde:** F1, F5, F6, F7, F9, F10, F11, F15 (Beschreibung unten).

## 6. Tests prüfen

**Mutationsproben** (`mutate.py`, 42 Mutationen, jede per `git checkout -- <Datei>` zurückgenommen; die 7 Überlebenden
zusätzlich mit `mutate_full.py` gegen die ganze Suite geprüft):

Erkannt (35): Kauf-/Verkaufsgebühr weggelassen (M01, M02), Ausführung auf der Signal-Kerze (M03, M04), Slippage-Vorzeichen
(M05), Limit bei Berührung (M06), Stop bei Gap (M07), FX-Zeitpunkt (M08), Maker/Taker (M09), Reihenfolge Verkauf/Kauf (M10),
Aufwärmphase (M11), Trigger `transactions` und TRUNCATE (M17, M18), Umgebungsprüfung in `connect()`/`upgrade()` (M19, M20),
Decimal-Grenzen (M21–M23), Telegram-Chat-ID (M24), Dashboard-Anmeldung (M25), Risikokonfiguration Akteur/Prüfsumme (M27, M28),
Tagesverlust, veraltete Daten (M29, M30), Order-Duplikat (M32), Abgleich (M33), Live-Sperre (M34), Holdout (M35, M36),
Walk-Forward (M37), Marktphase (M38), Paper-Stop (M39), Tagesend-Ausstieg (M40), Paketregel (M41), Fehlermeldung (M42).

Nicht erkannt (7), auch von der ganzen Suite nicht:

| Mutation | Stelle | Folge |
|---|---|---|
| M12 Konto-ID-Filter bei Positionen entfernt | `src/trady/trading/engine.py` (Abfrage `positions`) | F8 |
| M13 Konto-ID-Filter bei offenen Orders entfernt | `src/trady/trading/engine.py` (Abfrage `orders`) | F8 |
| M14 Konto-ID-Filter beim Laden der Risikogrenzen entfernt | `src/trady/trading/risk/limits.py` | F8 |
| M15 Konto-ID-Filter bei Paper-Beständen entfernt | `src/trady/trading/exchange/paper.py` | F8 |
| M16 Trigger für `guard_events` fehlt | Migration 0002, `IMMUTABLE` | F19 |
| M26 CSRF-Prüfung im Dashboard entfernt | `src/trady/apps/dashboard/app.py:299` | F12 |
| M31 Sperre gegen doppelte Kerze entfernt | `src/trady/trading/engine.py:344` | F19 (zweite Sicherung über `client_order_id` greift, M32) |

Weitere Beobachtungen zur Testqualität stehen in F19.

---

## Funde im Einzelnen

### F1 – hoch – Fehlgeschlagener Verkauf wird nie wiederholt; Verbindungsfehler blockiert Verkäufe
- **Stelle:** `src/trady/trading/engine.py:330` (und `:388`, `:210`), `src/trady/trading/risk/manager.py:185`.
- **Beschreibung:** Wirft die Börse beim Verkauf einen `ExecutionError`, wird die Order als `rejected` markiert und nicht
  erneut gestellt. Das Ziel der Strategie bleibt 0, es entsteht aber kein neues Signal, die Position bleibt offen. Zusätzlich
  lehnt der Risk Manager bei `connection_ok=False` auch Verkäufe ab („Verbindungsfehler: keine Orders"), weil die Prüfung
  vor der Verkaufsfreigabe steht. Das widerspricht dem Docstring in `manager.py:5` („Verkäufe … nie blockiert").
- **Nachstellen:** `p5_engine.py` – Executor, der beim ersten Verkauf `ExecutionError` wirft: Position ist vier Kerzen
  später noch offen, Order `rejected`, kein zweiter Versuch.
- **Erwartung:** Risikomindernde Orders dürfen nicht verloren gehen; ein Fehler darf nicht in einen stillen Dauerzustand führen.

### F2 – hoch – Backtest bricht mit `LookaheadError` ab, wenn der Schutz-Stop auf der Einstiegskerze auslöst
- **Stelle:** `src/trady/research/engine.py:255` (Stop-Order erhält `lot.entry_ts` als `signal_ts`) gegen die Prüfung in `:165`.
- **Beschreibung:** Fällt der Kurs schon auf der Einstiegskerze unter den Stop, ist Ausführungszeit = `entry_ts`, die Wache
  verlangt aber „Ausführung nach Signal" und wirft. Der ganze Backtest endet mit einer Ausnahme. Betroffen ist auch
  `research/compare.py`, das mit `protective_stop` rechnet. Die Paper-Engine behandelt denselben Fall ohne Fehler
  (Kauf 100,08, Stop-Verkauf 85,2124), Backtest und Paper weichen also ab.
- **Nachstellen:** `p3_future.py` (Variante mit Stop): breakout, sma_trend, momentum_rotation, rsi_reversion mit Stop 8 % (1d)
  und alle Intraday-Strategien mit Stop 1 % (15m) auf einfachen synthetischen Daten.
- **Erwartung:** Bestehender Code ohne Abbruch; Backtest und Paper verhalten sich gleich.

### F3 – mittel – Risikokonfiguration B ist nicht angeschlossen, die README meldet sie als wirksam
- **Stelle:** `src/trady/trading/risk/config.py:109–134` (nirgends aufgerufen), `src/trady/trading/risk/limits.py:23,110–113`,
  `src/trady/trading/risk/manager.py:137`, `README.md` (Satz „Risikogrenzen ändert nur ein Mensch (Rolle admin), mit Grund.
  Jede Änderung ist eine neue, unveränderliche Zeile").
- **Beschreibung:** `seed/current/change` der neuen Konfiguration werden weder in Setup, Engine, Runner noch CLI verwendet;
  es gibt keinen Befehl zum Anlegen, Anzeigen oder Ändern. Wirksam sind die alten Grenzen aus `[risk]` (z. B. 30 %
  Gesamtverlust) in der veränderbaren Tabelle `risk_limits`, geschützt nur durch eine Negativliste. `set_limit(actor="research-agent")`,
  `"test"` und `"pruefer"` werden angenommen, ohne Grund. Ausserdem nimmt `current()` eine per SQL eingefügte Zeile mit
  Akteur `agent` und gültiger (schlüsselloser) Prüfsumme an; „technisch nicht möglich" im Docstring ist überzeichnet.
  `docs/V1.1-MIGRATION.md` nennt Grenzen `usdc_idle_max`/`exchange_limit`, die es in der Konfiguration nicht gibt.
- **Nachstellen:** `p5_misc.py`; `grep -rn "risk.config\|risk_config" src/trady --include=*.py`.
- **Erwartung:** Dass die Verdrahtung erst in Phase 1 kommt, ist zulässig. Die Dokumentation darf sie aber nicht als erledigt darstellen.

### F4 – mittel – `db upgrade` migriert, bevor die Umgebung geprüft wird
- **Stelle:** `src/trady/core/db.py:150` (Migration) vor `:154–159` (Markierungsprüfung).
- **Beschreibung:** Eine als `live` markierte Datenbank auf Stand 0001, aufgerufen mit Umgebung `dev`, wird erst auf 0002
  gehoben, danach kommt `DatabaseError`. Das Schema der fremden Datenbank ist verändert. Das Docker-`CMD` ruft
  `trady db upgrade` automatisch auf. Der Test `test_each_environment_has_its_own_database` prüft nur eine bereits aktuelle DB.
- **Nachstellen:** `p5_misc.py`, Abschnitt „upgrade auf fremder Umgebung": danach existiert `transactions` in der live-DB.
- **Erwartung:** Getrennte Umgebungen; keine Schreibzugriffe auf die Datenbank einer anderen Umgebung.

### F5 – mittel – Offene Limit-Orders werden nur in der Datenbank storniert
- **Stelle:** `src/trady/trading/engine.py:476` (`_handle_signal`), `:419` (`_check_stops`), ebenso `:323`, `:384`.
- **Beschreibung:** Der Status wird auf `cancelled` gesetzt, `executor.cancel()` wird nicht aufgerufen (0 Aufrufe bei 2
  gestellten Limits). Im Paper-Betrieb folgenlos, an einer echten Börse bliebe die Order aktiv und könnte später füllen.
- **Nachstellen:** `p5_engine.py`, zählender Executor.
- **Erwartung:** Bot-Buchführung und Börse stimmen überein.

### F6 – mittel – Paper-Limit-Käufe können die Kasse eines Sleeves überziehen
- **Stelle:** `src/trady/trading/engine.py:509–512` (Budget je Order), `src/trady/trading/exchange/paper.py:84` (`check_limit` ohne Kassenprüfung).
- **Beschreibung:** Drei gültige Zielgewichte von je 1/3 führen im Paper-Betrieb zu einer Sleeve-Kasse von −666,67 EUR, der
  Backtest endet bei 0. Das ist ein Hebel in der Buchführung und eine Abweichung Paper ≠ Backtest.
- **Nachstellen:** `p5_engine.py`, Abschnitt „Limit-Budget".
- **Erwartung:** Kein Hebel, Paper entspricht dem Backtest.

### F7 – mittel – Staubreste aus dem Abrunden summieren sich bis zum Halt
- **Stelle:** `src/trady/trading/engine.py:281–296`, `:564–591` (`reconcile`), `src/trady/trading/exchange/base.py:137`.
- **Beschreibung:** Die Verkaufsmenge wird auf 8 Stellen abgerundet, die Position gilt als geschlossen, der Rest bleibt auf
  dem Paper-Konto. Nach 224 Kauf-/Verkaufsrunden meldet der Abgleich „BTC: Bot 0.00731650, Boerse 0.00731763" und hält den Handel an.
- **Nachstellen:** `p5_engine.py`, Schleife über 224 Runden.
- **Erwartung:** Abgleich schlägt nur bei echten Abweichungen an; Reste werden gebucht statt verloren.

### F8 – mittel – Konto-ID-Filter sind ungetestet und teils nur Dekoration
- **Stelle:** `src/trady/trading/engine.py` (Abfragen `positions`, `orders`), `src/trady/trading/risk/limits.py`,
  `src/trady/trading/exchange/paper.py`; Schema: `kv`, `meta` (Primärschlüssel nur `key`), `holdout_usage.strategy`, `users.username`.
- **Beschreibung:** Die Mutationen M12–M15 (Filter entfernt) bleiben in der ganzen Suite grün, weil alle Tests nur Konto 1
  benutzen. `kv_get/kv_set` und mehrere Abfragen filtern gar nicht nach Konto; Signale werden mit Konto 0 eingefügt.
- **Nachstellen:** `mutate_full.py M12 M13 M14 M15`.
- **Erwartung:** Konto-ID durchgängig wirksam und durch einen Test mit zwei Konten abgesichert.

### F9 – niedrig – Fehlende Kerze eines Marktes wird im Live-Pfad still übersprungen
- **Stelle:** `src/trady/trading/runner.py:162–194`.
- **Beschreibung:** Fehlt für einen von mehreren Märkten die Kerze, läuft die Verarbeitung ohne Meldung und ohne Audit-Eintrag
  weiter (7 gegen 6 gespeicherte Kerzen). Der Backtest füllt Lücken dagegen flach auf, die Pfade weichen ab.
- **Nachstellen:** `p5_runner.py`, Quelle mit einer fehlenden ETH-Kerze.
- **Erwartung:** Keine still verschluckten Datenlücken.

### F10 – niedrig – Marktphase nimmt den alphabetisch ersten vorhandenen Markt als Referenz
- **Stelle:** `src/trady/trading/engine.py:189` (`sorted(bars)[0]`).
- **Beschreibung:** Fehlt einmal die BTC-Kerze, wird der ETH-Kurs in dieselbe Reihe gespeist; die Phase springt für die
  folgenden Kerzen auf „chaos" und steht so im Journal. Letzter Schluss/letzte Rendite werden zudem über Zeitrahmen geteilt.
- **Nachstellen:** `p5_runner.py`, gleiche Lücke wie F9, Spalte `market_phase`.
- **Erwartung:** Feste Referenz, bei fehlender Referenz keine Aussage.

### F11 – niedrig – Neustart verändert das Verhalten offener Orders
- **Stelle:** `src/trady/trading/engine.py:457–476`.
- **Beschreibung:** Nach einem Neustart wird eine offene Limit-Order mit „neues Signal" storniert und zum neuen Kurs neu
  gestellt (Fill 111 statt 110 im Backtest). Eine nach Absturz zwischen Eintrag und Ausführung liegende Market-Order wird
  eine Kerze später ausgeführt. Signalzeilen werden nach dem Neustart doppelt geschrieben.
- **Nachstellen:** `p5_engine.py`, Abschnitte „Neustart mit Limit" und „Absturz zwischen Insert und Ausführung".
- **Erwartung:** Neustart mitten im Trade ohne Verhaltensänderung.

### F12 – niedrig – Dashboard: Endpunkt ohne Anmeldung, Schreibzugriff, ungetestete CSRF-Prüfung
- **Stelle:** `src/trady/apps/dashboard/app.py:279` (`/health`), `:131` (`seed_limits`), `:299` (CSRF), `:319` (`except Exception`),
  `:184–205` (`DEFAULT_ACCOUNT_ID`).
- **Beschreibung:** `/health` ist ohne Anmeldung erreichbar; die Regel lautet „Anmeldung auf jedem Endpunkt", eine Ausnahme
  steht nicht in `docs/BAUPLAN-AENDERUNGEN.md`. `render_dashboard` ruft `seed_limits` auf und schreibt damit, obwohl „nur lesend".
  Ausnahmen werden zu einem 500 ohne Protokoll. Abfragen nutzen das feste Standardkonto; `_mark_price` mischt Börsen und
  Zeitrahmen. Die CSRF-Prüfung lässt sich entfernen, ohne dass ein Test rot wird (M26).
- **Nachstellen:** `app.handle("GET", "/health", {})` → 200; `mutate_full.py M26`.
- **Erwartung:** Sicherheitsregel Dashboard; Ausnahme als Bauplan-Änderung beantragen.

### F13 – niedrig – Float im Geldpfad
- **Stelle:** `src/trady/trading/engine.py:281` (`2 * 10 ** -qty_decimals` ergibt float), `src/trady/intelligence/agents/llm.py` (`cost_usd` als float).
- **Beschreibung:** Beide Stellen entgehen dem AST-Test in `tests/test_money.py`.
- **Erwartung:** Geld ausschliesslich in Decimal.

### F14 – niedrig – Stille Konfigurations-Defaults
- **Stelle:** rund 28 Aufrufe `cfg.get(key, default)`, z. B. `paper.quote` „EUR", `general.exchange` „bitvavo",
  `backtest.initial_capital_eur` 1000.0, `data.holdout_months` 6, Agenten-Modell und -Preise; `config/default.toml`
  enthält veraltete Kommentare zu `config/local.toml`/`TRADY_LIVE`.
- **Nachstellen:** `grep -rn "cfg.get(.*," src/trady`.
- **Erwartung:** Fehlende Konfiguration ist ein Fehler, kein stiller Standardwert.

### F15 – niedrig – Verlust der Datenbankverbindung beendet den Prozess ohne Alarm
- **Stelle:** `src/trady/trading/runner.py:214–215`, `:174–176`.
- **Beschreibung:** Der `except`-Zweig von `run_forever` schreibt ins Audit über die tote Verbindung; der Prozess stirbt mit
  `OperationalError`, ohne Benachrichtigung (nur der Watchdog bemerkt es). DB-Fehler in `_process` würden als
  „Datenquelle nicht erreichbar" etikettiert.
- **Nachstellen:** `p5_runner.py`, Verbindung vor dem Tick schliessen.
- **Erwartung:** Verbindungsverlust wird gemeldet.

### F16 – niedrig – Research- und Statuspfad sind nicht nur lesend
- **Stelle:** `src/trady/research/jobs.py:55` (`build_paper`), `cmd_status` in `src/trady/apps/cli.py`.
- **Beschreibung:** `ResearchJobs.compare` ruft `build_paper` auf; das legt Grenzen, Paper-Guthaben und Sleeves an, obwohl
  der Docstring „verändert ihn nicht" sagt. `cmd_status` hat dieselben Nebenwirkungen. `AgentService` hält eine Referenz auf
  die Engine und teilt die DB-Verbindung; die Trennung ist nur per Importregel, nicht technisch.
- **Erwartung:** Research verändert den Handelszustand nicht; Agenten ohne Zugriff auf Orders und Einstellungen.

### F17 – niedrig – Holdout wird vor dem Laden der Daten verbraucht
- **Stelle:** `src/trady/intelligence/dataset.py:115–149` (`guard.claim` vor Laden und Qualitätsprüfung).
- **Beschreibung:** Scheitert danach die Datenprüfung (`DataQualityError`), ist der einmalige Holdout trotzdem verbraucht.
  Die Grenze liegt global in `meta`, nicht je Börse/Zeitrahmen; Wrapper-Namen (`+volfilter`) zählen als eigene Strategie
  und erlauben so eine zweite Nutzung.
- **Erwartung:** Holdout genau einmal je Strategie, und nur bei tatsächlicher Auswertung.

### F18 – niedrig – Walk-Forward-Verkettung
- **Stelle:** `src/trady/research/walkforward.py` (`_chain`).
- **Beschreibung:** Offene Positionen am Fold-Ende werden kostenfrei zum Schluss bewertet und fehlen in der Trade-Statistik;
  Stops sowie abgelehnte/stornierte Orders gehen bei der Verkettung verloren. Der fehlende Abstand zwischen Train und Test
  gehört zu Phase 2 und ist kein Fund.
- **Erwartung:** Kennzahlen nach Kosten, vollständig.

### F19 – niedrig – Schwache oder fehlende Tests
- `test_no_silently_swallowed_errors` erkennt nur nacktes `except` und reine `pass`-Blöcke, nicht F9, F12, F15.
- Der Test für unveränderliche Tabellen ist nur für die Tabellen aus 0001 parametrisiert; der Trigger für `guard_events`
  kann fehlen, ohne dass ein Test rot wird (M16).
- Die Sperre gegen doppelte Kerzen in `engine.py:344` ist nicht eigenständig getestet (M31).
- Der Neustart-Test nutzt eine Strategie ohne Signale und nicht den `LiveRunner`.
- Tests ändern Grenzen mit `actor="test"`, was die Negativliste passiert (siehe F3).
- Der Lookahead-Test ist für `intraday_momentum` leer (0 Signale auf synthetischen Daten), `tests/test_strategies_more.py:222`.
- `tests/test_runner.py:104`: `PytestApproxDecimalToleranceWarning`.

### F20 – niedrig – Vermutungen, nicht nachgestellt
Nur aus dem Lesen des Codes, ohne Zugang zur echten Börse nicht prüfbar:
- Bitvavo-Adapter hält `_stops`/`_exchange_ids` nur im Speicher; nach einem Neustart drohen doppelte Stops und verwaiste
  Limit-Orders. Teilausführungen führen zu einer Ausnahme. API-Parameter sind ungeprüft.
- Anthropic-Anbindung: Parameter und Modellname ungeprüft; ein Rückfall-Modell widerspricht der festen Modellversion.
- Keine Sperre gegen einen zweiten Handelsprozess auf derselben Datenbank.
- Umgebung `dev` ohne `--synthetic` nutzt die echte `CcxtSource`.
- `requirements.lock` ohne Hashes; Entwicklungsabhängigkeiten im Docker-Image.

---

## Nicht geprüft

- Bitvavo- und Anthropic-Schnittstelle gegen den echten Dienst (kein Netzzugang zu Börsen, vorgegeben).
- Telegram gegen den echten Dienst; Docker-Build und Deployment nach `docs/DEPLOY.md`.
- Ob `pip-audit` im Testlauf tatsächlich eine Online-Abfrage gemacht hat.
- Nebenläufigkeit (zwei Prozesse, Wettläufe zwischen Runner und Dashboard).
- Zukunftstest für `intraday_momentum` mit Daten, die Signale auslösen.

## Tabelle aller Funde

| ID | Schwere | Stelle | Kurzbeschreibung |
|---|---|---|---|
| F1 | hoch | `trading/engine.py:330`, `trading/risk/manager.py:185` | Fehlgeschlagener Verkauf wird nie wiederholt; Verbindungsfehler blockiert Verkäufe |
| F2 | hoch | `research/engine.py:255`, `:165` | Backtest bricht mit `LookaheadError` ab, wenn der Stop auf der Einstiegskerze auslöst |
| F3 | mittel | `trading/risk/config.py:109–134`, `risk/limits.py:23`, `README.md` | Risikokonfiguration B nicht angeschlossen, README meldet sie als wirksam |
| F4 | mittel | `core/db.py:150` | `db upgrade` migriert vor der Umgebungsprüfung |
| F5 | mittel | `trading/engine.py:476`, `:419` | Limit-Orders nur in der DB storniert, kein `executor.cancel` |
| F6 | mittel | `trading/engine.py:509–512`, `exchange/paper.py:84` | Paper-Limit-Käufe überziehen die Sleeve-Kasse |
| F7 | mittel | `trading/engine.py:281–296`, `:564` | Staubreste summieren sich, Abgleich hält den Handel an |
| F8 | mittel | `trading/engine.py`, `risk/limits.py`, `exchange/paper.py` | Konto-ID-Filter ungetestet (M12–M15), teils nicht vorhanden |
| F9 | niedrig | `trading/runner.py:162–194` | Fehlende Kerze eines Marktes still übersprungen |
| F10 | niedrig | `trading/engine.py:189` | Marktphase mit wechselndem Referenzmarkt |
| F11 | niedrig | `trading/engine.py:457–476` | Neustart storniert/verschiebt offene Orders, doppelte Signalzeilen |
| F12 | niedrig | `apps/dashboard/app.py:279`, `:131`, `:299`, `:319` | `/health` ohne Anmeldung, Schreibzugriff, CSRF ungetestet, 500 ohne Protokoll |
| F13 | niedrig | `trading/engine.py:281`, `intelligence/agents/llm.py` | Float im Geldpfad |
| F14 | niedrig | `cfg.get(key, default)`, ca. 28 Stellen | Stille Konfigurations-Defaults |
| F15 | niedrig | `trading/runner.py:214–215` | DB-Verbindungsverlust beendet den Prozess ohne Alarm |
| F16 | niedrig | `research/jobs.py:55`, `apps/cli.py` | Research/Status mit Schreibzugriffen, Agenten nicht technisch getrennt |
| F17 | niedrig | `intelligence/dataset.py:115–149` | Holdout vor dem Laden verbraucht, über Wrapper-Namen mehrfach nutzbar |
| F18 | niedrig | `research/walkforward.py` | Fold-Ende kostenfrei, Stops fehlen in der Verkettung |
| F19 | niedrig | `tests/` | Schwache/fehlende Tests (M16, M31, leerer Lookahead-Test u. a.) |
| F20 | niedrig (Vermutung) | `trading/exchange/bitvavo.py` u. a. | Nicht nachgestellte Risiken im Live-Adapter und Umfeld |
