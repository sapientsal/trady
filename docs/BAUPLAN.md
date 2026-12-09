# Bauplan Krypto-Trading-Bot V1

Dec 9, 2026 · Salem

## 1. Ziel und Grundregeln

V1 ist ein Trading-System für den eigenen Einsatz. Es soll in 2–3 Wochen gebaut sein und
zeigen, ob es einen echten Vorteil gegenüber einfachem Halten gibt. Es ist noch kein
Produkt für andere.

- **Coins:** BTC, ETH, XRP
- **Markt:** nur Spot, kein Hebel, keine Futures
- **Messlatte:** Jede Strategie muss „Kaufen und Halten“ nach Gebühren und Slippage
  schlagen. Sonst ist sie wertlos.
- **Startkapital:** 3–5k € insgesamt, davon zum Start live nur 500–1.000 €
- **Grundsatz:** Ausführlich bauen ist erlaubt, ausführlich glauben nicht. Jede Strategie
  und jeder Agent besteht dieselbe Prüfung, bevor echtes Geld fließt.
- **Rollen:** Die KI stellt Thesen auf, die Mathematik prüft sie, fester Code führt aus. Die KI
  handelt nie direkt mit Geld.

## 2. Architektur

Modular aufgebaut: Jedes Modul hat eine klare Schnittstelle, damit später Börsen, Coins
und Agenten andocken können, ohne dass der Kern umgebaut werden muss.

1. **Data Layer:** holt und speichert Kursdaten (historisch und live)
2. **Strategy Engine:** Strategien als austauschbare Plugins, alle mit derselben
   Schnittstelle (Daten rein, Signal raus)
3. **Backtest-Engine:** spielt Strategien auf historischen Daten durch, mit allen Kosten
4. **Validierung:** Walk-Forward-Tests und Vergleich mit Kaufen und Halten
5. **Paper-Trading-Engine:** führt Signale live mit virtuellem Geld aus
6. **Risk Manager:** prüft jedes Signal vor der Ausführung und kann alles stoppen
7. **Execution Layer:** Börsenanbindung, zuerst nur Paper, später live
8. **Agenten-Schicht (Schattenmodus):** bewertet Signale, beeinflusst aber nichts
9. **Logging und Datenbank:** jedes Signal, jeder Trade, jede Agenten-Bewertung mit
   Zeitstempel
10. **Dashboard:** zeigt alles an

Technik-Vorschlag: Python, PostgreSQL oder SQLite für den Anfang, Börsenanbindung
über die Bibliothek ccxt, Betrieb auf dem eigenen Hetzner-Server über Coolify.

### Börse: Bitvavo

- **Warum:** MiCA-reguliert (gilt in Deutschland), WebSocket- und REST-API, sehr
  niedrige Gebühren auf USDC-Märkten
- **Gebühren als Rechengrundlage im Backtest** (Stand Dez. 2026, vor dem Start im
  Konto prüfen): USDC-Paare 0,05 % Maker / 0,05 % Taker; Euro-Paare 0,15 % Maker /
  0,25 % Taker
- **Bevorzugt USDC-Paare** (BTC/USDC, ETH/USDC, XRP/USDC, falls vorhanden), sonst
  Euro-Paare
- Gebühren werden beim Start live über die API abgefragt, nicht fest im Code
  hinterlegt
- Binance fällt raus (keine MiCA-Lizenz), Kraken ist auf der Einstiegsstufe für Day
  Trading zu teuer

**Offene Entscheidung: USDC oder Euro.** Die Wahl wird erst nach einer Messung
getroffen, nicht vorab:

- **Währungsrisiko:** Geht der Bot auf USDC-Märkten „in Cash“, hält er Dollar. Fällt der
  Dollar gegen den Euro, verliert das Konto ohne Trade an Wert. Der Backtest rechnet
  deshalb alles in Euro und bezieht den EUR/USD-Kurs ein.
- **Spread messen:** In Woche 1 eine Woche lang Spread und Orderbuchtiefe für BTC, ETH
  und XRP auf USDC- und Euro-Märkten aufzeichnen. Gewählt wird der Markt mit den
  niedrigeren Gesamtkosten (Gebühr plus Spread).
- **Gebühr prüfen:** Im Konto klären, ob die 0,05 % auf USDC-Paaren dauerhaft gelten
  oder eine Aktion sind.
- **Börsenrisiko:** Auf Bitvavo liegt nur das Trading-Kapital, nie mehr.

### Vorbereitung für spätere Kunden

V1 läuft nur für den eigenen Einsatz. Die Architektur wird aber so angelegt, dass später
Kunden dazukommen können, ohne den Kern umzubauen. Das kostet jetzt fast nichts und
spart später den Umbau.

- **Konto als eigene Ebene:** Jede Tabelle (Positionen, Orders, Trades, Tagebuch,
  Risikogrenzen, Kapitaltöpfe) trägt von Anfang an eine Konto-ID. In V1 gibt es genau
  ein Konto.
- **Trennung Signal und Ausführung:** Strategien und Agenten erzeugen Signale einmal
  zentral. Die Ausführung läuft pro Konto, mit eigenem Kapital und eigenen
  Risikogrenzen.
- **Schlüssel pro Konto:** Börsenschlüssel werden verschlüsselt und getrennt je Konto
  gespeichert, nie im Code.
- **Börse austauschbar:** Die Börsenanbindung hängt hinter einer einheitlichen
  Schnittstelle, damit Kunden später andere Börsen nutzen können.
- **Rechte:** Das Dashboard bekommt von Anfang an eine Anmeldung mit Rollen (in V1 nur
  Admin).
- **Nachvollziehbarkeit:** Jede Order und jede Änderung an Einstellungen wird
  unveränderbar protokolliert.

**Bewusst nicht in V1:** Kundenregistrierung, Abrechnung, Kundenoberfläche. Vor dem
ersten Kunden muss geklärt sein, welche Lizenz im jeweiligen Land nötig ist.

## 3. Daten

- **Historisch:** Kerzendaten (OHLCV) für BTC, ETH und XRP von einer großen Börse,
  mindestens 4–5 Jahre, mit Bullenmarkt, Crash und Seitwärtsphase. Zeitrahmen: 1
  Stunde und 1 Tag, optional 15 Minuten.
- **Live:** laufende Kurse über die Börsen-API für Paper Trading.
- **Kosten:** in V1 nur kostenlose Datenquellen. Kostenpflichtige Daten (z. B. On-Chain,
  Liquidationen) erst, wenn klar ist, dass sie etwas bringen.
- **Datenqualität:** Lücken und Ausreißer automatisch prüfen und melden. Ein Backtest
  auf fehlerhaften Daten ist schlimmer als keiner.

## 4. Strategien

Das Framework nimmt beliebig viele Strategien auf. Zum Start 4–6 bekannte, einfache
Typen, damit klar ist, ob die Prüfkette funktioniert:

- **Trendfolge:** gleitende Durchschnitte (z. B. 50/200), steigt bei Aufwärtstrend ein
- **Breakout:** Kauf, wenn der Kurs ein Hoch der letzten X Tage durchbricht
- **Mean Reversion:** Kauf nach starkem Rückgang, z. B. über RSI oder Bollinger-Bänder
- **Momentum-Rotation:** hält jeweils den stärksten der drei Coins oder geht in Cash
- **Volatilitätsfilter:** als Zusatz für alle, nimmt Risiko raus, wenn der Markt extrem
  schwankt

Regeln:

