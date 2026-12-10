# trady

Krypto-Trading-System (Bauplan V1.1 final) für BTC, ETH und XRP (Spot, Long-only) auf Bitvavo.
Der Bauplan liegt in [docs/BAUPLAN.md](docs/BAUPLAN.md), die technischen
Entscheidungen in [DECISIONS.md](DECISIONS.md).

**Stand:** Es werden keine echten Trades ausgeführt. Im Repo liegen keine Schlüssel.

## Einrichten

Gebraucht werden Python ab 3.11, [uv](https://docs.astral.sh/uv/), PostgreSQL 16 und gitleaks.

```bash
uv sync --all-extras --frozen        # feste Versionen aus uv.lock
scripts/install-hooks.sh             # gitleaks als Pre-Commit-Hook
.venv/bin/python -m pytest           # startet für die Tests einen eigenen Wegwerf-Cluster von PostgreSQL
```

Es gibt drei Umgebungen mit je eigener Datenbank und eigener Datei in `config/`:
`dev` (simulierte Börse, Testdaten), `paper` (echte Daten, virtuelles Geld) und `live`
(echtes Geld, nur hier werden Börsenschlüssel gelesen). Ohne `TRADY_ENV` und
`TRADY_DATABASE_URL` startet nichts. Eine Datenbank gehört zu genau einer Umgebung.

```bash
export TRADY_ENV=dev
export TRADY_DATABASE_URL=postgresql://trady:...@localhost/trady_dev
trady db upgrade                     # Schema anlegen oder aktualisieren (Alembic)
```

## Benutzen

```bash
trady strategies                 # Steckbriefe aller Strategien
trady download                   # 5 Jahre Kerzen von Bitvavo laden und prüfen (öffentlich, kein Schlüssel)
trady backtest sma_trend         # Prüflauf auf den Entwicklungsdaten, Euro-Paare
trady backtest breakout --quote USDC -p entry_lookback=30
trady record-spread --forever    # Spread und Tiefe dauerhaft aufzeichnen (Server)
trady engine-check               # Kontrolltests der Backtest-Engine
trady runs                       # gespeicherte Läufe
trady rerun <id>                 # Lauf wiederholen und Ergebnis vergleichen
trady spread-report
trady walkforward sma_trend -g fast=20,50 -g slow=100,200   # nur ungesehene Abschnitte zählen
trady register <lauf-id>         # Lauf als Strategie-Version ins Register aufnehmen (Status Research)
trady versions                   # Versionen mit Status
trady validate <version>         # Freigabe-Prüfprogramm: zehn Kriterien, Bericht je Kriterium
trady critic <version>           # Einwände des Critic ansehen (schließen nur durch dich)
trady final-exam <version> --confirm-once   # unberührter Datensatz, je Version genau einmal
trady cost-check                 # Kostenregel: Kosten höchstens 15 % des Trade-Risikos
trady research --max 2           # einfache Research-Funktion: neue Varianten aus vorhandenen Bausteinen (höchstens 20 je Monat)
trady kraken-fetch --dest <Ordner>          # Krakens Kerzen-Archiv laden und prüfen (Forschungsdaten)
trady paper                      # Paper Trading als Dauerschleife (virtuelles Geld)
trady status
trady kill --reason "..."        # Notabschaltung
trady risk show
trady journal
trady agents                     # Agenten im Schattenmodus: Urteile und API-Kosten
trady research-jobs               # Research-Prozess: eigener Dienst neben dem Bot, sendet nie Orders
trady proposals                  # Vorschläge des Research-Prozesses (Freigabe nur durch dich)
trady reoptimize sma_trend -g fast=20,50 -g slow=100,200
trady dashboard-user <name>      # Admin für das Dashboard anlegen
trady dashboard                  # Dashboard starten (nur lesend)
```

Betrieb auf dem Server: [docs/DEPLOY.md](docs/DEPLOY.md).

Ohne Netzzugang lässt sich die ganze Kette mit Testdaten durchspielen. Das geht nur in
der Umgebung `dev`, und jede Ausgabe ist als Testdaten markiert:

```bash
trady --synthetic download
trady --synthetic backtest sma_trend
```

## Aufbau

Ein Repo, eine Datenbank, vier Pakete. Ein Test prüft die Abhängigkeiten: `core` kennt keines
der anderen, `intelligence` weder `trading` noch `research`, und `trading` kennt `research` nicht.

| Pfad | Inhalt |
|---|---|
| `src/trady/core/` | Datenbank (PostgreSQL, Alembic-Migrationen), Konfiguration, Geld (Decimal), Datentypen, Kostenmodell, Strategien, Meldungen |
| `src/trady/trading/` | Handels-Engine, Dauerschleife, Risk Manager und Risikokonfiguration, Börsen (Paper, Bitvavo gesperrt), Tagebuch |
| `src/trady/intelligence/` | Marktdaten, Datenprüfung, unberührter Datensatz, Spread-Messung, Agenten im Schattenmodus |
| `src/trady/research/` | Backtest, Walk-Forward, Kennzahlen, Vorschläge. Läuft als eigener Prozess, nie im Handelsprozess |
| `src/trady/apps/` | Einstiegspunkte: Kommandozeile und Dashboard |
| `config/` | `default.toml` und je Umgebung `dev.toml`, `paper.toml`, `live.toml` |
| `docs/` | Bauplan, Migrationsplan V1.1, Änderungen am Bauplan, Betrieb |

## Sicherheitsregeln

- Schlüssel stehen nur in Umgebungsvariablen (siehe `.env.example`), nie im Repo. gitleaks prüft jeden Commit und läuft im Test.
- Geld, Preise und Stückzahlen sind `Decimal`. Ein Test verbietet Gleitkomma in allen Modulen, die Geld bewegen.
- Zeiten sind UTC. Der Handelstag ist der UTC-Tag.
- Abhängigkeiten sind fest gepinnt (`uv.lock`, `requirements.lock`, fürs Image `requirements-runtime.lock` mit Prüfsummen). Der Test prüft sie auf bekannte Schwachstellen.
- Kein stiller Ersatzwert bei Fehlern: fehlende Konfiguration, falsche Umgebung oder ein veraltetes Schema stoppen den Start.
- Risikogrenzen ändert nur ein Mensch (Rolle admin). Jeder andere Name wird abgelehnt.
- Risikogrenzen: Es gilt die Risikokonfiguration nach Bauplan V1.1 B (`trady risk-config show`). Sie wird beim
  Start angelegt und geprüft; jede Änderung ist eine neue, unveränderliche Zeile mit Grund. Seit Phase 3 setzt der
  Risk Manager sie im Order-Weg durch (Strategie → Portfolio Manager → Risk Manager → Order State Manager → Börse).
  Von den alten Grenzen (`trady risk show`) gelten nur noch Topf-Anteile und Datenalter.
- Protokoll, Trades, Tagebuch und Transaktionen lassen sich nicht ändern oder löschen (Trigger in der Datenbank).
- Die letzten 6 Monate der Historie sind gesperrt. Jeder Prüflauf zählt als Versuch.
- Echte Orders sind mehrfach gesperrt: Umgebung `live`, Konfiguration und Umgebungsvariable. Auszahlungen kennt der Code nicht.
- Agenten laufen im Schattenmodus. Sie bewerten, lösen aber nichts aus und verhindern nichts.
- Das Dashboard ist nur lesend. Kapital wird nie automatisch verschoben.
