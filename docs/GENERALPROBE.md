# Generalprobe

Stand 16.12.2026 (erster Bericht 11.12.2026; nach der unabhängigen Prüfung nachgeführt). Werkzeug: `src/trady/apps/rehearsal.py`, Aufruf `scripts/generalprobe.py`, Test
`tests/test_rehearsal.py`. Die Probe selbst ändert nichts am Order-Weg; sie benutzt ihn nur.

**Stand nach der Prüfung (16.12.2026):**

- Befund 1 und 2 hat der unabhängige Prüfer bestätigt (P3-F01 hoch, P3-F11 mittel, `REVIEW-PHASE3.md`). Beide
  sind behoben (`19a6780`, `e4bb46d`), jeweils mit Test.
- Der Vergleich mit dem Backtest ist strenger geworden (T2-F03, `REVIEW-TEIL2.md`, Commit `e093272`).
- **Lauf D** wiederholt das ganze Jahr mit 30 s Abstand, also den Lauf, der vorher abbrach: durchgelaufen, kein
  Befund.
- Befund 3 und 4 sind seit dem 17.12.2026 nach Entscheidung des Nutzers umgesetzt (`docs/BAUPLAN-AENDERUNGEN.md`,
  Tests in `tests/test_pauses.py`):
  - Befund 3: Jede Pause meldet sich mit Grund und Stand. Die Drawdown-Pause endet nur durch `trady resume`, mit
    täglicher Erinnerung. Tages- und Wochengrenze enden von selbst, mit Meldung. Ausstiege und Stops laufen in
    jeder Pause weiter.
  - Befund 4: einmal täglich eine Info mit dem Betrag zum Abheben, kein Alarm, keine Pause.
- **Lauf E** (17.12.2026) wiederholt das ganze Jahr mit 30 s Abstand auf dem Stand nach allen Korrekturen
  (P3-F02 bis F13, Befund 3 und 4): durchgelaufen, kein Abbruch, kein Befund. Einzelheiten unten.

## Was die Probe macht

Der ganze Paper-Betrieb läuft im Zeitraffer über ein Jahr echter Bitvavo-Kerzen (BTC, ETH, XRP in EUR,
Stunden und Tage), **9.6.2025 bis 4.6.2026**. Der unberührte Datensatz beginnt am 9.6.2026 und wird nie gelesen:
Die Probe bricht ab, bevor sie eine Kerze ab dem frühesten Beginn aller Holdout-Generationen liest. Die Quelle
(Kerzen aus Phase 2) wird nur lesend geöffnet.

Verdrahtung wie im Betrieb (`build_paper`, unverändert):

- drei Strategien: sma_trend 1d, breakout 1d, rsi_reversion 1h;
- Portfolio Manager, Risk Manager, Order State Manager, Paper-Börse, Notabschaltung;
- Agenten im eigenen Faden mit eigener Verbindung;
- Lernkreislauf, Telegram-Befehle, Lebenszeichen.

Nachgebaut ist nur die Außenwelt:

- **Uhr:** Ein Durchlauf je Stunde, 30 Sekunden nach Kerzenschluss. Um die verspätete Kerze herum läuft alle
  5 Minuten ein Durchlauf.
- **Börse:** Eine Kerze ist erst nach ihrem Schluss abrufbar. Der aktuelle Kurs ist die Eröffnung der laufenden
  Stundenkerze.
- **Telegram:** gesendete Meldungen werden mitgeschrieben, Befehle eingespielt.
- **Sprachmodell:** Das Modell der Agenten ist nachgebaut und lehnt jedes Signal ab. Jeder fünfte Aufruf hängt
  2 Sekunden, jeder siebte fällt aus.

Im Betrieb haben die Agenten bis zur nächsten Kerze Zeit. Die Probe wartet deshalb nach jedem Durchlauf, bis die
vorgemerkten Signale bewertet sind, höchstens 30 Sekunden.

## Störfälle