- Pro Strategie nur wenige Parameter. Je mehr Stellschrauben, desto eher passt sie sich
  zufällig an die Vergangenheit an.
- Keine massenhaften Parameter-Suchen. Wenn, dann nur mit Walk-Forward-Prüfung
  (siehe Abschnitt 5).
- Jede Strategie bekommt einen Steckbrief: Idee, Parameter, warum sie funktionieren
  könnte.

### Ausrichtung: Long-only, zwei Bereiche

Der Bot handelt nur Long (Spot). Im Abwärtstrend geht er in Cash statt Short. Es gibt zwei
getrennte Bereiche mit eigenem Kapital und eigenen Risikogrenzen:

- **Swing:** Stunden- und Tageskerzen, Haltedauer Tage bis Wochen
- **Day Trading:** 1-, 5- und 15-Minuten-Kerzen, Positionen werden spätestens am Ende
  des Tages geschlossen

### Day Trading im Detail

**Daten:** Minutenkerzen für BTC, ETH, XRP, mindestens 1–2 Jahre. Live zusätzlich
Orderbuch-Snapshots und Trades über WebSocket, damit Slippage realistisch gemessen
werden kann.

**Start-Strategien Intraday:**

- **VWAP-Reversion:** Kauf, wenn der Kurs deutlich unter dem Tages-VWAP liegt,
  Ausstieg bei Rückkehr
- **Opening-Range-Breakout:** Ausbruch aus der Spanne der ersten Stunde nach US-
  Börsenöffnung (15:30 Uhr deutscher Zeit)
- **Intraday-Momentum:** Einstieg bei starkem Volumenanstieg mit Richtung, enger Stop
- **Volatilitäts-Squeeze:** Ausbruch nach Phasen sehr geringer Schwankung

**Gebühren sind hier entscheidend:**

- Wo möglich Limit-Orders (Maker) statt Market-Orders (Taker), das senkt die
  Gebühren deutlich
- Backtest rechnet mit den echten Gebühren des eigenen Kontos
- Härtetest: Jede Intraday-Strategie muss auch mit doppelten Gebühren und doppelter
  Slippage noch im Plus sein

**Eigene Risikogrenzen Day Trading:**

- Eigener Kapitaltopf (Vorschlag: max. 30–40 % des Testkapitals)
- Tagesverlust-Limit −3 %, danach Stopp bis zum nächsten Tag
- Max. Anzahl Trades pro Tag, damit ein Fehler im Code nicht hunderte Trades auslöst
- Alle Positionen werden vor Tagesende automatisch geschlossen

**Vorteil fürs Testen:** Day Trading liefert viel schneller viele Trades. Nach 2–3 Wochen Paper
Trading gibt es hier genug Daten für eine echte Aussage, beim Swing Trading nicht.

**Agenten:** laufen auch hier im Schattenmodus, aber nur bei Signalen, nicht bei jeder Kerze,
wegen API-Kosten und Geschwindigkeit.

## 5. Backtest und Validierung

Das ist das wichtigste Modul. Hier entscheidet sich, ob etwas echt ist oder Zufall.

- **Kosten realistisch:** Börsengebühren je Trade, Slippage, Spread
- **Walk-Forward:** Daten in Abschnitte teilen. Strategie auf Abschnitt A einstellen, auf
  dem ungesehenen Abschnitt B testen, dann weiterschieben. Nur das Ergebnis auf
  ungesehenen Daten zählt.
- **Kennzahlen je Strategie:** Rendite netto, maximaler Drawdown, Sharpe Ratio,
  Trefferquote, Anzahl Trades, Ergebnis je Marktphase
- **Vergleich:** immer neben Kaufen und Halten von BTC, ETH, XRP und einer Mischung
- **Keine Zukunftsdaten:** Jede Entscheidung darf nur Daten nutzen, die zu dem
  Zeitpunkt bekannt waren. Der Code prüft das automatisch.

### Schutz vor Selbsttäuschung

- **Unberührter Datensatz:** Die letzten 6 Monate Daten werden komplett weggelegt und
  weder beim Entwickeln noch im Walk-Forward benutzt. Sie werden genau einmal
  verwendet, als Abschlussprüfung vor dem Paper Trading. Wer danach die Strategie
  ändert, hat den Datensatz verbraucht.
- **Mindestzahl Trades:** Ein Ergebnis zählt erst ab einer Mindestzahl an Trades
  (Vorschlag: 100 im Day Trading, 30 im Swing). Darunter ist es Zufall.
- **Zahl der Versuche mitzählen:** Das System protokolliert, wie viele Strategie- und
  Parameter-Varianten getestet wurden. Je mehr Versuche, desto höher die Hürde für
  ein „gutes“ Ergebnis.

### Ehrliche Simulation von Limit-Orders

Kerzendaten zeigen nicht, ob eine Limit-Order wirklich ausgeführt worden wäre. Limit-
Orders werden zudem bevorzugt gefüllt, wenn der Kurs gegen einen läuft.

- Eine Limit-Order gilt im Backtest und im Paper Trading nur als ausgeführt, wenn der
  Kurs klar **durch** das Limit gehandelt hat, nicht wenn er es nur berührt.
- Nicht ausgeführte Orders werden als verpasste Trades gezählt, nicht ignoriert.
- Zusätzlich wird jede Strategie mit reinen Market-Orders (Taker-Gebühr plus Spread)
  gerechnet. Das ist der Worst Case.
- Die echten Werte liefert erst die Mikro-Live-Phase (siehe Abschnitt 11).

### Derselbe Code für Backtest und Live

- Die Strategie bekommt im Backtest die Daten Kerze für Kerze, genau wie im Live-
  Betrieb, über dieselbe Schnittstelle und mit demselben Code. Sie sieht nie die ganze
  Zeitreihe. So kann sie technisch nicht in die Zukunft schauen.
- Signal bei Kerzenschluss, Ausführung frühestens zum nächsten Kurs, nie zum selben
  Schlusskurs.

### Misstrauens-Alarm

Ergebnisse, die zu gut aussehen, werden automatisch als „erst prüfen“ markiert, nicht als
Gewinner. Schwellen als Start: über 30 % Jahresrendite, Sharpe Ratio über 2 oder eine
auffällig glatte Gewinnkurve. Solche Strategien werden zuerst auf Fehler im Test
untersucht.

### Datenpflichten

- **Vollständige Historie:** Börsen liefern Kursdaten seitenweise. Der Download lädt alle
  Seiten und prüft die Vollständigkeit, bevor gerechnet wird.
- **Aufwärmphase:** Indikatoren brauchen Vorlauf. Die ersten Kerzen ohne gültige Werte
  erzeugen keine Signale.

## 6. Paper Trading

- Alle Strategien, die Abschnitt 5 bestehen, laufen live mit virtuellem Geld.
- Gleiche Kosten- und Slippage-Annahmen wie im Backtest.
- Läuft 24/7 auf dem Server und läuft auch nach dem Live-Start parallel weiter.
- Täglicher Abgleich: Weicht das Paper-Ergebnis stark vom Backtest ab, wird die
  Strategie markiert und geprüft.

## 7. Risikomanagement

Fester Code, keine KI. Jedes Signal läuft hier durch, bevor es ausgeführt wird.

- **Positionsgröße:** max. X % des Kapitals pro Trade (Start: 20–25 %)
- **Verlust pro Tag:** bei −5 % Stopp für den Tag
- **Gesamtverlust:** bei −30 % auf das Testkapital stoppt das ganze System, ohne
  Ausnahme
