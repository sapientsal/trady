# Phase 2: Ergebnisse auf echten Daten

Stand 09.12.2026. Alle Läufe stehen mit Prüfsumme in der Datenbank (`trady runs`, `trady versions`) und lassen sich
mit `trady rerun <id>` wiederholen. Gerechnet wurde nach Kosten, in Euro, mit dem Stop aus dem Steckbrief.

**Wichtig:** Spread und Orderbuchtiefe sind noch nicht gemessen (der Server fehlt). Darum zählt kein Lauf als
Validierung auf dem Handelsmarkt, und Punkt 8 des Prüfprogramms ist bei allen Versionen offen. Die Spreads sind
vorsichtig angenommen; jedes Ergebnis steht zusätzlich mit doppeltem Spread da.

## Kurzfassung

- **Keine der acht Start-Strategien besteht das Freigabe-Prüfprogramm.** Alle bleiben im Status Validation.
- Am weitesten kommt **Breakout** auf den langen Kraken-Daten (ab 2018): 4 von 10 Punkten.
- **Alle vier Day-Trading-Strategien verlieren nach Kosten deutlich**, auch auf den günstigen USDC-Paaren.
- Die USDC-Historie reicht für die Mindestzahl an Trade-Gruppen (100): 215 bis 301 Gruppen je Strategie.
- Day Trading auf Euro-Paaren erfüllt die Kostenregel (höchstens 15 % des Trade-Risikos) praktisch nicht.

**Berichtigung nach der Prüfung (Fund P2-F01):** Punkt 6 hat zunächst mit dem Anteil der Zeit im Markt gerechnet
statt mit dem durchschnittlich investierten Anteil. Dadurch galt Punkt 6 bei den Versionen 2 und 10 fälschlich als
erfüllt. Die Tabellen unten zeigen den berichtigten Stand (Version 10: 4 statt 5 Punkte, Version 2: 1 statt 2).
Die Day-Trading-Versionen sind nicht betroffen (Punkt 6 war dort ohnehin nicht erfüllt).

## Swing-Strategien (Tageskerzen, BTC, ETH, XRP gegen Euro)

Ein Lauf über den ganzen Zeitraum der Entwicklungsdaten (bis 09.06.2026; danach beginnt der unberührte Datensatz):

| Strategie | Daten | Zeitraum | Rendite | bei doppeltem Spread | Kaufen und Halten | max. Rückgang | Trades | Trade-Gruppen |
|---|---|---|---|---|---|---|---|---|
| sma_trend | Bitvavo | 4,0 Jahre | −17,1 % | −17,3 % | +137,1 % | 37,2 % | 14 | 7 |
| breakout | Bitvavo | 4,4 Jahre | +32,9 % | +31,4 % | +6,5 % | 38,8 % | 68 | 31 |
| rsi_reversion | Bitvavo | 4,5 Jahre | −23,7 % | −24,3 % | −4,2 % | 23,7 % | 51 | 34 |
| momentum_rotation | Bitvavo | 4,4 Jahre | +191,1 % | +183,3 % | +17,6 % | 48,2 % | 49 | 49 |
| sma_trend | Kraken | 7,9 Jahre | +339,0 % | +337,5 % | +403,3 % | 55,1 % | 26 | 10 |
| breakout | Kraken | 8,3 Jahre | +837,5 % | +820,4 % | +269,1 % | 54,0 % | 117 | 52 |
| rsi_reversion | Kraken | 8,4 Jahre | −18,2 % | −19,2 % | +174,2 % | 39,7 % | 93 | 68 |
| momentum_rotation | Kraken | 8,3 Jahre | +9,1 % | +3,4 % | +277,0 % | 69,7 % | 106 | 106 |

Kraken-Daten sind Forschungsdaten (längere Historie). Gehandelt wird auf Bitvavo.

### Freigabe-Prüfprogramm (nur ungesehene Abschnitte, Walk-Forward)

Die zehn Punkte: 1 Kontrolltests, 2 Trade-Gruppen, 3 Bootstrap, 4 Deflated Sharpe Ratio, 5 besser als Zufall,
6 besser als Kaufen und Halten bei gleicher Exposition, 7 Robustheit, 8 Handelsmarkt, 9 Abschlussprüfung, 10 Critic.