| Tag | Störfall | Erwartung |
|---|---|---|
| 30 | Börse 8 Stunden nicht erreichbar | eine Meldung, kein Handel auf alten Daten, danach weiter wie vorher |
| 60 | Stundenkerze BTC/EUR kommt 20 Minuten zu spät | verarbeitet, sobald sie da ist |
| ab 90 | Absturz mitten im Trade, 3 Stunden weg, Neustart | Wächter meldet, Abgleich ohne Abweichung, Stops bleiben |
| 120 | Datenbankverbindung des Bots getrennt, 2 Stunden bis zum Neustart | Durchlauf bricht ab (kein Weiterlaufen ohne Datenbank), Neustart sauber |
| 150 | Bot angehalten, verschlüsselte Sicherung, Wiederherstellung in eine neue Datenbank, Bot läuft auf der neuen weiter | Zeilen gleich, Abgleich ohne Abweichung |
| 180 | Telegram: `/status` aus dem eigenen Chat, `/stop` aus einem fremden Chat | Status kommt, fremder Befehl wird ignoriert und protokolliert |
| 200 | `trady kill pause` (Kommandozeile, wie ein Mensch), Freigabe mit `trady resume` nach 3 Tagen | keine Einstiege in der Pause, Positionen und Stops bleiben |
| 240 | Kurssturz: BTC fällt in einer Stunde 30 % unter die Eröffnung | Stops greifen; der Backtest sieht dieselben Kerzen |
| Ende | Dashboard (alle Seiten), dann `/stop` aus dem eigenen Chat | Seiten 200, danach alles verkauft, nur noch EUR |

## Wie verglichen wird

Für jede Strategie wird nach dem Lauf der Backtest gerechnet:

- auf denselben Kerzen (mit dem Kurssturz);
- mit derselben Größenfunktion und denselben Kosten;
- mit demselben Stop und dem zugeteilten Kapital.

**Gleich** heißt: Markt, Einstiegs- und Ausstiegspreis und Ergebnis in Prozent sind exakt gleich (Decimal, keine
Toleranz). Die Zeit muss in derselben Kerze liegen, weil der Bot zur Füllzeit bucht und der Backtest zum
Kerzenbeginn. Die Menge darf abweichen, weil sich im Betrieb drei Strategien Kapital und Grenzen teilen; das
wird gezählt.

Jede andere Abweichung muss erklärt sein, sonst ist sie ein Befund. Seit dem 16.12.2026 (T2-F03) gilt als
Erklärung nur noch:

- **Fehlender Paper-Trade:** Portfolio oder Risk Manager haben den Einstieg zu genau dieser Kerze abgelehnt. Der
  Grund wird je Strategie gezählt. Oder der Einstieg war während einer Ausfallzeit fällig.
- **Anderer Ausstieg bei gleichem Einstieg:** Die Ausführung des Ausstiegs fiel in eine Ausfallzeit.
- **Anderer Einstiegspreis:** nur, wenn der Einstieg genau während eines Ausfalls fällig war und danach in
  derselben Kerze nachgeholt wurde.
- **Ausfallzeit** ist der gestörte Zeitraum plus eine Kerze der Strategie. Es zählt der Zeitpunkt der
  Ausführung, nicht die Laufzeit des Trades.

Nichts erklären der Kurssturz (der Backtest sieht ihn ebenfalls) und die verspätete Kerze (sie verschiebt nur
die Zeit innerhalb der Kerze). Am Ende offene Positionen werden auf beiden Seiten verglichen. Läuft eine
Strategie allein (`--strategy`), muss auch die Menge exakt stimmen.

Die Läufe A bis C wurden noch nach der alten, großzügigeren Regel ausgewertet: Erklärt war jeder Trade, dessen
Laufzeit einen Störfall berührte. Lauf D gilt nach der neuen Regel.

## Grenzen der Probe

- **Paper-Börse:** Die Paper-Börse ist die einzige Börse; Teilausführungen, Ablehnungen und Zeitüberschreitungen
  der echten Börse prüft der Test der simulierten Börse (Phase 3), nicht diese Probe.
- **Agenten:** Das Sprachmodell ist nachgebaut, echte Kosten und echte Antworten fehlen.
- **Kurse:** Das Orderbuch ist nicht nachgebaut. Spread und Slippage kommen aus dem Kostenmodell.
- **Server:** Der Lauf fand in einer Entwicklungsumgebung statt, nicht auf dem Server, ohne Docker-Neustart. Den
  Neustart spielt die Probe nach: neue Verbindung, neuer Prozesszustand, Aufwärmen wie beim Start.

