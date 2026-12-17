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

### Neurechnung mit Engine-Version 2 (10.12.2026)

Seit dem 10.12.2026 rechnen Backtest und Order-Weg die Positionsgröße mit derselben Funktion
(`docs/BAUPLAN-AENDERUNGEN.md`, Engine-Version 2): Risiko je Trade 0,5 % des Kapitals ÷ Abstand zum Stop,
offenes Gesamtrisiko höchstens 1,5 %, gebundenes Kapital Swing höchstens 35 %, höchstens 20 % je Coin und je
Strategie, Abrundung auf die Stellen der Börse. Die Tabelle oben ist mit Version 1 gerechnet (Zielgewicht: bis
zu 100 % des Kapitals in einer Position). Gleiche Daten, gleicher Zeitraum, gleiche Kosten, gleicher Stop;
nur die Größe ist anders.

Zur Kontrolle wurde Version 1 im selben Lauf noch einmal gerechnet: Sie trifft die Zahlen der Tabelle oben auf
die Nachkommastelle. Die Unterschiede kommen also allein von der neuen Größe.

| Strategie | Daten | Rendite alt → neu | bei doppeltem Spread alt → neu | max. Rückgang alt → neu | Trades alt → neu | Trade-Gruppen alt → neu | im Mittel investiert alt → neu | abgelehnte Einstiege neu |
|---|---|---|---|---|---|---|---|---|
| sma_trend | Bitvavo | −17,1 % → +0,1 % | −17,3 % → +0,0 % | 37,2 % → 4,0 % | 14 → 11 | 7 → 7 | 31,6 % → 3,3 % | 3 |
| breakout | Bitvavo | +32,9 % → −0,1 % | +31,4 % → −0,3 % | 38,8 % → 5,5 % | 68 → 60 | 31 → 31 | 33,5 % → 4,2 % | 8 |
| rsi_reversion | Bitvavo | −23,7 % → −5,1 % | −24,3 % → −5,3 % | 23,7 % → 5,2 % | 51 → 51 | 34 → 34 | 5,4 % → 1,2 % | 0 |
| sma_trend | Kraken | +339,0 % → +47,2 % | +337,5 % → +47,0 % | 55,1 % → 23,7 % | 26 → 18 | 10 → 10 | 38,8 % → 6,8 % | 8 |
| breakout | Kraken | +837,5 % → +40,5 % | +820,4 % → +40,1 % | 54,0 % → 7,8 % | 117 → 98 | 52 → 53 | 33,7 % → 4,1 % | 19 |
| rsi_reversion | Kraken | −18,2 % → −2,0 % | −19,2 % → −2,3 % | 39,7 % → 9,4 % | 93 → 93 | 68 → 68 | 4,5 % → 1,0 % | 0 |

Kaufen und Halten (Messlatte, ohne Stop) bleibt unverändert: Bitvavo +137,1 % / +6,5 % / −4,2 %, Kraken
+403,3 % / +269,1 % / +174,2 % (je nach Zeitraum der Strategie).

Was das heißt:

- Mit den Risikogrenzen aus Bauplan V1.1 ist im Mittel nur 1 bis 7 % des Kapitals investiert. Gewinne und
  Verluste schrumpfen entsprechend; der größte Rückgang fällt von 24 bis 55 % auf 4 bis 24 %.
- Abgelehnte Einstiege: Bei sma_trend und breakout ist das offene Gesamtrisiko (1,5 %) oft schon durch zwei bis
  drei Positionen belegt; ein drittes oder viertes Signal wird dann abgelehnt, genau wie im Order-Weg.
- Die Sharpe Ratio ändert sich weniger als die Rendite (breakout Kraken 0,91 → 0,75, sma_trend Kraken 0,66 → 0,47):
  Die Rangfolge der Strategien bleibt ungefähr, die Beträge sind klein.
- Der Vergleich mit Kaufen und Halten bei voller Investition ist jetzt noch ungleicher; Punkt 6 des
  Prüfprogramms vergleicht ohnehin mit gleicher durchschnittlicher Exposition.

Rahmen der Neurechnung (Vorgabe vom 10.12.2026):

- Nur die drei Swing-Strategien sma_trend, breakout und rsi_reversion. momentum_rotation und die vier
  Day-Trading-Strategien sind Retired und wurden nicht neu gerechnet.
- Skript: `scripts/phase2_engine2_vergleich.py` (alte Engine aus Commit `8888061`). Gerechnet in einer eigenen Wegwerf-Datenbank, in die nur Tageskerzen **vor** dem unberührten Datensatz
  (vor dem 09.06.2026) kopiert wurden. Der unberührte Datensatz wurde nicht gelesen.
- Nichts davon zählt im Versuchszähler: Die Läufe wurden nicht gespeichert (kein Eintrag in `experiments` oder
  `backtest_runs` der Arbeitsdatenbank).
- Das Freigabe-Prüfprogramm (zehn Punkte) wurde **nicht** neu gerechnet. Kein Status hat sich geändert; ein
  Statuswechsel geht nur über eine reguläre Validation mit allen zehn Kriterien.
