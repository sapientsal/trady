# Betrieb auf dem Server (Hetzner + Coolify)

Stand: Paper Trading. Es wird kein echtes Geld bewegt, es braucht keinen Börsen-Schlüssel.

> **Das Börsenkonto gehört ausschließlich Trady.** Keine eigenen Coins darauf, keine Käufe oder Verkäufe von
> Hand, kein zweites Programm mit demselben Konto. Die Glattstellung liest den Bestand von der Börse und verkauft
> **alles**, was auf dem Konto liegt, auch Coins, die nicht von Trady stammen. Für eigene Anlagen ein eigenes,
> getrenntes Konto (Unterkonto) verwenden.

## Was läuft

| Dienst | Befehl | Zweck |
|---|---|---|
| Bot | `trady paper` | Dauerschleife: Kerzen holen, Strategien rechnen, virtuell handeln, Lebenszeichen schreiben |
| Dashboard | `trady dashboard --host 0.0.0.0 --port 8080` | Nur lesend: Übersicht, Strategien, Risiko-Zentrum, Journal, Infrastruktur. `/health` für den Wächter gibt es nur mit `TRADY_HEALTH_TOKEN` (mindestens 32 Zeichen, als Bearer-Token) |
| Research | `trady research-jobs` | Eigener Prozess: Abgleich Paper gegen Backtest, Vorwärtstests, Neu-Optimierung als Vorschlag. Sendet nie Orders |
| Wächter | `trady watchdog` | Alarm per Telegram, wenn ein Dienst kein Lebenszeichen mehr schreibt (Bot, Spread-Messung, Kerzen, Research, Sicherung; Höchstalter in `[monitoring.services]`). Den Bot erst nach `trady paper-release` |
| Spread-Messung | `trady record-spread --forever` | Dauerdienst: Spread und Orderbuchtiefe aller Märkte aufzeichnen (Bauplan J). Auswertung mit `trady spread-report` |
| Daten | `trady download` (täglich) | Neue Kerzen laden, die letzten 3 Tage nachtragen |
| Sicherung | `trady backup` (täglich) | Verschlüsselte Sicherung außerhalb des Servers, Wiederherstellung bei jedem Lauf geprüft (siehe unten) |

Alle Dienste nutzen dieselbe PostgreSQL-Datenbank der Umgebung `paper` (`TRADY_DATABASE_URL`).
Damit Backtest-Läufe für Freigaben zählen, bekommt das Image den Commit als `TRADY_COMMIT` und seine Kennung als `TRADY_IMAGE`.
Notabschaltung als eigenes Programm kommt in Phase 4 dazu.

## Stufe 0: Server nur für Daten (vor Phase 4)

Zweck: Spread, Orderbuchtiefe und Kerzen dauerhaft aufzeichnen und die Datensätze (Bitvavo, Kraken) ablegen.
Kein Handel, keine Börsenschlüssel, kein Telegram, kein Sprachmodell.

**Größe:** 4 CPU-Kerne, 8 GB Arbeitsspeicher, 80 GB Platte (bei Hetzner z. B. CX32), Ubuntu 24.04, Standort
Deutschland oder Finnland. Bedarf im ersten Jahr: Kerzen und Kraken-Archiv rund 10 GB, Orderbuch-Aufzeichnung
rund 15 GB, dazu Sicherungen. Derselbe Server reicht später für Paper Trading und Dashboard.

**Einrichten:**

1. Coolify auf dem Server installieren, dieses Repository als Quelle verbinden (Build mit dem `Dockerfile`).
2. PostgreSQL 16 als Dienst in Coolify, eine Datenbank für die Umgebung `paper`. Nicht nach außen öffnen.
3. Secrets für alle Dienste: `TRADY_ENV=paper`, `TRADY_DATABASE_URL=postgresql://...`. Sonst nichts.
4. Ein dauerhaftes Laufwerk (Volume) unter `/data` für die unveränderten Quelldateien.
5. Dienste aus demselben Image:

| Dienst | Befehl | Art |
|---|---|---|
| Schema | `trady db upgrade` | einmalig, vor allem anderen |
| Spread und Tiefe | `trady record-spread --forever` | Dauerdienst, Neustart-Regel „unless-stopped“ |
| Kerzen | `trady download --timeframes 1m 5m 15m 1h 1d --years 8` | geplante Aufgabe, täglich; der erste Lauf lädt die ganze Historie |
| Kraken-Archiv | `trady kraken-fetch --dest /data/kraken-archiv` (lädt und prüft die Teile), dann `trady kraken-import --zip … --sha256 … --dest /data/kraken`, danach `trady kraken-sample` | einmalig, siehe `docs/KRAKEN.md` |

