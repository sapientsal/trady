# Betrieb auf dem Server (Hetzner + Coolify)

Stand: Paper Trading. Es wird kein echtes Geld bewegt, es braucht keinen Börsen-Schlüssel.

## Was läuft

| Dienst | Befehl | Zweck |
|---|---|---|
| Bot | `trady paper` | Dauerschleife: Kerzen holen, Strategien rechnen, virtuell handeln, Lebenszeichen schreiben |
| Dashboard | `trady dashboard --host 0.0.0.0 --port 8080` | Übersicht, Not-Aus-Knopf, `/health` für den Wächter |
| Wächter | `trady watchdog` | Alarm per Telegram, wenn das Lebenszeichen ausbleibt |
| Spread-Messung | `trady record-spread --minutes 10080` | Einmalig eine Woche: USDC gegen Euro |

Alle Dienste teilen sich das Volume `/data` (SQLite-Datenbank).

## Einrichten in Coolify

1. Neues Projekt, Quelle: dieses Repository, Build mit dem `Dockerfile`.
2. Persistentes Volume auf `/data` legen.
3. Umgebungsvariablen als Secrets in Coolify eintragen, nie ins Repository:
   - `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`: Meldungen und die Befehle `/stop`, `/status`
   - `ANTHROPIC_API_KEY`: Sprachmodell für die Agenten. Ohne Schlüssel geben sie kein Urteil ab, alles andere läuft
   - `HEALTHCHECK_URL` (optional): Adresse eines externen Dienstes, der Alarm schlägt, wenn der ganze Server ausfällt
4. Bot-Dienst starten (Standardbefehl `trady paper`).
5. Zweiten Dienst aus demselben Image mit dem Befehl `trady watchdog` und demselben Volume anlegen.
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
- Einmal täglich: Abgleich Paper gegen Backtest. Ab 2 Prozentpunkten Abweichung kommt eine Meldung.

## Echtes Geld

Gesperrt. Der Bitvavo-Adapter sendet nur, wenn in `config/local.toml` `[live] enabled = true` steht **und** die Umgebungsvariable `TRADY_LIVE=ICH_WILL_ECHTES_GELD` gesetzt ist. Beides setzt nur der Admin, frühestens nach bestandener Abschlussprüfung und vier Wochen Paper Trading. Der Schlüssel bekommt nur Handelsrechte, keine Auszahlung.