- **Notabschaltung:** ein Knopf (und ein Telegram-Befehl), der alle Positionen schließt
  und den Bot stoppt
- **Technische Sicherungen:** keine Trades bei veralteten Daten, Verbindungsfehlern oder
  ungewöhnlich großen Kurssprüngen
- **API-Schlüssel:** nur Handelsrecht, niemals Auszahlungsrecht

### Betriebssicherungen (Pflicht vor echtem Geld)

1. **Stop-Loss direkt an der Börse:** Jede offene Position hat eine Stop-Order, die bei
   Bitvavo liegt. So ist sie geschützt, auch wenn Server oder Bot ausfallen.
2. **Abgleich mit dem Börsenkonto:** Der Bot gleicht regelmäßig (z. B. jede Minute) seine
   Positionen und Guthaben mit dem echten Konto ab. Bei Abweichungen (z. B. teilweise
   ausgeführte Orders) stoppt er und meldet sich.
3. **Lebenszeichen und Alarm:** Ein externer Check warnt per Telegram, wenn sich der Bot
   5 Minuten nicht meldet.
4. **Marktphasen-Erkennung:** Ein Filter erkennt Trend, Seitwärts und Chaos und schaltet
   die passenden Strategien an oder aus.
5. **Positionsgröße nach Schwankung:** Bei hoher Volatilität automatisch kleinere
   Positionen (z. B. über ATR).

**Sicherheit:** API-Schlüssel ohne Auszahlungsrecht, 2FA, IP-Sperre auf die Server-IP.

### Robustheit im Live-Betrieb

Erfahrungsberichte von Bot-Betreibern zeigen: Im Live-Betrieb scheitert selten die
Strategie, meistens die Technik darum herum.

1. **Eindeutige Order-ID:** Jede Order bekommt eine eigene ID, die der Bot vergibt. So
   kann dieselbe Order nie doppelt abgeschickt werden.
2. **Abgleich nach Abbruch und Neustart:** Nach jedem Verbindungsabbruch, Absturz
   oder Server-Neustart gleicht der Bot zuerst offene Orders, Ausführungen und
   Positionen mit der Börse ab. Erst danach handelt er weiter.
3. **Bremse gegen Order-Stürme:** Ein zentraler Begrenzer für alle Anfragen an die Börse,
   dazu eine Sperre, die bei ungewöhnlich vielen Orders pro Minute alles stoppt und
   alarmiert.
4. **Drift-Überwachung pro Trade:** Bei jedem Trade werden erwarteter und tatsächlicher
   Preis gespeichert. Wächst die Abweichung über Wochen, warnt das System.
5. **Prüfung vor jeder Order:** Mindestordergröße, Mindestwert und Preisgenauigkeit der
   Börse werden vor dem Absenden geprüft.
6. **Uhrzeit:** Die Serveruhr läuft synchron (NTP), sonst lehnt die Börse Anfragen ab.
7. **Fehler sichtbar machen:** Jede abgelehnte Order und jeder API-Fehler wird
   protokolliert und gemeldet, nichts wird still verschluckt.

### Zwei feste Regeln für dich

- **Keine Änderung am laufenden System**, ohne dass sie vorher denselben Backtest,
  Walk-Forward und Paper-Test durchläuft. Kein Eingreifen aus Frust nach Verlusttagen.
- **Trade-Tagebuch:** Jeder Trade wird mit Begründung gespeichert (Strategie, Signal,
  Marktphase, Agenten-Meinung, Ergebnis). Entscheidungen werden anhand dieser
  Daten getroffen, nicht aus dem Bauch.

## 8. KI-Agenten im Schattenmodus

Die Agenten werden in V1 komplett gebaut und laufen ab Tag 1 mit. Sie beeinflussen aber
keinen Trade.

**Warum Schattenmodus:** KI-Modelle kennen die Vergangenheit aus ihren Trainingsdaten.
Ein Backtest mit Agenten wäre deshalb geschönt. Ehrlich messen lässt sich ihr Nutzen
nur live, ab heute.

**Agenten:**

- **News-Agent:** liest Krypto-Nachrichten und bewertet sie (positiv, negativ, neutral,
  Wichtigkeit)
- **Sentiment-Agent:** bewertet die Marktstimmung, z. B. Fear & Greed Index und Social
  Media
- **Analyse-Agent:** bekommt jedes Strategie-Signal mit Kontext und sagt: zustimmen,
  ablehnen oder neutral, mit Begründung

### Makro- und Politik-Agent

Vierter Agent, ebenfalls im Schattenmodus. Er beobachtet politische und wirtschaftliche
Nachrichten, die Krypto bewegen: Zinsentscheidungen, Regulierung, Zölle, Konflikte,
ETF-Entscheidungen.

- **Rolle:** Risikofilter, kein Kaufsignal. Er meldet, wenn etwas Großes passiert, und
  empfiehlt „Risiko runter“ oder „Day Trading pausieren“. Bei der Geschwindigkeit kann
  er nicht gewinnen, beim Schutz vor schlechten Tagen schon.
- **Quellen:** Nachrichten-Feeds und News-Schnittstellen als Basis, dazu eine feste Liste
  geprüfter Telegram-Kanäle (Nachrichtenagenturen, offizielle Stellen). Signal- und
  Pump-Gruppen bleiben draußen.
- **Bestätigung:** Eine Meldung zählt erst, wenn zwei unabhängige Quellen sie
  bestätigen.
- **Absicherung:** Texte aus Kanälen sind fremde Inhalte. Der Agent gibt nur eine feste
  Bewertung aus (Thema, Richtung, Wichtigkeit, Empfehlung) und kann selbst nichts
  auslösen.
- **Technik:** Telegram-Kanäle mitlesen geht nur über ein eigenes Nutzerkonto mit
  Telefonnummer, nicht über einen normalen Bot.
- **Auswertung:** wie bei den anderen Agenten nach 4–6 Wochen: Hätten seine
  Warnungen Verluste vermieden?

**Was gespeichert wird:** jede Bewertung mit Zeitstempel und Bezug zum Signal, z. B.
„Agent hätte diesen Trade blockiert“.

**Auswertung nach 4–6 Wochen:** Wären die Ergebnisse mit dem Agenten-Filter besser
gewesen als ohne? Nur wenn ja, werden die Agenten scharfgeschaltet, zuerst als Filter
(Trades blockieren), nicht als Auslöser.

**Kosten:** API-Kosten pro Tag mitloggen und im Dashboard anzeigen.

## 8b. Lernkreislauf

Der Bot lernt von Anfang an aus seinen eigenen Trades, aber mit klaren Freigabestufen. Er
soll Muster lernen, nicht dem Zufall hinterherlaufen. Grundlage ist das Trade-Tagebuch.

**Stufe 1: darf der Bot alleine (ab Tag 1)**

- **Kapital umverteilen:** Strategien mit guter Leistung in den letzten Wochen bekommen
  mehr Kapital, schwache weniger. Feste Grenzen: keine Strategie unter 5 % oder über
  40 %.
- **Marktphasen lernen:** speichern, welche Strategie in welcher Phase funktioniert, und
  danach gewichten
- **Agenten bewerten:** messen, welcher Agent im Schattenmodus richtig lag

**Stufe 2: darf der Bot vorschlagen, nur über den Test**

- **Parameter nachjustieren:** monatliche Neu-Optimierung per Walk-Forward. Die neue
  Version läuft im Paper Trading gegen die alte und ersetzt sie nur, wenn sie über
  mehrere Wochen besser ist.