| Version | Strategie | Daten | erfüllt | Trade-Gruppen (nötig 30) | Nettorendite, 90-%-Bereich | DSR (nötig 0,90) | besser als … % der Zufallsstrategien (nötig 95) |
|---|---|---|---|---|---|---|---|
| 1 | sma_trend | Bitvavo | 1 von 10 (Punkt 1) | 2 | −6,0 % (−22,1 bis +13,9) | 0,04 | 54,1 |
| 2 | breakout | Bitvavo | 1 von 10 (1) | 14 | +60,0 % (−44,7 bis +527,7) | 0,34 | 85,1 |
| 3 | rsi_reversion | Bitvavo | 1 von 10 (1) | 15 | −10,6 % (−25,2 bis +4,7) | 0,01 | 15,1 |
| 4 | momentum_rotation | Bitvavo | 1 von 10 (1) | 24 | +67,6 % (−72,5 bis +1211,5) | 0,29 | 75,0 |
| 9 | sma_trend | Kraken | 1 von 10 (1) | 7 | +46,6 % (−55,6 bis +476,6) | 0,24 | 69,8 |
| 10 | breakout | Kraken | **4 von 10** (1, 2, 3, 5) | 39 | +480,8 % (+21,4 bis +3050,5) | 0,84 | 96,0 |
| 11 | rsi_reversion | Kraken | 2 von 10 (1, 2) | 39 | −10,0 % (−40,3 bis +32,8) | 0,04 | 29,9 |
| 12 | momentum_rotation | Kraken | 2 von 10 (1, 2) | 71 | +802,5 % (−30,1 bis +13404,3) | 0,74 | 83,3 |

Was Breakout (Version 10) noch fehlt:

- Punkt 4: Deflated Sharpe Ratio 0,84 statt 0,90.
- Punkt 6: Die Strategie macht +480,8 % bei 53,7 % maximalem Rückgang. Kaufen und Halten mit derselben
  durchschnittlichen Exposition (33 %) macht +193,6 % bei 34,1 %. Die Strategie hat also mehr Rendite, aber deutlich
  mehr Risiko, als ihr bei dieser Exposition zusteht (Grenze: das 1,2-Fache).
- Punkt 7: Ohne die besten 5 % der Trades (5 Stück) ist das Ergebnis negativ. Der Gewinn hängt an wenigen großen Trades.
- Punkt 8: Auf Bitvavo selbst +32,9 % mit 31 Trade-Gruppen, aber Spread und Tiefe sind nicht gemessen.
- Punkt 9: Abschlussprüfung geht erst, wenn 1 bis 8 erfüllt sind.
- Punkt 10: Der Critic hat einen offenen Einwand (Jahresrendite 38 % liegt über der Alarmschwelle von 30 %),
  und der Sprachmodell-Teil des Critic ist ohne Anthropic-Schlüssel nicht gelaufen.

### Auffälligkeit: momentum_rotation hängt am Starttag

Die Strategie schichtet alle 7 Tage um. Je nachdem, an welchem Tag der Lauf beginnt, fällt der Umschichtungstag auf
einen anderen Wochentag. Auf den Kraken-Daten, sonst alles gleich:

| Start | Rendite bis 09.06.2026 |
|---|---|
| 13.01.2018 | +9,1 % |
| 14.01.2018 | −34,9 % |
| 15.01.2018 | +657,1 % |
| 16.01.2018 | +140,6 % |
| 18.01.2018 | +66,5 % |

Ein Ergebnis, das so stark vom Starttag abhängt, ist Zufall und keine Aussage. Das Prüfprogramm lässt die Strategie
auch so nicht durch (Bootstrap, DSR, Zufallsvergleich, Robustheit). Vorschlag, nicht umgesetzt: einen Test „Starttag
um 1 bis 6 Tage verschoben“ in Punkt 7 (Robustheit) aufnehmen. Das wäre eine Ergänzung des Bauplans (Abschnitt F)
und steht darum in `docs/BAUPLAN-AENDERUNGEN.md` als Vorschlag.

## Day-Trading-Strategien (15-Minuten-Kerzen, BTC, ETH, XRP gegen USDC)

USDC-Paare sind erst ab 2025 brauchbar. Entwicklungsdaten: 01.01.2025 bis 09.06.2026 (1,4 Jahre).

| Strategie | Rendite | bei doppeltem Spread | Kaufen und Halten | Trades | Trade-Gruppen im ganzen Zeitraum |
|---|---|---|---|---|---|
| vwap_reversion | −68,8 % | −75,2 % | −48,3 % | 1183 | 393 |
| opening_range_breakout | −54,0 % | −62,3 % | −48,1 % | 983 | 397 |
| intraday_momentum | −84,8 % | −90,6 % | −48,4 % | 2400 | 524 |
| volatility_squeeze | −62,4 % | −68,9 % | −50,8 % | 960 | 426 |

Prüfprogramm (Walk-Forward mit 180 Tagen Training und 60 Tagen Test, weil die Historie für die üblichen 730 und
180 Tage nicht reicht):

