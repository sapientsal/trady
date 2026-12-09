# Phase 3: Portfolio, Risk, Order State Manager gegen die simulierte Börse

Stand 09.12.2026. Grundlage: Bauplan V1.1 final, Abschnitte A, B, C, H und I, dazu die Entscheidungen
vom 09.12.2026 (Day Trading pausiert, Schwerpunkt Swing auf Euro-Paaren). Dieser Plan legt nur fest, wie
der Bauplan umgesetzt wird. Er ändert den Bauplan nicht.

## Weg einer Order (A)

```
Strategie (Signal) → Portfolio Manager → Risk Manager (Veto, Größe) → Order State Manager (eine Warteschlange) → Börse
```

Nichts anderes darf eine Order an die Börse schicken. Ein Strukturtest prüft, dass nur der Order State
Manager die Sendefunktion der Börse aufruft.

## Module und Reihenfolge

Jedes Modul wird mit seinen Tests fertig, dann folgt der Commit.

| Schritt | Modul | Inhalt | Tests |
|---|---|---|---|
| 1 | `trading/exchange/simulated.py` | Simulierte Börse für `dev`: Orders mit eigener Order-ID (clientOrderId), Zustände wie bei Bitvavo, Stops an der Börse, Kontostand, Börsenstatus. Einstellbare Fehler: Timeout (Order angekommen oder nicht), Ablehnung, Teilausführung, doppelte Nachricht, Anfragesperre (Gewichtspunkte), nicht erreichbar, gesperrte Auszahlungen | eigene Tests je Fehlerart |
| 2 | `trading/risk/rules.py` (Risk Manager V1.1) | alle Grenzen aus B, siehe unten. **Tests zuerst** | je Grenze ein Test, der sie auslöst |
| 3 | `trading/portfolio.py` (Portfolio Manager) | C, siehe unten | Rangfolge, Obergrenzen, Gegensignale, Journal |
| 4 | `trading/osm.py` (Order State Manager) | H, siehe unten. **Tests zuerst** | Ausfalltests gegen die simulierte Börse |
| 5 | `trading/killswitch.py` | Stufe Pause und Stufe Glattstellen in der festen Reihenfolge aus H, `docs/NOTFALL.md` | jeder Fehlerfall der Notabschaltung |
| 6 | Verdrahtung | Handelsprozess auf den neuen Weg umstellen, alter Weg entfällt; Transaktionsbuch (I) aus bestätigten Ausführungen; Startdatum des neuen Order-Wegs festhalten (offener Punkt 11) | Ende-zu-Ende gegen die simulierte Börse, Neustart mitten im Trade |

Die Anbindung an Bitvavo selbst bleibt gesperrt (offener Punkt 3). Sie bekommt dieselbe Schnittstelle wie die
simulierte Börse und wird erst nach dem Lese-Test gegen die echte Schnittstelle gebaut (Phase 4/5).

## Risk Manager (B)

Eingaben sind ein Auftrag (Einstieg oder Ausstieg, Bereich, Markt, Einstiegspreis, Stop, geschätzte Kosten)
und ein Zustand (Gesamtkapital, Höchststand, Stand zu Tages- und Wochenbeginn, offene Positionen mit Stops,
offene Einstiegs-Orders, Wächter). Ausstiege werden nie blockiert.

| Regel aus B | Umsetzung |
|---|---|
| Positionsgröße = Risiko / Abstand zum Stop, Risiko inkl. Kosten | Menge = Risikobetrag / (Einstieg − Stop + Kosten je Stück) |
| Risiko je Trade Swing 0,5 %, Day 0,25 % | aus `risk_config` |
| Offenes Gesamtrisiko 1,5 %, BTC/ETH/XRP ein Block | Summe der Risiken aller offenen Positionen und Einstiegs-Orders im Block; die neue Order wird auf den Rest verkleinert oder abgelehnt |
| Gebundenes Kapital 50 % (Swing 35 %, Day 15 %) | Wert der Positionen und offenen Einstiegs-Orders; verkleinern oder ablehnen |
| Tagesverlust 1,5 % | keine Einstiege bis zum nächsten UTC-Tag, Day-Positionen schließen (Auftrag an den Portfolio Manager) |
| Wochenverlust 4 % | keine Einstiege bis zur nächsten Woche (Montag 00:00 UTC) |
| Drawdown 10 % | Pause, nur Stops aktiv |
| Drawdown 15 % | Glattstellen über die Notabschaltung, Stopp, Neustart nur durch dich |
| Kosten ≤ 15 % des Trade-Risikos | sonst Ablehnung mit Grund |
| Börsenlimit | Wächter: liegt mehr als `trading_capital_eur` auf der Börse, Alarm und Ereignis mit Betrag; gerechnet wird höchstens mit diesem Betrag |
| Ungenutztes USDC ≤ Day-Topf | Wächter mit Alarm (der Day-Topf ist derzeit 0) |
| Stablecoin-Wächter | USDC weicht mehr als 1 % von 1 € ab → keine Einstiege auf USDC-Märkten, Alarm |
| Börsen-Wächter | Störung oder gesperrte Auszahlungen → keine Einstiege, Alarm |