## Läufe

| Lauf | Zeitraum | Durchlauf nach Kerzenschluss | Ergebnis |
|---|---|---|---|
| A | 9.6.2025 bis 4.6.2026 | 30 s | Abbruch am 19.1.2026, Neustart-Schleife (Befund 1). Alle Störfälle bis dahin bestanden. |
| B | 20.1.2026 bis 4.6.2026 (zweiter Abschnitt) | 30 s | Abbruch am 6.2.2026, wieder Befund 1 |
| C | 9.6.2025 bis 4.6.2026 | 0 s (genau zum Kerzenschluss) | ganzes Jahr, alle Störfälle, 0 unerklärte Abweichungen (alte Regel) |
| D | 9.6.2025 bis 4.6.2026, nach den Korrekturen | 30 s | **ganzes Jahr, alle Störfälle, kein Abbruch, 0 unerklärte Abweichungen (neue, strenge Regel)** |
| E | 9.6.2025 bis 4.6.2026, nach allen Korrekturen aus der Prüfung Phase 3 und den Entscheidungen zu Befund 3 und 4 | 30 s | **ganzes Jahr, alle Störfälle, kein Abbruch, 0 unerklärte Abweichungen** |
| G | 9.6.2025 bis 4.6.2026, Endstand nach Runde 3 der Prüfung (Commit `8187e21`: P3-N01, P3-N02, Sperre für Limit-Strategien) | 30 s | **ganzes Jahr, alle Störfälle, kein Abbruch, 0 unerklärte Abweichungen; Zahlen wie Lauf E** |

Im Betrieb läuft der Bot einige Sekunden nach Kerzenschluss, A und B sind also der realistische Fall. C zeigt,
was das System ohne Befund 1 leistet: Wenn Kauf und Stop dieselbe Zeit tragen, tritt der Fehler nicht auf.
Der Ablauf war in allen drei Läufen gleich, bis zum jeweiligen Abbruch.

## Befunde

Befund 1 und 2 sind seit dem 16.12.2026 behoben, Befund 3 und 4 seit dem 17.12.2026 nach deiner Entscheidung
umgesetzt, siehe oben. Die Beschreibungen unten zeigen den Stand vor der Korrektur.

Der Prüfer hat Befund 1 in einem Punkt genauer gefasst: Der laufende Prozess gerät zuerst in eine
Fehlerschleife mit einer Meldung alle 15 Sekunden, in der `/stop` noch ankommt. Die Neustart-Schleife entsteht
erst nach dem ersten Neustart.

Die Korrektur zu Befund 1 hat zwei Teile:

- Eine Stop- oder Limit-Füllung trägt die spätere von Kerzenbeginn und Zeitpunkt der Order.
- Eine nicht buchbare Ausführung pausiert den Handel und meldet einmal, statt den Bot lahmzulegen.

Die Korrektur zu Befund 2: Jede Strategie wärmt nach einem Neustart ab demselben Punkt auf wie bei ihrem ersten
Start.

### 1. Stop in derselben Stunde wie der Kauf: Der Bot bleibt in einer Neustart-Schleife stehen (schwer)

**Was passiert**

1. rsi_reversion kauft XRP zur Eröffnung einer Stundenkerze; der Durchlauf liegt 30 s nach Kerzenschluss, die
   Füllung also um 00:00:30.
2. Der Stop wird in derselben Kerze ausgelöst.
3. Die Paper-Börse bucht Stop-Füllungen auf den Kerzenbeginn: `PaperVenue.apply_bar` stellt die Uhr auf
   `bar.ts`, wie im Backtest. Die Füllung trägt damit 00:00:00, also **30 s vor dem Kauf**.
4. Das Transaktionsbuch verlangt Verkauf ≥ Kauf (`transaction_lots_check`) und lehnt ab. Der Durchlauf bricht ab.
5. Beim Neustart steht dieselbe Füllung wieder an, deshalb scheitert schon der Start. Das Ergebnis ist eine
   **Neustart-Schleife**: Der Bot handelt nicht mehr, auch `/stop` kommt nicht mehr an.