- **Research-Agent:** formuliert neue Strategie-Ideen, die automatisch Backtest, Walk-
  Forward und Paper Trading durchlaufen

**Stufe 3: braucht immer deine Freigabe**

- Eine Strategie bekommt echtes Geld
- Risikogrenzen ändern (der Bot fasst sie nie selbst an)
- Agenten scharfschalten

**Wöchentlicher Lernbericht per Telegram:** Was hat funktioniert, was nicht, welche
Vorschläge warten auf Freigabe.

## 9. Dashboard

Einfach und funktional, kein Schnickschnack in V1.

- Übersicht: Kapital (Paper und live), Rendite gegenüber Kaufen und Halten
- Tabelle aller Strategien: Backtest-Ergebnis, Walk-Forward-Ergebnis, Paper-Ergebnis,
  Status
- Offene Positionen und letzte Trades
- Agenten-Auswertung: Wie oft lagen sie richtig, wie hätte der Filter gewirkt
- Risiko-Status: Verlustgrenzen, Notabschaltung
- Benachrichtigungen per Telegram bei Trades, Fehlern und Stopps

## 10. Zeitplan (3 Wochen)

**Woche 1: Fundament**

- Projekt aufsetzen, Datenbank, Data Layer
- Historische Daten laden und prüfen
- Backtest-Engine mit Kosten
- Erste 2 Strategien plus Vergleich mit Kaufen und Halten

**Woche 2: Strategien und Prüfung**

- Alle Start-Strategien einbauen
- Walk-Forward-Validierung
- Risk Manager
- Agenten bauen und anbinden (Schattenmodus)

**Woche 3: Live mit virtuellem Geld**

- Paper Trading auf dem Server starten
- Dashboard und Telegram-Benachrichtigungen
- Notabschaltung testen
- Börsenanbindung für echtes Geld vorbereiten (noch nicht aktiv)

**Ergänzungen im Zeitplan:** Bitvavo-Anbindung, Trade-Tagebuch und Lernkreislauf Stufe 1
in Woche 2. Betriebssicherungen (Börsen-Stop, Kontoabgleich, Alarm) und Lernkreislauf
Stufe 2 in Woche 3. Ohne Betriebssicherungen kein echtes Geld.

### Reihenfolge, wenn die Zeit knapp wird

Ein Modul gilt erst als fertig, wenn es getestet ist. Lieber weniger Module, denen man
trauen kann. Priorität von oben nach unten:

1. Daten, Backtest mit Kosten, unberührter Datensatz
2. Swing- und Day-Trading-Strategien mit Walk-Forward
3. Risk Manager, Betriebssicherungen, Trade-Tagebuch
4. Paper Trading auf dem Server
5. Agenten im Schattenmodus, Lernkreislauf Stufe 1
6. Dashboard (einfach)
7. Lernkreislauf Stufe 2 und Research-Agent (rutschen notfalls in Woche 4–5)

**Dauerbetrieb:** Ein System, das rund um die Uhr läuft, braucht nach dem Bau dauerhaft ein
paar Stunden Pflege pro Woche (Updates, Fehler, API-Änderungen der Börse).

**Aussagekraft:** Drei Wochen Paper Trading decken nur eine Marktphase ab. Ein gutes
Ergebnis dort ist ein Hinweis, kein Beweis.

## 11. Go/No-Go für echtes Geld

Echtes Geld (500–1.000 €) erst, wenn alle Punkte erfüllt sind:

- Mindestens eine Strategie schlägt Kaufen und Halten auf **ungesehenen** Daten, nach
  Kosten
- Der maximale Drawdown ist für dich aushaltbar
- Paper Trading widerspricht dem Backtest nicht
- Risk Manager und Notabschaltung sind getestet

Zusätzlich vor dem Start mit 500–1.000 €:

- Die Strategie hat die Abschlussprüfung auf dem unberührten Datensatz bestanden
- **Mikro-Live-Phase:** 1–2 Wochen mit 50–100 € echtem Geld, nur um Ausführung,
  Füllrate der Limit-Orders und Slippage zu messen. Weichen die echten Werte deutlich
  vom Backtest ab, wird der Backtest mit den echten Werten neu gerechnet, bevor
  mehr Geld fließt.

Aufstocken Richtung 3–5k erst, wenn die echten Ergebnisse 1–2 Monate zum Test passen.

**Abbruch:** −30 % auf das Testkapital, oder nach 3 Monaten keine Strategie, die Kaufen und
Halten schlägt. Dann ist Schluss, ohne „noch ein Versuch“.

## 12. Bewusst später

- Agenten scharfschalten (nur nach positiver Schatten-Auswertung)
- On-Chain-Daten, Liquidationen, Funding Rates (kostenpflichtig)
- Weitere Coins und Börsen
- Selbstlernendes Strategy Lab, das neue Strategien vorschlägt
- Chat-Assistent für das System
- Produkt für andere (nur mit Prüfung der Regulierung, BaFin und MiCA)
- Memecoins: nicht im Bot

Ebenfalls später: echtes maschinelles Lernen (neuronale Netze, Reinforcement Learning).
Dafür sind die Datenmengen am Anfang zu klein, und solche Modelle passen sich
besonders leicht an Zufall an.

## 13. Startanweisung für Claude Code

Diesen Text als erste Nachricht an Claude Code geben, zusammen mit diesem Bauplan:

> Wir bauen ein Krypto-Trading-System in Python nach dem beiliegenden Bauplan, mit
> Bitvavo als Börse (über ccxt bzw. die Bitvavo-API) für BTC, ETH und XRP, Long-only,
> mit Swing- und Day-Trading-Bereich. Starte mit Woche 1: Projektstruktur, Datenbank
> mit Trade-Tagebuch, Data Layer, Backtest-Engine mit Gebühren und Slippage sowie
> Vergleich mit Kaufen und Halten. Baue modular, jede Strategie als Plugin mit
> einheitlicher Schnittstelle. Achte streng darauf, dass keine Entscheidung
> Zukunftsdaten nutzt, und schreibe Tests dafür. Keine echten Trades, keine API-
> Schlüssel mit Auszahlungsrecht. Zeig mir nach jedem Schritt die Ergebnisse, bevor
> du weitermachst.

---

# V1.1-Ergänzung

Stand: 09.12.2026. Der Bauplan wurde unabhängig geprüft und erweitert. Die Grundarchitektur
bleibt. **Bei Widerspruch zum Text oben gilt V1.1.** Der Umsetzungsplan steht in
[V1.1-MIGRATION.md](V1.1-MIGRATION.md).

## A. Struktur

- Ein Repo, eine Datenbank, vier Pakete: **core**, **trading** (Strategie-Laufzeit, Portfolio
  Manager, Risk Manager, Order State Manager, Börse, Abgleich, Notabschaltung),
  **intelligence** (Marktdaten, Spread-Aufzeichnung, Marktphasen, News, Sentiment, Makro),
  **research** (Backtest, Walk-Forward, Statistik, Strategie-Register).
- Keine Microservices. Research läuft als eigener Prozess, nie im Live-Handelsprozess.
- Einziger Weg zu einer Order: Strategie → Portfolio Manager → Risk Manager (Veto) → Order
  State Manager → Börse.
- PostgreSQL mit Alembic-Migrationen (kein SQLite). Konto-ID in jeder Tabelle. Geld als
  Decimal, Zeit in UTC, Handelstag = UTC-Tag.
