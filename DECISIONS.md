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