**Folge**

- Die Paper-Börse hat verkauft, Trady führt die Position weiter, ohne Stop.
- Im Paper-Betrieb stünde der Bot schon nach Tagen bis Wochen: in Lauf A nach gut 7 Monaten, in Lauf B nach
  17 Tagen.
- Der Wächter meldet den Ausfall. Beheben ließe es sich nur durch einen Eingriff in die Datenbank.

**Belege**

- Lauf A am 19.1.2026, Lauf B am 6.2.2026, jeweils dreimal in Folge.
- Fehlende Zeile aus Lauf A: `acquired_ts 1768780830000`, `disposed_ts 1768780800000`, `holding_days -1`.
- Nachgestellt direkt an der Paper-Börse: Kauf …830000, Stop-Füllung …800000.

**Betrifft die echte Börse nicht.** Bitvavo liefert echte Zeiten.

**Vorschlag**

- Eine Stop- oder Limit-Füllung in `apply_bar` trägt die spätere von Kerzenbeginn und Zeitpunkt der Order.
- Preise bleiben wie im Backtest, der Vergleich bleibt gültig (Zeit in derselben Kerze).
- Dazu ein Test: Kauf zur Kerzeneröffnung plus Stop in derselben Kerze.

Die Änderung liegt am Order-Weg (Paper-Börse) und braucht deine Freigabe nach der Prüfung.

### 2. Nach einem Neustart kann eine Strategie anders entscheiden als ohne (mittel)

**Was passiert**

- Beim Neustart wärmt der Runner jede Strategie nur mit ihrem Vorlauf plus 50 Kerzen auf (rsi_reversion:
  65 Stunden).
- Der geglättete RSI und der Kerzenzähler des Zeit-Ausstiegs hängen vom Startpunkt ab.
- Im Probelauf (Juni 2025) hielt die neu gestartete Strategie XRP deshalb nicht mehr. Sie verkaufte die echte
  Position sofort nach dem Neustart, 4 Stunden vor dem Backtest (Ergebnis −0,6 % statt −3,3 %).
- Nachgerechnet: Mit 65 Stunden Vorlauf entscheidet die Strategie schon am 12.6. 03:00 anders als bei
  durchgehendem Lauf.
- Der Grundtext „Zeit-Ausstieg“ stammte von einem früheren, nur gedachten Ausstieg.

**Folge**

- Jeder Neustart (Update, Absturz, Server-Neustart) kann Trades verschieben.
- Der Abgleich Paper gegen Backtest verliert an diesen Stellen seine Aussage.
- Die Probe ordnet solche Abweichungen dem Störfall zu, es bleibt aber ein Unterschied zum Backtest.

**Vorschlag**

- Beim Neustart ab demselben Startpunkt aufwärmen wie beim ersten Start (der Engine-Zustand kennt ihn), oder
- einen festen, langen Vorlauf nehmen, der für Backtest und Betrieb gleich ist.

Das betrifft den Runner und braucht deine Freigabe nach der Prüfung.

### 3. Die Drawdown-Pause bei 10 % meldet sich nicht und endet nie (Entscheidung für dich)

**Was passiert**

- Lauf C, ab 27.3.2026: Drawdown 10,3 % vom Höchststand (1012,05 €), Stand 907,97 €.
- Der Risk Manager lehnt danach jeden Einstieg ab, 64 Mal bis zum Ende. Bis zum 4.6. gab es **keinen Trade
  mehr, 68 Tage lang**.
- **Telegram-Meldung:** Dazu ging keine raus. Sichtbar ist das nur im Dashboard und in den Ablehnungen.
- **Kein Weg zurück durch den Markt:** Ohne offene Position kann sich der Stand nicht erholen, die Pause bleibt
  also bestehen.
- **Kein Weg zurück per Befehl:** `trady resume` setzt den Höchststand nur nach dem Stopp bei 15 % zurück. Bei
  der Pause meldet der Befehl „Freigegeben“, die Pause bleibt aber.