| Version | Strategie | erfüllt | Trade-Gruppen in den ungesehenen Abschnitten (nötig 100) | Nettorendite, 90-%-Bereich | positive Fenster |
|---|---|---|---|---|---|
| 5 | vwap_reversion | 2 von 10 (1, 2) | 215 | −48,7 % (−59,8 bis −34,8) | 0 von 5 |
| 6 | opening_range_breakout | 3 von 10 (1, 2, 5) | 221 | −24,9 % (−42,6 bis −2,1) | 1 von 5 |
| 7 | intraday_momentum | 2 von 10 (1, 2) | 301 | −65,4 % (−71,5 bis −57,5) | 0 von 5 |
| 8 | volatility_squeeze | 2 von 10 (1, 2) | 241 | −39,9 % (−50,2 bis −27,5) | 0 von 5 |

**Zur Frage der Trade-Gruppen (Listenpunkt 29):** Die USDC-Historie gibt bei allen vier Strategien mehr als die
verlangten 100 unabhängigen Gruppen her, und zwar in allen drei Marktphasen. Die Mindestzahl ist also nicht das
Hindernis. Das Hindernis ist, dass alle vier nach Kosten verlieren. Der Zeitraum ist außerdem kurz (1,4 Jahre) und
war für die drei Coins ein Abwärtsmarkt (Kaufen und Halten rund −48 %).

Hinweis zu Punkt 5 bei Version 6: Die Strategie ist „besser als 97,4 % der Zufallsstrategien“ und gilt damit als
erfüllt, obwohl sie Geld verliert. Die Zufallsstrategien verlieren nur noch mehr. Der Punkt misst, ob die Einstiege
besser als Zufall sind, nicht ob die Strategie Gewinn macht; das prüfen die Punkte 3 und 7.

## Kostenregel: Kosten höchstens 15 % des Trade-Risikos (Listenpunkt 30)

Befehl: `trady cost-check --area daytrading`. Gerechnet wird eine Rundreise (Gebühr, halber Spread, Slippage) gegen
den Stop-Abstand der Strategie. Spalten: Anteil der Kosten am Trade-Risiko.

**Euro-Paare** (Maker 0,15 %, Taker 0,25 %, halber Spread 0,03 % angenommen, Slippage 0,05 %):

| Strategie | Stop | Market rein, Market raus | Limit rein, Market raus | Limit rein, Limit raus |
|---|---|---|---|---|
| vwap_reversion | 1,5 % | 31 % nein | 24 % nein | 17 % nein |
| opening_range_breakout | 2,0 % | 25 % nein | 19 % nein | 13 % ja |
| intraday_momentum | 0,6 % | 52 % nein | 44 % nein | 33 % nein |
| volatility_squeeze | 1,5 % | 31 % nein | 24 % nein | 17 % nein |

Kleinster Stop-Abstand, mit dem die Regel auf Euro-Paaren erfüllt ist: 3,74 % (Market/Market), 2,72 %
(Limit/Market), 1,70 % (Limit/Limit). Bei doppeltem Spread: 4,08 %, 2,89 %, 1,70 %.

**Antwort auf die Frage:** Mit Limit-Orders auf beiden Seiten ginge es auf Euro-Paaren erst ab 1,7 % Stop-Abstand.
Das hat nur eine der vier Strategien. Dazu kommt: Ein Stop ist an der Börse eine Market-Order. Wird der Trade am
Stop beendet, gilt die mittlere Spalte, und dort braucht es 2,7 % Abstand. Das ist für Day Trading sehr weit. Auf
Euro-Paaren erfüllt Day Trading die Kostenregel also praktisch nicht. Eine Entscheidung treffe ich dazu nicht.

**USDC-Paare** (Maker und Taker 0,05 %): kleinster Stop-Abstand 1,47 % / 1,02 % / 0,57 %. Drei der vier Strategien
erfüllen die Regel in allen Spalten; intraday_momentum (Stop 0,6 %) nur mit Limit-Orders auf beiden Seiten. Bei
doppeltem Spread fallen vwap_reversion und volatility_squeeze in der Spalte Market/Market knapp durch (18 %).

## Was das bedeutet

- Das Prüfprogramm tut, was es soll: Es lässt auf echten Daten nichts durch, was nur in einem einzelnen Lauf gut
  aussieht (momentum_rotation auf Bitvavo: +191 % im Einzellauf, 1 von 10 Punkten im Prüfprogramm).
- Die Start-Strategien sind einfache Lehrbuch-Strategien. Dass keine besteht, ist kein Fehler des Systems, sondern
  der erwartbare Befund. Die Suche nach besseren Varianten ist Aufgabe der Research-Funktion (Bauplan K) und läuft
  durch dasselbe Prüfprogramm.
- Vor einer echten Aussage über Bitvavo fehlt weiterhin die Woche Spread- und Tiefenmessung (Server).