- Drei Umgebungen mit eigener Datenbank und Konfiguration: dev (simulierte Börse), paper
  (echte Daten, simulierte Ausführung), live (echte Schlüssel nur hier).

## B. Risikogrenzen

Ersetzen alle bisherigen Werte. Zentral in einer Konfiguration, jede Änderung protokolliert,
kein Agent kann sie ändern.

- Positionsgröße = Risiko / Abstand zum Stop. Risiko = Verlust bei Stop inklusive
  geschätzter Kosten.
- Risiko je Trade: Swing 0,5 %, Day Trading 0,25 % des Gesamtkapitals.
- Offenes Gesamtrisiko aller Positionen: max 1,5 %. BTC, ETH, XRP gelten als ein
  gemeinsamer Risikoblock.
- Gebundenes Kapital: max 50 % (Swing max 35 %, Day Trading max 15 %).
- Tagesverlust 1,5 %: keine neuen Einstiege bis zum nächsten UTC-Tag, Day-Positionen
  schließen. Swing-Positionen bleiben mit ihren Stops.
- Wochenverlust 4 %: keine neuen Einstiege bis zur nächsten Woche.
- Drawdown vom Höchststand 10 %: Pause, nur Stops aktiv.
- Drawdown 15 %: alles glattstellen, Stopp, Neustart nur durch den Admin.
- Trade nur, wenn erwartete Kosten ≤ 15 % des Trade-Risikos.
- Jede Grenze braucht einen Test, der sie auslöst.

## C. Portfolio Manager

Neu, fester Code, vor dem Risk Manager.

- Töpfe und Zuteilung nach Strategie-Status: Approved kleiner fester Betrag, Champions
  teilen ihren Topf nach gleichem Risiko.
- Feste Rangfolge bei konkurrierenden Signalen, Obergrenze je Coin und je Strategie,
  gegensätzliche Signale heben sich auf.
- Jede Entscheidung, auch Ablehnungen, mit Grund ins Journal.
- Keine automatische Kapitalverschiebung nach kurzfristiger Leistung. Die bisherige
  „Lernstufe 1: Kapital umverteilen“ entfällt.

## D. Strategy Lifecycle

- Status: Research, Backtesting, Validation, Challenger (Paper), Approved (live klein),
  Champion, Suspended, Retired.
- Version = Code-Stand + Parametersatz + Datenversion. Ergebnisse, Statuswechsel und
  Freigaben werden gespeichert, nie überschrieben.
- Neue Versionen treten als Challenger im Paper Trading gegen den Champion an. Approved
  und Champion nur mit Freigabe des Admins.
- Marktphasenfilter und Zuteilungsregel sind eigene Einträge mit eigenem Backtest gegen
  „Filter aus“ und „gleiche Zuteilung“.
- Jede Strategie braucht einen Steckbrief mit Begründung, wer auf der Gegenseite Geld
  verliert und warum.

## E. Statistik

- Kennzahlen: Nettorendite, max Drawdown, Sharpe, Sortino, Calmar, Profit Factor,
  Erwartungswert je Trade, Ø Gewinn und Verlust, Trefferquote, Trades, Marktexposition,
  Ergebnis je Marktphase, Handelskosten.
- Vergleich mit Kaufen und Halten bei **gleicher** durchschnittlicher Exposition (z. B.
  40 % investiert gegen 40 % Kaufen und Halten).
- Bootstrap-Unsicherheitsbereiche (Trades; Block-Bootstrap für Tagesrenditen),
  Monte-Carlo-Verteilung des Drawdowns.
- Versuchszähler für jede getestete Variante, Deflated Sharpe Ratio.
- Validation besteht nur, wenn die untere Grenze des Unsicherheitsbereichs nach Kosten
  über null liegt.
- Bestehende Regeln bleiben: Kerze für Kerze, derselbe Code wie live, Walk-Forward,
  6 Monate unberührter Datensatz, Kontrolltests (Zukunftstest, Zufallsstrategie, Kaufen
  und Halten), Härtetest mit doppelten Kosten, Misstrauens-Alarm.

## F. Order State Manager und Betrieb

- Zentrale Zustandsmaschine je Order: erstellt, gesendet, bestätigt, teilweise ausgeführt,
  ausgeführt, storniert, abgelehnt, unbekannt.
- Eine Order-Warteschlange. Eigene Order-ID vor dem Senden speichern. Nach Timeout erst
  mit dieser ID nachfragen, nie blind neu senden.
- Position = tatsächlich ausgeführte Menge. „Unbekannt“ blockiert den Markt bis zum
  Abgleich.
- Abgleich mit dem Börsenkonto regelmäßig und nach jedem Neustart oder Abbruch. Die Börse
  ist die Wahrheit. Bei Abweichung stoppen, melden.
- Notabschaltung als eigenes Programm, unabhängig vom Bot, zwei Stufen: Pause (keine neuen
  Orders, Stops bleiben) und Glattstellen (alles stornieren, alles verkaufen, beenden).
- Tägliche Datenbanksicherung außerhalb des Servers, Wiederherstellung getestet.
- Ausfalltests gegen eine simulierte Börse: Abbruch, Timeout, Ablehnung, Teilausführung,
  Neustart mitten im Trade, doppelte Nachricht, Anfragesperre.

## G. Bitvavo

Geprüft am 09.12.2026. Vor dem Bau der Anbindung erneut in der offiziellen Doku prüfen und
nach `docs/BITVAVO.md` schreiben.

- Gebühren: Euro-Märkte 0,15 % Maker / 0,25 % Taker. USDC-Märkte 0,05 % / 0,05 %. Tausch
  USDC/EUR 0,10 % je Richtung.
- Swing auf Euro-Paaren mit Limit-Orders. Day Trading auf USDC-Paaren (BTC-USDC, ETH-USDC,
  XRP-USDC), Market-Orders erlaubt.
- USDC-Paare existieren erst seit Juli 2024: lange Backtests auf Euro-Paaren. USDC-Märkte
  sind dünner: Spread und Tiefe dauerhaft aufzeichnen, in Phase 1 eine Woche messen.
- Ordertypen: market, limit, stopLoss, stopLossLimit, takeProfit, takeProfitLimit. Kein
  kombinierter Stop-und-Ziel-Auftrag gefunden: Stop liegt immer an der Börse, das
  Gewinnziel verwaltet der Bot.
- operatorId (Zahl) ist Pflicht bei jeder Handelsanfrage. clientOrderId für eigene
  Order-IDs.
- Limit 1000 Gewichtspunkte pro Minute. Offene Orders je Markt abfragen (5 Punkte), nicht
  für alle Märkte (100 Punkte). Zentraler Zähler mit Reserve, Stornieren und Stops haben
  Vorrang.
- Kerzen: max 1440 je Anfrage, Intervalle ohne Handel fehlen. Lücken erkennen und als „kein
  Handel“ auffüllen.

## H. Agenten und Module

- KI-Agenten nur, wo Sprache verstanden werden muss: News, Sentiment-Texte, Makro/Politik,
  Analyse (alle im Schattenmodus), dazu Critic als Pflichtschritt vor Validation.
  Research-Agent erst später, mit festem Versuchsbudget pro Monat.
- Normaler Code, keine KI: Performance, System Health, Korrelation, Marktmikrostruktur (in
  V1 nur aufzeichnen), später Derivate und On-Chain.
- Jeder Agent einzeln schaltbar, feste strukturierte Ausgabe, kein Zugriff auf Schlüssel,
  Orders oder Konfiguration.
