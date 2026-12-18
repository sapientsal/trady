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

## Modul 3: Backtest-Engine

| # | Entscheidung | Warum |
|---|---|---|
| 18 | Die Engine reicht der Strategie nur die eben geschlossene Kerze. Den Verlauf merkt sich die Strategie selbst | Derselbe Code läuft später live. Zukunftsdaten sind so technisch nicht erreichbar |
| 19 | Ausführung immer zur Eröffnung der nächsten Kerze; die Engine bricht ab, falls eine Ausführung nicht nach ihrem Signal liegt | Bauplan 5: nie zum selben Schlusskurs |
| 20 | Market-Order: Eröffnungskurs ± (halber Spread + Slippage), Taker-Gebühr | Alle drei Kostenarten getrennt einstellbar |
| 21 | Limit-Order: gilt nur als gefüllt, wenn der Kurs um mindestens 0,02 % **durch** das Limit handelt. Gefüllt wird zum Limitpreis mit Maker-Gebühr, auch wenn die Kerze günstiger eröffnet | Vorsichtige Annahme. Berühren reicht nicht |
| 22 | Ein nicht gefüllter Limit-**Ausstieg** wird zur nächsten Kerze als Market-Order nachgeholt und gezählt | Eine Position darf nicht hängen bleiben, nur weil das Limit nicht kam. Nicht gefüllte Einstiege zählen als verpasste Trades |
| 23 | Abrechnung in Euro: Startkapital wird in die Quote-Währung getauscht, das Kapital je Kerze mit dem zuletzt bekannten Euro-Kurs bewertet | Bauplan 2: Cash in USDC trägt Währungsrisiko. Der Euro-Kurs kommt vom Markt USDC/EUR auf Bitvavo |
| 24 | Zum Ende wird zum Schlusskurs bewertet, nicht zwangsverkauft. Für Strategie und Messlatte gleich | Fairer Vergleich |
| 25 | Strategien melden bei jeder Kerze ihren Zielzustand; gehandelt wird nur bei Änderung (`TargetTracker`) | Ein Test hat gezeigt: Sonst bleibt eine Strategie in Cash, wenn die Messung mitten im Trend beginnt. Gilt genauso beim Neustart des Bots |
| 26 | Umschichtungen unter 2 % des Kapitals werden ignoriert | Verhindert Mini-Orders, die nur Gebühren kosten |
| 27 | Sharpe Ratio aus Kerzenrenditen, hochgerechnet mit 365,25 Tagen (Krypto handelt durchgehend), risikofreier Zins 0 | Üblich für Krypto |
| 28 | Zukunftsdaten-Prüfung: Die Daten nach einem Stichtag werden einmal stark steigend und einmal stark fallend verfälscht. Signale und Kapitalkurve davor müssen gleich bleiben | Eine rein zufällige Verfälschung hat einen absichtlich schummelnden Test-Bot nur manchmal erwischt. Mit zwei Richtungen wird er sicher erkannt |

## Modul 4: Erste Strategien, Messlatte, Prüflauf

| # | Entscheidung | Warum |
|---|---|---|
| 29 | Erste zwei Strategien: `sma_trend` (50/200) und `breakout` (20/10), beide auf Tageskerzen | Stehen so im Bauplan. Je zwei Parameter |
| 30 | Kaufen und Halten läuft als normale Strategie durch dieselbe Engine und zahlt dieselben Kosten | Die Messlatte darf nicht bevorzugt werden |
| 31 | „Schlägt Kaufen und Halten“ heißt: höhere Netto-Rendite als die Mischung **und** als jeder einzelne gehandelte Coin, im selben Zeitraum | Strenge Auslegung. Die Mischung allein wird zusätzlich angezeigt |
| 32 | Gemessen wird für Strategie und Messlatte erst nach der Aufwärmphase der Strategie | Sonst hätte die Messlatte einen Vorsprung |
| 33 | Marktphasen (Bulle, Bär, Seitwärts, Chaos) aus 30 Tagen Rückblick auf den ersten Markt (BTC): ±10 % Trend, Chaos bei mehr als doppelter üblicher Schwankung | Einfach, nachvollziehbar, nutzt nur Vergangenheit. Wird später für den Phasenfilter wiederverwendet |
| 34 | Versuche zählen: Jede Kombination aus Strategie, Parametern, Orderart und Märkten zählt einmal. Die nötige Sharpe Ratio steigt mit der Zahl der Versuche (Bonferroni, 5 %) | Bauplan 5. Bewusst einfach und eher streng |
| 35 | Gesamturteil „bestanden“ nur, wenn Messlatte geschlagen, Sharpe-Hürde genommen und kein Alarm (zu gut, zu wenige Trades, Härtetest) | Ein Alarm heißt „erst prüfen“, nie „Gewinner“ |
| 36 | Synthetische Testdaten liegen in einer eigenen Datenbank (`synthetic.sqlite`) und jede Ausgabe ist als Testdaten markiert | Testdaten dürfen nie mit echten Ergebnissen verwechselt werden und verbrauchen keinen echten unberührten Datensatz |

## Modul 5: Alle Start-Strategien

| # | Entscheidung | Warum |
|---|---|---|
| 37 | Mean Reversion über RSI (14, Einstieg unter 30, Ausstieg über 55) mit Zeit-Ausstieg nach 10 Kerzen | Der Zeit-Ausstieg verhindert, dass die Strategie im Crash dauerhaft investiert bleibt |
| 38 | Momentum-Rotation entscheidet nur alle 7 Kerzen neu | Sonst wechselt sie ständig den Coin und zahlt nur Gebühren |
| 39 | Der Volatilitätsfilter ist eine Hülle um eine beliebige Strategie, kein eigenes Plugin. Er zählt als eigene Variante | „Zusatz für alle“ laut Bauplan. Mit Filter ist es ein neuer Versuch und wird mitgezählt |
| 40 | Day Trading: Der Tag ist der UTC-Tag, ab 23:00 UTC wird nichts mehr gehalten | Krypto hat keinen Börsenschluss. UTC ist eindeutig und ohne Sommerzeit |
| 41 | Opening-Range-Breakout orientiert sich an 9:30 Uhr New York, nicht fest an 15:30 Uhr deutscher Zeit | USA und Europa stellen die Uhr an verschiedenen Tagen um. In diesen Wochen wäre 15:30 Uhr deutscher Zeit die falsche Stunde |
| 42 | Stops der Day-Trading-Strategien werden am Schlusskurs geprüft und zur nächsten Eröffnung ausgeführt | Vorsichtige Annahme im Backtest. Live liegt zusätzlich ein Stop an der Börse (Betriebssicherung 1) |
| 43 | Nach einem Stop kauft die Strategie denselben Markt an diesem Tag nicht noch einmal | Verhindert Serien von Fehleinstiegen an einem schlechten Tag |
| 44 | Squeeze heißt: Bandbreite unter der Hälfte ihres Medians der letzten 96 Kerzen. Die Bollinger-Breite 2,0 ist fest, keine Stellschraube | Wenige Parameter. Die erste Fassung („so eng wie nie“) schlug auf gleichmäßigen Daten dauernd an, das hat ein Test gezeigt |

## Modul 6: Walk-Forward und Abschlussprüfung

| # | Entscheidung | Warum |
|---|---|---|
| 45 | Rollendes Fenster: Standard 730 Tage einstellen, 180 Tage ungesehen testen, dann 180 Tage weiterschieben | Zwei Jahre enthalten meist mehr als eine Marktphase. Ein halbes Jahr Test ergibt bei 4,5 Jahren Daten etwa 4 bis 5 ungesehene Abschnitte |
| 46 | Höchstens 12 Parametersätze je Walk-Forward | Bauplan 4: keine massenhaften Parameter-Suchen. Wird vom Code abgelehnt, nicht nur empfohlen |
| 47 | Ausgewählt wird je Abschnitt der Parametersatz mit der besten Sharpe Ratio auf den Daten davor | Belohnt gleichmäßige Ergebnisse statt einzelner Glückstreffer |
| 48 | Jeder ausprobierte Parametersatz zählt als Versuch und hebt die Hürde | Bauplan 5 |
| 49 | Die ungesehenen Abschnitte werden verkettet (Kapital läuft weiter). An jeder Abschnittsgrenze startet die Strategie frisch und kauft offene Positionen neu | Einfach und eher zu streng: Die Strategie zahlt an der Grenze einmal zusätzlich Kaufkosten |
| 50 | Die Messlatte läuft über genau denselben ungesehenen Zeitraum | Fairer Vergleich |
| 51 | Abschlussprüfung nur mit ausdrücklicher Bestätigung (`--confirm-once`). Der Zugriff wird protokolliert, bevor gerechnet wird | Auch ein abgebrochener Lauf hat die Daten gesehen. Der Vorlauf für Indikatoren kommt aus den Daten vor der Grenze, gemessen wird erst ab der Grenze |

## Modul 7: Risk Manager

Die **Werte** der Risikogrenzen sind deine Entscheidung. Ich habe als Startwerte die Zahlen aus dem
Bauplan eingetragen, bei Spannen jeweils das vorsichtigere Ende. Sie stehen in `config/default.toml`
unter `[risk]` und sind unten im Etappenbericht als offene Frage an dich aufgeführt.

| # | Entscheidung | Warum |
|---|---|---|
| 52 | Grenzen liegen in der Datenbank je Konto und Topf. Die Konfiguration liefert nur die Startwerte beim ersten Anlegen | Je Konto eigene Grenzen (Bauplan 2). Änderungen sind nachvollziehbar |
| 53 | `set_limit` lehnt Bot, System, Agenten, Strategien und Lernkreislauf als Absender ab | Bauplan 8b Stufe 3: Der Bot fasst Risikogrenzen nie selbst an. Vom Code erzwungen |
| 54 | Verkäufe werden nie durch Verlustgrenzen blockiert | Raus muss man immer können |
| 55 | Gesamtverlust-Stopp und Order-Sturm lösen die Notabschaltung aus. Sie rastet ein, überlebt Neustarts und lässt sich nur von einem Menschen aufheben | „Ohne Ausnahme“ laut Bauplan |
| 56 | Tagesverlust-Stopp gilt je Topf bis zum nächsten UTC-Tag, auch wenn sich der Topf am selben Tag erholt | Kein Weiterhandeln nach einem schlechten Tag |
| 57 | Zu große Orders werden auf die Obergrenze gekürzt statt abgelehnt; jede Kürzung und jede Ablehnung wird protokolliert | Die Strategie bleibt handlungsfähig, das Risiko bleibt begrenzt |
| 58 | Die Obergrenze je Position bezieht sich auf den Topf. Bei hoher Schwankung (ATR über 5 % vom Kurs) sinkt sie im selben Verhältnis | Betriebssicherung 5: bei hoher Volatilität kleinere Positionen |
| 59 | Bei Verbindungsfehlern geht gar keine Order raus, auch kein Verkauf | Eine Order ohne sichere Verbindung kann doppelt oder gar nicht ankommen. Dafür liegt der Stop an der Börse |

## Modul 8: Paper Trading, Ausführungsschicht, Trade-Tagebuch

| # | Entscheidung | Warum |
|---|---|---|
| 60 | Backtest und Paper Trading rufen dieselben drei Funktionen für Market-, Limit- und Stop-Ausführung auf | Bauplan 6: gleiche Kosten- und Slippage-Annahmen. Ein Test spielt vier Strategien durch beide und vergleicht die Kapitalkurve Kerze für Kerze |
| 61 | Jede Strategie bekommt eine eigene „Scheibe“ Kapital mit eigenem Cash und eigenen Positionen | Strategien lassen sich einzeln messen und später einzeln mit Kapital ausstatten (Lernkreislauf) |
| 62 | Ablauf je Kerze in zwei Schritten: zur Eröffnung Market-Orders ausführen (Verkäufe zuerst), zum Schluss Limits und Stops prüfen und Strategien befragen | Entspricht dem Backtest. Live ist „Eröffnung“ der aktuelle Kurs direkt nach Kerzenschluss |
| 63 | Die Order-ID wird aus Konto, Strategie, Markt, Signalzeit und Seite berechnet, nicht zufällig vergeben | Wird derselbe Anlass nach einem Absturz noch einmal verarbeitet, entsteht dieselbe ID und die Datenbank lehnt sie ab. Doppelte Orders sind so ausgeschlossen |
| 64 | Jede Kerze wird höchstens einmal verarbeitet; der Stand steht in der Datenbank | Schutz nach Neustart und bei doppelt gelieferten Daten |
| 65 | Die Paper-Börse führt ein eigenes Kontobuch, getrennt von der Buchführung des Bots | Der Abgleich mit dem Börsenkonto (Betriebssicherung 2) wird so schon im Paper-Betrieb wirklich geprüft |
| 66 | Bei einer Abweichung im Abgleich hält der Bot an und meldet sich. Weiter geht es erst, wenn ein Mensch freigibt | Bauplan 7 |
| 67 | Stop-Loss an der Börse je Position, als Anteil unter dem Einstandspreis je Topf einstellbar. Derselbe Stop ist auch im Backtest zuschaltbar | Betriebssicherung 1. Der Wert ist eine Risikogrenze und damit deine Entscheidung |
| 68 | Mengen werden auf die Genauigkeit der Börse abgerundet, nie aufgerundet. Zu kleine Orders werden abgelehnt und gemeldet | Prüfung vor jeder Order (Robustheit 5) |
| 69 | Bei der Notabschaltung werden offene Orders storniert und alle Positionen sofort verkauft. Strategien rechnen weiter mit, handeln aber nicht | So stimmt ihr Zustand, wenn ein Mensch den Betrieb wieder freigibt |
| 70 | Fehler in Agenten oder Benachrichtigungen werden protokolliert und ändern nichts am Handel | Schattenmodus: Agenten können nichts auslösen und nichts verhindern |
| 71 | Tagebuch-Eintrag entsteht beim vollständigen Schließen einer Position und ist danach unveränderbar | Ein Trade ist erst fertig, wenn er zu ist. Das Tagebuch ist die Grundlage für den Lernkreislauf |