6. Wächter: `trady watchdog` als Dauerdienst. Er meldet, wenn die Spread-Messung länger als 15 Minuten oder der
   Kerzen-Download länger als 26 Stunden kein Lebenszeichen schreibt. Er braucht `TELEGRAM_BOT_TOKEN` und
   `TELEGRAM_CHAT_ID` und startet ohne sie nicht (nur mit `--no-telegram`; die Alarme stehen dann allein in der
   Datenbank). Eine Meldung, die Telegram nicht annimmt, wiederholt er alle fünf Minuten, bis sie zugestellt ist.
   Fällt die Datenbank aus, meldet er direkt an Telegram und verbindet sich neu, sobald sie wieder da ist.
   Prüfen von Hand: `trady watchdog --once` (Ausgabe je Dienst „lebt“ oder „KEIN LEBENSZEICHEN“).
   Fällt der ganze Server aus, schweigt auch der Wächter: dafür `WATCHDOG_HEALTHCHECK_URL` (eigener Prüfpunkt bei
   einem externen Dienst wie healthchecks.io, den der Wächter jede Minute anpingt; nicht derselbe wie
   `HEALTHCHECK_URL` des Bots) oder ein zweiter Wächter auf einem anderen Rechner mit
   `trady watchdog --url https://…/health` (`TRADY_HEALTH_TOKEN`).
7. Ausgehende Verbindungen: nur `api.bitvavo.com`, `api.kraken.com`, `assets.kraken.com`, `api.telegram.org`. Eingehend: nur SSH
   (Schlüssel, kein Passwort) und Coolify.

Nach 7 Tagen: `trady spread-report`. Erst dann kann ein Lauf als Handelsplatz-Validierung zählen.

## Einrichten in Coolify (Paper-Betrieb, Phase 4)

1. Neues Projekt, Quelle: dieses Repository, Build mit dem `Dockerfile`.
2. PostgreSQL 16 als Dienst in Coolify anlegen, eine Datenbank nur für diese Umgebung.
3. Umgebungsvariablen als Secrets in Coolify eintragen, nie ins Repository:
   - `TRADY_ENV=paper` und `TRADY_DATABASE_URL=postgresql://...` (Pflicht, ohne sie startet nichts)
   - `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`: Meldungen und die Befehle `/stop`, `/status`
   - `ANTHROPIC_API_KEY`: Sprachmodell für die Agenten. Ohne Schlüssel geben sie kein Urteil ab, alles andere läuft
   - `HEALTHCHECK_URL` (optional): Adresse eines externen Dienstes, der Alarm schlägt, wenn der ganze Server ausfällt
4. Bot-Dienst: Befehl `trady paper`. **Erst nach bestandener Vollprüfung von Phase 3** und nur nach
   `trady paper-release --actor admin --reason "…"` (ohne diese Freigabe beendet sich `trady paper` sofort mit Hinweis;
   siehe `docs/PRUEFUNG-NACH-PHASE3.md`). Vorher einmal `trady db upgrade` (Standardbefehl des Images).
   In Coolify für jeden Dienst die Neustart-Regel „unless-stopped“ einstellen (bei reinem Docker: `--restart unless-stopped`).
   Fällt die Datenbank aus, meldet sich der Bot per Telegram und beendet sich; der Neustart kommt von dieser Regel.
   Die Stops liegen in der Zwischenzeit an der Börse.
5. Weitere Dienste aus demselben Image und mit denselben Secrets: `trady watchdog` und `trady research-jobs`.
6. Dashboard: dritter Dienst mit `trady dashboard --host 0.0.0.0 --port 8080`, in Coolify eine Domain mit HTTPS davorlegen. Einmalig im Terminal des Containers den Admin anlegen: `trady dashboard-user <name>` (fragt das Passwort ab, mindestens 12 Zeichen). Ohne HTTPS funktioniert die Anmeldung absichtlich nicht.
7. Spread-Messung und Kerzen laufen schon seit Stufe 0 (siehe oben).

Der Server braucht ausgehenden Zugriff auf `api.bitvavo.com`, `api.telegram.org`, `api.anthropic.com`, `api.alternative.me` und die Nachrichten-Feeds aus `config/default.toml`.

## Tägliche Sicherung