Jede Entscheidung (auch die Ablehnung) geht mit Grund ins Journal.

## Portfolio Manager (C)

- Töpfe nach Status. Live: Approved bekommt einen kleinen festen Betrag, Champions teilen ihren Topf nach
  gleichem Risiko. Paper: die Strategien aus `[paper.strategies]` handeln wie Champions (gleiches Risiko je
  Trade). Day-Trading-Topf = 0 (Entscheidung vom 09.12.2026): Day-Trading-Signale werden mit Grund abgelehnt.
- Feste Rangfolge bei konkurrierenden Signalen auf denselben Coin (Reihenfolge in der Konfiguration).
- Obergrenze je Coin und je Strategie (Anteil des Gesamtkapitals, gebunden).
- Gegensätzliche Signale auf denselben Coin im selben Takt heben sich auf (kein Einstieg).
- Jede Entscheidung, auch Ablehnungen, mit Grund ins Journal.
- Keine automatische Kapitalverschiebung nach kurzfristiger Leistung.

**Werte, die B und C nicht nennen (Vorschlag, deine Entscheidung offen):**

| Wert | Vorschlag | Begründung |
|---|---|---|
| Obergrenze je Coin (gebunden) | 20 % des Gesamtkapitals | drei Coins, zusammen höchstens 35 % Swing |
| Obergrenze je Strategie (gebunden) | 20 % des Gesamtkapitals | keine Strategie belegt den Swing-Topf allein |
| Fester Betrag für Approved | 100 € | „klein“, unter der Grenze je Strategie; gilt erst ab Phase 6 |

Bis zu deiner Entscheidung stehen diese Werte in `[portfolio]` als Vorschlag und gelten nur gegen die simulierte
Börse und im Paper-Betrieb.

## Order State Manager (H)

- Zustände: erstellt, gesendet, bestätigt, teilweise ausgeführt, ausgeführt, storniert, abgelehnt, unbekannt.
  Jeder Übergang wird unveränderlich gespeichert.
- Eine Warteschlange: Orders werden nacheinander von genau einem Prozess gesendet (Datenbanksperre).
- Eigene Order-ID wird gespeichert, bevor gesendet wird. Nach einem Timeout wird mit dieser ID nachgefragt,
  nie blind neu gesendet (offener Punkt 9).
- Position = tatsächlich ausgeführte Menge (Summe der bestätigten Ausführungen; doppelte Nachrichten zählen
  einmal).
- „Unbekannt“ blockiert den Markt bis zum Abgleich.
- Abgleich regelmäßig und nach jedem Neustart. Die Börse ist die Wahrheit. Bei Abweichung stoppen und melden.
- Vor jedem Senden wird das dauerhafte Stopp-Kennzeichen gelesen; nicht lesbar heißt nicht senden.

## Datenbank

Neue Migration 0008: Order-Zustände und Übergänge, Ausführungen der Börse (eindeutig je Ausführungs-ID),
Stopp-Kennzeichen, Abläufe der Glattstellung mit Schritten, Zustand des Risk Managers. Alles mit Konto-ID,
Geld als NUMERIC, Zeiten in UTC-Millisekunden, Protokolle nur anfügen.

## Offene Punkte, die in Phase 3 erledigt werden

1 (Rest), 3 (Adapter-Schnittstelle, Anbindung selbst bleibt gesperrt), 4, 7, 9, 11, 25 aus
`docs/OFFENE-PUNKTE.md`.