## Modul 9: Betriebssicherungen

| # | Entscheidung | Warum |
|---|---|---|
| 72 | Jede Meldung wird zuerst in der Datenbank gespeichert, dann per Telegram verschickt. Ohne Token läuft alles weiter, nur ohne Versand | Nichts geht verloren, wenn Telegram ausfällt. Bis du den Token lieferst, stehen die Meldungen im Dashboard |
| 73 | Telegram-Befehle (`/stop`, `/status`) werden nur aus dem eingestellten Chat angenommen. Fremde Chats werden verworfen und protokolliert | Sonst könnte jeder, der den Bot findet, die Notabschaltung auslösen |
| 74 | Lebenszeichen doppelt: eigener Wächter-Prozess (`trady watchdog`) plus optionaler Ping an einen externen Dienst (`HEALTHCHECK_URL`) | Fällt der ganze Server aus, kann nur ein Dienst von außen Alarm schlagen |
| 75 | Der Wächter meldet einmal beim Ausfall und einmal bei der Rückkehr | Kein Alarm im Minutentakt |
| 76 | Marktphasen-Filter und Volatilitätsfilter sind Hüllen um eine Strategie und zählen als eigene Variante | Ein Filter ist eine Änderung an der Strategie und muss dieselbe Prüfung bestehen. Im Chaos handelt nichts |
| 77 | Ein zentraler Begrenzer (Token-Bucket) sitzt vor allen Anfragen an die Börse | Robustheit 3 |

## Modul 10: Betrieb

| # | Entscheidung | Warum |
|---|---|---|
| 78 | Der Bitvavo-Adapter ist fertig, aber doppelt gesperrt: `[live] enabled = true` in der lokalen Konfiguration und die Umgebungsvariable `TRADY_LIVE=ICH_WILL_ECHTES_GELD`. Fehlt eines, wird keine Order gesendet | Keine echten Trades ohne ausdrückliche Freigabe durch den Admin. Ein einzelner Tippfehler kann die Sperre nicht aufheben |
| 79 | Der Adapter kennt keine Auszahlung. Die Funktion gibt es im Code nicht | Der Schlüssel soll nur Handelsrechte haben. Was nicht existiert, kann nicht missbraucht werden |
| 80 | Die Felder `clientOrderId` und `operatorId` im Bitvavo-Adapter sind gegen einen nachgebauten Client getestet, nicht gegen die echte Börse | Ohne Schlüssel nicht prüfbar. Vor Mikro-Live gegen die echte API prüfen |
| 81 | Paper Trading startet mit allen acht Start-Strategien. Das Kapital eines Topfs wird gleichmäßig auf seine Strategien verteilt | Paper Trading kostet nichts und liefert die Daten für den Vergleich mit dem Backtest. Für echtes Geld zählt weiter nur, was die Abschlussprüfung bestanden hat |
| 82 | Paper Trading rechnet bis zur Entscheidung aus der Spread-Messung mit den Euro-Paaren | Teurere Gebühren, also die vorsichtigere Annahme. Umstellen ist eine Zeile in der Konfiguration |
| 83 | Stop-Loss an der Börse ist eine Risikogrenze je Topf: Swing 15 % unter dem Einstand, Day-Trading 5 %. **Vorschlag, bitte bestätigen** | Der Bauplan verlangt den Stop, nennt aber keinen Wert. Der Stop ist das Sicherheitsnetz für den Fall, dass der Bot ausfällt, nicht der normale Ausstieg |
| 84 | Notabschaltung von außen (Kommandozeile, Dashboard) setzt nur den Schalter in der Datenbank. Die Dauerschleife verkauft im nächsten Durchlauf, spätestens nach 15 Sekunden | Nur ein Prozess handelt. Kein zweiter Prozess, der gleichzeitig Orders sendet |
| 85 | Verbindungsstatus getrennt nach Datenquelle und Börsenkonto | Ein gelungener Kontoabgleich darf einen Ausfall der Kursdaten nicht überdecken |
| 86 | Abgleich Paper gegen Backtest läuft einmal täglich in der Dauerschleife | Bauplan 5.6: Abweichungen ab 2 Prozentpunkten werden gemeldet |
| 87 | Betrieb als Docker-Container mit einem Volume für die Datenbank, Bot und Wächter als getrennte Dienste | Passt zu Coolify. Der Wächter überlebt einen Absturz des Bots |

## Modul 11: KI-Agenten im Schattenmodus

| # | Entscheidung | Warum |
|---|---|---|
| 88 | Die Engine meldet ein Signal nur über einen Haken. Bewertet wird danach, außerhalb der Handelslogik. Ein Test prüft: Lehnen alle Agenten alles ab, sind Trades und Kapital auf den Cent gleich | Schattenmodus heißt: keine Wirkung. Das ist so gebaut, dass es nicht anders geht, nicht nur so eingestellt |
| 89 | Bewertet werden nur Einstiege, nicht jede Kerze und keine Ausstiege | Bauplan 4: Agenten nur bei Signalen. Ein späterer Filter könnte nur Käufe blockieren. Spart Kosten |
| 90 | Vier Urteile: zustimmen, ablehnen, neutral, kein_urteil. Fällt ein Agent aus (kein Schlüssel, Budget, Netz), wird kein_urteil gespeichert | Ein Ausfall darf in der Auswertung nicht wie eine Meinung aussehen. Es wird nie ein Urteil erfunden |
| 91 | Sprachmodell: Claude über das offizielle SDK, Modell `claude-opus-5-5`, niedrige Denktiefe, Antwort als festes JSON-Schema. Modell und Preise stehen in der Konfiguration | Die Aufgaben sind Einordnen und Zusammenfassen. **Kostenentscheidung, bitte bestätigen** (siehe Bericht) |
| 92 | Tagesbudget für die Agenten: 2 USD. Danach gibt es bis Mitternacht UTC kein Urteil mehr. Jeder Aufruf steht mit Token und Kosten in der Datenbank | Bauplan 8: Kosten pro Tag mitloggen. Ein Fehler in einer Schleife kann so keine große Rechnung erzeugen. **Vorschlag, bitte bestätigen** |
| 93 | Texte aus Feeds stehen im Prompt als Daten, mit dem Hinweis, darin keine Anweisungen zu befolgen. Die Antwort wird im Code gegen feste Werte geprüft, alles andere wird verworfen. Die Agenten haben keine Werkzeuge | Bauplan 8: fremde Inhalte. Selbst eine gelungene Manipulation kann höchstens ein falsches Urteil im Schattenmodus erzeugen |
| 94 | Makro-Agent: Das Modell fasst Meldungen zu Ereignissen zusammen. Ob zwei unabhängige Quellen dahinterstehen, zählt der Code anhand der Feed-Namen | Die Bestätigung durch zwei Quellen darf nicht vom Modell abhängen |
| 95 | Makro-Agent kann nur „keine“, „Risiko runter“ oder „Day Trading pausieren“ sagen. Zustimmen kann er nicht | Risikofilter, kein Kaufsignal |
| 96 | Sentiment-Agent arbeitet regelbasiert mit dem Fear & Greed Index: ab 80 ablehnen, bis 20 zustimmen. Kein Sprachmodell, keine Kosten | Eine Zahl braucht kein Sprachmodell. Die Schwellen sind eine Hypothese, die der Schattenmodus prüft. Social Media kommt später |
| 97 | News-Agent bewertet jede Meldung einmal im Stapel (alle 30 Minuten). Zum Signal wird nur noch gerechnet: Summe aus Richtung mal Wichtigkeit der letzten 24 Stunden | Ein Aufruf je halbe Stunde statt einer je Signal. Das Urteil ist nachvollziehbar |
| 98 | Telegram-Kanäle als Quelle sind noch nicht angebunden | Braucht ein eigenes Nutzerkonto mit Telefonnummer (Bauplan 8). Die Quellen sind steckbar, der Kanal-Leser kommt dazu, sobald das Konto da ist |
| 99 | Die Feed-Adressen in der Konfiguration sind nicht gegen das Netz geprüft | Die Entwicklungsumgebung hat keinen Zugang. Eine ausgefallene Quelle wird protokolliert und hält die anderen nicht auf |

## Modul 12: Lernkreislauf Stufe 1

| # | Entscheidung | Warum |
|---|---|---|
| 100 | Umverteilt wird einmal pro Woche und nur innerhalb eines Topfs. Die Aufteilung zwischen Swing und Day Trading bleibt unberührt | Die Topf-Aufteilung ist eine Risikogrenze. Die fasst der Bot nie selbst an |
| 101 | Grenzen 5 % und 40 % gelten für den Anteil am Gesamtkapital. Je Woche bewegt sich ein Anteil höchstens um 5 Prozentpunkte | Bauplan 8b. Kleine Schritte, damit der Bot Mustern folgt und nicht dem Zufall einer Woche |
| 102 | Maßstab ist die Rendite der letzten 28 Tage. Eine Strategie mit weniger als 5 Trades in dieser Zeit zählt als Durchschnitt | Ohne Trades gibt es nichts zu beurteilen |
| 103 | Wer 10 Punkte über dem Schnitt des Topfs liegt, bekommt das 1,5-Fache des Gleichgewichts, wer 10 Punkte darunter liegt, die Hälfte | Einfache, begrenzte Regel statt einer Optimierung, die sich an Rauschen anpasst |
| 104 | Verschoben wird nur freies Bargeld. Offene Positionen werden für eine Umverteilung nie verkauft | Keine zusätzlichen Gebühren, kein Eingriff in laufende Trades |
| 105 | Leistung wird zeitgewichtet gemessen: Zu- und Abflüsse zählen nicht als Gewinn oder Verlust. Auch der Abgleich Paper gegen Backtest rechnet so | Sonst sähe eine Strategie gut aus, nur weil sie Kapital bekommen hat |
| 106 | Marktphasen: Hat eine Strategie in der aktuellen Phase mindestens 10 eigene Trades, wird ihr Gewicht mit 1,25 (im Schnitt Gewinn) oder 0,75 (im Schnitt Verlust) multipliziert | „Muster lernen“ braucht Belege. Darunter gibt es kein Urteil |
| 107 | Agenten-Auswertung: Trefferquote (zustimmen bei Gewinn, ablehnen bei Verlust) und Filter-Effekt (Ergebnis ohne die Trades, die der Agent blockiert hätte). kein_urteil zählt nicht mit | Genau die Frage aus dem Bauplan: Wären die Ergebnisse mit Filter besser gewesen? |
| 108 | Bei Notabschaltung oder Halt wird nichts umverteilt | Erst klären, dann weiterarbeiten |
| 109 | Der Lernbericht geht wöchentlich per Telegram und steht zusätzlich in der Datenbank | Bauplan 8b. Ohne Telegram-Token liegt er im Dashboard |

## Modul 13: Dashboard

| # | Entscheidung | Warum |
|---|---|---|
| 110 | Dashboard nur mit der Standardbibliothek, serverseitig gerendert, ohne JavaScript. Die Seite lädt sich alle 60 Sekunden neu | Bauplan 9: einfach und funktional. Keine weiteren Abhängigkeiten, kaum Angriffsfläche |
| 111 | Anmeldung mit Rollen (in V1 nur admin). Passwörter als scrypt-Hash, Sitzungs-Token nur als Hash in der Datenbank, Sitzung läuft nach 12 Stunden ab | Bauplan 2: Rechte von Anfang an |
| 112 | Nach 5 Fehlversuchen in 15 Minuten ist die Anmeldung für diesen Benutzer gesperrt | Bremse gegen Durchprobieren |
| 113 | Cookie mit HttpOnly, SameSite=Strict und Secure. Jede schreibende Anfrage braucht ein CSRF-Token. Strenge Content-Security-Policy | Der Not-Aus-Knopf darf nicht von einer fremden Seite ausgelöst werden können |
| 114 | Der Admin wird per Kommandozeile angelegt. Es gibt kein Standardpasswort, das Passwort steht nie im Befehl | Kein Zugang, den man vergessen kann zu ändern |
| 115 | Das Dashboard kann stoppen (Notabschaltung mit Bestätigung), aber nicht wieder starten und keine Risikogrenzen ändern. Beides geht nur über die Kommandozeile auf dem Server | Stoppen muss schnell gehen. Wieder starten und Grenzen ändern soll bewusst geschehen |
| 116 | Alle Texte aus der Datenbank werden vor der Ausgabe maskiert | Nachrichten und Agenten-Begründungen sind fremde Inhalte |
| 117 | `/health` ist ohne Anmeldung erreichbar und zeigt nur das Alter des Lebenszeichens | Der Wächter auf einem anderen Rechner braucht es. Es verrät nichts über Geld oder Positionen |
| 118 | Dashboard läuft als eigener Dienst und teilt sich die Datenbank mit dem Bot | Ein Fehler im Dashboard kann den Handel nicht anhalten |

## Modul 14: Lernkreislauf Stufe 2 und Research-Agent

