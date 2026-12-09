# Nachprüfung zu REVIEW.md (F1–F20)

Geprüft am 2026-12-09 gegen Commit `d42a606`. Unabhängiger Prüfer, kein Code unter `src/` oder `tests/` geändert, nichts committet.
Skripte und Ergebnisse: `/tmp/claude-0/s/999930087801/scratchpad/review2/`
(`p3_future.py`, `p5_engine.py`, `p5_misc.py`, `p5_runner.py` = angepasste Skripte der ersten Prüfung; `n1.py`–`n5.py`, `n3_step.py` = neue
Szenarien; `mut.py` = Mutationen in einer Arbeitskopie `kopie/`, Ergebnisse in `mut_result.jsonl` und `mut_full.txt`).

## Kurzfassung

- Testsuite: 299 Tests grün (ein Lauf, Exit 0).
- 14 Funde behoben, 6 teilweise, 0 unverändert offen.
- Mutationen: 42 in der Arbeitskopie. 31 erkennt schon `tests/test_review_phase0.py`, 6 weitere die ganze Suite. 5 überleben die ganze
  Suite, davon ist eine belanglos (F1c) und vier sind echte Testlücken (siehe N10).
- 10 neue Funde: 2 mittel, 8 niedrig. Der wichtigste: Migration 0003 bucht auf einer bestehenden Paper-Datenbank das Startkapital ein
  zweites Mal ein, der Bot hält danach an (N1).

## Status je Fund

„Nachgestellt" heißt: selbst ausgeführt. „Gelesen" heißt: nur am Code geprüft.