- Je Aufruf protokollieren: Quelle, Prompt-Version, Modellversion, Antwort, Antwortzeit,
  Kosten. Modellversion fest.

## I. Kosten

- Tageslimit für KI-Aufrufe, technisch erzwungen, Startwert 10 € pro Monat. Kleines Modell,
  Aufruf nur bei neuen Meldungen und bei Signalen, nie bei jeder Kerze. Keine
  kostenpflichtigen Daten.
- Dashboard zeigt Ergebnis vor und nach Betriebskosten.

## J. Dashboard V1

Nur lesend, mit Anmeldung: Overview, Strategies (Register mit Status und Versionen), Risk
Center, Journal, Infrastructure. Weitere Bereiche nur in der Navigation vorsehen, nicht
bauen.

## K. Reihenfolge

Ersetzt den Wochenplan. Eine Phase ist erst fertig, wenn ihr Prüfpunkt bestanden ist.

0. Migration auf V1.1
1. Daten und Backtest-Kern
2. Strategien, Statistik, Register
3. Portfolio, Risk, Order State Manager gegen simulierte Börse
4. Paper Trading auf dem Server, Monitoring, Notabschaltung, Backups, Dashboard, Agenten im
   Schattenmodus
5. Sicherheitsprüfung und Mikro-Live
6. Approved
7. Research-Agent

**Nicht bauen:** Kundenoberfläche, Abrechnung, weitere Börsen, Research-Agent, On-Chain,
Derivate, maschinelles Lernen, übrige Dashboard-Bereiche.

## Arbeitsregeln (gelten für jede Etappe und jeden Commit)

### Prüfung am Ende jeder Etappe

Zusätzlich zu den normalen Tests startet ein separater Prüf-Agent, der den Bau nicht gesehen
hat. Er bekommt nur den Bauplan und den Code und sucht aktiv Fehler:

1. Abgleich mit dem Bauplan: Was fehlt, was weicht ab, was ist nur als Platzhalter gebaut?
2. Handrechnung: 3 zufällige Trades aus dem Backtest von Hand nachrechnen (Einstieg,
   Ausstieg, Gebühren, Slippage, Ergebnis).
3. Zukunftstest: Daten nach einem Stichtag verändern und prüfen, dass sich kein Signal vor
   dem Stichtag ändert.
4. Kontrolltest: Eine Zufallsstrategie darf nach Kosten keinen Gewinn zeigen. Kaufen und
   Halten muss exakt die Kursentwicklung minus Gebühren ergeben.
5. Fehlerfälle: Datenlücke, abgelehnte Order, Verbindungsabbruch, Neustart mitten im Trade.
6. Tests prüfen: Testen die Tests wirklich das Verhalten, oder laufen sie nur durch?

Der Prüfer schreibt seine Funde in `REVIEW.md`. Alle Funde werden behoben und im
Etappenbericht aufgelistet. Wurde nichts gefunden, steht das ausdrücklich im Bericht.

### Sicherheitsregeln

- Secrets nur über Umgebungsvariablen. `.env` in `.gitignore`. Secret-Scanner (gitleaks) als
  Pre-Commit-Hook und im Test.
- Keine Secrets, Schlüssel oder Kontostände in Logs.
- Geldbeträge und Preise mit Decimal, nie float. Zeiten immer UTC.
- Kein `except: pass`, keine stillen Standardwerte bei Fehlern. Bei unerwartetem Zustand:
  stoppen und alarmieren.
- Jede Abhängigkeit vor dem Einbau prüfen (existiert, verbreitet, gepflegt). Versionen fest
  pinnen, Lockfile, Audit im Test.
- Externe APIs nie aus dem Gedächtnis: erst Doku lesen, dann ein Lese-Test gegen die echte
  Schnittstelle.
- Dashboard und API: Anmeldung auf jedem Endpunkt, keine Debug-Routen, parametrisierte
  Datenbankabfragen, CORS eng.
- Alle Orders laufen durch eine einzige Warteschlange, damit gleichzeitige Ereignisse keine
  doppelten Orders erzeugen.
- Texte aus News und Telegram sind fremde Daten. Agenten haben keinen Zugriff auf Schlüssel,
  Orders oder Einstellungen.
- Telegram-Befehle nur von der hinterlegten Chat-ID, nur Stoppen und Status.
- Nichts als fertig melden, was Platzhalter oder TODO enthält.


---

# V1.1 final

Stand 09.12.2026. Final geprüft und ab jetzt verbindliche Entwicklungsgrundlage. Enthält die
V1.1-Ergänzung vollständig. **Bei Widerspruch gilt V1.1 final.** Die Grundarchitektur bleibt.
Nichts wird neu gebaut, was schon funktioniert.

**Vorgehen.** (1) Vorhandenen Stand analysieren und in `docs/V1.1-MIGRATION.md` festhalten.
(2) Reihenfolge nach Priorität: (a) Datenmodell und Struktur, (b) Risikokonfiguration,
(c) Backtest-Korrektheit und Reproduzierbarkeit, (d) alles Weitere in der Phase, in die es
gehört. (3) Alle bisherigen Tests müssen nach der Migration grün sein.

**Änderungsregel.** Der Bauplan ändert sich nur noch durch eine konkrete technische
Erkenntnis, ein Testergebnis, eine nachgewiesene Schwachstelle oder eine geänderte äußere
Tatsache (z. B. Börsen-API). Jede Änderung steht mit Datum, Anlass und Beleg in
`docs/BAUPLAN-AENDERUNGEN.md`. Abweichungen werden vorgeschlagen, nicht stillschweigend
umgesetzt.

## A. Struktur

- Ein Repo, eine Datenbank, vier Pakete: `core`, `trading` (Strategie-Laufzeit, Portfolio
  Manager, Risk Manager, Order State Manager, Börse, Abgleich, Notabschaltung),
  `intelligence` (Marktdaten, Spread-Aufzeichnung, Marktphasen, News, Sentiment, Makro),
  `research` (Backtest, Walk-Forward, Statistik, Strategie-Register).
- Keine Microservices. Research läuft als eigener Prozess, nie im Handelsprozess.
- Einziger Weg zu einer Order: Strategie → Portfolio Manager → Risk Manager (Veto) → Order
  State Manager → Börse.
- PostgreSQL mit Alembic (kein SQLite). Konto-ID in jeder Tabelle. Geld als Decimal, Zeit in
  UTC, Handelstag = UTC-Tag.
- Umgebungen `dev` (simulierte Börse), `paper` (echte Daten, simulierte Ausführung), `live`
  (echte Schlüssel nur hier), je eigene Datenbank und Konfiguration.

## B. Risikogrenzen

Ersetzen alle bisherigen Werte. Zentral in einer Konfiguration, jede Änderung protokolliert,
kein Agent kann sie ändern.

- Positionsgröße = Risiko / Abstand zum Stop. Risiko = Verlust bei Stop inklusive
  geschätzter Kosten.
- Risiko je Trade: Swing 0,5 %, Day Trading 0,25 % des Gesamtkapitals.
- Offenes Gesamtrisiko: max 1,5 %. BTC, ETH, XRP sind ein Risikoblock.
- Gebundenes Kapital: max 50 % (Swing max 35 %, Day Trading max 15 %).
- Tagesverlust 1,5 %: keine neuen Einstiege bis zum nächsten UTC-Tag, Day-Positionen
  schließen. Swing-Positionen bleiben mit ihren Stops.