| # | Entscheidung | Warum |
|---|---|---|
| 119 | Ein Vorschlag durchläuft feste Stufen: im Test, bestanden, übernommen. Übernehmen kann nur ein Mensch, und nur, was den Test bestanden hat | Bauplan 8b: vorschlagen ja, aber nur über den Test |
| 120 | Auch im Paper Trading ersetzt eine neue Version die alte erst nach deiner Freigabe (`trady proposals accept`). Der Bauplan erlaubt hier den automatischen Wechsel | Vorsichtigere Auslegung für den Anfang. Ein Klick pro Monat, dafür weißt du immer, welche Version läuft. Lässt sich später automatisieren |
| 121 | „Neue Version gegen alte im Paper Trading“ wird als Vorwärtstest gerechnet: beide Versionen laufen über die Kerzen seit dem Vorschlag, mit denselben Kosten und demselben Code wie der Paper-Betrieb | Diese Kerzen hat bei der Auswahl niemand gesehen. Kein zweites virtuelles Konto nötig, das die Kapitalzahlen im Dashboard verfälscht. Dass Paper und Backtest übereinstimmen, prüft der tägliche Abgleich |
| 122 | Bestanden nach mindestens 4 Wochen, wenn die Rendite um mehr als 0,5 Punkte besser und der Drawdown höchstens 2 Punkte schlechter ist. Nach 12 Wochen ohne Vorsprung wird verworfen | „Über mehrere Wochen besser“ als feste Regel |
| 123 | Die Neu-Optimierung wählt die Parameter des jüngsten Trainingsfensters im Walk-Forward. Besteht der Walk-Forward nicht (schlägt Kaufen und Halten nicht, Alarm), wird sofort verworfen | Dieselbe Prüfkette wie für jede Strategie |
| 124 | Die Neu-Optimierung sieht nur die Entwicklungsdaten. Der unberührte Datensatz bleibt gesperrt | Sonst wäre die Abschlussprüfung wertlos |
| 125 | Der Research-Agent schreibt keinen Code. Er kombiniert vorhandene Bausteine: Basis-Strategie, Zahlenwerte in der Nähe der Standardwerte (Faktor 4), Filter, Zeitrahmen. Alles andere wird im Code verworfen, bevor etwas läuft | Automatisch ausgeführter, vom Modell geschriebener Code wäre ein Risiko für Server und Geld. Neue Bausteine schreibt ein Mensch |
| 126 | Höchstens 3 Ideen je Monat. Jede Idee zählt als Versuch und erhöht die Hürde. Schon geprüfte Ideen laufen nicht noch einmal | Bauplan 5: wer viel probiert, findet Zufallstreffer |
| 127 | Neue Ideen müssen im Vorwärtstest Kaufen und Halten schlagen. Danach warten sie auf deine Freigabe | Grundregel 1 des Bauplans gilt für jede Strategie |
| 128 | Fehler in Stufe 2 (keine Daten, Modell nicht erreichbar) werden protokolliert und halten weder den Handel noch die anderen Aufgaben auf | Der Lernkreislauf ist eine Nebenaufgabe |

# V1.1

Ab hier gilt die V1.1-Ergänzung des Bauplans. Frühere Entscheidungen, die ihr widersprechen, sind überholt und unten genannt.

## Phase 0: Migration