| Fund | Status | Beleg |
|---|---|---|
| F1 | behoben | Nachgestellt (`p5_engine.py` A, B): gescheiterter Verkauf bleibt `new`, wird zur nächsten Kerze gefüllt; Verkauf bei `connection_ok=False` geht durch. Mutationen F1a, F1b erkannt. Rest siehe N5 |
| F2 | behoben | Nachgestellt (`p3_future.py`): alle Varianten mit Stop laufen ohne `LookaheadError`, 0 Abweichungen. Mutation erkannt |
| F3 | behoben | Nachgestellt (`p5_misc.py` K): `set_limit` lehnt `research-agent` ab, `current()` verwirft Zeile von `agent`. README sagt jetzt, dass B noch nicht durchgesetzt wird. Mutationen F3, F3b erkannt. Durchsetzung selbst fehlt weiter (zulässig, ab Phase 3) |
| F4 | behoben | Nachgestellt (`p5_misc.py` J): live-DB auf 0001 bleibt nach `upgrade(url, 'dev')` auf 0001. Mutation erkannt |
| F5 | behoben | Nachgestellt (`p5_misc.py` G): 2 Limits, 2 `cancel`-Aufrufe. Mutationen F5a, F5b erkannt. Folgefehler siehe N4 |
| F6 | teilweise | Kein Überziehen mehr (`p5_engine.py` F, `p5_misc.py` H: Kasse 0; Mutationen F6, F6b erkannt). Die Erwartung „Paper entspricht dem Backtest" ist aber neu verletzt, siehe N2 |
| F7 | behoben | Nachgestellt (`p5_engine.py` D): 399 Runden, kein Halt, Abgleich leer. Mutationen F7a, F7b erkannt |
| F8 | teilweise | Filter wirken, `kv` ist je Konto, Signale tragen die Konto-ID (Mutationen F8a, c–j erkannt). Aber: M13 (Konto-Filter bei offenen Orders, `engine.py:177`) überlebt weiterhin die ganze Suite, und die Migration dazu hat einen Fehler (N1) |
| F9 | behoben | Nachgestellt (`p5_runner.py` 4): `data_gap` im Protokoll, eine Meldung, eine Entwarnung. Mutation erkannt. Rest siehe N8 |
| F10 | behoben | Nachgestellt (`p5_engine.py` E): Phase bleibt „seitwaerts", kein Sprung auf „chaos". Mutation erkannt |
| F11 | teilweise | Limit-Order überlebt den Neustart, Fill 110 wie im Backtest, keine doppelten Signale (`p5_runner.py` 1, 3; Mutationen F11a–c erkannt). Offen: Absturz zwischen `on_close` und `on_open` – die Market-Order wird weiterhin eine Kerze später ausgeführt (`p5_runner.py` 2: Fill 112,0896 am Tag 3 statt 110,088 am Tag 2), siehe N3 |
| F12 | behoben | Mutationen F12a–e (CSRF, `/health` ohne Prüfung, beliebiges Token, ohne eingerichtetes Token offen, Schreibzugriff) alle von `tests/test_dashboard.py` erkannt. Konto des Benutzers und Protokoll bei 500: gelesen |
| F13 | behoben | Gelesen: `engine.py:347–348` und `llm.py` rechnen in Decimal, AST-Test um Potenzen erweitert. Nicht mutiert |
| F14 | behoben | Nachgestellt: alle 28 `require`-Schlüssel sind in dev, paper und live vorhanden; kein `cfg.get(x, ersatz)` mehr. Rest: `limits.py:81–84` überspringt fehlende optionale Grenzen (`exchange_stop_pct`) weiter still |
| F15 | behoben | Nachgestellt (`p5_runner.py` 5): Alarm ohne Datenbank, dann Ende. Mutation erkannt. Nebenwirkung siehe N9 |
| F16 | teilweise | Status und Research legen nichts mehr an, Engine `read_only` kann nicht handeln (Mutation erkannt). Offen und in DECISIONS #169/#156 auch so benannt: der Abgleich schreibt weiter `flagged` in `sleeves`, Agenten teilen die Datenbankverbindung |
| F17 | behoben | Mutationen F17a–c erkannt. Gelesen: globale Grenze in `meta` unverändert (nicht begründet); Altzeilen mit Wrapper-Namen in `holdout_usage` werden von `used_by` nicht mehr gefunden |
| F18 | behoben | Gelesen und direkter Test der Liquidation. Aber: die Verdrahtung in `walk_forward` ist ungetestet (Mutation „ohne `liquidate_at_end`" überlebt die ganze Suite), siehe N10 |
| F19 | teilweise | Behoben: Trigger aller 8 Tabellen, doppelte Kerze (M31 erkannt), `intraday_momentum` liefert Signale, Akteur `admin`. Offen: kein Neustart-Test über den `LiveRunner` (genau dort liegt N3); M13 weiter unerkannt |
| F20 | teilweise | Sperre gegen zweiten Prozess (Mutation erkannt), kein Ersatzmodell (gelesen). Bitvavo-Adapter und Lockfile-Hashes laut DECISIONS #173 bewusst offen |

## Neue Funde

### N1 – mittel – Migration 0003 führt zu doppeltem Paper-Startkapital und Halt (nachgestellt)
- **Stelle:** `src/trady/core/migrations/versions/0003_kv_je_konto.py:20–24`, `src/trady/trading/setup.py:74–76`.
- **Beschreibung:** Der alte Schlüssel heißt `paper_funded:1`. Die Migration setzt nur seine Konto-ID, der neue Code sucht aber
  `paper_funded`. Er findet nichts und bucht das Startkapital erneut ein. Der Abgleich beim Start meldet
  „EUR: Bot 1000, Boerse 2000" und hält an. Das Docker-`CMD` führt `trady db upgrade && trady paper` automatisch aus.
  Ebenso bleibt `learning:last:1:paper` auf Konto 0 und wird nicht mehr gefunden (Wochenbericht beginnt neu).
- **Nachstellung:** `n3.py` – Datenbank mit dem Code von `HEAD~1` einrichten, dann mit `HEAD` `db.upgrade()` und `build_paper()`.
- Kein Test prüft die Datenübernahme der Migration (Mutation M0003 überlebt die ganze Suite).

### N2 – mittel – Limit-Kauf wird storniert, sobald die Kasse vorübergehend leer ist (nachgestellt)
- **Stelle:** `src/trady/trading/engine.py:465–471`.
- **Beschreibung:** Die Kappung läuft bei jeder Kerze vor der Prüfung, ob das Limit überhaupt erreicht wurde. Ist die Kasse gerade
  leer, wird die Order mit „kein Guthaben mehr" storniert. Der Backtest prüft die Kasse erst bei der Ausführung
  (`research/engine.py:186–190`) und lässt die Order bis dahin stehen.
- **Nachstellung:** `n1.py` A – Limit-Kauf BTC (TTL 5) und Market-Kauf ETH in derselben Kerze, ETH wird wieder verkauft, danach fällt
  BTC durch das Limit. Paper: kein BTC-Kauf, Endwert 993,42. Backtest: BTC-Kauf zu 90, Endwert 1047,04.

### N3 – niedrig – Absturz zwischen Kerzenschluss und Ausführung: Order eine Kerze zu spät (nachgestellt, Rest von F11)
- **Stelle:** `src/trady/trading/runner.py:175–211` (kein `on_open` nach dem Neustart, solange keine neue Kerze schließt).
- **Nachstellung:** `p5_runner.py` 2, siehe F11. DECISIONS #164 nennt „Neustart ohne Verhaltensänderung", das gilt für diesen Fall nicht.

### N4 – niedrig – Nach gescheiterter Stornierung und Freigabe gilt die alte Order weiter (nachgestellt)
- **Stelle:** `src/trady/trading/engine.py:576–578`, `:708–713`.
- **Beschreibung:** Scheitert die Stornierung, ist das neue Signal schon gespeichert und das Ziel im Tracker gesetzt, die neue Order
  entsteht aber nie. Nach `resume` bleibt die alte Order offen und kann füllen.
- **Nachstellung:** `n5.py` – Ziel 100 % (Limit), dann 10 %; Stornierung scheitert, Halt, Freigabe: die alte Order füllt, Position 100 %
  statt 10 %.

### N5 – niedrig – Verkauf, der an Mindestgröße oder Mindestwert scheitert, wird nie wiederholt (nachgestellt, Rest von F1)
- **Stelle:** `src/trady/trading/engine.py:400–402` (`OrderInvalid` → `rejected`), ebenso `:410–412`.
- **Nachstellung:** `n2.py` – Mindestwert 5 EUR, Kurs bricht ein, Verkaufssignal: Order `rejected`, eine Meldung, Position bleibt
  offen, auch nachdem der Kurs wieder bei 100 steht. Im Paper-Betrieb mit Standardwerten (Mindestwert 0) tritt das nicht auf.

### N6 – niedrig – Börsenfehler bei der Limit-Prüfung: falsche Meldung, Order läuft nie ab (nachgestellt)
- **Stelle:** `src/trady/trading/engine.py:474–478`, `:252–259`.
- **Beschreibung:** Auch ein Limit-KAUF wird als „Verkauf gescheitert, wird wiederholt" gemeldet, bei jeder Kerze erneut (7 Meldungen
  in 7 Kerzen). Die Laufzeit (`ttl`) wird in diesem Zweig nicht verringert. Der Zweig ist ungetestet (Mutation F1d überlebt).
