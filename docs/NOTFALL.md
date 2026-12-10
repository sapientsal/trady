# Notfall: Bot von Hand stoppen

Diese Anleitung gilt, wenn die Notabschaltung des Bots nicht hilft: Server weg, Bot hängt, Glattstellung meldet
„unvollständig" oder „Börse nicht erreichbar" und es eilt. Alles hier machst du selbst bei Bitvavo, ohne den Bot.

> **Das Börsenkonto gehört ausschließlich Trady.** Keine eigenen Coins darauf, keine Käufe oder Verkäufe von
> Hand, kein zweites Programm mit demselben Konto. Die Glattstellung liest den Bestand von der Börse und verkauft
> **alles**, was auf dem Konto liegt, auch Coins, die nicht von Trady stammen. Für eigene Anlagen ein eigenes,
> getrenntes Konto (Unterkonto) verwenden.

## 1. API-Schlüssel löschen (zuerst)

Melde dich bei Bitvavo an (Website oder App) und lösche in den Einstellungen unter **API** den Schlüssel des Bots.
Danach kann der Bot keine Order mehr senden, egal in welchem Zustand er ist. Ein neuer Schlüssel ist später schnell
angelegt; ein Schlüssel zu viel ist das größere Risiko.

## 2. Offene Orders prüfen

In der Bitvavo-App unter den offenen Orders nachsehen. Einstiegs-Orders (Kauf-Limits) stornieren.
**Stop-Loss-Orders stehen lassen**, solange du eine Position nicht von Hand verkaufst: sie schützen sie.

## 3. Positionen von Hand schließen

Je Coin: zuerst den Stop-Loss dieses Coins stornieren, dann sofort den ganzen Bestand zum Marktpreis verkaufen.
Klappt der Verkauf nicht, den Stop-Loss gleich wieder setzen. Reste unter der Mindestordergröße lassen sich nicht
verkaufen; sie sind kein Risiko.

## 4. Danach

- Bot nicht neu starten, bevor die Ursache klar ist.
- Beim Neustart gleicht der Bot zuerst mit der Börse ab. Weicht etwas ab, bleibt er in Pause und meldet sich.
- Das Stopp-Kennzeichen bleibt gesetzt, bis du es aufhebst.

## Was die eingebaute Notabschaltung tut

- **Pause:** keine neuen Orders, Einstiegs-Orders storniert. Positionen und Stops bleiben.
- **Glattstellen**, immer in dieser Reihenfolge: 1. Stopp-Kennzeichen setzen. 2. Handelsprozess stoppt (die
  Notabschaltung übernimmt die einzige Order-Warteschlange). 3. Offene Orders außer Stops stornieren, bis einige
  Sekunden Ruhe ist. 4. Bestand von der Börse lesen. 5. Je Coin: Stop stornieren, sofort verkaufen; scheitert der
  Verkauf, Stop sofort wieder setzen. 6. Erneut abgleichen; „bestätigt" erst, wenn nichts mehr Verkaufbares übrig
  ist.
- Börse nicht erreichbar: nichts wird storniert, Stops bleiben, neuer Versuch mit wachsendem Abstand, wiederholter
  Alarm.
- Verkauf gescheitert oder nur teilweise: Meldung „Glattstellung unvollständig" mit Coin und Restmenge, weitere
  Versuche, Alarm bis zu deiner Bestätigung.
