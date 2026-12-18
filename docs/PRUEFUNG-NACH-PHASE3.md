# Prüfung in zwei Teilen (Vorgabe vom 10.12.2026)

Die unabhängige Vollprüfung läuft in zwei getrennten Teilen:

1. **Phase 3**: Stand bis einschließlich Commit `8ccb307` („Phase 3, Schritt 6b und 6c fertig“).
2. **Alles danach**: die Commits in der Liste unten (Phase 4, nur Teile ohne Order-Weg).

Vollständig und maßgeblich ist immer `git log --oneline 8ccb307..HEAD`. Die Liste unten wird bei jedem Commit
nachgeführt: der jeweils neueste Commit steht erst im nächsten, weil ein Commit seine eigene Kennung nicht kennt.

## Regeln bis zur bestandenen Vollprüfung von Phase 3

- Paper Trading wird nicht gestartet, die 6-Wochen-Frist beginnt nicht. Technisch: `trady paper` startet außerhalb
  von `dev` nur nach `trady paper-release --actor admin --reason …` (nur ein Mensch, mit Grund, im Protokoll). Das
  Docker-Image startet von sich aus nur `trady db upgrade`.
- Der Bitvavo-Adapter bleibt gesperrt.
- Keine Änderungen an Risk Manager (`trading/risk/rules.py`, `trading/risk/config.py`), Portfolio Manager
  (`trading/portfolio.py`), Order State Manager (`trading/osm.py`) und Notabschaltung (`trading/killswitch.py`),
  außer den erlaubten unten. `tests/test_cli.py::test_protected_modules_are_unchanged_since_phase3_build` hält
  für jede dieser Dateien die Prüfsumme des erlaubten Stands fest und schlägt bei jeder anderen Änderung an.
- Erlaubt in Phase 4: Server-Einrichtung und Datenaufzeichnung, Dashboard (nur lesend), Agenten im Schattenmodus.
- Die Research-Funktion läuft im Rahmen ihres Monatsbudgets weiter.

## Erlaubte Änderungen an den geschützten Modulen (Vorgabe vom 10.12.2026)

Nur die Entscheidungen 1 (Höchstanteile) und 3 (Swing-Topf) sowie a) (gemeinsame Größenfunktion für Backtest und
Order-Weg) und b) (Fehlerbremse im Order State Manager). Alle stehen in `docs/BAUPLAN-AENDERUNGEN.md`.

| Punkt | Datei | Änderung | Stand |
|---|---|---|---|
| 1 | – | Keine Code-Änderung nötig: der Portfolio Manager misst schon am Positionswert, die Werte stehen in der Konfiguration | erledigt |
| 3 | – | Keine Code-Änderung nötig: der Swing-Topf war schon 70 % (Konfiguration) | erledigt |
| b) | `trading/osm.py` | Fehlerbremse (10 Orders je 60 s, Pause und Meldung, Stops und Glattstellung nie blockiert), höchstens ein aktiver Stop je Position, offene Verkäufe nie über der gehaltenen Menge | erledigt, Tests in `tests/test_osm.py` |
| a) | `core/sizing.py` (neu), `trading/risk/rules.py`, `trading/portfolio.py`, dazu `research/engine.py` | Eine Größenfunktion für Backtest und Order-Weg (Risiko, Grenzen, Höchstanteile, Abrundung), Engine-Version 2, exakter Vergleich Paper gegen Backtest, eigene Toleranz nur bei verspäteter Kerze. `core/sizing.py` ist seitdem ebenfalls durch die Prüfsumme geschützt | erledigt, Tests siehe `docs/BAUPLAN-AENDERUNGEN.md` (10.12.2026, Engine-Version 2) |

## Zusätzlicher Auftrag an den Prüfer (Vorgabe vom 10.12.2026)

- Volle Suite auf einem frischen Checkout des letzten Commits ausführen, nicht im Arbeitsverzeichnis.
- DECISIONS.md 236 gegen die Korrektur N7 prüfen (im Auftrag irrtümlich N6 genannt) (Klarstellung in `docs/BAUPLAN-AENDERUNGEN.md`, 10.12.2026).
- Den Test aus a) prüfen (exakter Vergleich Paper gegen Backtest, eigene Toleranz nur bei verspäteter Kerze).
- Prüfen, ob durch den Wegfall der alten Grenzen (Kurssprung, Volatilitätsziel, Orders je Minute, Gesamtverlust
  30 %) eine Schutzlücke entstanden ist.