- Wochenverlust 4 %: keine neuen Einstiege bis zur nächsten Woche.
- Drawdown vom Höchststand 10 %: Pause, nur Stops aktiv.
- Drawdown 15 %: glattstellen, Stopp, Neustart nur durch den Nutzer.
- Trade nur, wenn erwartete Kosten ≤ 15 % des Trade-Risikos.
- Jede Grenze braucht einen Test, der sie auslöst.
- Risiken außerhalb der Kapitalbindung:
  - Börsenlimit: auf Bitvavo höchstens das festgelegte Trading-Kapital, Anzeige des
    betroffenen Betrags im Risk Center.
  - Ungenutztes USDC höchstens in Höhe des Day-Trading-Topfs.
  - Stablecoin-Wächter: USDC weicht > 1 % vom Sollwert ab → USDC-Handel pausieren, Alarm.
  - Börsen-Wächter: Störung oder gesperrte Auszahlungen → Pause, Alarm.

## C. Portfolio Manager

Fester Code, vor dem Risk Manager.

- Töpfe und Zuteilung nach Status: Approved kleiner fester Betrag, Champions teilen ihren
  Topf nach gleichem Risiko.
- Feste Rangfolge bei konkurrierenden Signalen, Obergrenze je Coin und je Strategie,
  gegensätzliche Signale heben sich auf.
- Jede Entscheidung, auch Ablehnungen, mit Grund ins Journal.
- Keine automatische Kapitalverschiebung nach kurzfristiger Leistung.

## D. Strategy Lifecycle

- Status: Research, Backtesting, Validation, Challenger (Paper), Approved (live klein),
  Champion, Suspended, Retired.
- Version = Code-Stand + Parametersatz + Datenversion. Ergebnisse, Statuswechsel und
  Freigaben werden gespeichert, nie überschrieben.
- Neue Versionen treten als Challenger gegen den Champion an. Approved und Champion nur mit
  Freigabe des Nutzers.
- Marktphasenfilter und Zuteilungsregel sind eigene Einträge mit eigenem Backtest gegen
  „Filter aus“ und „gleiche Zuteilung“.
- Steckbrief je Strategie mit Begründung, wer auf der Gegenseite Geld verliert und warum.

## E. Datenebenen

- Forschungsdaten: lange Historie der Euro-Paare und einer zweiten Börse. Belegen, ob eine
  Idee grundsätzlich trägt.
- Handelsplatzdaten: Kerzen, Spread, Tiefe und Gebühren genau des Marktes, auf dem
  gehandelt wird.
- Abschließende Validierung immer auf dem Handelsmarkt. Eine Strategie für BTC-USDC besteht
  nicht allein mit BTC-EUR-Ergebnissen. USDC-Ergebnisse in USDC und in Euro ausweisen.
- Reicht die Historie des Handelsmarktes nicht für die Mindestzahl an Trades, verlängert
  sich die Paper-Phase; Status bleibt Challenger.
- Jedes Ergebnis nennt Datenebene und Markt.

## F. Statistik und Freigabekriterien

Statistische Ergebnisse sind Evidenz, kein Beweis künftiger Profitabilität.

Kennzahlen: Nettorendite, max Drawdown, Sharpe, Sortino, Calmar, Profit Factor,
Erwartungswert je Trade, Ø Gewinn und Verlust, Trefferquote, Trades, Marktexposition,
Ergebnis je Marktphase, Handelskosten.

Validation → Challenger nur, wenn ALLE Punkte erfüllt sind:

1. Engine-Kontrolltests grün: Zukunftstest, Kaufen und Halten exakt, Zufallseinstiege
   ergeben im Mittel die negativen Kosten.
2. Mindestens 100 unabhängige Trade-Gruppen (Day Trading) bzw. 30 (Swing), über mehrere
   Marktphasen.
3. Untere Grenze des 90-%-Bootstrap-Intervalls der Nettorendite nach Kosten > 0
   (5.000 Ziehungen, fester Seed).
4. Deflated Sharpe Ratio ≥ 0,90 (für Approved ≥ 0,95). Versuche = alle Varianten der
   Strategie-Familie im Register, mindestens 10.
5. Besser als 95 % von 1.000 Zufallsstrategien mit gleicher Trade-Zahl, Haltedauer und
   Exposition.
6. Besser als Kaufen und Halten bei GLEICHER durchschnittlicher Exposition (mehr Rendite
   bei ähnlichem Risiko oder ähnliche Rendite bei deutlich geringerem Drawdown).
7. Robust: nicht negativ bei doppelten Kosten, nicht negativ ohne die besten 5 % der
   Trades, positiv bei um 20 % verschobenen Parametern, Mehrheit der Walk-Forward-Fenster
   positiv.
8. Handelsplatzspezifische Validierung bestanden (Punkt E).
9. Abschlussprüfung auf dem unberührten Datensatz bestanden.
10. Critic-Bericht ohne offenen Einwand.

Abhängige Trades: Trades derselben Strategie am selben UTC-Tag auf BTC/ETH/XRP oder mit
zeitlicher Überlappung sind EINE Gruppe. Block-Bootstrap der Tagesergebnisse, Blocklänge ≥
längste Haltedauer (Swing mindestens 5 Tage). Im Walk-Forward eine Lücke ≥ längste
Haltedauer zwischen Entwicklungs- und Testabschnitt.

Unberührter Datensatz (letzte 6 Monate): technisch gesperrt für Strategie-Code und
Research, jeder Zugriff protokolliert. Jede Version genau einmal; durchgefallen = Retired,
keine Nachbesserung auf demselben Datensatz. Das Sicherheitsniveau wird durch die Zahl
bisheriger Prüfungen geteilt. Nach 5 Prüfungen verbraucht: geht in die Forschungsdaten,
neuer Datensatz aus neu angefallenen Daten ab 6 Monaten. Solange keiner existiert:
mindestens 12 Wochen Paper statt Abschlussprüfung.

Weiterhin: Kerze für Kerze, derselbe Code wie live, Signal bei Kerzenschluss und Ausführung
frühestens zum nächsten Kurs, Limit-Order nur ausgeführt, wenn der Kurs klar durch das Limit
ging, Versuchszähler, Misstrauens-Alarm (> 30 % Jahresrendite, Sharpe > 2).

## G. Reproduzierbarkeit

Jeder Backtest-Lauf speichert: Commit (Läufe mit ungespeicherten Änderungen sind markiert
und zählen nicht für Freigaben), Strategie-Version und Parameter, Datenversion als Prüfsumme
(Datensätze unveränderlich), Risikokonfiguration und Kostenmodell mit Prüfsumme,
Python-Version, Prüfsumme des Lockfiles, Docker-Image, alle Seeds, Zeitraum, Markt,
Datenebene, Prüfsumme des Ergebnisses. Ein Befehl wiederholt einen Lauf per Kennung und
vergleicht. Ein Test prüft, dass derselbe Lauf zweimal dasselbe Ergebnis liefert.

## H. Order State Manager, Abgleich, Notabschaltung

- Zustände je Order: erstellt, gesendet, bestätigt, teilweise ausgeführt, ausgeführt,
  storniert, abgelehnt, unbekannt.
- Eine Order-Warteschlange. Eigene Order-ID vor dem Senden speichern. Nach Timeout erst mit
  dieser ID nachfragen, nie blind neu senden.
- Position = tatsächlich ausgeführte Menge. „Unbekannt“ blockiert den Markt bis zum
  Abgleich.
