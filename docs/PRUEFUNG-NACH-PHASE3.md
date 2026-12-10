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
  (`trading/portfolio.py`), Order State Manager (`trading/osm.py`) und Notabschaltung (`trading/killswitch.py`).
- Erlaubt in Phase 4: Server-Einrichtung und Datenaufzeichnung, Dashboard (nur lesend), Agenten im Schattenmodus.
- Die Research-Funktion läuft im Rahmen ihres Monatsbudgets weiter.

## Commits seit 8ccb307

| Commit | Inhalt | Berührt den Order-Weg? |
|---|---|---|
| (dieser Commit) | Sperre für den Paper-Start (`trady paper-release`), Image startet nur `db upgrade`, diese Liste | nein: nur Kommandozeile, Dockerfile, Doku |
