# trady

Krypto-Trading-System V1 für BTC, ETH und XRP (Spot, Long-only) auf Bitvavo.
Der Bauplan liegt in [docs/BAUPLAN.md](docs/BAUPLAN.md), die technischen
Entscheidungen in [DECISIONS.md](DECISIONS.md).

**Stand:** Es werden keine echten Trades ausgeführt. Im Repo liegen keine Schlüssel.

## Einrichten

```bash
pip install -e ".[dev]"
python -m pytest
```

## Benutzen

```bash
trady strategies                 # Steckbriefe aller Strategien
trady download                   # 5 Jahre Kerzen von Bitvavo laden und prüfen (öffentlich, kein Schlüssel)
trady backtest sma_trend         # Prüflauf auf den Entwicklungsdaten, Euro-Paare
trady backtest breakout --quote USDC -p entry_lookback=30
trady record-spread --minutes 10080   # eine Woche Spread aufzeichnen (USDC gegen Euro)
trady spread-report
trady walkforward sma_trend -g fast=20,50 -g slow=100,200   # nur ungesehene Abschnitte zählen
trady final-exam sma_trend --confirm-once                   # unberührter Datensatz, genau einmal
trady paper                      # Paper Trading als Dauerschleife (virtuelles Geld)
trady status
trady kill --reason "..."        # Notabschaltung
trady risk show
trady journal
trady agents                     # Agenten im Schattenmodus: Urteile und API-Kosten
trady proposals                  # Vorschläge des Lernkreislaufs (Freigabe nur durch dich)
trady reoptimize sma_trend -g fast=20,50 -g slow=100,200
trady dashboard-user <name>      # Admin für das Dashboard anlegen
trady dashboard                  # Dashboard starten
```

Betrieb auf dem Server: [docs/DEPLOY.md](docs/DEPLOY.md).

Ohne Netzzugang lässt sich die ganze Kette mit Testdaten durchspielen. Sie liegen
in einer eigenen Datenbank und sind in jeder Ausgabe als Testdaten markiert:

```bash
trady --synthetic download
trady --synthetic backtest sma_trend
```

## Aufbau

| Pfad | Inhalt |
|---|---|
| `src/trady/db.py` | Datenbank, Konto-ID in allen fachlichen Tabellen, unveränderbares Protokoll |
| `src/trady/data/` | Datenquellen, Download, Datenprüfung, unberührter Datensatz, Spread-Messung |
| `src/trady/strategies/` | Strategien als Plugins (Daten rein, Signal raus) |
| `src/trady/backtest/` | Engine, Kosten, Kennzahlen, Marktphasen, Misstrauens-Alarm, Prüflauf |
| `src/trady/risk/` | Risk Manager: Grenzen, Tages-Stopp, Gesamt-Stopp, Notabschaltung |
| `src/trady/execution/` | Ausführung: Paper (virtuell) und Bitvavo (vorbereitet, gesperrt) |
| `src/trady/trading/` | Handels-Engine, Dauerschleife, Trade-Tagebuch, Abgleich Paper gegen Backtest |
| `src/trady/agents/` | KI-Agenten im Schattenmodus: News, Sentiment, Analyse, Makro. Kostenprotokoll |
| `src/trady/learning/` | Lernkreislauf: Kapital umverteilen, Marktphasen, Agenten bewerten, Vorschläge, Research-Agent |
| `src/trady/dashboard/` | Dashboard mit Anmeldung und Not-Aus-Knopf |
| `src/trady/ops/` | Telegram-Meldungen, Lebenszeichen, Wächter |
| `config/default.toml` | Annahmen und Schwellen. Eigene Werte in `config/local.toml` |

## Sicherheitsregeln

- Die letzten 6 Monate der Historie sind gesperrt. Sie lassen sich je Strategie genau einmal laden.
- Jeder Prüflauf zählt als Versuch. Mit jedem Versuch steigt die Hürde für ein gutes Ergebnis.
- Zu gute Ergebnisse werden als „erst prüfen“ markiert, nicht als Gewinner.
- Schlüssel stehen nur in Umgebungsvariablen (siehe `.env.example`), nie im Repo.
- Risikogrenzen ändert nur ein Mensch. Bot, Agenten und Lernkreislauf werden abgewiesen, jede Änderung steht im Protokoll.
- Echte Orders sind doppelt gesperrt (Konfiguration und Umgebungsvariable). Auszahlungen kennt der Code nicht.
- Agenten laufen im Schattenmodus. Sie bewerten, lösen aber nichts aus und verhindern nichts.
- Der Lernkreislauf verteilt Kapital nur innerhalb fester Grenzen um. Neue Parameter und Ideen sind Vorschläge, die erst nach bestandenem Test und deiner Freigabe gelten.