- Abgleich regelmäßig und nach jedem Neustart oder Abbruch. Die Börse ist die Wahrheit. Bei
  Abweichung stoppen und melden.
- Notabschaltung als eigenes Programm, unabhängig vom Bot.
  - **Stufe Pause:** keine neuen Orders, Einstiegs-Orders stornieren, Positionen und Stops
    bleiben.
  - **Stufe Glattstellen**, feste Reihenfolge:
    1. Dauerhaftes Stopp-Kennzeichen setzen. Die Warteschlange prüft es vor jedem Senden;
       nicht lesbar = nicht senden.
    2. Handelsprozess bestätigt den Stopp oder wird beendet. Erst dann weiter, damit kein
       zweiter Prozess parallel Orders schickt.
    3. Je Markt: offene Orders stornieren, erneut abfragen, wiederholen, bis mehrere
       Sekunden keine offene Order mehr erscheint.
    4. Bestand von der Börse lesen, nicht aus der Datenbank.
    5. Zum Markt verkaufen. Den Stop eines Marktes erst unmittelbar vor dessen Verkauf
       stornieren; scheitert der Verkauf, Stop sofort wieder setzen.
    6. Erneut abgleichen. „Glattstellung bestätigt“ erst, wenn alle Positionen bis auf
       Reste unter der Mindestordergröße weg sind.
  - Börse nicht erreichbar: nichts stornieren, Stops bleiben, Meldung, Wiederholung mit
    wachsendem Abstand, wiederholter Alarm.
  - Verkauf gescheitert oder teilweise: „Glattstellung unvollständig“ mit Markt und
    Restmenge, weitere Versuche, Alarm bis zur Bestätigung durch den Nutzer.
  - Kurze Handanleitung im Repo: API-Schlüssel in Bitvavo löschen, Positionen in der App
    schließen.
- Tägliche Datenbanksicherung außerhalb des Servers, Wiederherstellung getestet.
- Ausfalltests gegen die simulierte Börse: Abbruch, Timeout, Ablehnung, Teilausführung,
  Neustart mitten im Trade, doppelte Nachricht, Anfragesperre und jeder Fehlerfall der
  Notabschaltung.

## I. Transaktionsdokumentation

Nur Dokumentation, keine steuerliche Bewertung, keine Steuerberechnung.

- Jeder Vorgang: Käufe, Verkäufe, Tausch Euro↔USDC, Gebühren, Ein- und Auszahlungen.
- Je Vorgang: Zeit UTC, Markt, Richtung, Menge, Preis, Gebühr mit Währung, Order- und
  Ausführungs-ID der Börse, Strategie, Konto.
- Euro-Gegenwert zum Ausführungszeitpunkt mit Kurs und Kursquelle (USDC-EUR-Markt von
  Bitvavo).
- Anschaffungskosten und Veräußerungserlöse in Euro, Zuordnung der Verkäufe zu Käufen nach
  Anschaffungsreihenfolge mit Datum und Haltedauer.
- Quelle sind bestätigte Ausführungen der Börse. Regelmäßiger Abgleich mit dem
  Bitvavo-Handelsverlauf. Einträge unveränderlich.
- CSV-Export für frei wählbaren Zeitraum. Paper-Trades getrennt.
- Datenmodell jetzt anlegen, Export fertig und geprüft vor Phase 5.

## J. Bitvavo

Geprüft 09.12.2026. Vor dem Bau der Anbindung erneut in der offiziellen Doku prüfen, Fakten
nach `docs/BITVAVO.md`.

- Gebühren: Euro-Märkte 0,15 % Maker / 0,25 % Taker. USDC-Märkte 0,05 % / 0,05 %. Tausch
  USDC/EUR 0,10 % je Richtung.
- Swing auf Euro-Paaren mit Limit-Orders. Day Trading auf BTC-USDC, ETH-USDC, XRP-USDC,
  Market-Orders erlaubt.
- USDC-Paare existieren seit Juli 2024 und sind dünner: Spread und Tiefe dauerhaft
  aufzeichnen, in Phase 1 eine Woche messen.
- Ordertypen: market, limit, stopLoss, stopLossLimit, takeProfit, takeProfitLimit. Kein
  kombinierter Stop-und-Ziel-Auftrag gefunden: Stop immer an der Börse, Gewinnziel verwaltet
  der Bot.
- operatorId (Zahl) Pflicht bei jeder Handelsanfrage. clientOrderId für eigene Order-IDs.
- 1000 Gewichtspunkte pro Minute. Offene Orders je Markt abfragen (5 Punkte), nicht für alle
  Märkte (100). Zentraler Zähler mit Reserve; Stornieren und Stops haben Vorrang.
- Kerzen: max 1440 je Anfrage, Intervalle ohne Handel fehlen. Lücken erkennen und als „kein
  Handel“ auffüllen.

## K. Agenten, Research, Kosten

- KI-Agenten nur für Sprache: News, Sentiment-Texte, Makro/Politik, Analyse (alle im
  Schattenmodus), Critic als Pflichtschritt vor Validation.
- Normaler Code, keine KI: Performance, System Health, Korrelation, Marktmikrostruktur (in
  V1 nur aufzeichnen).
- Einfache Research-Funktion ab bestandenem Prüfpunkt von Phase 2, unabhängig davon, ob
  eine Start-Strategie besteht oder live handelt: kein freier Code, nur Kombination
  vorhandener Bausteine mit Steckbrief, höchstens 20 Varianten pro Monat, jede zählt im
  Versuchszähler, kein Zugriff auf den unberührten Datensatz, läuft im Research-Prozess,
  Nachrang gegenüber Kapitalschutz und Betrieb.
- Jeder Agent einzeln schaltbar, feste strukturierte Ausgabe, kein Zugriff auf Schlüssel,
  Orders oder Konfiguration. Je Aufruf: Quelle, Prompt-Version, feste Modellversion,
  Antwort, Antwortzeit, Kosten.
- KI-Tageslimit technisch erzwungen, Startwert 10 € pro Monat. Kleines Modell, Aufruf nur
  bei neuen Meldungen und Signalen. Keine kostenpflichtigen Daten. Dashboard zeigt Ergebnis
  vor und nach Betriebskosten.

## L. Dashboard V1

Nur lesend, mit Anmeldung: Overview, Strategies, Risk Center, Journal, Infrastructure.
Übrige Bereiche nur in der Navigation vorsehen.

## M. Reihenfolge

0 Migration auf V1.1 → 1 Daten und Backtest-Kern → 2 Strategien, Statistik, Register
(danach einfache Research-Funktion parallel) → 3 Portfolio, Risk, Order State Manager gegen
simulierte Börse → 4 Paper Trading auf dem Server, Monitoring, Notabschaltung, Backups,
Dashboard, Agenten im Schattenmodus → 5 Sicherheitsprüfung und Mikro-Live → 6 Approved →
7 freie Research-Agenten und Weiteres.

Eine Phase ist erst fertig, wenn ihr Prüfpunkt bestanden ist und der unabhängige Prüf-Agent
seine Funde abgearbeitet sieht.

## Nicht bauen

Kundenoberfläche, Abrechnung, weitere Börsen, frei codierende Research-Agenten, On-Chain,
Derivate, maschinelles Lernen, Steuerberechnung, übrige Dashboard-Bereiche.

Alle bisherigen Regeln (Tests, Prüf-Agent je Etappe, Sicherheitsregeln, keine echten Trades
ohne Freigabe des Nutzers) gelten weiter.
