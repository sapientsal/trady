# Offene Punkte

Niedrige Funde des unabhängigen Prüfers, die eine Phase nicht aufhalten. Sie werden gesammelt
abgearbeitet, spätestens vor Phase 5. Funde am Order-Weg, an der Geldberechnung oder an den
Risikogrenzen stehen hier nie: sie werden immer sofort behoben.

## Regeln für den Prüfer (Vorgabe vom 09.12.2026)

- Höchstens zwei Runden je Phase: eine Prüfung, eine Nachprüfung.
- Blockierend sind nur Funde der Stufen hoch und mittel. Niedrige kommen auf diese Liste.
- Ausnahme: Order-Weg, Geldberechnung, Risikogrenzen werden immer sofort behoben.
- Die Nachprüfung kontrolliert nur, ob hohe und mittlere Funde behoben sind und ob die Korrekturen
  neue Fehler erzeugt haben. Keine neue Vollprüfung.
- Geprüft werden nur die Änderungen der Phase. Vollprüfung des ganzen Systems nur am Ende von
  Phase 3 und vor Phase 5.
- Bleibt nach der zweiten Runde ein hoher oder mittlerer Fund offen, entscheidet der Nutzer.
- Im Etappenbericht: Zahl der Funde je Stufe, was behoben ist, was hier steht.

## Liste

| Nr. | Aus | Punkt | Geplant |
|---|---|---|---|
| 1 | Phase 0, N8 | Eine verspätet gelieferte Kerze wird nicht nachgetragen und nicht verarbeitet, wenn schon eine spätere Kerze verarbeitet ist. Lücken werden gemeldet, aber noch nicht nach der Bitvavo-Regel („keine Kerze = kein Handel“) behandelt | Phase 1 (Datenebene) |
| 2 | Phase 0, F16/F3 | Agenten und Research nutzen dieselben Datenbank-Rechte wie der Bot. Die Trennung ist im Code erzwungen, aber nicht in der Datenbank. Nötig: eigene Datenbank-Rolle ohne Schreibrecht auf Orders, Positionen und Risikotabellen | Phase 4 (Deployment) |
| 3 | Phase 0, F20 | Bitvavo-Adapter ist gegen die echte Schnittstelle ungeprüft und merkt sich Stops und Order-IDs nur im Speicher. Er ist gesperrt (vierfache Live-Freigabe) und wird mit dem Order State Manager neu gebaut | Phase 3 (Neubau), Phase 4 (Doku lesen, Lese-Test) |
| 4 | Phase 0, Nachprüfung | Vermutung, nicht nachgestellt: `build_paper` legt Startwerte an, bevor die Sperre gegen einen zweiten Handelsprozess greift. Beide Schritte sind so gebaut, dass eine Wiederholung nichts ändert | Phase 3 |
| 5 | Phase 0, F19 | Ob jeder neue Test vor der Korrektur rot war, ist nur für die vom Prüfer mutierten Stellen belegt (37 von 42 Mutationen erkannt; die fünf Lücken sind inzwischen durch Tests geschlossen, aber nicht erneut mutiert) | Vollprüfung Ende Phase 3 |
| 6 | Phase 0, F20 | Umgebung `dev` ohne `--synthetic` liest echte öffentliche Marktdaten. Orders gehen in `dev` immer an die simulierte Börse. Klären, ob `dev` auch für Daten nur Testdaten nutzen soll | Phase 1 |
| 7 | Phase 0, F9 | Hält der Bot an (Abgleich, gescheiterte Stornierung), sehen die Strategien in dieser Zeit keine Kerzen. Nach der Freigabe ist ein Neustart mit Aufwärmen nötig, damit die Indikatoren stimmen | Phase 3 (Ablauf Notabschaltung und Halt) |
| 8 | Phase 0 | Nicht prüfbar ohne Zugang: Anthropic- und Telegram-Anbindung gegen den echten Dienst, Docker-Build | Phase 4, sobald Schlüssel und Server da sind |