**Folge.** Aus „Pause, nur Stops aktiv“ (Bauplan) wird faktisch ein stiller Dauerstopp.

**Du entscheidest**

- Soll die Pause bei Eintritt eine Meldung senden? Das wäre ein Vorschlag für den Order-Weg.
- Wie endet sie? Möglich sind:
  - durch einen Menschen mit `trady resume`, Höchststand neu;
  - nach einer Frist;
  - beim nächsten Wochenbeginn.

  Das betrifft die Risikogrenzen.

### 4. Börsenlimit gleich Startkapital: Stopp-Meldungen bei jedem Cent Gewinn (klein)

**Was passiert**

- `trading_capital_eur = 1000` ist auch das Startkapital.
- Sobald das Konto über 1000 € steht, löst der Wächter `exchange_limit` aus und sendet eine Meldung der Kategorie
  „stopp“. Fällt es darunter, gilt er wieder als in Ordnung.
- Das ergab 47 Stopp-Meldungen im Jahr, meist um wenige Cent bis wenige Euro.
- **Kontostand im Text:** Die Meldung enthält ihn auch. Das geht nur an dich, es ist kein Log, aber es steht
  in der Tabelle `notifications`.
- **Handel:** Darauf wirkt der Wächter nicht.

**Vorschlag**

- Meldung als „info“ einmal am Tag, mit dem Betrag zum Abheben (Bauplan: Überschuss anzeigen), oder
- Limit mit Abstand zum Startkapital.

Das ist deine Entscheidung (Risikogrenze), die Meldung liegt am Order-Weg.

### 5. Rundung in der letzten von 28 Stellen (klein)

- Zwei Stop-Ausstiege in Lauf C: Preis und Ergebnis weichen in der 27. bis 28. Nachkommastelle vom Backtest ab,
  zum Beispiel 2,212077358690834370399999999 gegen 2,212077358690834370400000000.
- Ursache: Das Journal rechnet den Ausstiegspreis aus Erlös durch Menge zurück.
- Beim Geld ist das ohne Bedeutung. Der Vergleich führt diese Fälle eigens als „Rundung“ und nicht als „gleich“.
- Vorschlag: Preise im Journal auf die Stellen der Börse runden, oder im Vergleich die Stellen der Börse
  vergleichen.

### 6. Beobachtungen ohne Handlungsbedarf

- **Agenten:** Ihre Warteschlange liegt nur im Speicher. Was beim Absturz vorgemerkt war, wird nicht mehr
  bewertet. Im Schattenmodus kostet das nur Daten. In Lauf C hatten alle 245 Trades eine Bewertung.
- **Notabschaltung per Kommandozeile:** Die Meldung trägt die echte Uhrzeit, nicht die der Probe, weil der
  Befehl keine nachgebaute Uhr bekommt. Ein Artefakt der Probe.

## Was hielt (Lauf C, und A bis zum Abbruch)

- **Abgleich mit der Börse:** nach jedem Neustart und vor dem Ende ohne Abweichung.
- **Orders:** keine doppelte Kennung, jede offene Position mit genau einem Stop. Nach `/stop` aus dem eigenen
  Chat ist alles verkauft, nur noch EUR (907,97 €), Stufe „flatten“.
- **Börse 8 Stunden weg:** eine Fehlermeldung, eine Entwarnung, kein Handel auf alten Daten, danach weiter.
- **Verspätete Kerze:** verarbeitet, sobald sie da war.
- **Absturz mitten im Trade (sma_trend BTC offen), 3 Stunden:** Der Wächter meldete nach 15 Minuten und meldete
  die Rückkehr. Neustart ohne Abweichung, Stop blieb.
- **Datenbank weg:** Der Durchlauf brach ab, statt ohne Datenbank weiterzulaufen, und die Verbindung wurde als
  verloren erkannt. Neustart sauber.
- **Sicherung:** verschlüsselt, rund 570 kB, 56 Tabellen, 19 375 Zeilen. In eine neue Datenbank
  wiederhergestellt, gleich gezählt, der Bot lief auf der neuen weiter.