`trady backup` als geplante Aufgabe, täglich (z. B. 02:30 UTC), mit denselben Secrets wie die anderen Dienste und zusätzlich:

- `TRADY_BACKUP_KEY`: Schlüssel, einmal erzeugen mit `trady backup-key`. **Zweimal aufbewahren** (Coolify-Secret und
  ein Ort außerhalb des Servers, z. B. Passwort-Manager): ohne ihn ist keine Sicherung lesbar.
- `TRADY_BACKUP_DIR`: Ordner auf einem Speicher **außerhalb des Servers**, als Laufwerk in den Container eingebunden
  (z. B. eine Hetzner Storage Box über SMB/CIFS oder SSHFS). Ein Ordner auf derselben Platte zählt nicht.

Was ein Lauf tut: Zeilen zählen und sichern aus demselben Schnappschuss, verschlüsseln (AES-256-GCM), in den
Zielordner schreiben, von dort zurücklesen, in die leere Prüfdatenbank `trady_backup_verify` wiederherstellen und
jede Tabelle mit dem Manifest vergleichen. Erst danach werden Sicherungen über 14 Stück gelöscht und das
Lebenszeichen `backup` geschrieben. Jeder Fehler: Alarm per Telegram und Eintrag `backup_failed`. Bleibt die
Sicherung länger als 26 Stunden aus, meldet sich der Wächter.

Der Datenbank-Benutzer braucht dafür das Recht `CREATEDB` (für die Prüfdatenbank). Das Image bringt `pg_dump`
und `pg_restore` 16 mit; passen sie nicht zur Hauptversion des Servers, bricht die Sicherung mit Meldung ab.

**Wiederherstellen** (Server verloren oder Datenbank kaputt):

1. Alle Dienste anhalten. Neue, **leere** Datenbank anlegen (PostgreSQL 16).
2. `TRADY_RESTORE_URL=postgresql://…/neue_db trady backup-restore /pfad/trady-paper-<zeit>.dump.enc`
   (mit `TRADY_BACKUP_KEY`). Eine Datenbank mit Tabellen wird nie überschrieben.
3. Der Befehl prüft Prüfsumme, Entschlüsselung und jede Zeilenzahl gegen das Manifest.
4. `TRADY_DATABASE_URL` aller Dienste auf die neue Datenbank stellen, `trady db upgrade`, dann die Dienste starten.
   Der Bot gleicht beim Start seine Buchführung mit dem Konto ab (die Börse ist die Wahrheit).

## Bedienung

```
trady status                 # Kapital, Positionen, Stopps, Lebenszeichen
trady kill pause --reason "..."     # Notabschaltung Stufe Pause: keine neuen Orders, Stops bleiben
trady kill flatten --reason "..."   # Stufe Glattstellen: ALLES auf dem Konto verkaufen, Bot stoppt
trady resume --actor admin          # Freigabe nach Notabschaltung, nur durch einen Menschen
trady risk-config show              # Risikogrenzen (Bauplan V1.1 B)
trady risk-config set daily_loss 0.015 --actor admin --reason "..."
trady journal --group-by market_phase
```

In Coolify über das Terminal des Bot-Containers ausführen. Per Telegram gehen `/stop` und `/status`.

## Verhalten bei Störungen

- Neustart: Der Bot lädt die Historie, wärmt die Strategien auf, gleicht seine Buchführung mit dem Konto ab und handelt erst danach. Schon verarbeitete Kerzen werden nicht doppelt gehandelt.
- Börse nicht erreichbar: keine neuen Käufe, Meldung per Telegram, einmal beim Ausfall und einmal bei der Rückkehr.
- Abweichung im Abgleich: Bot hält an und meldet sich. Freigabe mit `trady resume --actor admin`.
- Einmal täglich (im Research-Prozess): Abgleich Paper gegen Backtest. Ab 2 Prozentpunkten Abweichung kommt eine Meldung.

## Echtes Geld

Gesperrt. Der Bitvavo-Adapter sendet nur, wenn alle vier Bedingungen erfüllt sind: Umgebung
`live` (`TRADY_ENV=live` und eigene Datenbank), `[live] enabled = true` in `config/live.toml`
und die Umgebungsvariable `TRADY_LIVE=ICH_WILL_ECHTES_GELD`. Das setzt nur der Admin, frühestens
nach bestandener Sicherheitsprüfung (Phase 5). Der Schlüssel bekommt nur Handelsrechte, keine
Auszahlung. Die Anbindung an Bitvavo ist noch nicht gegen die offizielle Doku geprüft.
