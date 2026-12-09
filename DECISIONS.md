# Technische Entscheidungen

Jede Entscheidung, die ich beim Bauen selbst getroffen habe, mit kurzer Begründung.
Entscheidungen über echtes Geld oder Risikogrenzen stehen hier **nicht**; die triffst du.

## Modul 1: Projekt, Konfiguration, Datenbank

| # | Entscheidung | Warum |
|---|---|---|
| 1 | Python ≥ 3.11, `src/`-Layout, Paket `trady`, Tests mit pytest | Standard, sauber installierbar, später einfach in einen Container zu packen |
| 2 | SQLite über die Standardbibliothek, kein ORM | Bauplan erlaubt SQLite für den Anfang. Ein Prozess, eine Datei, kein Server nötig. SQL ist bewusst schlicht gehalten, damit ein Umzug auf PostgreSQL später überschaubar bleibt |
| 3 | Zeitstempel überall als Millisekunden UTC (Ganzzahl) | Gleiches Format wie die Börsen-API, keine Zeitzonen-Fehler |
| 4 | Jede fachliche Tabelle trägt `account_id`; Signale und Marktdaten sind zentral ohne Konto | Bauplan 2: Konto als eigene Ebene, Signal und Ausführung getrennt |
| 5 | `audit_log`, `trades`, `holdout_usage` sind per Datenbank-Trigger unveränderbar (kein UPDATE/DELETE) | „Unveränderbar protokolliert“ wird von der Datenbank erzwungen, nicht nur vom Code versprochen |
| 6 | Konfiguration in `config/default.toml`, eigene Werte in `config/local.toml` (nicht im Repo), Schlüssel nur über Umgebungsvariablen | Keine Schlüssel im Code oder Repo |
| 7 | Gebühren stehen als **Annahme** in der Konfiguration, nicht im Code | Bauplan: Gebühren live über die API abfragen. Der Backtest braucht trotzdem eine Rechengrundlage |
| 8 | Signale sind Zielgewichte zwischen 0 und 1 je Markt | Erzwingt Long-only ohne Hebel schon im Datentyp. Passt auch für die Momentum-Rotation |

## Modul 2: Data Layer

| # | Entscheidung | Warum |
|---|---|---|
| 9 | Datenquelle hinter der Schnittstelle `CandleSource`; `CcxtSource` für Bitvavo, `SyntheticSource` für Tests | Börse austauschbar. Tests laufen ohne Netz |
| 10 | Historische Kerzen kommen von Bitvavo selbst, nicht von einer anderen „großen Börse“ | Es sind genau die Kurse, zu denen später gehandelt wird. Binance fällt laut Bauplan raus. Reicht die Bitvavo-Historie für einen Markt nicht (USDC-Paare sind jünger), wird das gemeldet und über die Euro-Paare ergänzt |
| 11 | Die noch offene Kerze wird nie gespeichert | Ihr Schlusskurs steht noch nicht fest; sie wäre eine Quelle für Zukunftsdaten |
| 12 | Leere Seiten beenden den Download nicht, es wird weitergesprungen | Bitvavo lässt Kerzen ohne Handel aus. Ob die Historie taugt, entscheidet erst die Prüfung danach |
| 13 | Lücken bis 3 Kerzen werden flach mit dem letzten Schlusskurs und Volumen 0 gefüllt und gemeldet; größere Lücken blockieren den Backtest | Ohne Handel gilt der letzte Kurs weiter. Die Füllung nutzt nur vergangene Werte |
| 14 | Ausreißer (Sprung über 35 % je Kerze, extreme Dochte) werden gemeldet, aber nicht gelöscht | Krypto hat echte große Sprünge. Automatisch löschen würde Crashs wegschönen. Unmögliche Kerzen (z. B. Hoch unter Schluss) sind dagegen Fehler und blockieren |
| 15 | Die Grenze des unberührten Datensatzes wird einmal in der Datenbank festgeschrieben und wandert nicht mit neuen Daten | Sonst rutschen frühere „ungesehene“ Monate unbemerkt in die Entwicklung |
| 16 | Der unberührte Datensatz lässt sich je Strategie-Name genau einmal laden; der Zugriff wird unveränderbar protokolliert | Bauplan 5: genau einmal, als Abschlussprüfung. Erzwungen von der Datenbank |
| 17 | Spread-Auswertung rechnet die Preiswirkung für eine Ordergröße von 250 (Quote-Währung) aus dem Orderbuch | Entspricht 25 % von 1.000 € Startkapital. Bei zu dünnem Buch gibt es keine Empfehlung statt einer geschönten Zahl |