- **Telegram:** `/status` beantwortet. `/stop` aus fremdem Chat ignoriert und protokolliert.
- **Pause per `trady kill pause`:** 3 Tage ohne Einstieg, Freigabe mit `trady resume`.
- **Kurssturz −30 % BTC:** Er traf keine offene BTC-Position. rsi_reversion kaufte danach (RSI-Signal) und
  verkaufte mit +12,4 %, genau wie im Backtest.
- **Dashboard:** alle fünf Seiten mit Status 200.
- **Agenten:**
  - 342 Bewertungen, 47 Ausfälle des Modells (nachgebaut), jeder fünfte Aufruf hing 2 s.
  - Alles abgelehnt, trotzdem 245 Trades wie im Backtest: keine Wirkung, keine Verzögerung.
  - Jeder Trade trägt die Meinung im Journal.
- **Tempo:** 8658 Durchläufe in 37 Minuten, der langsamste Durchlauf dauerte 0,62 s.

## Paper gegen Backtest (Lauf C)

| Strategie | Paper | Backtest | exakt gleich | Rundung | erklärt | unerklärt |
|---|---|---|---|---|---|---|
| sma_trend (1d) | 1 | 3 | 1 | 0 | 2 | 0 |
| breakout (1d) | 11 | 16 | 11 | 0 | 5 | 0 |
| rsi_reversion (1h) | 233 | 319 | 231 | 2 | 88 | 0 |

Jeder Trade, den beide haben, ist gleich in Preis und Ergebnis. Die Zeit stimmt auf die Sekunde, weil der
Durchlauf zum Kerzenschluss läuft. Die Menge weicht ab, weil drei Strategien Kapital und Grenzen teilen.

Woher die Trades kommen, die nur der Backtest hat:

- Ablehnungen durch den Risk Manager:
  - 32 wegen „offenes Gesamtrisiko 1,5 %“;
  - 64 wegen der Drawdown-Pause (Befund 3);
- die Pause per Kommandozeile;
- die Störfälle.

## Paper gegen Backtest (Lauf D, 30 s Abstand, strenge Regel)

| Strategie | Paper | Backtest | exakt gleich | Rundung | abgelehnt (Risk Manager, Pause) | Ausfallzeit | unerklärt |
|---|---|---|---|---|---|---|---|
| sma_trend (1d) | 1 | 3 | 1 | 0 | 2 | 0 | 0 |
| breakout (1d) | 11 | 16 | 11 | 0 | 5 | 0 | 0 |
| rsi_reversion (1h) | 233 | 319 | 231 | 2 | 88 | 0 | 0 |

- **Zeitversatz:** höchstens 30 s, also der Abstand des Durchlaufs.
- **Ablehnungen:**
  - 31 Mal „offenes Gesamtrisiko 1,5 %“;
  - 63 Mal Drawdown-Pause (Befund 3);
  - einmal die Pause per Kommandozeile.
- **Störfälle:** Kein Trade musste über eine Ausfallzeit erklärt werden.
- **Am Ende offen:** im Paper nichts. Im Backtest hielt rsi_reversion BTC und ETH. Beide Einstiege hatte der
  Risk Manager am letzten Tag wegen der Drawdown-Pause abgelehnt.
- **Übrige Prüfungen** wie in Lauf C:
  - Abgleich ohne Abweichung nach jedem Neustart und vor dem Ende;
  - keine doppelte Order-Kennung;
  - nach `/stop` alles verkauft, 907,97 €;
  - Dashboard 200.

## Lauf E: Stand nach allen Korrekturen (17.12.2026)

| Strategie | Paper | Backtest | exakt gleich | Rundung | abgelehnt | Ausfallzeit | unerklärt |
|---|---|---|---|---|---|---|---|
| sma_trend (1d) | 1 | 3 | 1 | 0 | 2 | 0 | 0 |
| breakout (1d) | 8 | 16 | 8 | 0 | 8 | 0 | 0 |
| rsi_reversion (1h) | 202 | 318 | 200 | 2 | 118 | 0 | 0 |

Was sich gegenüber Lauf D geändert hat, und warum:

- **Die Drawdown-Pause beginnt früher und hält:** am 23.2.2026 (10,1 % unter dem Höchststand 1012,05 €, Stand
  910,08 €). In Lauf D begann sie am 27.3.2026, weil sie vorher nicht hielt: Erholte sich der Stand kurz, war sie
  wieder weg. Jetzt gilt sie bis zur Freigabe; im Lauf gab niemand frei. Darum weniger Paper-Trades (202 statt
  233) und 99 Ablehnungen durch die Pause (Lauf D: 63).
- **Meldungen zur Pause:** eine beim Beginn, danach 101 Erinnerungen, eine je Tag bis zum Ende des Laufs.
- **Börsenlimit:** 62 Infos mit dem Betrag zum Abheben, eine je Tag über dem Limit, statt 47 Stopp-Meldungen.
- **Kurssprung-Schutz:** eine Ablehnung im Paper-Betrieb, im Backtest an derselben Stelle ebenso.
- **Backtest rsi_reversion:** 318 statt 319 Trades, wegen des Kurssprung-Schutzes (Engine-Version 3).
- **Ende:** nach `/stop` alles verkauft, 914,00 € (Lauf D: 907,97 €). Abgleich ohne Abweichung nach jedem
  Neustart und vor dem Ende, keine doppelte Order-Kennung, Dashboard 200.

Der Lauf zeigt auch die Kehrseite der Entscheidung zu Befund 3: Ohne Freigabe steht der Handel ab dem 23.2. bis
zum Ende, gut drei Monate. Das ist so gewollt; die tägliche Erinnerung sorgt dafür, dass es nicht still bleibt.

## Lauf G: Endstand nach Runde 3 der Prüfung (18.12.2026)

Nach den Korrekturen P3-N01, P3-N02 und der Sperre für Limit-Strategien (Commit `8187e21`), 30 s Abstand: das
ganze Jahr ohne Abbruch und ohne Befund. Die Zahlen sind die von Lauf E:

- sma_trend 1 von 3, breakout 8 von 16, rsi_reversion 202 von 318 Trades; jeder gemeinsame Trade gleich in Preis
  und Ergebnis, zwei davon nur in der letzten Stelle verschieden; alle übrigen durch Ablehnungen erklärt.
- Abgleich vor dem Ende ohne Abweichung, keine doppelte Order-Kennung, nach `/stop` 914,00 €.

Das war zu erwarten: Die drei Korrekturen betreffen Fälle, die die Paper-Börse nicht auslöst
(Zeitüberschreitung, abgelehnter Stop, blockierter Markt bei `/stop`). Der Lauf belegt, dass sie den normalen
Betrieb nicht verändert haben. Der in Runde 3 offen gebliebene Fund P3-R3-01 (`REVIEW-PHASE3-RUNDE3.md`) lässt
sich mit der Generalprobe nicht auslösen, aus demselben Grund.

Ein Lauf auf dem Stand einen Commit davor (`bf2839f`) ergab dieselben Zahlen.

## Handelsergebnis (nur zur Einordnung)

1000 € → 907,97 € (−9,2 %) in einem Jahr. Der größte Teil kommt von rsi_reversion: Ihr Topf fiel von 233 € auf
153 €. Monatlich, in EUR:

| 06/25 | 07 | 08 | 09 | 10 | 11 | 12 | 01/26 | 02 | 03 |
|---|---|---|---|---|---|---|---|---|---|
| −17,10 | +0,78 | +11,79 | +0,59 | +2,51 | −1,40 | −14,00 | −41,63 | −14,11 | −19,46 |

Ab April 2026 gab es keinen Handel mehr (Befund 3). Das ist keine Bewertung der Strategien: Paper und Backtest
rechnen gleich, das Ergebnis ist das der Strategien auf diesen Kerzen.

## Wiederholen

```
TRADY_ENV=dev python scripts/generalprobe.py --admin <Server> --source <Kerzen-Datenbank> \
    --start 2025-06-09 --days 360 --report bericht.md                       # wie Lauf A
    ... --tick-offset 0 --name trady_generalprobe_c                         # wie Lauf C
    ... --strategy rsi_reversion                                            # eine Strategie allein: Menge exakt
```