- Die Läufe der Tabelle oben (Version 1) bleiben gespeichert. `trady rerun` wiederholt sie nicht mit dem neuen
  Code, sondern verweist auf den damaligen Commit.

### Neurechnung mit Engine-Version 3: Kurssprung-Schutz (17.12.2026)

Seit dem 17.12.2026 gilt in Backtest und Order-Weg wieder der Kurssprung-Schutz aus Bauplan 7
(`docs/BAUPLAN-AENDERUNGEN.md`, Engine-Version 3, Prüfung P3-F13): Bewegt sich der Schlusskurs der Signalkerze
um mehr als 15 % gegenüber der Kerze davor, gibt es in diesem Markt keinen Einstieg. Sonst ist nichts anders:
gleiche Daten, gleicher Zeitraum, gleiche Kosten, gleicher Stop, gleiche Größe.

„Alt“ ist Version 2 (Tabelle darüber, Spalte „neu“), „neu“ ist Version 3. Zur Kontrolle wurde Version 2 im selben
Lauf noch einmal gerechnet: Sie trifft die Zahlen vom 10.12.2026 genau.

| Strategie | Daten | Rendite alt → neu | bei doppeltem Spread alt → neu | max. Rückgang alt → neu | Trades alt → neu | Trade-Gruppen alt → neu | Sharpe alt → neu | abgelehnte Einstiege alt → neu | davon Kurssprung |
|---|---|---|---|---|---|---|---|---|---|
| sma_trend | Bitvavo | +0,07 % → +0,07 % | +0,05 % → +0,05 % | 4,03 % → 4,03 % | 11 → 11 | 7 → 7 | 0,02 → 0,02 | 3 → 3 | 0 |
| breakout | Bitvavo | −0,12 % → +0,99 % | −0,25 % → +0,86 % | 5,52 % → 4,93 % | 60 → 55 | 31 → 29 | 0,01 → 0,09 | 8 → 13 | 6 |
| rsi_reversion | Bitvavo | −5,13 % → −4,84 % | −5,28 % → −4,97 % | 5,23 % → 5,23 % | 51 → 48 | 34 → 33 | −0,41 → −0,44 | 0 → 3 | 3 |
| sma_trend | Kraken | +47,17 % → +47,17 % | +46,95 % → +46,95 % | 23,72 % → 23,72 % | 18 → 18 | 10 → 10 | 0,47 → 0,47 | 8 → 8 | 0 |
| breakout | Kraken | +40,50 % → +41,93 % | +40,10 % → +41,53 % | 7,84 % → 7,83 % | 98 → 91 | 53 → 49 | 0,75 → 0,78 | 19 → 26 | 10 |
| rsi_reversion | Kraken | −1,98 % → +0,23 % | −2,29 % → −0,07 % | 9,39 % → 7,35 % | 93 → 86 | 68 → 64 | −0,06 → 0,02 | 0 → 7 | 7 |

Im Mittel investiert bleibt gleich (1,0 bis 6,8 %). Kaufen und Halten ist unverändert.

Was das heißt:

- **sma_trend:** unverändert. Das Signal (Kreuzung gleitender Durchschnitte) fiel nie auf eine Kerze mit mehr als
  15 % Bewegung.
- **breakout:** 6 (Bitvavo) und 10 (Kraken) Einstiege abgelehnt. Ein Ausbruch entsteht oft gerade durch eine
  große Kerze. Die Zahl der Trades sinkt stärker als die Zahl der Ablehnungen durch den Kurssprung, weil manche
  dieser Einstiege mehrere Märkte am selben Tag betrafen und andere Ablehnungen (offenes Gesamtrisiko) sich
  dadurch verschieben. Das Ergebnis ist etwas besser, der Rückgang etwas kleiner.
- **rsi_reversion:** 3 und 7 Einstiege abgelehnt, alle nach Abstürzen (der RSI fällt nach einer großen roten
  Kerze unter die Schwelle). Das Ergebnis ist etwas besser, bleibt aber um null oder negativ.
- Die Unterschiede sind klein und beruhen auf wenigen Trades (3 bis 10 je Reihe). Sie sind kein Beleg, dass der
  Schutz die Strategien besser macht. Er ist eine technische Sicherung, keine Optimierung.

Rahmen der Neurechnung (Vorgabe vom 17.12.2026):

- Skript: `scripts/phase2_engine3_vergleich.py` (alte Engine aus Commit `39d1940`, dem letzten Stand der
  Version 2). Gerechnet in derselben Wegwerf-Datenbank wie am 10.12.2026, mit Tageskerzen **vor** dem unberührten
  Datensatz (vor dem 09.06.2026). Der unberührte Datensatz wurde nicht gelesen.
- Nichts davon zählt im Versuchszähler: Die Läufe wurden nicht gespeichert.
- Das Freigabe-Prüfprogramm wurde **nicht** neu gerechnet. Kein Status hat sich geändert; ein Statuswechsel geht
  nur über eine reguläre Validation.
- Gespeicherte Läufe der Version 2 wiederholt `trady rerun` nicht mit dem neuen Code.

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
