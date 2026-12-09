# Betrieb auf dem Server (Hetzner + Coolify)

Stand: Paper Trading. Es wird kein echtes Geld bewegt, es braucht keinen Börsen-Schlüssel.

## Was läuft

| Dienst | Befehl | Zweck |
|---|---|---|
| Bot | `trady paper` | Dauerschleife: Kerzen holen, Strategien rechnen, virtuell handeln, Lebenszeichen schreiben |
| Dashboard | `trady dashboard --host 0.0.0.0 --port 8080` | Übersicht (nur lesend). `/health` für den Wächter gibt es nur mit `TRADY_HEALTH_TOKEN` (mindestens 32 Zeichen, als Bearer-Token) |
| Research | `trady research-jobs` | Eigener Prozess: Abgleich Paper gegen Backtest, Vorwärtstests, Neu-Optimierung als Vorschlag. Sendet nie Orders |
| Wächter | `trady watchdog` | Alarm per Telegram, wenn das Lebenszeichen ausbleibt |
| Spread-Messung | `trady record-spread --forever` | Dauerdienst: Spread und Orderbuchtiefe aller Märkte aufzeichnen (Bauplan J). Auswertung mit `trady spread-report` |
| Daten | `trady download` (täglich) | Neue Kerzen laden, die letzten 3 Tage nachtragen |

Alle Dienste nutzen dieselbe PostgreSQL-Datenbank der Umgebung `paper` (`TRADY_DATABASE_URL`).
Damit Backtest-Läufe für Freigaben zählen, bekommt das Image den Commit als `TRADY_COMMIT` und seine Kennung als `TRADY_IMAGE`.
Notabschaltung als eigenes Programm, tägliche Sicherung außerhalb des Servers und Monitoring kommen in Phase 4 dazu.

## Einrichten in Coolify

1. Neues Projekt, Quelle: dieses Repository, Build mit dem `Dockerfile`.
2. PostgreSQL 16 als Dienst in Coolify anlegen, eine Datenbank nur für diese Umgebung.
3. Umgebungsvariablen als Secrets in Coolify eintragen, nie ins Repository:
   - `TRADY_ENV=paper` und `TRADY_DATABASE_URL=postgresql://...` (Pflicht, ohne sie startet nichts)
   - `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`: Meldungen und die Befehle `/stop`, `/status`
   - `ANTHROPIC_API_KEY`: Sprachmodell für die Agenten. Ohne Schlüssel geben sie kein Urteil ab, alles andere läuft
   - `HEALTHCHECK_URL` (optional): Adresse eines externen Dienstes, der Alarm schlägt, wenn der ganze Server ausfällt
4. Bot-Dienst starten. Der Standardbefehl bringt zuerst das Schema auf Stand (`trady db upgrade`) und startet dann `trady paper`.
   In Coolify für jeden Dienst die Neustart-Regel „unless-stopped“ einstellen (bei reinem Docker: `--restart unless-stopped`).
   Fällt die Datenbank aus, meldet sich der Bot per Telegram und beendet sich; der Neustart kommt von dieser Regel.
   Die Stops liegen in der Zwischenzeit an der Börse.
5. Weitere Dienste aus demselben Image und mit denselben Secrets: `trady watchdog` und `trady research-jobs`.
6. Dashboard: dritter Dienst mit `trady dashboard --host 0.0.0.0 --port 8080`, in Coolify eine Domain mit HTTPS davorlegen. Einmalig im Terminal des Containers den Admin anlegen: `trady dashboard-user <name>` (fragt das Passwort ab, mindestens 12 Zeichen). Ohne HTTPS funktioniert die Anmeldung absichtlich nicht.
7. Für die Spread-Messung einen dritten Dienst mit `trady record-spread --minutes 10080` eine Woche laufen lassen, danach `trady spread-report`.

Der Server braucht ausgehenden Zugriff auf `api.bitvavo.com`, `api.telegram.org`, `api.anthropic.com`, `api.alternative.me` und die Nachrichten-Feeds aus `config/default.toml`.

## Bedienung

```
trady status                 # Kapital, Positionen, Stopps, Lebenszeichen
trady kill --reason "..."    # Notabschaltung: alles verkaufen, Bot stoppt
trady resume --actor admin   # Freigabe nach Notabschaltung, nur durch einen Menschen
trady risk show
trady risk set swing max_position_pct 0.25 --actor admin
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