- P2-N10 wie vereinbart.

Die Vollprüfung startet erst auf Anweisung des Nutzers (nach Samstag 19 Uhr, mit Fable).

## Commits seit 8ccb307

| Commit | Inhalt | Berührt den Order-Weg? |
|---|---|---|
| `a8e8d8b` | Sperre für den Paper-Start (`trady paper-release`), Image startet nur `db upgrade`, diese Liste | nein: nur Kommandozeile, Dockerfile, Doku |
| `fc87b12` | b) Fehlerbremse im Order State Manager, ein Stop je Position, Verkäufe nie über dem Bestand | ja: `trading/osm.py` (erlaubte Änderung b) |
| `8888061` | c) Konto nur für Trady; Einträge zu den Entscheidungen 1 bis 4; Prüfsummen-Test für die geschützten Module; diese Liste | nein: Doku, Tests, Konfigurationskommentare |
| `a4874a7`, `2a59fac`, `2778d25`, `6017708` | a) Zwischenstände: gemeinsame Größenfunktion, Engine-Version 2, exakter Vergleich Paper gegen Backtest, Neurechnung der Swing-Strategien aus Phase 2, Tests, Prüfsummen | ja: `core/sizing.py`, `trading/risk/rules.py`, `trading/portfolio.py`, `trading/engine.py`, `trading/setup.py`, `research/engine.py`, `research/compare.py`, `research/runs.py`, `research/controls.py` (erlaubte Änderung a) |
| `c3d3c35` | a) abgeschlossen: volle Suite grün bis auf das Abhängigkeits-Audit | nein: nur diese Liste |
| `ca76135` | orjson (über ccxt) aus den Abhängigkeiten genommen: neue Schwachstellen ohne reparierte Version (DECISIONS.md 238) | nein: Abhängigkeiten, Lock-Dateien |
| `c4aacc9` | DECISIONS 239: Richtung nach der Neurechnung (Entscheidung des Nutzers) | nein: nur Doku |
| `ab0675a` | P4-2: Lebenszeichen je Dienst (Spread-Messung, Kerzen, Research, Sicherung), Wächter prüft alle Dienste, `/health` mit Diensten (DECISIONS.md 240) | nein: `core/heartbeat.py`, Kommandozeile, Dashboard `/health`, `research/jobs.py`, Konfiguration `[monitoring.services]` |
| `140c2fc` | P4-3: tägliche verschlüsselte Sicherung mit Wiederherstellungsprobe bei jedem Lauf (`trady backup`, `backup-restore`, `backup-key`), `pg_dump` 16 im Image, `cryptography` direkt gepinnt, Kostenwert `[operations]` für P4-4 (DECISIONS.md 241) | nein: `core/backup.py`, Kommandozeile, Dockerfile, Konfiguration, Abhängigkeiten |
| `d024fad` | P4-4: Dashboard V1 in fünf Seiten (Übersicht, Strategien mit Register, Risiko-Zentrum, Journal, Infrastruktur), weitere Bereiche nur in der Navigation; Ergebnis vor und nach Betriebskosten (DECISIONS.md 242) | nein: nur `apps/dashboard`, liest die Tabellen von Risk Manager und Notabschaltung, schreibt nichts |
| `b7618f2` | P4-5 Zwischenstand: Agenten in eigenem Faden | nein: Verdrahtung der Agenten in `trading/setup.py`, `intelligence/agents/service.py` |
| `07fb7f4` | P4-5: Agenten im Schattenmodus abgesichert: eigener Faden mit eigener Verbindung, Zeitgrenze 60 s, jeder Aufruf vollständig protokolliert (Migration 0010), Monatsbudget 10 USD für alle KI-Kosten, jeder Agent einzeln schaltbar (DECISIONS.md 243) | nein: Agenten, Kommandozeile (Critic-Budget), Schema `agent_costs` |
| `e6034e4` | Zeitgrenze der Agenten ohne float (Regel: keine Gleitkommazahlen in Geld-Modulen) | nein |
| `e56be7b` | Generalprobe, Werkzeug: ganzer Paper-Betrieb im Zeitraffer auf gespeicherten Kerzen mit Störfällen, Vergleich jedes Trades mit dem Backtest (`apps/rehearsal.py`, `scripts/generalprobe.py`, Test) | nein: benutzt `build_paper` unverändert, liest Kerzen über die Research-Sperre |
| `965951b` | Generalprobe: Kerzen nur lesend aus der Quelle (älterer Schema-Stand der Phase-2-Daten), strengste Holdout-Grenze | nein |
| `104a7e0` | Generalprobe: abgebrochener Durchlauf wird Befund, Neustart wie Docker, nach drei Abbrüchen in Folge geordnetes Ende mit Teilbericht | nein |
| `954c870` | Generalprobe: Auswertung auch nach Neustart-Schleife (Nur-Lese-Sicht), Stops je Position, Rundung in der letzten Stelle eigens gezählt, Ende der Probe im Vergleich, Plan und Name im Skript | nein |
| `314999d` | Generalprobe: Abstand des Durchlaufs zum Kerzenschluss einstellbar (`--tick-offset`) | nein |
| `3519dc4` | Generalprobe: Bericht `docs/GENERALPROBE.md` (drei Läufe, vier Befunde am Order-Weg und an den Risikogrenzen als Vorschläge), DECISIONS 244 | nein: nur Doku |
| `a4e5822` | Agenten auf dem kleinen Modell, Critic mit eigener Einstellung auf dem größeren, zweite Preisstufe für lange Prompts im Kostenprotokoll (DECISIONS.md 245) | nein: Agenten, Konfiguration, Kommandozeile (Critic) |
| `fbe965d` | Bericht der unabhängigen Prüfung Teil 1, Runde 1 (`REVIEW-PHASE3.md`, Belege in `docs/belege-phase3/`): nicht bestanden, 3 hoch, 10 mittel | nein: nur Bericht und Belege |
| `19a6780` | Korrektur P3-F01 (Generalprobe Befund 1): Stop- und Limit-Füllung der Paper-Börse nie vor der Order; eine nicht buchbare Ausführung pausiert und meldet, statt den Bot lahmzulegen | ja: `trading/exchange/paper_venue.py`, `exchange/simulated.py`, `trading/engine.py` (keine der geschützten Dateien), Tests in `tests/test_review_phase3.py` |
| `e4bb46d` | Korrektur P3-F11 (Generalprobe Befund 2): Neustart wärmt jede Strategie ab demselben Punkt auf wie bei ihrem ersten Start; gespeicherte Kerzen werden nicht neu geholt | ja: `trading/runner.py`, `trading/engine.py` (keine der geschützten Dateien), Tests in `tests/test_review_phase3.py` |
| `df61215` | Bericht der unabhängigen Prüfung Teil 2, Runde 1 (`REVIEW-TEIL2.md`, Belege in `docs/belege-teil2/`): nicht bestanden, 3 mittel (Wächter, Sicherung, Generalprobe); Korrekturen P3-F01 und P3-F11 an der Ursache bestätigt | nein: nur Bericht und Belege |
| `7995020` | Korrektur T2-F01: Wächter wiederholt eine nicht zugestellte Meldung, startet nicht ohne Telegram, überlebt einen Ausfall der Datenbank | nein: `core/heartbeat.py`, Kommandozeile |
| `67d0a75` | Korrektur T2-F02: `trady backup` protokolliert und meldet jeden Fehler, Text ohne Passwort | nein: Kommandozeile |
| `e093272` | Korrektur T2-F03: Generalprobe erklärt eine Abweichung nur noch durch Ablehnung zur selben Kerze oder durch eine Ausführung in der Ausfallzeit; verspätete Kerze ohne Fenster; offene Positionen am Ende verglichen; mit einer Strategie allein auch die Menge exakt (`--strategy`) | nein: `apps/rehearsal.py`, Skript, Tests |
| `6331793` | Tests für die drei Lücken aus Teil 2 (Reihenfolge der Buchungen je Position, Startpunkt je Strategie, kein erneutes Abholen alter Kerzen); Fundnummer N7 statt N6 berichtigt | nein: Tests und Doku |
| `7166013` | `docs/GENERALPROBE.md` nachgeführt: Stand nach der Prüfung, neue Vergleichsregel, Lauf D (ganzes Jahr mit 30 s Abstand nach den Korrekturen, kein Abbruch, kein Befund) | nein: nur Doku |
| `38539c8` | Nachprüfung Teil 2, Runde 2 (`REVIEW-TEIL2-NACHPRUEFUNG.md`, Belege in `docs/belege-teil2/runde2/`): **bestanden**, T2-F01 bis F03 an der Ursache behoben, 801 von 801 Tests grün, sechs Notizen niedrig (T2-N01 bis N06) | nein: nur Bericht und Belege |
| `ec4c456` | Korrektur P3-F02: Unbekannte Orders werden in jedem Durchlauf und im regelmäßigen Abgleich geklärt, die Position bekommt sofort wieder ihren Stop | ja: `trading/engine.py` (nicht geschützt) |
| `c8ed095` | Korrektur P3-F03: jede abgelehnte Order gemeldet und protokolliert; abgelehnter Stop → Alarm, Pause, Position zum Markt verkauft | ja: `trading/osm.py` (Freigabe vom 17.12.2026), `trading/engine.py` |
| `a29e72a` | Korrektur P3-F05: wartender Einstieg verfällt nach der Frist für veraltete Daten; jedes Stopp-Kennzeichen verwirft wartende Einstiege | ja: `trading/osm.py` (Freigabe vom 17.12.2026), `trading/engine.py` |
| `007c358` | Korrektur P3-F06: Verkauf für eine schon durch den Stop geschlossene Position entfällt ohne Pause; echte Überdeckung pausiert weiter | ja: `trading/osm.py` (Freigabe vom 17.12.2026) |
| `9543a3f` | Korrektur P3-F07: Fehlerbremse zählt nur Orders, die die Börse erreicht haben | ja: `trading/osm.py` (Freigabe vom 17.12.2026) |
| `f040aa0` | Korrektur P3-F08: Stopp-Kennzeichen wird nur angehoben; eine laufende Glattstellung wird nicht auf Pause gesenkt | ja: `trading/osm.py` (Freigabe vom 17.12.2026) |
| `0bce431` | Korrektur P3-F09: Glattstellung gibt das Stornieren nach 20 Runden mit Alarm auf und verkauft die Bestände trotzdem; Schritt nur „ok“, wenn wirklich storniert | ja: `trading/killswitch.py` (Freigabe vom 17.12.2026) |
| `2da9533` | Korrektur P3-F10: eine Order gilt erst als ausgeführt, wenn jede Ausführung abgerechnet und gebucht ist | ja: `trading/osm.py` (Freigabe vom 17.12.2026) |
| `31d5aa4` | Korrektur P3-F04: der Stop wird ersetzt, wenn Menge oder Stop-Kurs der Position abweichen (Limit-Einstieg in Teilen) | ja: `trading/engine.py` (nicht geschützt) |
| `39d1940` | Korrektur P3-F12: Vergleichstests mit 30 s Abstand für alle drei Strategien, mit Kurslücke, Stop in der Einstiegskerze und Limit-Einstieg; täglicher Abgleich vergleicht die Zahl der Trades. Neuer offener Punkt: Limit-Ausstieg | nein: Tests, `research/compare.py`, Doku |
| `ae2c7f0` | Korrektur P3-F13: Kurssprung-Schutz, eine Funktion für Backtest und Order-Weg, Engine-Version 3 (Entscheidung des Nutzers vom 17.12.2026); DECISIONS 246 für alle Korrekturen | ja: `core/sizing.py` (Entscheidung zu P3-F13), `trading/engine.py`, `research/engine.py`, `trading/setup.py` |
| `137a776` | Neurechnung der Swing-Strategien mit Engine-Version 3, alt und neu nebeneinander (`docs/PHASE2-ERGEBNISSE.md`, `scripts/phase2_engine3_vergleich.py`); nichts gespeichert, kein Statuswechsel | nein: Skript und Doku |
| `3d1f12c` | Befund 3 der Generalprobe: Pausen melden sich mit Grund und Stand, Drawdown-Pause endet nur durch `trady resume` (tägliche Erinnerung), Ausstiege und Stops laufen in jeder Pause (Klarstellung vom 17.12.2026, DECISIONS 247) | ja: `trading/risk/rules.py`, `trading/osm.py` (Entscheidung zu Befund 3), `trading/engine.py`, Kommandozeile |
| `2fd62a7` | Befund 4 der Generalprobe: Guthaben über dem Börsenlimit als tägliche Info mit Betrag zum Abheben, kein Alarm, keine Pause (Entscheidung vom 17.12.2026) | ja: `trading/engine.py` (nicht geschützt) |
| `041b678` | Ergänzung zu P3-F03: ein gescheiterter Schutzverkauf wird je Kerze wiederholt und eigens gemeldet | ja: `trading/engine.py` (nicht geschützt) |
| `0fbea96` | Generalprobe Lauf E nach allen Korrekturen (kein Abbruch, kein Befund), `docs/GENERALPROBE.md`; Meldung des Kurssprung-Schutzes mit zwei Nachkommastellen; Stand der Prüfung | nur der Meldungstext in `core/sizing.py` |
| `b8d2c15` | Nachprüfung Teil 1, Runde 2 (`REVIEW-PHASE3-NACHPRUEFUNG.md`, Belege in `docs/belege-phase3/runde2/`): **nicht bestanden**; alle 13 Funde behoben, neu offen P3-N02 (hoch), P3-N01 (mittel), Limit-Ausstieg (mittel, ruhend) | nein: nur Bericht und Belege |
| `bd53114` | Korrektur P3-N02: je Markt höchstens eine wartende Verkaufsorder der Glattstellung; nach bestätigter Glattstellung und bei Freigabe werden wartende Verkaufsorders der Notabschaltung und Stops ohne Position verworfen | ja: `trading/osm.py`, `trading/killswitch.py` (Freigabe vom 18.12.2026) |
| `0f34dda` | Korrektur P3-N01: ein nie angekommener Stop wird einmal neu gesetzt; erst nach dem zweiten verlorenen Versuch Alarm, Pause und Verkauf | ja: `trading/engine.py`, `trading/osm.py` (nur der Vermerk `NEVER_ARRIVED`; Freigabe vom 18.12.2026) |
| `bf2839f` | Sperre für Limit-Strategien im Order-Weg (`add_strategy`); Ausnahme zur Prüfer-Regel und Wiederholung der vollen Prüfung in Phase 5 (BAUPLAN-AENDERUNGEN, DECISIONS 248) | ja: `trading/engine.py` (nicht geschützt) |
| `8187e21` | Ergänzung zu P3-N02: ein durch die Freigabe verworfener Schutzverkauf wird nicht als gescheitert gemeldet | ja: `trading/engine.py` (nicht geschützt) |
| `110096d` | Prüfung Teil 1, Runde 3 (`REVIEW-PHASE3-RUNDE3.md`, Belege in `docs/belege-phase3/runde3/`): **nicht bestanden**; drei Punkte behoben, neu offen P3-R3-01 (mittel) | nein: nur Bericht und Belege |
| (dieser Commit) | Generalprobe Lauf G auf dem Endstand nach Runde 3 (kein Abbruch, kein Befund, Zahlen wie Lauf E), `docs/GENERALPROBE.md` | nein: nur Doku |