- **Nachstellung:** `n1.py` D.

### N7 – niedrig – Zieländerung während der Notabschaltung: Verhalten hängt vom Neustart ab (nachgestellt)
- **Stelle:** `src/trady/trading/engine.py:443–444` (Signal wird nicht gespeichert) gegen `:109–116` (Ziele aus `signals`).
- **Nachstellung:** `n1.py` E – Ziel wird während der Notabschaltung 100 %. Nach Freigabe ohne Neustart: kein Kauf. Mit Neustart: Kauf.

### N8 – niedrig – Fehlt eine Kerze für alle Märkte, bleibt das still; verspätete Kerzen gehen verloren (nachgestellt)
- **Stelle:** `src/trady/trading/runner.py:200–202` (Lücken nur je vorhandenem Zeitstempel), `:178–185`.
- **Nachstellung:** `n4.py` G1 (ganze Stunde fehlt: 0 `data_gap`, keine Meldung), G2 (verspätete ETH-Kerze wird weder gespeichert
  noch der Strategie gezeigt, obwohl „Datenlücke beendet" gemeldet wird).

### N9 – niedrig – Jeder `OperationalError` gilt als Verbindungsverlust und beendet den Bot (nachgestellt)
- **Stelle:** `src/trady/core/db.py:33`, `src/trady/trading/runner.py:247–251`.
- **Beschreibung:** Auch Abfrage-Abbruch, Deadlock und Serialisierungsfehler sind `OperationalError`. Der Bot meldet dann
  „Datenbank nicht erreichbar" und endet. Der Kommentar verlässt sich auf einen Neustart durch das Betriebssystem; in
  `docs/DEPLOY.md` und im `Dockerfile` steht dazu nichts.
- **Nachstellung:** `n4.py` G3 mit `QueryCanceled`.

### N10 – niedrig – Testlücken trotz neuer Tests (nachgestellt per Mutation, ganze Suite)
- Konto-Filter bei offenen Orders entfernt (`engine.py:177`, M13 aus REVIEW.md): grün. Der Zwei-Konten-Test
  (`tests/test_review_phase0.py:224`) hat nie gleichzeitig offene Orders beider Konten.
- `liquidate_at_end` in `walkforward.py:199` entfernt: grün.
- Wiederholung nach Börsenfehler in `_check_limits` entfernt (`engine.py:477`): grün.
- Datenübernahme in Migration 0003 abgeschaltet: grün.

## Dokumentation

- `docs/BAUPLAN-AENDERUNGEN.md:14–15`: „alle 20 Funde wurden im Code behoben". Das stimmt nicht: DECISIONS #173 lässt Teile von F20
  bewusst offen, #169 und #156 Teile von F16, und F6, F8, F11 sind nur teilweise behoben (siehe oben). Auch die Commit-Nachricht sagt „behoben (F1-F20)".
- DECISIONS #164 („Neustart ohne Verhaltensänderung") und #159 („wie im Backtest") gehen weiter als der Code (N3, N7, N2).
- `tests/test_review_phase0.py:3`: „Jeder Test … war vor der Korrektur rot" – nicht geprüft und für die Trigger-Tests unwahrscheinlich.
- `docs/DEPLOY.md` Schritt 3 nennt `TRADY_HEALTH_TOKEN` nicht bei den Secrets; kein Hinweis zum Upgrade einer bestehenden Datenbank.
- README und `risk/config.py` stellen den Stand der Risikokonfiguration B jetzt richtig dar.

## Nicht geprüft

- Bitvavo, Anthropic und Telegram gegen den echten Dienst; Docker-Build und Deployment.
- Sperre mit zwei echten Prozessen und Wettläufe (z. B. zwei gleichzeitige Starts vor der Sperre: `build_paper` schreibt vor `_lock`).
  Nur vermutet, nicht nachgestellt.
- Reihenfolge der WHERE-Bedingungen in Migration 0003 (Umwandlung in `bigint` vor dem Muster): im Versuch ohne Fehler, laut
  PostgreSQL aber nicht zugesichert. Nur vermutet.
- F13 per Mutation; ob Umgebung `dev` ohne `--synthetic` weiter die echte Datenquelle nutzt (F20).
- Ob die neuen Tests vor der Korrektur rot waren.