| # | Entscheidung | Warum |
|---|---|---|
| 129 | Abhängigkeiten geprüft und auf feste Versionen gepinnt: ccxt 4.5.96 (Börsen-Bibliothek, sehr verbreitet, tägliche Releases), psycopg 3.3.10 (Standard-Treiber für PostgreSQL), alembic 1.20.1 und sqlalchemy 2.1.10 (Standard für Migrationen, vom selben Team), anthropic 2.18.0 (offizielles SDK, nur für die Agenten), pytest 9.2.0, pip-audit 2.10.1 (von der Python Packaging Authority) | Sicherheitsregel: existiert, verbreitet, gepflegt. Alle kommen von PyPI |
| 130 | Lockfile `uv.lock` (mit Prüfsummen) und daraus `requirements.lock`. Ein Test prüft, dass beide zu `pyproject.toml` passen | Gleiche Versionen auf jedem Rechner |
| 131 | `pip-audit` läuft im Test gegen das Lockfile. Ohne Netz schlägt der Test fehl, außer `TRADY_OFFLINE=1` ist bewusst gesetzt | Ein Audit, das still ausfällt, ist keins |
| 132 | gitleaks 8.21.2 als Pre-Commit-Hook (`.githooks/pre-commit`, aktiviert mit `scripts/install-hooks.sh`) und im Test. Fehlt gitleaks, schlagen Hook und Test fehl. Ein zweiter Test legt einen erfundenen Schlüssel ab und prüft, dass der Scanner ihn findet | Ein Scanner, der nichts finden kann, schützt nicht |
| 133 | Tests gegen stille Fehlerbehandlung (`except` ohne Typ, `except: pass`) und gegen Platzhalter (TODO, NotImplementedError) im Code | Arbeitsregeln V1.1. Der Test fand fünf Stellen, alle behoben: Fehler werden jetzt festgehalten oder gemeldet |
| 134 | Vier Pakete `core`, `trading`, `intelligence`, `research`, dazu `apps` nur für Einstiegspunkte (Kommandozeile, Dashboard). Ein Test liest alle Importe und prüft die Regel; ein zweiter startet den Handelsprozess und prüft, dass kein Research-Modul geladen ist | V1.1, A. `apps` hält die vier Pakete frei von Verdrahtung |
| 135 | Strategien liegen in `core`, weil Handel und Research denselben Strategie-Code brauchen und `trading` `research` nicht kennen darf | Derselbe Code im Backtest und live |
| 136 | Research ist ein eigener Prozess (`trady research-jobs`): Abgleich Paper gegen Backtest, Vorwärtstests, Neu-Optimierung als Vorschlag. Er liest dieselbe Datenbank und sendet nie eine Order | V1.1, A |
| 137 | Entfernt: automatische Kapital-Umverteilung (früher #100 ff.), Research-Agent mit Sprachmodell, Not-Aus-Knopf im Dashboard. Das Dashboard hat außer An- und Abmelden keine schreibende Route | V1.1, C, K, L. Stoppen geht über `trady kill` und Telegram |
| 138 | Befund: `src/trady/data/` war seit Modul 2 durch die Regel `data/` in `.gitignore` nie im Repository. Die Regel heißt jetzt `/data/`, die Module liegen in `intelligence` und sind eingecheckt | Ohne sie lief der Code nur auf meinem Rechner |
| 139 | PostgreSQL 16 mit psycopg 3. Eine dünne eigene Hülle (`core/db.py`) statt eines ORM: Abfragen bleiben lesbares SQL, Werte werden immer getrennt übergeben | Wenig Code, keine versteckte Logik, parametrisierte Abfragen |
| 140 | Schema nur über Alembic. `connect()` legt nichts an: stimmt der Schema-Stand nicht, startet der Bot nicht und nennt `trady db upgrade` | Kein stiller Zustand. Migration ist ein bewusster Schritt |
| 141 | Konto-ID in jeder Tabelle. Gemeinsame Daten (Kerzen, Nachrichten, Versuche) gehören dem Systemkonto 0. Tabellen mit Kundendaten haben keinen Standardwert für die Konto-ID | V1.1, A ohne Ausnahme. Ein vergessenes Konto ist ein Fehler |
| 142 | Zeiten bleiben ganze UTC-Millisekunden (`BIGINT`), keine Zeitstempel-Spalten mit Zeitzone | Eindeutig, ohne Umrechnung, in Python und SQL gleich |
| 143 | Umgebung aus `TRADY_ENV` ohne Standardwert. Die Datenbank merkt sich ihre Umgebung; eine andere Umgebung bekommt keine Verbindung. Konfiguration `config/default.toml` plus `config/<umgebung>.toml`; fehlende Datei ist ein Fehler | V1.1, A. Verhindert, dass Paper-Code auf der Live-Datenbank läuft |
| 144 | Testdaten (`--synthetic`) nur in `dev`. Börsenschlüssel und Live-Freigabe nur in `live` | Trennung der Umgebungen |
| 145 | Tests laufen gegen echtes PostgreSQL: ein Wegwerf-Cluster je Testlauf, eine frische Datenbank je Test aus einer migrierten Vorlage. Fehlt PostgreSQL, schlagen die Tests fehl | Eine Attrappe hätte die Unterschiede zu SQLite nicht gezeigt (es waren neun) |
| 146 | Schlägt eine Anweisung fehl, rollt die Hülle die Transaktion zurück und reicht den Fehler weiter. Doppelte Orders und doppelte Benutzer werden mit `ON CONFLICT DO NOTHING` erkannt statt über eine abgefangene Ausnahme | Nichts Halbes bleibt gespeichert, die Verbindung bleibt benutzbar |
| 147 | Geld, Preise und Stückzahlen sind `Decimal` in Code und Datenbank (`NUMERIC`). `dec()` lehnt NaN, unendlich, bool und None ab. Ein Test verbietet Gleitkomma in allen Modulen, die Geld bewegen | Sicherheitsregel. Kaufen und Halten stimmt jetzt exakt |
| 148 | Strategien und Kennzahlen rechnen weiter mit Gleitkomma. Die Strategie bekommt eine Gleitkomma-Sicht der Kerze und liefert nur ein Zielgewicht; den Betrag rechnet der Order-Weg in Decimal | Indikatoren und Statistik sind kein Geld. Die Grenze ist an genau einer Stelle (`Strategy.handle_bar`) |
| 149 | Werte von außen (ccxt liefert Gleitkomma) werden über ihre kürzeste Dezimaldarstellung umgewandelt. An Bitvavo gehen Mengen und Preise als Text | Kein Binär-Rauschen in Beträgen |
| 150 | Risikokonfiguration B als eigene, versionierte Tabelle: jede Änderung ist eine neue unveränderliche Zeile mit Prüfsumme, Akteur und Grund. Ändern darf nur die Rolle `admin` (Positivliste statt Verbotsliste). Stimmt die Prüfsumme nicht, wird nicht gehandelt | V1.1 final, B. Die alte Verbotsliste hätte jeden unbekannten Namen durchgelassen |
| 151 | Die Werte aus B stehen als Startwerte in `[risk_limits]`. Der bisherige Risk Manager läuft bis Phase 3 mit den alten Grenzen aus `[risk]` weiter, nur im Paper-Betrieb. Durchgesetzt werden die neuen Grenzen erst mit dem neuen Order-Weg | Reihenfolge M: Risk Manager ist Phase 3. Bis dahin handelt nichts mit echtem Geld |
| 152 | Datenmodell der Transaktionsdokumentation jetzt angelegt (`transactions`, `transaction_lots`), unveränderlich, Paper und Live getrennt, dieselbe Börsen-Ausführung kann nicht zweimal verbucht werden. Befüllung in Phase 3, Export vor Phase 5 | V1.1 final, I |
| 153 | Docker-Image installiert aus `requirements.lock`, das Paket danach ohne weitere Auflösung. Die Migrationen sind Teil des Pakets | Gleiche Versionen im Betrieb wie im Test |
| 154 | Nach dem Prüfbericht Phase 0 (REVIEW.md, 20 Funde): ein gescheiterter Verkauf bleibt offen und wird mit jeder Kerze erneut versucht; der Risk Manager blockiert Verkäufe auch bei gestörter Verbindung nicht. Ein gescheiterter Kauf wird nicht nachgeholt | F1. Eine Order, die Risiko abbaut, darf nicht verloren gehen; im Zweifel kein neues Risiko |
| 155 | Der Stop an der Börse darf im Backtest schon auf der Einstiegskerze auslösen. Die Zukunftsprüfung gilt weiter für jede andere Order | F2. Paper und Backtest liefern in diesem Fall denselben Betrag |
| 156 | Positivliste `admin` überall, wo nur ein Mensch entscheiden darf (Grenzen, Notabschaltung aufheben, Halt aufheben, Vorschläge freigeben). `current()` verwirft Zeilen der Risikokonfiguration, die nicht von `setup` oder `admin` stammen. Schutz gegen direkten Datenbankzugriff braucht eine eigene Datenbank-Rolle und kommt mit dem Deployment (Phase 4) | F3. Eine Verbotsliste lässt jeden unbekannten Namen durch |
| 157 | `db upgrade` prüft zuerst die Umgebung der Datenbank und migriert erst danach | F4. Eine fremde Datenbank wird nicht verändert |
| 158 | Offene Limit-Orders werden zuerst an der Börse storniert, dann in der Datenbank. Scheitert die Stornierung, hält der Handel an und meldet sich | F5. Buchführung und Börse müssen übereinstimmen |
| 159 | Ein Limit-Kauf kostet nie mehr, als die Strategie noch in der Kasse hat. Ist die Kasse leer, bleibt die Order stehen und verfällt erst, wenn das Limit erreicht wird (wie im Backtest) | F6. Kein Hebel in der Buchführung |
| 160 | Reste unterhalb der Börsen-Genauigkeit werden je Coin gebucht und im Abgleich mitgezählt | F7. Der Abgleich schlägt nur noch bei echten Abweichungen an |
| 161 | Migration 0003: der Zwischenspeicher `kv` ist je Konto eindeutig. Signale tragen die Konto-ID. Ein Test fährt zwei Konten in einer Datenbank. Bewusst global bleiben: `meta` (Umgebung der Datenbank), `holdout_usage` (Forschungsdaten gehören dem System) und Benutzernamen | F8 |
| 162 | Fehlt die Kerze eines Marktes, wird das protokolliert und einmal gemeldet. Für diesen Markt gibt es in der Kerze kein Signal. Die Regel „Lücke = kein Handel“ nach Bitvavo-Doku folgt in Phase 1 | F9 |
| 163 | Marktphase immer am ersten Markt des Zeitrahmens (BTC). Fehlt dessen Kerze, gibt es keine neue Aussage. Rendite der letzten Kerze je Zeitrahmen | F10 |
| 164 | Nach einem Neustart gilt das zuletzt verarbeitete Ziel je Markt weiter. Wird eine Kerze nach einem Absturz erneut verarbeitet, bleibt eine schon geschriebene Order unberührt. Eine Market-Order, die beim Absturz noch wartete, wird beim nächsten Durchlauf zuerst ausgeführt (zur Eröffnung der Folgekerze, falls die schon vorliegt, sonst zum aktuellen Kurs) | F11. Neustart ohne Verhaltensänderung |
| 165 | `/health` nur mit `TRADY_HEALTH_TOKEN` (Bearer). Ohne Token gibt es den Endpunkt nicht. Das Dashboard schreibt beim Anzeigen nichts, zeigt das Konto des angemeldeten Benutzers und protokolliert Fehler | F12. Regel „Anmeldung auf jedem Endpunkt“ ohne Ausnahme, daher keine Bauplan-Änderung nötig |
| 166 | API-Kosten der Agenten in Decimal. Kein Ersatzmodell: antwortet ein anderes Modell als eingestellt, gibt es kein Urteil | F13, F20 |
| 167 | `Config.require` für Pflichtwerte, `Config.get` ohne Ersatzwert. Ein Test verbietet Ersatzwerte im Code | F14 |
| 168 | Fällt die Datenbank aus, geht ein Alarm ohne Datenbank an Telegram und ins Log, dann beendet sich der Prozess. Die Stops liegen an der Börse | F15. Ohne Datenbank gibt es keinen sicheren Zustand |
| 169 | `build_paper(read_only=True)` für Status und Research: legt nichts an und kann nicht handeln. Der Abgleich Paper gegen Backtest schreibt nur einen eigenen Research-Eintrag (siehe #176). Agenten bekommen je Signal eine Kopie der Angaben und halten keine Engine mehr | F16 |
| 170 | Der unberührte Datensatz wird erst verbraucht, wenn die Daten geladen und geprüft sind. Varianten mit Filter (`name+filter`) zählen als dieselbe Strategie | F17 |
| 171 | Im Walk-Forward endet jeder Testabschnitt in bar: offene Positionen werden mit Gebühr, Spread und Slippage verkauft und zählen als Trade | F18. Vorher war der Ausstieg am Abschnittsende kostenlos |
| 172 | Je Konto und Modus läuft nur ein Handelsprozess (Sperre in PostgreSQL, löst sich mit dem Prozessende) | F20 |
| 173 | Offen aus F20, bewusst nicht jetzt: Der Bitvavo-Adapter merkt sich Stops und Order-IDs nur im Speicher und ist gegen die echte Schnittstelle ungeprüft. Er bleibt gesperrt (Live-Freigabe vierfach) und wird in Phase 3 (Order State Manager) und Phase 4 (Doku lesen, Lese-Test) neu gebaut. Lockfile-Hashes siehe #176 | Ohne Zugang zu docs.bitvavo.com wäre jede Änderung am Adapter geraten |
| 174 | Nachprüfung (REVIEW-NACHPRUEFUNG.md, N1 bis N10): Migration 0003 ordnet Bestandseinträge dem Konto zu und lässt den Schlüsseltext unverändert (sonst wäre das Paper-Startkapital doppelt gebucht worden). Wiederholungen melden sich einmal je Fehlerbild. Ein Verkauf unter Mindestgröße bleibt offen statt abgelehnt. Scheitert eine Stornierung, gilt das neue Ziel als nicht umgesetzt und wird nach der Freigabe erneut versucht. Während der Notabschaltung merkt sich der Bot kein neues Ziel. Fehlt eine Kerze für alle Märkte, wird das ebenfalls gemeldet. Nur ein echter Verbindungsverlust beendet den Bot, kein gewöhnlicher Abfragefehler | Zweiter Durchgang des unabhängigen Prüfers |
| 175 | Offen und einer Phase zugeordnet: verspätet gelieferte Kerzen nachtragen und Lücken nach Bitvavo-Regel behandeln (Phase 1, Datenebene). Agenten und Research teilen die Datenbank-Rechte des Bots, bis es eigene Datenbank-Rollen gibt (Phase 4). Bitvavo-Adapter und Lockfile-Hashes siehe #173 | Ehrlicher Stand statt „alles behoben“ |
| 176 | Regel des Nutzers für den Prüfer übernommen (höchstens zwei Runden, nur hoch und mittel blockieren, niedrige Funde nach `docs/OFFENE-PUNKTE.md`, Order-Weg/Geld/Risikogrenzen immer sofort). Der Abgleich Paper gegen Backtest schreibt sein Ergebnis in einen eigenen Research-Eintrag statt in die Strategietabelle des Handels. Das Image installiert nur Laufzeit-Abhängigkeiten aus `requirements-runtime.lock`, jede Datei mit Prüfsumme | Vorgabe vom 09.12.2026; Abschluss der teilweise behobenen Funde F16 und F20 |
| 177 | Datensätze werden eingefroren: Kerzen eines Laufs liegen gepackt mit Prüfsumme in `datasets`, unveränderlich. Ein Lauf verweist auf Datensatz, Commit, Lockfile, Parameter und Seed | V1.1 final, G. `trady rerun <id>` rechnet denselben Lauf erneut und vergleicht die Ergebnis-Prüfsumme |
| 178 | Ein Lauf zählt für Freigaben nur, wenn Commit bekannt und sauber, Lockfile vorhanden, echte Daten, Laufkontext vorhanden und die Strategie aus ihrem Rezept wieder aufbaubar ist. Sonst steht der Grund im Lauf | V1.1 final, G |
| 179 | Unberührter Datensatz als Generationen (`holdout_sets`): Sperre im Kerzenspeicher, jeder Zugriff protokolliert, Zähler bis 5 Prüfungen, danach neue Generation. Lesen im gesperrten Bereich braucht eine Freigabe (`HoldoutGrant`) oder den Zugang `trading`/`ingest` | V1.1 final, F. Research und Strategie-Code kommen technisch nicht an die Daten |
| 180 | Ausnahme: Vorwärtstest und Abgleich Paper gegen Backtest lesen mit Handelszugang, protokolliert. Ein Strukturtest erlaubt das nur in `research/jobs.py` und `research/proposals.py` | Beide rechnen bewusst auf Kerzen nach dem Vorschlag. Offener Punkt 13 |
| 181 | Jedes Ergebnis trägt Börse, Markt und Datenebene (Forschung oder Handelsplatz). USDC-Ergebnisse stehen in USDC und in Euro; der Euro-Kurs kommt aus USDC/EUR desselben Datensatzes | V1.1 final, E |
| 182 | Eigener Lese-Client für Bitvavo (`urllib`, nach Doku) statt ccxt für Kerzen und Orderbuch. Zentraler Zähler für das Ratenlimit mit 200 Punkten Reserve; bei 429 kein neuer Versuch | ccxt kommt nicht durch den Proxy dieser Umgebung; der eigene Client ist klein, gegen die echte Schnittstelle getestet und hält das Limit selbst ein |
| 183 | Regel „keine Kerze = kein Handel“: Pausen bis 8 Stunden (`data.max_no_trade_hours`) werden flach aufgefüllt, in Download, Datensatz, laufendem Betrieb und Abgleich gleich. Längere Pausen: kein Backtest über diese Stelle, kein Signal im Betrieb | Bitvavo-Doku. 8 Stunden deckt die längste Pause der Euro-Paare (6 h) und schließt die dünne Anfangszeit der USDC-Paare aus. Siehe `docs/BITVAVO.md` |
| 184 | Im Betrieb wartet der Bot 60 Sekunden nach Kerzenschluss auf die Kerze, bevor er sie als Handelspause wertet. Die flache Kerze wird nicht gespeichert | Die Börse liefert Kerzen manchmal Sekunden verspätet; gespeichert wird nur, was die Börse geliefert hat |
| 185 | Jeder Download lädt die letzten 3 Tage erneut (`data.refresh_days`) und trägt so verspätete Kerzen nach. Eingefrorene Datensätze ändern sich dadurch nicht | Offener Punkt 1 |
| 186 | Engine-Kontrollen als eigenes Modul (`trady engine-check`): Vorausschau (eine Strategie, die die Zukunft liest, muss auffliegen), Kaufen und Halten exakt, Zufallseinstiege auf einem Kurs ohne Trend. Geprüft wird die exakte Gleichung (1 + Rendite mit Kosten) = (1 + Rendite ohne Kosten) · k^n und der Mittelwert über 200 Läufe | V1.1 final, F Punkt 1. Die exakte Gleichung findet Kostenfehler, die ein Mittelwert im Rauschen versteckt |
| 187 | Umgebung `dev` darf echte öffentliche Marktdaten lesen. Orders gehen in `dev` immer an die simulierte Börse | Offener Punkt 6. Forschung mit echten Kerzen braucht keine Schlüssel und bewegt kein Geld |
| 188 | Richtung (long/short) und Instrument (spot/future) an Orders und Positionen, die Datenbank kennt long/short und spot/future, erlaubt ist nur long und spot: der Risk Manager lehnt alles andere als Erstes ab. Datenmodell für Nachrichtenquellen angelegt (`news_sources`, Änderungsprotokoll unveränderlich) | Vorgabe vom 09.12.2026. Keine Short- oder Futures-Logik |
| 189 | Nach dem Prüfbericht Phase 1 (`REVIEW-PHASE1.md`, 19 Funde): Eine Freigabe für gesperrte Kerzen ist an ihren Anlass gebunden. `exam` braucht eine Strategie, die ihre Prüfung noch nicht verbraucht hat, `rerun` einen gespeicherten Prüfungslauf | P1-F02. Vorher reichte ein beliebiger Text |
| 190 | Die Wiederholung eines Prüfungslaufs bestätigt nur. Ist der Strategie-Code seither geändert, wird sie abgelehnt. Weicht das Ergebnis aus anderem Grund ab, werden die neuen Kennzahlen nicht ausgegeben und nicht gespeichert | P1-F01. Sonst wäre `trady rerun` eine beliebig oft wiederholbare zweite Prüfung |
| 191 | Die Abschlussprüfung wird erst verbraucht, wenn Kerzen UND Euro-Kurs geladen und geprüft sind. Der Euro-Kurs muss den ganzen Zeitraum decken: kein Kurs vor Beginn der Reihe, kein Kurs älter als ein Tag (bei Tageskerzen drei). Sonst Fehler statt Euro-Ausweis | P1-F03, P1-F07 |
| 192 | Ist der unberührte Datensatz nach 5 Prüfungen verbraucht und sind seither mindestens 6 Monate neue Kerzen angefallen, legt das nächste Laden eines Datensatzes den Nachfolger an | P1-F04. Bauplan F; `rotate` war gebaut, aber nicht angeschlossen |
| 193 | Beim Neustart füllt das Aufwärmen auch eine Handelspause auf, die noch läuft, bis zur zuletzt verarbeiteten Kerze | P1-F05. Die Strategie sieht nach dem Neustart dieselben Kerzen wie davor |
| 194 | Der Bitvavo-Client merkt sich eine Sperre (429) für 15,5 Minuten und sendet in dieser Zeit nichts. Unlesbare Antworten werden als Quellenfehler gemeldet. `trady paper` liest Kerzen und Kurse (`GET /ticker/price`, per Lese-Test geprüft, Gewicht 1 je Markt) über denselben Client | P1-F06, P1-F10, P1-F12. Ein Zähler für das Anfragelimit, Decimal ohne Umweg über Gleitkomma |
| 195 | Die erlaubte Handelspause ist ohne Mindestzahl an Kerzen: 8 Stunden heißen bei Tageskerzen null fehlende Kerzen | P1-F08. Vorher wurden bis zu drei fehlende Tage flach aufgefüllt |
| 196 | Vierte Engine-Kontrolle „Handrechnung je Orderart“: Market-Kauf und -Verkauf, Limit, Stop und Euro-Ausweis exakt gegen eine Rechnung, die keine Funktion der Engine benutzt | P1-F09. Ein zu guter Verkaufspreis blieb sonst unbemerkt |
| 197 | Ergebnisse auf Handelsplatzdaten tragen einen Hinweis, solange für einen Markt weniger als 7 Tage Spread-Messung vorliegen: Spread und Tiefe sind dann angenommen, die Validierung auf dem Handelsmarkt gilt nicht als bestanden | P1-F11. Die Woche Messung braucht den Server (Phase 4) |
| 198 | Tauschgebühr USDC/EUR (0,10 % je Richtung, `fees.USDC.conversion`) geht in den Euro-Ausweis ein: beim Tausch des Startkapitals und bei der Bewertung in Euro | P1-F13. Betrifft Geldberechnung, darum sofort behoben |
| 199 | Nachprüfung Phase 1 (`REVIEW-PHASE1-NACHPRUEFUNG.md`): Eine Freigabe für gesperrte Kerzen gilt nur für Börse und Märkte ihres Anlasses (bei einer Wiederholung: die Märkte des Laufs samt Euro-Kurs). Je Strategie gibt es nur eine offene Freigabe; sie endet durch Verbrauch oder durch Rückgabe mit Grund im Protokoll. Stürzt der Prozess dazwischen ab, bleibt die Freigabe offen und die Strategie gesperrt | N2. Im Zweifel gilt der Versuch als verbraucht. Schutz gegen direkten Datenbankzugriff bleibt Phase 4 (eigene Rollen) |
| 200 | Im Walk-Forward wird die Tauschgebühr einmal am Anfang und einmal in der Bewertung abgezogen, nicht je Testabschnitt | N1 (hoch). Der Fehler entstand durch die Korrektur #198 und machte USDC-Ergebnisse zu schlecht |
| 201 | Aufwärmen nach Neustart füllt von einer zu langen Handelspause genau so viele Kerzen auf wie der laufende Bot (bis zur Grenze). Beim allerersten Start wird eine eben fällige, noch fehlende Kerze nicht aufgefüllt, sondern im ersten Durchlauf geholt | N3, N7 |
| 202 | Eine Sperre der Börse (429) wird in der Datenbank gemerkt und gilt für alle Prozesse und über Neustarts | N4. Die Sperre gilt der IP-Adresse, nicht dem Prozess |
| 203 | Ein Lauf auf Handelsplatzdaten zählt erst für Freigaben, wenn für jeden Markt an mindestens 7 Tagen Spread und Tiefe gemessen wurden. Der Grund steht am gespeicherten Lauf | N6. Bis der Server misst, zählt damit kein Lauf als Handelsplatz-Validierung; das ist gewollt |
| 204 | Zweite Börse: Krakens offizielles Kerzen-Archiv (`assets.kraken.com`, Stand 30.09.2026). Dateien werden unverändert abgelegt und mit Prüfsumme in `source_files` festgeschrieben (Migration 0006, nur anfügen). Eine Datei mit doppelten Zeitstempeln, falschem Raster oder kaputten Kerzen liefert keine Kerzen; geglättet wird nichts. Kraken-Kerzen sind Forschungsdaten | Entscheidung des Nutzers vom 09.12.2026 (Variante B) |
| 205 | Dritte Prüfung (`REVIEW-PHASE1-RUNDE3.md`): Die Freigabe einer Prüfung öffnet gesperrte Kerzen nur für `load_dataset`, das Kerzen und Euro-Kurs prüft, den Versuch verbraucht und die Daten erst dann herausgibt. Direktes Lesen mit der Freigabe wird abgelehnt und protokolliert; Laden ohne Verbrauchen gibt es nicht mehr. Eine Freigabe lässt sich einmal zurückgeben und öffnet danach nichts. Die Freigabe einer Wiederholung gilt nur für die abgelegten Datensätze ihres Laufs, nicht für den Kerzenspeicher | R3-1 (Rest von N2). Verbleibende Grenze: Wer Python-Code im Research-Prozess schreibt, kann interne Funktionen aufrufen; dagegen helfen erst getrennte Datenbank-Rollen (Phase 4, offener Punkt 10) |
| 206 | Jedes Backtest- und Walk-Forward-Ergebnis wird zusätzlich mit doppeltem Spread ausgewiesen (Zeile „doppelter Spread“, gespeichert als `return_double_spread`). Gebühren und Slippage bleiben dabei unverändert; „doppelte Kosten“ bleibt als härterer Test daneben | Vorgabe vom 09.12.2026: solange der Spread geschätzt ist. Bleibt auch nach der Messung als Ausweis stehen |
| 207 | Phase 2, Steckbrief: Jede Strategie nennt die Gegenseite (`counterparty`: wer verliert und warum) und einen Stop-Abstand (`stop_loss` oder Parameter `stop`). Ohne beides lässt sie sich nicht anmelden. Nur die Messlatte (Kaufen und Halten) hat keinen Stop | Bauplan D und B. Werte: sma_trend 15 %, breakout 10 %, rsi_reversion 6 %, momentum_rotation 15 %, vwap_reversion 1,5 %, opening_range_breakout 2 %, intraday_momentum 0,6 %, volatility_squeeze 1,5 %. Das sind Startwerte der Strategien, keine Risikogrenzen |
| 208 | Der Stop aus dem Steckbrief liegt im Backtest und im Walk-Forward als Stop an der Börse (ausgelöst innerhalb der Kerze, bei Kurslücke zur schlechteren Eröffnung). Er steht am gespeicherten Lauf; ältere Läufe werden ohne Stop wiederholt | Live liegt derselbe Stop an der Börse. Die Positionsgröße aus Risiko / Stop-Abstand kommt mit dem Risk Manager in Phase 3; bis dahin rechnet der Backtest mit Zielgewichten |
| 209 | Abhängige Trades: Trades mit Einstieg am selben UTC-Tag oder mit zeitlicher Überlappung sind eine Gruppe, über alle Coins. Ein Trade, den nur das Ende eines Walk-Forward-Abschnitts geteilt hat, zählt nicht doppelt | Bauplan F |
| 210 | Gemessen werden die Kriterien 2 bis 7 auf den ungesehenen Abschnitten des Walk-Forward, nicht auf dem ganzen Entwicklungszeitraum. Die Lücke zwischen Entwicklungs- und Testabschnitt ist die längste Haltedauer (Swing mindestens 5 Tage), gemessen in einem Vorlauf | Auf Daten, an denen eingestellt wurde, wäre jede Statistik geschönt |
| 211 | Bootstrap: kreisförmiger Block-Bootstrap der Tagesergebnisse, 5.000 Ziehungen, fester Seed, Blocklänge = längste Haltedauer (Swing mindestens 5 Tage) | Bauplan F3 |
| 212 | Deflated Sharpe Ratio nach Bailey und López de Prado auf Tagesrenditen. Versuche = alle Varianten der Familie im Versuchszähler (Strategie samt Zusätzen), mindestens 10. Die Streuung der Versuche hat als Untergrenze die Streuung einer wertlosen Strategie (1/(T-1)) | Ähnliche Parametersätze streuen kaum; ohne Untergrenze läge die Hürde zu niedrig |
| 213 | Zufallsstrategien: je Markt gleich viele Trades mit denselben Haltedauern und Gewichten an zufälligen Stellen, mit den Kosten des Kostenmodells in der Orderart der Strategie. Beide Seiten werden gleich gerechnet (Produkt aus 1 + Gewicht × Nettorendite) | 1.000 volle Engine-Läufe wären bei 15-Minuten-Kerzen zu langsam. Die schnelle Rechnung ist gegen eine Handrechnung getestet |
| 214 | Kaufen und Halten bei gleicher Exposition: Messlatte × durchschnittliche Exposition, täglich kostenlos zurückgestellt (zu ihren Gunsten). Bestanden nur mit Gewinn, und dann bei mehr Rendite und höchstens 1,2-fachem Drawdown oder bei mindestens 90 % der Rendite und höchstens 70 % des Drawdowns | Der Bauplan nennt „ähnlich“ und „deutlich“ ohne Zahl; die Zahlen stehen in `[gates]` |
| 215 | Robustheit: je Zahl-Parameter ein Lauf mit −20 % und +20 % (ganze Zahlen mindestens um 1), alle müssen positiv sein. Diese Läufe dienen nicht der Auswahl und zählen nicht im Versuchszähler | Bauplan F7 |
| 216 | Register (Migration 0007, nur anfügen): Version = Code-Stand + Parameter + Datenversion, entsteht aus einem gespeicherten Lauf. Status setzen nur das System und der Nutzer (Rolle admin). Challenger nur mit bestandenem Prüfprogramm; approved und champion nur durch den Nutzer mit Namen, das verlangt auch die Datenbank. Nach einer Sperre geht es höchstens zurück in den Status davor. Retired ist endgültig | Bauplan D |
| 217 | Abschlussprüfung je Version genau einmal: Der Schlüssel der Prüfung besteht aus Name, Stand der Handelslogik (`revision`), Parametern, Orderart, Märkten und Zeitrahmen, bewusst ohne Datenversion und ohne Code-Prüfsumme. Ein neuer Download oder ein Umbau ohne neue Regeln gibt keine zweite Prüfung | Punkt 14 der Liste. Schließt den Weg, über neue Daten oder kosmetische Änderungen eine zweite Prüfung zu bekommen |
| 218 | Abschlussprüfung erst, wenn die Punkte 1 bis 8 erfüllt sind. Bestanden ist sie, wenn die untere Grenze der Nettorendite im Block-Bootstrap zur Irrtumsschwelle 5 % / k über null liegt (k = wievielte Prüfung auf diesem Datensatz). Durchgefallen = Retired, auch alle Versionen mit demselben Prüfungsschlüssel. Ein technischer Fehler nach dem Verbrauch zählt als durchgefallen | Bauplan F („Sicherheitsniveau geteilt“). Die Auslegung ist streng, siehe Vorschlag in BAUPLAN-AENDERUNGEN.md. Punkt 26 der Liste ist damit geregelt |
| 219 | Punkt 8 mit getrenntem Handelsmarkt: Die Strategie wird mit denselben Parametern auf dem Handelsmarkt gerechnet (USDC in USDC und Euro ausgewiesen). Nötig: Lauf zählt (Spread gemessen), Rendite positiv, nicht negativ bei doppelten Kosten. Gibt die Historie weniger als die Mindestzahl an Trade-Gruppen her, ist der Punkt mit Auflage erfüllt: verlängerte Paper-Phase, Status bleibt Challenger | Bauplan E und Vorgabe vom 09.12.2026 |
| 220 | Critic: feste Regeln (Code) plus Sprachmodell mit fester Ausgabe. Jeder Einwand, gleich welcher Schwere, blockiert Punkt 10, bis der Nutzer ihn mit Grund schließt. Ohne Schlüssel läuft das Modell nicht und Punkt 10 ist nicht erfüllt. Der Critic bekommt nur Steckbrief und Zahlen | Bauplan F10 und K. Je Aufruf werden Prompt-Version, Modell, Antwort, Antwortzeit und Kosten gespeichert |
| 221 | Die Punkte 9 und 10 lassen sich nachziehen, ohne neu zu rechnen (`trady validate N --refresh`): Die Abschlussprüfung liegt zeitlich nach dem Prüfprogramm, Einwände schließt der Nutzer danach. Das Ergebnis ist ein neuer Eintrag mit Verweis auf den alten | Ergebnisse werden nie überschrieben |
| 222 | `trady final-exam` nimmt nur noch eine Version aus dem Register. Der frühere Weg über den Strategienamen ist als Befehl entfernt | Sonst ließe sich eine Prüfung am Register vorbei verbrauchen |
| 223 | Kostenregel (15 % des Trade-Risikos): `trady cost-check` rechnet je Strategie und Markt nach, ob die Regel mit dem Stop-Abstand erfüllbar ist. Trade-Risiko = Stop-Abstand + Kosten. Durchgesetzt wird die Regel je Trade vom Risk Manager in Phase 3 | Vorgabe vom 09.12.2026: berichten, nicht entscheiden |

## 224. Niedrige Listenpunkte in Phase 2 abgearbeitet (09.12.2026)

- Punkt 32: `load_dataset` prüft in der Abschlussprüfung den Euro-Kurs, bevor es Kerzen lädt. Der Zeitraum kommt aus den
  gespeicherten Zeitstempeln (`store.span`), nicht aus den Kerzen selbst.
- Punkt 24: `max_gap_bars` hat keinen festen Standardwert 3 mehr. Ohne Angabe gilt `allowed_gap_bars(timeframe, 8)`,
  derselbe Wert wie `data.max_no_trade_hours`; ein Test hält Konstante und Konfiguration gleich.
- Punkt 23: `_fx` in der Kommandozeile prüft die Abdeckung des Euro-Kurses vor dem Lauf.
- Punkt 20: `months_before` nimmt den letzten gültigen Tag des Zielmonats statt pauschal den 28.
- Punkt 18: Tests für drei der bisher unbemerkten Mutationen.
- Der Test zur Prozess-Sperre wartet bis zu 10 Sekunden auf die Freigabe durch Postgres (unter Last war er einmal rot,
  weil der Server die Verbindung noch nicht beendet hatte). Die Sperre selbst ist unverändert.

## 225. Läufe auf echten Daten, Forschungsdaten per Befehl (09.12.2026)

- `trady backtest` und `trady walkforward` nehmen `--exchange kraken`. Ein solcher Lauf trägt die Datenebene
  „Forschungsdaten“; die Version daraus wird in Punkt 8 zusätzlich auf dem Bitvavo-Markt gerechnet.
- `trady kraken-fetch` lädt Krakens Archiv in Teilen und prüft jede Teil-Prüfsumme gegen Krakens Liste. Die Prüfsumme
  des ganzen Archivs vergleicht weiterhin `kraken-import` mit dem veröffentlichten Wert.
- Reicht die Historie nicht für ein Walk-Forward-Fenster, lehnt der Befehl mit Zahlen und Hinweis ab (Rückgabe 4).
- Day-Trading-Versionen auf USDC wurden mit 180 Tagen Training und 60 Tagen Test geprüft, weil 1,4 Jahre Historie
  für 730 und 180 Tage nicht reichen. Die Fensterlängen stehen in den Bedingungen jedes Prüflaufs.
- Ergebnisse: `docs/PHASE2-ERGEBNISSE.md`. Keine Start-Strategie besteht das Prüfprogramm.

## 226. Funde der Prüfung Phase 2 und einfache Research-Funktion (09.12.2026)

- **P2-F01:** „Gleiche Exposition“ in Punkt 6 ist der durchschnittlich investierte Anteil des Kapitals
  (`BacktestResult.invested_share`), nicht der Anteil der Kerzen mit Position. Das neue Feld geht nicht in die
  Ergebnis-Prüfsumme ein, damit gespeicherte Läufe wiederholbar bleiben (es folgt aus Kapitalkurve und Ausführungen).
- **P2-F02:** Approved aus Challenger nur mit bestandenem Prüfprogramm, DSR auf der strengeren Schwelle und vom
  Nutzer bestätigten Auflagen (`trady status-set … --confirm-conditions`).
- **P2-F03:** Für Punkt 10 zählen auch frühere Berichte des Sprachmodells zur Version mit offenem Einwand.
- **P2-F04:** Ein verbrauchter Versuch ohne Ergebnis wird als nicht bestanden nachgetragen.
- **P2-F05:** Das Prüfprogramm misst nur den Parametersatz der Version. Ein Raster gehört in `trady walkforward`.
- **P2-F06:** Prüfprogramm und Abschlussprüfung lehnen ab, wenn die Code-Prüfsumme nicht mehr zur Version passt.
- **Einfache Research-Funktion (Bauplan K):** `research/explore.py`, Befehl `trady research`, im Research-Prozess
  höchstens einmal am Tag und zuletzt. Bausteine: angemeldete Strategien mit Steckbrief, Parameterwerte aus
  `[research.blocks]`, Zusatz Volatilitätsfilter. Die Monatsgrenze (20) wird vor dem Rechnen im unveränderbaren
  Protokoll gebucht; ein Abbruch gibt sie nicht zurück. „ANSEHEN“ ist nur ein Hinweis (ungesehen und bei doppelten
  Kosten positiv, kein Alarm, besser als die Messlatte), keine Freigabe. Im Prozess läuft nur der Bereich Swing;
  Day Trading von Hand, weil der Prozess nur die Märkte des Paper-Betriebs lädt.

## 227. Abschlussprüfung als Konsistenzprüfung, Starttag in Kriterium 7 (09.12.2026, Entscheidung des Nutzers)

- Die Erwartung kommt aus den Tagesergebnissen der ungesehenen Walk-Forward-Abschnitte des letzten Prüfprogramms
  der Version (Forschungsdaten). Sie stehen im Prüfprogramm (`gate_runs.summary_json`, `oos_daily_returns`). Daraus
  wird per Block-Bootstrap (gleiche Blocklänge wie in Kriterium 3, fester Seed) die Verteilung der Nettorendite über
  genau so viele Tage gezogen, wie die Prüfung hat; das 5. Perzentil ist die Untergrenze.
- Bestanden: Nettoergebnis nach Kosten (Euro) > 0 UND ≥ diese Untergrenze. In `exam_results` steht die Untergrenze in
  `lower_bound`, das Quantil (0,05) in `alpha`, die laufende Nummer der Prüfung auf dem Datensatz in `divisor`
  (nur festgehalten, teilt nichts mehr).
- Fehlen die Tagesergebnisse (Prüfprogramm von vor der Änderung), wird die Prüfung vor dem Verbrauch abgelehnt.
- Kriterium 7: je ein Backtest mit um 1 bis 6 Kerzen später beginnenden Daten (`[gates] start_shifts`), alle müssen
  positiv sein. Reine Backtests, kein Eintrag im Versuchszähler.

## 228. Stillgelegte Familien und Reserve (09.12.2026, Entscheidung des Nutzers)

- Stillgelegte Familien stehen in `src/trady/core/retired.py` (nicht in den Strategie-Modulen, deren Quelltext in
  die Prüfsumme jeder Version eingeht): die vier Day-Trading-Strategien und `momentum_rotation`, jeweils mit Grund,
  Datum und Ergebnis aus Phase 2.
- Wirkung: keine neue Version (`register_version`), kein Baustein der Research-Funktion, kein Paper-Betrieb
  (`strategy_factories` lehnt ab). `trady db` und `trady versions` setzen vorhandene Versionen dieser Familien mit
  dem Grund aus `retired.py` auf Retired (Akteur `system`, Übergang nach Retired ist dem System erlaubt). In der
  Entwicklungsdatenbank betraf das die Versionen 4, 5, 6, 7, 8, 12 und 13.
- `[risk.daytrading] capital_share = 0`. Der Swing-Topf bleibt bei 70 %; die Grenzen hebt nur der Nutzer an.
  Das nicht zugeteilte Geld bleibt als Reserve auf dem Konto. Die Engine führt sie (`set_reserve`), rechnet sie in
  Gesamtwert, Startkapital und Kontoabgleich ein. Ohne das hätte der Abgleich die 30 % als Abweichung gemeldet und den
  Handel angehalten.
- Aus der Konfiguration entfernt: die Day-Trading-Strategien und `momentum_rotation` in `[paper.strategies]`,
  `[research.blocks.*]` und `[learning.grids.*]`.

## 229. Zahlen aus dem Kerzenspeicher in eindeutiger Schreibweise (09.12.2026, offener Punkt 47)

- `CandleStore.load` gibt Preise und Volumen über `money.canon` heraus (ohne Nullen am Ende, ohne Exponent), also
  genau so, wie sie im abgelegten Datensatz stehen. Lauf und Wiederholung rechnen damit auf derselben Schreibweise; die
  Ergebnis-Prüfsumme bleibt unverändert definiert, gespeicherte Bitvavo-Läufe stimmen weiter.
- Kraken-Läufe von vor der Änderung (31, 32, 78) bleiben bei „weicht ab“: ihre Prüfsumme wurde über die alte
  Schreibweise gerechnet, die sich aus dem abgelegten Datensatz nicht wiederherstellen lässt. Sie zählen für nichts.

## 230. Sperre je Prüfungsschlüssel (09.12.2026, offene Punkte 43 und 44)

- `holdout.exam_lock(conn, schluessel)`: Postgres-Sitzungssperre (`pg_try_advisory_lock`, eigener Namensraum),
  im selben Prozess verschachtelbar, belegt → `HoldoutError`. Endet der Prozess, gibt Postgres sie frei.
- `run_exam` läuft ganz unter dieser Sperre. Zu Beginn gibt sie offene Freigaben derselben Strategie zurück
  (`release_orphans`, Grund im Zugriffsprotokoll): Unter der Sperre läuft sicher keine andere Prüfung, eine offene
  Freigabe kann also nur aus einem abgebrochenen Lauf stammen.
- `settle_lost_exam` trägt nichts nach, solange ein anderer Prozess die Sperre hält; Kriterium 9 meldet dann
  „Abschlussprüfung läuft gerade“. Erst wenn die Sperre frei ist (Prozess beendet), gilt ein verbrauchter Versuch
  ohne Ergebnis als verloren.

## 231. Risk Manager V1.1 (Phase 3, Bauplan B)

`trading/risk/rules.py`, Tests zuerst (`tests/test_risk_v11.py`, je Grenze ein auslösender Test). Auslegungen,
wo B nichts Genaueres sagt:

- **Kapital** für Risiko und Kapitalbindung ist der Kontowert in Euro, höchstens `trading_capital_eur`
  (Börsenlimit). Liegt mehr auf der Börse, meldet der Wächter den Betrag darüber.
- **Offenes Gesamtrisiko:** offene Positionen und offene Einstiegs-Orders zählen mit dem Verlust bis zum Stop
  plus Verkaufskosten, nie unter null. Weil BTC, ETH und XRP ein Block sind, werden ihre Risiken ohne Abschlag
  addiert. Ein neuer Einstieg wird auf den verbleibenden Rest verkleinert oder abgelehnt.
- **Kapitalbindung:** Wert der Positionen und Einstiegs-Orders je Topf und insgesamt; verkleinern oder ablehnen.
  Nach dem Verkleinern muss der Mindestwert der Börse erreicht sein.
- **Drawdown 10 %:** Pause, solange der Drawdown bei mindestens 10 % liegt (B nennt für diese Stufe keinen
  Neustart durch den Nutzer). **Drawdown 15 %:** Stopp mit Kennzeichen, das bestehen bleibt, auch wenn der Kurs
  sich erholt; aufheben nur durch `admin` mit Grund, der Höchststand beginnt dann neu.
- **Woche** beginnt Montag 00:00 UTC, **Tag** um 00:00 UTC. Tages- und Wochenbeginn sind der erste Kontostand
  im neuen Zeitraum.
- **Stablecoin-Wächter:** unbekannter USDC-Kurs zählt wie eine Abweichung (keine Einstiege auf USDC-Märkten).
- **Ungenutztes USDC:** Grenze ist der Day-Trading-Topf laut Portfolio Manager (derzeit 0).
- Ausstiege werden nie blockiert.

## 232. Portfolio Manager (Phase 3, Bauplan C) und Migration 0008

- `trading/portfolio.py` entscheidet je Takt über alle Wünsche der Strategien und ruft für jeden Einstieg den
  Risk Manager auf; bereits freigegebene Einstiege desselben Takts zählen für die nächsten mit.
- Rangfolge aus `[portfolio] ranking`; eine Strategie, die dort fehlt, handelt nicht.
- **Gegensignale (Auslegung):** Will eine Strategie einen Coin kaufen, während eine andere ihn im selben Takt
  verkauft, entfällt der Einstieg. Der Ausstieg läuft, weil Ausstiege nie blockiert werden.
- Topf-Anteile `[portfolio.pot_share]`: Swing 1, Day Trading 0 (Entscheidung vom 09.12.2026). Der Day-Topf in Euro
  ist zugleich die Grenze für ungenutztes USDC.
- Live handeln nur Approved (fester Betrag als Obergrenze je Strategie) und Champions (gleiches Risiko je Trade);
  Paper-Strategien handeln wie Champions.
- **Vorschläge, offen für deine Entscheidung:** Obergrenze je Coin 20 %, je Strategie 20 %, fester Betrag für
  Approved 100 €.
- Migration 0008: `portfolio_decisions`, `osm_orders`, `osm_events`, `osm_fills`, `stop_flags`, `flatten_runs`,
  `flatten_steps`. Protokolle nur anfügbar.

## 233. Order State Manager (Phase 3, Bauplan H)

`trading/osm.py`, Tests zuerst (`tests/test_osm.py`, Ausfalltests gegen die simulierte Börse).

- Eigene Order-ID: UUID (Bitvavo verlangt UUID), per uuid5 aus Konto, Modus, Strategie, Markt, Seite, Zweck und
  Anlass. Gespeichert im Zustand `created`, bevor gesendet wird; derselbe Anlass gibt keine zweite Order.
- Vor der Anfrage wird `sent` gespeichert. Timeout → `unknown`, Markt blockiert. Nachfragen mit der eigenen ID;
  kennt die Börse die Order nach der Wartezeit (60 s) nicht, gilt sie als nie angekommen (`rejected`). Es wird nie
  automatisch neu gesendet; ein neuer Anlauf ist eine neue Entscheidung mit neuer ID (offener Punkt 9).
- Nicht erreichbar oder Anfragesperre: die Anfrage ist sicher nicht angekommen, die Order wartet in `created`.
- Eine Warteschlange: Senden nur unter einer Postgres-Sitzungssperre je Konto.
- Stopp-Kennzeichen vor jedem Senden; nicht lesbar → nichts senden, Alarm. In Pause und Glattstellung gehen nur
  Stops und Orders der Glattstellung raus (Stops schützen die bestehenden Positionen).
- Gewichtspunkte: normale Orders lassen 200 Punkte Reserve für Stornieren und Stops.
- Ausführungen zählen erst, wenn die Börse sie abgerechnet hat (Bitvavo `settled`, Gebühr bekannt); jede
  Ausführungs-ID einmal.
- Abgleich: Bestand je Coin und offene Orders je Markt gegen die Börse; Abweichung → Stopp-Kennzeichen Pause und
  Alarm. Die Euro- bzw. USDC-Bestände gleicht der Handelsprozess ab (er kennt Einzahlungen und Reserve).

## 234. Notabschaltung (Phase 3, Bauplan H)

`trading/killswitch.py`, Tests `tests/test_killswitch.py` gegen die simulierte Börse, Handanleitung
`docs/NOTFALL.md`.

- Schritt 2 „Handelsprozess bestätigt den Stopp oder ist beendet": umgesetzt als Übernahme der einzigen
  Order-Warteschlange (Postgres-Sitzungssperre). Der Handelsprozess hält sie nur während eines Sendedurchlaufs;
  bekommt die Notabschaltung sie nicht binnen 30 s, bricht sie mit Alarm ab, ohne etwas anzufassen.
- Schritt 3: „einige Sekunden" = 3 s ohne offene Order (außer Stops), Abfrage jede Sekunde. Auch Orders, die der Bot
  nicht kennt, werden storniert.
- Schritt 5: Der Stop eines Coins wird erst unmittelbar vor dessen Verkauf storniert, nicht alle am Anfang. Die
  Verkaufsmenge wird den Strategien laut Buch zugeordnet, ein Rest läuft unter `flatten`.
- Schritt 6: „unter der Mindestordergröße" heißt unter Mindestmenge oder Mindest-Orderwert der Börse.
- Wiederholung: `flatten_until_done`, erst 5 s, dann jeweils doppelt so lange, bis zu 8 Versuche; jeder Fehlversuch
  alarmiert, am Ende Verweis auf `docs/NOTFALL.md`.
- Das eigene Programm (`trady killswitch`) wird mit der Verdrahtung des Order-Wegs gebaut, weil es dieselbe
  Börsenanbindung wie der Handelsprozess braucht.

## 235. Paper-Börse und Transaktionsbuch (Phase 3, Verdrahtung Teil 1)

- `trading/exchange/paper_venue.py`: Im Paper-Betrieb ist die Börse eine simulierte Börse mit echten Kursen
  (Bauplan A: „paper = echte Daten, simulierte Ausführung"). Sie hat dieselbe Schnittstelle wie die echte Börse und
  rechnet mit den Ausführungsregeln aus `core.costs` wie der Backtest (Market zum Kurs plus halber Spread und
  Slippage, Limit erst durch das Limit, Stop zum Stop-Kurs oder zur schlechteren Eröffnung). Stops und Limits
  prüft sie je abgeschlossener Kerze, Stops vor Limits. Ihr ganzer Zustand steht nach jeder Änderung in
  `sim_venue_state` (Migration 0009), damit sie einen Neustart des Handelsprozesses übersteht wie eine echte Börse.
- `trading/ledger.py`: Transaktionsbuch aus bestätigten Ausführungen, einmal je Ausführungs-ID, Zuordnung nach
  Anschaffungsreihenfolge mit Haltedauer. Anschaffungskosten eines Teils = Anteil am Kaufwert plus Kaufgebühr,
  Erlös = Anteil am Verkaufswert minus Verkaufsgebühr, beides in Euro. Ohne Euro-Kurs (USDC) kein Eintrag, sondern
  Fehler. Ein Verkauf ohne passenden Kauf im Buch wird protokolliert und gemeldet, nicht versteckt. `dev` führt kein
  Buch. Der CSV-Export folgt vor Phase 5 (Bauplan I).
- Migration 0009 ergänzt `osm_orders` um erwarteten Kurs und geplanten Stop und `trades` um Verweis auf Order und
  Ausführungs-ID.

## 236. Handelsprozess auf dem Order-Weg V1.1 (Phase 3, Verdrahtung Teil 2)

Die Engine läuft jetzt über Strategie → Portfolio Manager → Risk Manager → Order State Manager → Paper-Börse. Der
alte Weg (PaperExecutor, alter RiskManager, Tabelle `orders`) wird vom Handelsprozess nicht mehr benutzt.

- **Größe:** Risiko je Trade ÷ Stop-Abstand (Entscheidung 208), nicht mehr Zielgewicht × Anteil. Der Anteil je
  Strategie (`sleeves`) bleibt als Buchhaltung für Ergebnis und Anzeige.
- **Stop:** nach der Ausführung bei Einstand × (1 − Stop-Abstand der Strategie), wie `protective_stop` im
  Backtest. Er liegt als Stop-Order an der Börse. Vor einem Verkauf wird er unmittelbar vorher storniert;
  scheitert der Verkauf, wird er sofort wieder gesetzt.
- **Vergleich mit dem Backtest:** Wegen der anderen Größe vergleichen `research/compare.py` und die Tests das
  Ergebnis je Trade (Ein- und Ausstieg, Preis, Prozent), nicht mehr den Kontostand.
- **Gescheiterter Verkauf:** Ist das Ziel 0, die Position noch offen und kein Verkauf unterwegs, wird zur nächsten
  Kerze neu verkauft, mit neuer Order-ID. „Abgelehnt“ setzt der Order State Manager erst nach Antwort der Börse;
  „unbekannt“ blockiert den Markt, bis per eigener ID nachgefragt ist (offener Punkt 9). Meldung und Protokoll
  einmal je Position, nicht je Kerze. Dasselbe gilt für einen Verkauf unter der Mindestgröße der Börse.
- **Ein- und Ausstiege gehen zur Eröffnung der nächsten Kerze raus,** auch nach einem Absturz mitten in der
  Verarbeitung. Zum Kerzenschluss sendet der Handelsprozess nur Stops.
- **Kein Einstieg** bei veralteten Daten, gestörter Datenquelle, gestörter Börse oder gesetztem
  Stopp-Kennzeichen; abgelehnt wird mit Grund in `portfolio_decisions`. **Ein abgelehnter Einstieg wird nach der
  Freigabe nicht nachgeholt.** Er wäre so veraltet wie ein Einstieg auf alten Daten. Das ändert Nachprüfung
  Phase 0, N7 (am 16.12.2026 berichtigt, vorher irrtümlich N6): Ein Ausstieg wird nachgeholt, ein Einstieg nicht. Das Bauplan legt das nicht fest; es ist eine
  Entscheidung innerhalb seiner Regeln, keine Abweichung.
- **Strategien sehen jede Kerze, auch während eines Halts** (offener Punkt 7). Nach der Freigabe ist kein Neustart
  nötig.
- **Alte Prüfungen des alten RiskManagers** (Kurssprung, Volatilitätsziel, Orders je Minute, Gesamtverlust 30 %)
  sind durch die Regeln von Bauplan V1.1 B ersetzt (Risiko je Trade, offenes Risiko, gebundenes Kapital,
  Tages- und Wochenverlust, Drawdown 10 %/15 %, Wächter). Die Tabelle `risk_limits` bleibt für Topf-Anteile und
  Datenalter.
- **Glattstellung verkauft den Bestand der Börse** (Bauplan H, Schritt 4), auch Coins, die keiner Strategie
  gehören. Dieser Teil wird auf die Kasse `flatten` gebucht, protokolliert (`flatten_sold_unbooked`) und gemeldet.
- **Notabschaltung als eigenes Programm:** `trady kill pause|flatten --reason … --actor …` baut nur Paper-Börse,
  Order State Manager und Notabschaltung, nicht den Handelsprozess. `trady resume` hebt den Halt auf, nur für
  Menschen. (Entscheidung 234 nannte es `trady killswitch`; der Name ist `trady kill`.)
- **Mehrere Prozesse, eine Paper-Börse:** Die Paper-Börse lädt ihren Zustand vor jeder Anfrage aus der Datenbank
  (beim Schreiben mit Zeilensperre) und speichert danach. So sehen Handelsprozess und Notabschaltung dieselbe Börse.
  Behalten werden 500 abgeschlossene Orders und 2000 Ausführungen; was eine offene Order noch braucht, bleibt.
- **Übernahme aus dem alten Weg:** Gibt es schon Paper-Bestand in `paper_balances`, aber noch keine Paper-Börse,
  wird er einmal übernommen (`paper_balances_carried`). Das Startkapital wird also weder doppelt noch gar nicht
  gebucht.
- **Prozesssperre zuerst** (offener Punkt 4): `build_paper` nimmt die Sperre gegen einen zweiten Handelsprozess,
  bevor es irgendetwas anlegt.
- **Beginn der Paper-Frist** (offener Punkt 11): Der erste Start des neuen Order-Wegs wird einmal festgehalten
  (`orderpath_v11_start`, Protokoll).
- **Zahlen von der Börse** (offener Punkt 25): nur Ziffern mit höchstens einem Punkt (`parse_exchange_number`),
  keine Leerzeichen, Unterstriche oder Exponenten.
- **Tests:** `tests/test_trading.py` und `tests/test_runner.py` laufen auf dem neuen Weg. Die Funde des
  Phase-0-Berichts (`tests/test_review_phase0.py`) prüfen dieselbe Eigenschaft jetzt auf dem neuen Weg. Wo sich ein
  Fund nur auf den alten Weg bezog (Kasse je Strategie als Größengrenze, Halt nach gescheiterter Stornierung),
  steht beim Test, was ihn ersetzt.

## 237. Gemeinsame Größenfunktion, Engine-Version 2 (Vorgabe a vom 10.12.2026, „Weg A“)

- **Eine Funktion:** `core/sizing.py` `size_entry` rechnet Kostenregel, Größe nach Risiko, alle Grenzen
  (offenes Risiko, gebundenes Kapital, Höchstanteile je Coin und Strategie), Abrundung und Mindestwert. Der Risk
  Manager ruft sie in `assess_entry`; der Portfolio Manager gibt seine Höchstanteile und die Nachkommastellen der
  Börse mit (vorher rechnete er die Höchstanteile selbst nach dem Risk Manager, gerundet wurde erst in der Engine).
  Der Backtest ruft dieselbe Funktion, die Zuordnung Bereich → Grenzen (`rules.size_limits`) und das Kapital
  (`rules.capital_of`) ebenfalls. Die Kosten je Stück (`entry_cost_rate`, `sell_cost_rate`) und die Abrundung
  (`floor_qty`) stehen auch dort; die Engine des Handels nutzt sie.
- **Reihenfolge der Grenzen** wie bisher: offenes Risiko, gebundenes Kapital Topf, gebundenes Kapital gesamt,
  je Coin, je Strategie; danach Abrundung, dann Mindestwert. Gemeldet wird die letzte Grenze, die verkleinert hat.
- **Backtest wie Order-Weg:** Mit Stop wird nach Risiko bemessen; ein Einstieg nur beim Wechsel des Ziels von 0
  auf über 0, wenn keine Position und kein Einstieg unterwegs ist; eine Gewichtsänderung bei offener Position
  handelt nicht und storniert nichts. Offene Positionen gehen mit Kurs zum Schluss und Stop (Einstand × (1 −
  Abstand)) in die Grenzen ein, wartende Einstiege mit Erwartungspreis und Stop, wie im Order-Weg.
  Ein Kauf mit fester Menge, für den das Guthaben nicht reicht, wird wie an der Börse abgelehnt.
- **Ohne Stop gilt das Zielgewicht** (Messlatte Kaufen und Halten, Kontrollen der Kosten). Solche Strategien kann
  der Order-Weg nicht handeln (er braucht einen Stop), es gibt also nichts zu vergleichen.
- **Grenzen im Backtest:** ohne Angabe die Startwerte aus der Konfiguration (`[risk_limits]`, `[portfolio]`),
  dieselben, mit denen ein neues Konto angelegt wird, und die Börsenangaben der Paper-Börse ohne eigene Werte.
  Der Abgleich Paper gegen Backtest (`research/compare.py`) nimmt die Grenzen des laufenden Kontos. Jeder Lauf
  speichert Engine-Version und Grenzen (`spec_json`: `engine_version`, `sizing`).
- **Alte Läufe:** bleiben unverändert gespeichert. `rerun` lehnt einen Lauf einer anderen Engine-Version mit
  Hinweis auf den damaligen Commit ab, statt ein abweichendes Ergebnis als „weicht ab“ zu melden.
- **Vergleich Paper gegen Backtest in den Tests:** Zeit, Menge, Einstands- und Ausstiegspreis, Ergebnis und
  Ergebnis in Prozent je Trade exakt (Decimal). Nur nach einer verspäteten Kerze darf die Zeit später liegen,
  höchstens Wartefrist (`no_trade_grace`) plus eine Sekunde; Preis, Menge und Ergebnis auch dann exakt.
- **Nicht im Backtest:** die Kontobremsen (Tages-, Wochenverlust, Drawdown 10/15 %) und die Wächter. Sie hängen
  am ganzen Konto, nicht an einer Strategie; ihre Eingriffe zählt der Abgleich als Ablehnungen.
- `core/sizing.py` gehört seitdem zu den durch Prüfsumme geschützten Modulen.


## 238. orjson aus den Abhängigkeiten genommen (10.12.2026)

- Das Abhängigkeits-Audit meldet für orjson 3.13.0 vier neue Schwachstellen (PYSEC-2026-4403 bis -4406:
  Speicherfehler beim Schreiben, Lesen freigegebenen Speichers, verwechselte Schlüssel bei Hash-Gleichheit). Eine
  reparierte Version gibt es noch nicht (3.13.0 ist die neueste).
- orjson kam nur über ccxt. ccxt nutzt es, wenn es installiert ist, sonst das `json` der Standardbibliothek. Gerade
  dort liest ccxt Antworten der Börse, also fremde Daten: Weglassen ist sicherer als Behalten.
- Umsetzung: `[tool.uv] override-dependencies = ["orjson; sys_platform == 'never'"]` in `pyproject.toml`; Lock-Dateien
  neu erzeugt. orjson steht nur noch mit einer nie zutreffenden Bedingung im Export, das Image installiert es nicht.
- Wieder aufnehmen, sobald eine reparierte Version erscheint (das Audit im Test zeigt neue Meldungen).

## 239. Richtung nach der Neurechnung (Entscheidung des Nutzers vom 11.12.2026)

- Erst das Grundgerüst stabilisieren (Phase 4 ohne Order-Weg, Vollprüfung, Paper Trading), die Research-Funktion
  sucht im Rahmen ihres Budgets weiter nach besseren Strategien (alle durch dasselbe Prüfprogramm).
- Die Risikogrenzen bleiben unverändert. Später, wenn alles läuft, kann eine riskantere Einstellung als Option
  geprüft werden; das entscheidet nur der Nutzer, vorbereitet mit Zahlen, nicht vorgeschlagen.

## 240. Wächter für alle Dienste (P4-2, 11.12.2026)

- Jeder Dauer- oder geplante Dienst schreibt ein eigenes Lebenszeichen (`heartbeat:<dienst>` in `kv`):
  Spread-Messung nach jeder Runde mit mindestens einer gültigen Messung, Kerzen-Download nur, wenn jede Reihe
  geladen werden konnte (Prüfbefunde meldet der Bericht), Research-Prozess nach jeder Runde, Sicherung (P4-3)
  nach jeder geprüften Sicherung. Das Lebenszeichen des Handelsprozesses bleibt unter dem alten Schlüssel und
  wird nur von ihm selbst geschrieben.
- Erlaubtes Höchstalter je Dienst in `[monitoring.services]`: Bot 5 Minuten, Spread-Messung 15 Minuten,
  Research 1 Stunde, Download und Sicherung 26 Stunden (täglicher Lauf plus Spielraum).
- `trady watchdog` prüft alle Dienste aus der Konfiguration, meldet je Dienst einmal beim Ausfall und einmal bei der
  Rückkehr. Den Bot außerhalb von dev erst nach `trady paper-release`, sonst wäre der Alarm Dauerlärm, solange
  Paper Trading gesperrt ist. `--service` beschränkt auf einzelne Dienste.
- Ein Wächter auf einem anderen Rechner liest `/health` (Token wie bisher); die Antwort enthält jetzt je Dienst
  Alter, Höchstalter und „lebt“. Ein Dienst, den `/health` nicht kennt, ist ein Alarm, keine stille Annahme.
- Ohne `TELEGRAM_BOT_TOKEN` und `TELEGRAM_CHAT_ID` landen die Alarme nur im Audit-Log. Für den Betrieb auf dem
  Server braucht der Wächter deshalb den Telegram-Zugang.
- Der Wächter pingt einen eigenen externen Prüfpunkt (`WATCHDOG_HEALTHCHECK_URL`), getrennt von `HEALTHCHECK_URL`
  des Bots: ein gemeinsamer Prüfpunkt würde einen Ausfall des Bots verdecken. So fällt auch ein Ausfall des
  Wächters oder des ganzen Servers auf, schon in Stufe 0, in der noch kein Bot läuft.

## 241. Tägliche Sicherung mit Wiederherstellungsprobe (P4-3, 11.12.2026)

- `trady backup` (`core/backup.py`): `pg_dump` im Format custom aus einem exportierten Schnappschuss; in genau
  diesem Schnappschuss werden die Zeilen jeder Tabelle gezählt. Zählung und Sicherung passen damit exakt
  zusammen, auch wenn die Dienste weiterschreiben.
- Verschlüsselung immer, ohne Ersatzweg: AES-256-GCM aus `cryptography` (kam schon über ccxt, jetzt direkt und fest
  gepinnt), stückweise zu 8 MB. Nummer und Ende-Kennzeichen jedes Stücks sind geprüfter Zusatz: vertauschte,
  fehlende oder abgeschnittene Stücke fallen auf. Schlüssel nur aus `TRADY_BACKUP_KEY`, nie in Datei, Manifest,
  Log oder Befehlszeile.
- Ziel: ein eingebundener Ordner außerhalb des Servers (`TRADY_BACKUP_DIR`). Kein eigener Upload-Client und keine
  neue Abhängigkeit; die Wahl des Speichers (Storage Box o. ä.) trifft der Nutzer.
- Probe bei jedem Lauf, nicht nur im Test: die Datei wird aus dem Ziel zurückgelesen, Prüfsumme geprüft,
  entschlüsselt und in eine leere Prüfdatenbank wiederhergestellt; jede Zeilenzahl und der Schema-Stand müssen
  dem Manifest entsprechen. Erst dann wird aufgeräumt (14 Stück) und das Lebenszeichen geschrieben.
- Wiederherstellen nur in eine leere Datenbank, nie über eine bestehende. Die Prüfdatenbank muss „verify“ im Namen
  tragen und darf nicht die Betriebsdatenbank sein, damit ein Konfigurationsfehler nie echte Daten löscht.
- Das Passwort der Datenbank geht über die Umgebung an `pg_dump`/`pg_restore`, nicht über die Befehlszeile, und
  wird aus Fehlermeldungen entfernt. Werkzeuge und Server müssen dieselbe Hauptversion haben, sonst Abbruch.
- Image: `postgresql-client-16` aus dem offiziellen PostgreSQL-Archiv, Schlüssel gegen den Fingerabdruck
  B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8 geprüft (gleich dem Schlüssel im Ubuntu-Paket postgresql-common).

## 242. Dashboard V1 (P4-4, 11.12.2026)

- Fünf Seiten nach Bauplan V1.1 J: Übersicht (`/`), Strategien (`/strategies`, Paper-Strategien und Register mit
  Version, Status, Prüfprogramm, Abschlussprüfung, letztem Grund), Risiko-Zentrum (`/risk`, Grenzen, Stand gegen
  die Grenzen, offene Positionen, Notabschaltung mit Verlauf, Wächter), Journal (`/journal`, Trades, Tagebuch,
  Agenten im Schattenmodus, Vorschläge), Infrastruktur (`/infrastructure`, Lebenszeichen aller Dienste,
  Sicherungen, Spread-Messung der letzten 24 Stunden, jüngste Kerze je Reihe, KI-Kosten, Meldungen).
  Research, Berichte, Einstellungen und Konten stehen nur grau in der Navigation; ihre Adressen gibt es nicht.
- Nur lesend wie bisher: einziges Formular ist Abmelden, jede Seite verlangt die Anmeldung, jeder Text aus der
  Datenbank wird maskiert. Ein Test zählt alle Tabellen vor und nach dem Anzeigen aller fünf Seiten.
- Warnungen (Notabschaltung, kein Lebenszeichen vom Bot, Bot hält an) stehen auf jeder Seite.
- Stand gegen die Grenzen: gelesen aus dem Zustand, den der Risk Manager führt (Höchststand, Tages- und
  Wochenbeginn), gerechnet mit dem jüngsten Kurs. Ohne Zustand steht „–“, nie eine Annahme.
- Ergebnis vor und nach Betriebskosten (Bauplan I): KI-Kosten wie gemessen (USD), umgerechnet mit dem jüngsten
  USDC-Kurs; ohne Kurs kein Ergebnis nach Kosten. Feste Kosten aus `[operations] fixed_costs_per_month`, anteilig
  je Tag. Der eingetragene Wert 11 ist eine Schätzung (Server und Storage Box) und muss mit der Rechnung
  abgeglichen werden.
- Seiten in `apps/dashboard/pages.py`, Anfragen und Sicherheit bleiben in `app.py`.

## 243. Agenten im Schattenmodus geprüft und abgesichert (P4-5, 11.12.2026)

- **Eigener Faden.** Bisher liefen Quellenabruf und Modellaufrufe der Agenten im Durchlauf des Handelsprozesses.
  Das SDK wartet ohne Einstellung bis zu zehn Minuten je Versuch, mit zwei Wiederholungen: ein hängender Aufruf
  hätte Kerzen und Lebenszeichen bis zu einer halben Stunde aufgehalten. Damit hätten die Agenten den Handel über
  die Zeit beeinflusst. Jetzt: `AgentWorker` (eigener Faden, eigene Datenbankverbindung). Der Haken im
  Handelsprozess legt nur in die Warteschlange. `build_paper` lehnt Agenten auf der Verbindung des Handels ab.
  Zeitgrenze je Aufruf 60 Sekunden, eine Wiederholung (`[agents] timeout_seconds`, `max_retries`).
- **Jeder Aufruf protokolliert** (Bauplan V1.1 K), Migration 0010: Eingabe (gekürzt auf 4000 Zeichen),
  Prompt-Version (Prüfsumme der Anweisung, ändert sich mit jedem Text), Modell, Antwort, Antwortzeit, Kosten und
  bei Fehlern der Grund, auch ohne Kosten. Ohne Schlüssel findet kein Aufruf statt und es gibt keinen Eintrag.
- **Monatsbudget technisch erzwungen** (Bauplan V1.1 K und I): `max_cost_usd_per_month = 10.0` für alle KI-Kosten
  zusammen, Agenten und Critic. 10 USD liegt etwas unter 10 EUR, also auf der sicheren Seite. Das Tagesbudget
  (2 USD, Eintrag 92) bleibt zusätzlich.
- **Jeder Agent einzeln schaltbar:** `[agents.active]` news, sentiment, makro, analyse.
- **Statische Prüfung im Test:** Der Agenten-Code importiert nichts aus Handel, Research oder Oberfläche, nennt
  keine Börsen- oder Telegram-Schlüssel und schreibt in keine Order-, Positions-, Risiko- oder Einstellungstabelle.
- **Offen, Entscheidung des Nutzers (Geld):** Eintrag 91 nennt das große Modell (`claude-opus-5-5`), der Bauplan
  V1.1 ein kleines. Ohne `ANTHROPIC_API_KEY` entstehen keine Kosten. Vorschlag: kleines Modell
  (`claude-haiku-5-5`) mit Preisen aus der offiziellen Preisliste, sobald der Schlüssel kommt.


## 244. Generalprobe (11.12.2026)

- **Was:** Der ganze Paper-Betrieb läuft im Zeitraffer über ein Jahr echter Kerzen (9.6.2025 bis 4.6.2026, vor
  dem unberührten Datensatz) mit Störfällen. Danach wird jeder Trade mit dem Backtest verglichen.
  Werkzeug: `apps/rehearsal.py` und `scripts/generalprobe.py`. Bericht: `docs/GENERALPROBE.md`.
- **Wo:** in `apps`, nicht in `research`. Die Probe braucht Kommandozeile und Dashboard, und Research darf
  `apps` nicht importieren.
- **Quelle:** Die Kerzen kommen aus der Phase-2-Datenbank (Schema 0006). Sie wird nur lesend geöffnet und
  nicht migriert. Die Holdout-Grenze ist der früheste Beginn aller Generationen.
- **Order-Weg:** nicht verändert. Die vier Befunde, die ihn oder die Risikogrenzen betreffen, sind Vorschläge
  und warten auf Prüfung und Entscheidung:
  1. Stop-Füllung vor dem Kauf, Neustart-Schleife;
  2. Aufwärmen nach Neustart;
  3. Drawdown-Pause ohne Meldung und ohne Ende;
  4. Börsenlimit gleich Startkapital.
- **Vergleich:** „Gleich“ heißt Preise und Ergebnis exakt gleich, die Zeit in derselben Kerze. Abweichungen in
  der letzten der 28 Stellen werden eigens gezählt, nicht als gleich.

## 245. Modelle der Agenten (Entscheidung des Nutzers, 16.12.2026)

- **Agenten:** News, Sentiment, Makro/Politik und Analyse laufen auf `claude-haiku-5-5`, sobald der Schlüssel da
  ist (`[agents] model`). Der Sentiment-Agent ist regelbasiert und ruft kein Modell auf.
- **Critic:** bleibt auf dem größeren Modell `claude-opus-5-5`, eigene Einstellung `[critic]`.
- **Budget:** unverändert. `max_cost_usd_per_month = 10.0` gilt für Agenten und Critic zusammen (10 USD liegt
  etwas unter 10 EUR), dazu das Tagesbudget von 2 USD.
- **Preise** aus der offiziellen Preisliste, gelesen am 16.12.2026, je Million Token:
  - Haiku 5.5: 0,10 USD Eingabe und 0,50 USD Ausgabe bei Prompts bis 100 000 Token; darüber 0,50 und 2,50 USD
    für den ganzen Aufruf. Beide Stufen stehen in `[agents.prices]`, das Kostenprotokoll wählt je Aufruf.
  - Opus 5.5: 4 USD Eingabe und 20 USD Ausgabe.
- **Vereinfachung auf der sicheren Seite:** Token aus dem Cache rechnet das Protokoll zum vollen Eingabepreis.
  Die protokollierten Kosten liegen damit nie unter den echten.
- Ersetzt die Modellangabe in Eintrag 91 und schließt die offene Frage aus Eintrag 243.

## 246. Korrekturen aus der Prüfung Phase 3 (17.12.2026)

Freigabe des Nutzers vom 17.12.2026: Order State Manager und Notabschaltung nur für die Funde aus
`REVIEW-PHASE3.md`. Je Fund ein Test, der vorher rot war, und ein eigener Commit. Tests in
`tests/test_review_phase3.py`.

- **P3-F02:** `resolve_unknown` läuft in jedem Durchlauf und im regelmäßigen Abgleich. Danach wird sofort gebucht
  und der Stop gesetzt.
- **P3-F03:** Jede abgelehnte Order wird gemeldet und protokolliert. Bei einem abgelehnten Stop: Alarm, Pause,
  und die Position wird zum Markt verkauft (als `flatten`, damit der Verkauf auch in der Pause rausgeht).
  Nicht umgesetzt: die Prüfung des Mindestwerts schon bei der Größe (`core/sizing.py` war dafür nicht freigegeben).
- **P3-F04:** Der Stop wird ersetzt, wenn Menge oder Stop-Kurs der Position abweichen. Erst stornieren, dann neu
  setzen, nie zwei aktive Stops.
- **P3-F05:** Ein wartender Einstieg verfällt nach der Frist für veraltete Daten (`max_data_age_candles`,
  gemessen ab dem Kerzenschluss der Entscheidung). Jedes Stopp-Kennzeichen verwirft wartende Einstiege.
- **P3-F06:** Ein Verkauf für eine Position, die ihr Stop inzwischen geschlossen hat, entfällt ohne Pause. Ohne
  ausgeführten Stop bleibt ein Verkauf ohne Bestand ein Programmfehler mit Pause.
- **P3-F07:** Die Fehlerbremse zählt nur Orders, die die Börse erreicht haben.
- **P3-F08:** Ein Stopp-Kennzeichen wird nur angehoben. Senken kann nur die Freigabe durch einen Menschen.
- **P3-F09:** Die Glattstellung gibt das Stornieren nach 20 Runden mit Alarm auf und verkauft die Bestände
  trotzdem. Ergebnis dann „unvollständig“.
- **P3-F10:** Eine Order gilt erst als ausgeführt, wenn jede Ausführung abgerechnet und gebucht ist.
- **P3-F12:** Vergleichstests mit 30 s Abstand für alle drei Strategien, mit Kurslücke, Stop in der
  Einstiegskerze und Limit-Einstieg. Der tägliche Abgleich vergleicht auch die Zahl der Trades.
- **P3-F13:** Kurssprung-Schutz wieder eingesetzt, eine Funktion für Backtest und Order-Weg, Engine-Version 3
  (`docs/BAUPLAN-AENDERUNGEN.md`, 17.12.2026). Die Grenze ist im Order-Weg und im Backtest ein Pflichtwert.
- **Neu gefunden, nicht behoben:** Limit-Ausstieg, siehe `docs/OFFENE-PUNKTE.md`.

## 247. Pausen: Meldung, Ende, Ausstiege (Entscheidung des Nutzers, 17.12.2026)

Klarstellung in `docs/BAUPLAN-AENDERUNGEN.md` (17.12.2026), Tests in `tests/test_pauses.py`.

- **Drawdown-Pause (10 %):** wird beim Auslösen gespeichert (`risk_state`, `v11:paused`) und gilt, bis ein Mensch
  sie mit `trady resume` aufhebt. Eine Erholung des Stands hebt sie nicht auf.
- **Nach der Freigabe** misst die Pause ab dem Stand bei der Freigabe (`v11:pause_base`). Der Stopp bei 15 % misst
  weiter ab dem Höchststand. Begründung: Sonst ließe sich der Stopp durch wiederholte Freigaben immer weiter
  hinausschieben. Das ist meine Auslegung; der Nutzer hat nur festgelegt, dass die Pause durch ihn endet.
- **Meldungen** macht der Handelsprozess (`trading/engine.py`, `_announce_pauses`): Beginn und Ende je Pause,
  bei der Drawdown-Pause dazu eine Erinnerung je UTC-Tag. Der Stand der Meldungen ist gespeichert, ein Neustart
  wiederholt nichts. Gemeldet wird, wenn eine Kerze verarbeitet wird.
- **Tages- und Wochenverlust** enden wie bisher von selbst; neu ist die Meldung beim Beginn und beim Ende.
- **Ausstiege in der Pause:** Der Order State Manager lässt bei Kennzeichen „pause“ Ausstiege durch, die Engine
  storniert dafür wie sonst den Stop unmittelbar vor dem Verkauf. Vier bestehende Tests, die das alte
  Liegenbleiben erwarteten, sind angepasst.

## 248. Korrekturen nach Runde 2 der Prüfung Phase 3 (18.12.2026)

Freigabe des Nutzers vom 18.12.2026, beschränkt auf P3-N01, P3-N02 und die Sperre für Limit-Strategien
(`REVIEW-PHASE3-NACHPRUEFUNG.md`). Je Punkt ein Test, der vorher rot war, und ein eigener Commit.

- **P3-N02:** Je Markt höchstens eine wartende Verkaufsorder der Glattstellung. Nach bestätigter Glattstellung
  und bei jeder Freigabe (`StopFlags.set("none")`) werden wartende Verkaufsorders der Notabschaltung und wartende
  Stops ohne Position verworfen (`osm.discard_stale_orders`, Protokoll `osm_stale_order_discarded`). Ein
  wartender Stop mit Position bleibt.
- **P3-N01:** „Nie angekommen“ ist keine Ablehnung. Der Stop wird einmal neu gesetzt. Erst nach dem zweiten
  verlorenen Versuch in Folge gilt: Alarm, Pause, Verkauf. Der Abgleich sendet dafür auch den Schutzverkauf,
  außer während einer Glattstellung (dort sendet nur die Notabschaltung).
- **Sperre für Limit-Strategien:** `add_strategy` lehnt Strategien mit `order_type = "limit"` ab, auch hinter
  einem Filter. Signale mit Limit, die eine Market-Strategie von sich aus sendet, sind davon nicht erfasst; die
  drei Paper-Strategien senden keine.
- **Prüfer-Regel:** Ausnahme für eine eng begrenzte dritte Runde und Wiederholung der vollen Prüfung des
  Order-Wegs in Phase 5 (`docs/BAUPLAN-AENDERUNGEN.md`, 18.12.2026).