## Stand der Prüfung (18.12.2026)

| Teil | Runde 1 | Runde 2 | Stand |
|---|---|---|---|
| 1: Phase 3 (Order-Weg) | nicht bestanden: 3 hoch, 10 mittel (`REVIEW-PHASE3.md`) | **nicht bestanden** (`REVIEW-PHASE3-NACHPRUEFUNG.md`): alle 13 Funde behoben, aber zwei neue Funde offen, P3-N02 (hoch) und P3-N01 (mittel), dazu der Limit-Ausstieg (mittel, ruhend). Der Nutzer gab am 18.12.2026 eine eng begrenzte Runde 3 frei. **Runde 3: nicht bestanden** (`REVIEW-PHASE3-RUNDE3.md`): P3-N01, P3-N02 und die Sperre für Limit-Strategien sind behoben, aber die Korrektur zu P3-N02 hat einen neuen Fund erzeugt, P3-R3-01 (mittel). Es wird nicht weitergebaut; der Nutzer entscheidet | Alle 13 Funde korrigiert, je Fund ein Test, der vorher rot war, und ein eigener Commit (Freigabe vom 17.12.2026, DECISIONS.md 246). Dazu die Entscheidungen des Nutzers zu Befund 3 und 4 der Generalprobe (DECISIONS.md 247). Neu gefunden und offen: Limit-Ausstieg (`docs/OFFENE-PUNKTE.md`). |
| 2: alles seit `8ccb307` | nicht bestanden: 3 mittel (`REVIEW-TEIL2.md`) | **bestanden** (`REVIEW-TEIL2-NACHPRUEFUNG.md`) | Notizen niedrig T2-N01 bis N06 und die Liste aus Runde 1 stehen in den Berichten |

Paper Trading und der Bitvavo-Adapter bleiben gesperrt, bis Teil 1 bestanden ist und der Nutzer freigibt.
