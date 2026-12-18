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
- Ausnahme (Vorgabe vom 18.12.2026, `docs/BAUPLAN-AENDERUNGEN.md`): Eine eng begrenzte dritte Runde ist
  möglich, wenn der Nutzer sie ausdrücklich freigibt. Sie prüft nur die genannten Punkte, die seit der zweiten
  Runde geänderten Zeilen und die volle Suite. Eine vierte Runde gibt es nicht ohne den Nutzer.
- Im Etappenbericht: Zahl der Funde je Stufe, was behoben ist, was hier steht.

Ergänzung ab Phase 1 (Vorgabe vom 09.12.2026):

- **Beleg:** Zu jedem Fund der Stufe hoch oder mittel liefert der Prüfer ein konkretes Beispiel
  (Eingabe, erwartetes Ergebnis, tatsächliches Ergebnis), möglichst als Test, der vor der Korrektur
  fehlschlägt. Funde ohne Beleg gelten als Vermutung und kommen auf diese Liste.
- **Stufen:**
  - hoch: kann Geld kosten, eine falsche Order auslösen, eine Risikogrenze umgehen, ein
    Backtest-Ergebnis verfälschen oder Schlüssel offenlegen.
  - mittel: falsches Verhalten unter realistischen Bedingungen ohne direkten Geldschaden, oder eine
    fehlende Prüfung an einer Stelle, die der Bauplan verlangt.
  - niedrig: Stil, Lesbarkeit, unwahrscheinliche Randfälle, Verbesserungsvorschläge.

## Liste

| Nr. | Aus | Punkt | Geplant |
|---|---|---|---|
| 1 | Phase 0, N8 | **Erledigt in Phase 1** bis auf einen Rest: Lücken folgen der Bitvavo-Regel, verspätete Kerzen trägt der Download nach. Rest: Hat der laufende Bot eine Stunde schon als Handelspause (flache Kerze) verarbeitet und die Börse liefert die Kerze später doch, rechnet der Bot nicht neu. Der Abgleich Paper gegen Backtest zeigt die Abweichung | Phase 3 (Vollprüfung) |
| 2 | Phase 0, F16/F3 | Agenten und Research nutzen dieselben Datenbank-Rechte wie der Bot. Die Trennung ist im Code erzwungen, aber nicht in der Datenbank. Nötig: eigene Datenbank-Rolle ohne Schreibrecht auf Orders, Positionen und Risikotabellen | Phase 4 (Deployment) |
| 3 | Phase 0, F20 | Bitvavo-Adapter ist gegen die echte Schnittstelle ungeprüft und merkt sich Stops und Order-IDs nur im Speicher. Er ist gesperrt (vierfache Live-Freigabe) und wird mit dem Order State Manager neu gebaut — Stand Phase 3: Schnittstelle `Venue` und Order State Manager stehen und sind gegen die simulierte Börse getestet; der Bitvavo-Adapter bleibt gesperrt, bis er in Phase 4 nach Doku und Lese-Test darauf umgebaut ist | Phase 3 (Neubau), Phase 4 (Doku lesen, Lese-Test) |
| 4 | Phase 0, Nachprüfung | **Erledigt in Phase 3 (Verdrahtung, DECISIONS.md 236):** `build_paper` nimmt die Prozesssperre vor allem anderen; Test `test_second_trading_process_for_the_same_account_is_refused`. Ursprünglich: Vermutung, nicht nachgestellt: `build_paper` legt Startwerte an, bevor die Sperre gegen einen zweiten Handelsprozess greift. Beide Schritte sind so gebaut, dass eine Wiederholung nichts ändert | Phase 3 |
| 5 | Phase 0, F19 | Ob jeder neue Test vor der Korrektur rot war, ist nur für die vom Prüfer mutierten Stellen belegt (37 von 42 Mutationen erkannt; die fünf Lücken sind inzwischen durch Tests geschlossen, aber nicht erneut mutiert) | Vollprüfung Ende Phase 3 |
| 6 | Phase 0, F20 | **Erledigt:** `dev` darf echte öffentliche Marktdaten lesen, Orders bleiben simuliert (DECISIONS #187) | erledigt |
| 7 | Phase 0, F9 | **Erledigt in Phase 3 (Verdrahtung, DECISIONS.md 236):** Strategien sehen jede Kerze auch während eines Halts; nach der Freigabe ist kein Neustart nötig. Test `test_reconcile_mismatch_pauses_until_a_human_resumes_and_strategies_keep_seeing_candles`. Ursprünglich: Hält der Bot an (Abgleich, gescheiterte Stornierung), sehen die Strategien in dieser Zeit keine Kerzen. Nach der Freigabe ist ein Neustart mit Aufwärmen nötig, damit die Indikatoren stimmen | Phase 3 (Ablauf Notabschaltung und Halt) |
| 8 | Phase 0 | Nicht prüfbar ohne Zugang: Anthropic- und Telegram-Anbindung gegen den echten Dienst, Docker-Build | Phase 4, sobald Schlüssel und Server da sind |
| 9 | Vorgabe 09.12.2026 | **Erledigt in Phase 3 (Verdrahtung, DECISIONS.md 236):** Ein Verkauf wird erst neu gesendet, wenn der vorige abgelehnt ist (Antwort der Börse) oder per eigener ID geklärt; „unbekannt“ blockiert den Markt. Tests `test_failed_sale_is_retried_until_it_fills_and_reported_once`, `test_crash_after_sending_is_resolved_by_asking_the_exchange_not_by_sending_again`. Ursprünglich: Ein gescheiterter Verkauf darf erst wiederholt werden, nachdem per eigener Order-ID bei der Börse geprüft wurde, ob der vorige Versuch doch ausgeführt wurde. Kein blindes Wiederholen (heute wiederholt `_retry_later` im Paper-Betrieb ohne diese Rückfrage) | Phase 3 (Order State Manager) |
| 10 | Vorgabe 09.12.2026 | Getrennte Datenbankrechte für Agenten und Research müssen aktiv sein, BEVOR der erste Agent läuft (verschärft Punkt 2) | Phase 4, vor dem ersten Agentenlauf |
| 11 | Vorgabe 09.12.2026 | **Erledigt in Phase 3 (Verdrahtung, DECISIONS.md 236):** Beginn wird beim ersten Start des neuen Order-Wegs festgehalten (`orderpath_v11_start`). Test `test_start_of_the_new_order_path_is_recorded_once`. Ursprünglich: Die Zeit vor Phase 3 (alte Risikogrenzen, alter Order-Weg) zählt nicht für die 6 Wochen Paper Trading der Go/No-Go-Kriterien. Die Frist beginnt mit den neuen Grenzen und dem neuen Order-Weg. Der Beginn wird beim Start des neuen Order-Wegs als Datum festgehalten | Phase 3 (Datum setzen), Phase 4/5 (Frist prüfen) |
| 12 | Vorgabe 09.12.2026 | Nachrichtenquellen und Quellenverwaltung, siehe Abschnitt unten. Das Datenmodell (`news_sources`, `news_source_changes`) ist angelegt, gebaut wird in Phase 4 | Phase 4 |
| 13 | Phase 1 | Der Vorwärtstest des Lernkreislaufs rechnet auf Kerzen aus dem gesperrten Bereich (Kerzen, die nach dem Vorschlag entstanden sind). Der Zugriff ist protokolliert und auf diese eine Stelle begrenzt. Sauber wird es, wenn die Challenger-Phase des Registers (Paper) diesen Test ersetzt | Phase 2 (Register) |
| 14 | Phase 1 | **Erledigt in Phase 2:** Das Register führt die Abschlussprüfung je Version (Schlüssel aus Name, Revision, Variante, Zeitrahmen), durchgefallen = Retired, Sicherheitsniveau geteilt. Ursprünglich: „Je Version genau eine Abschlussprüfung“ gilt heute strenger je Strategie (alle Varianten zusammen). Die Zuordnung je Version, „durchgefallen = Retired“ und das geteilte Sicherheitsniveau in der Statistik kommen mit dem Register. Zähler und Teiler (`significance_divisor`) sind vorhanden | Phase 2 |
| 15 | Phase 1, P1-F14 | `thaw` liefert alles, solange keine Grenze festgeschrieben ist. Die Sperre wirkt im Kerzenspeicher, nicht gegen direktes SQL (gehört zu Punkt 10: eigene Datenbank-Rollen) | Phase 4 |
| 16 | Phase 1, P1-F15 | Angaben an abgelegten Datensätzen können ungenau sein: Datenebene bei gleichem Inhalt aus zweiter Quelle, Zahl der aufgefüllten Kerzen nach `Dataset.slice` | Phase 2 |
| 17 | Phase 1, P1-F16 | Vermutung: Market-Orders laufen im Backtest auf Kerzen ohne Umsatz zum alten Kurs mit normalem Spread. Wirkung nicht belegt. Mit der Spread-Messung prüfen, ob dünne Stunden einen Aufschlag brauchen | Phase 4 (nach der Messung) |
| 18 | Phase 1, P1-F17 | **Teilweise erledigt in Phase 2** (Tests für `MAX_EXAMS` = 5, `git status`, Ausführungen und Kapitalkurve in der Prüfsumme; offen: Kerzen außerhalb des Fensters, Grenze „Daten enden vor dem Ende“, Hinweis auf die letzte Pause). Ursprünglich: Sieben Mutationen bemerkt kein Test (u. a. `MAX_EXAMS` 5→6, ignoriertes `git status`, fehlende Ausführungen in der Ergebnis-Prüfsumme) | Phase 2, spätestens Vollprüfung Ende Phase 3 |
| 19 | Phase 1, P1-F18 | Die Reserve des Anfragelimits greift nicht, wenn der Rücksetz-Zeitpunkt aus Sicht der eigenen Uhr schon vorbei ist (falsch gehende Uhr) | Phase 4 |
| 20 | Phase 1, P1-F19 | **Teilweise erledigt in Phase 2** (`months_before` ergibt nie mehr als die verlangten Monate; die Abschlussprüfung läuft nur noch über eine registrierte Version; offen: Beschriftung der Risikokonfiguration, `--start` nur als Datum). Ursprünglich: Kleinigkeiten: Risikokonfiguration im Lauf kommt aus der Datei statt aus der Datenbank (reine Beschriftung, der Backtest nutzt keine Risikogrenzen); die Abschlussprüfung lässt sich ohne Rückfrage auf einem Nicht-Handelsmarkt verbrauchen; `--start` nimmt nur ein Datum; `months_before` kann bis zu 4 Tage mehr als 6 Monate ergeben | Phase 2 (Register) |
| 21 | Phase 1, P1-F11 | Die Woche Spread- und Tiefenmessung fehlt noch (braucht den Server). Bis dahin tragen Ergebnisse den Hinweis „Spread angenommen“ | Phase 4, sobald der Server läuft |
| 22 | Nachprüfung Phase 1, N8 | Das Ende eines Nachfolge-Datensatzes hängt vom Markt des Aufrufs ab, der die Rotation auslöst | Phase 2 (Register) |
| 23 | Nachprüfung Phase 1, N9 | **Erledigt in Phase 2:** Backtest, Walk-Forward und `validate` prüfen den Euro-Kurs vor dem Lauf und brechen mit klarer Meldung ab. Ursprünglich: Der Euro-Kurs wird nur in der Abschlussprüfung vorab geprüft. Im Backtest und Walk-Forward kommt bei einer Lücke ein Fehler mitten im Lauf (kein falsches Ergebnis, aber unschöne Meldung) | Phase 2 |
| 24 | Nachprüfung Phase 1, N10 | **Erledigt in Phase 2:** Ohne Angabe gilt jetzt dieselbe Regel wie in der Konfiguration (8 Stunden, bei Tageskerzen keine fehlende Kerze). Ursprünglich: Der Standardwert `max_gap_bars=3` steht noch in `load_dataset`, `final_exam` und `download_history`. Die Befehle übergeben den richtigen Wert | Phase 2 |
| 25 | Nachprüfung Phase 1, N11 | **Erledigt in Phase 3 (Verdrahtung, DECISIONS.md 236):** `parse_exchange_number` nimmt nur Ziffern mit höchstens einem Punkt. Ursprünglich: `fetch_prices` nimmt Kurse mit Leerzeichen oder Unterstrich (`" 5 "`, `"1_000"`) an | Phase 3 (Order-Weg) |
| 26 | Nachprüfung Phase 1, N12 | **Erledigt in Phase 2:** Ein technischer Fehler nach dem Verbrauch wird im Register als nicht bestanden festgehalten (Version Retired), der Versuch geht nicht still verloren. Ursprünglich: Ein Fehler nach dem Verbrauch der Abschlussprüfung kostet den Versuch, weil Verbrauch und Speichern des Ergebnisses nicht in einer Transaktion liegen | Phase 2 (Register) |
| 27 | Nachprüfung Phase 1, N13 | Die Kontrolle „Handrechnung“ vergleicht nur das Endkapital; ein Euro-Kurs eine Kerze aus der Zukunft fiele dort nicht auf (der Zukunftstest prüft die Strategie, nicht den Kurs) | Phase 2 |
| 28 | Nachprüfung Phase 1 | Die Korrekturen der Funde N1 bis N7 hat kein unabhängiger Prüfer mehr gesehen (zwei Runden sind die Grenze). Sie sind durch die Belegtests des Prüfers abgedeckt | Vollprüfung Ende Phase 3, oder früher auf Wunsch |
| 29 | Vorgabe 09.12.2026 | **Erledigt in Phase 2:** 215 bis 301 Gruppen je Strategie in den ungesehenen Abschnitten, Mindestzahl erreicht (`docs/PHASE2-ERGEBNISSE.md`). Ursprünglich: Bei jeder Day-Trading-Strategie vermerken, wie viele unabhängige Trade-Gruppen die USDC-Historie (brauchbar ab 2025) hergibt. Reicht es nicht für die Mindestzahl (100), bleibt der Status Challenger mit verlängerter Paper-Phase (Bauplan E) | Phase 2 |
| 30 | Vorgabe 09.12.2026 | **Erledigt in Phase 2 (Bericht, keine Entscheidung):** auf Euro-Paaren erst ab 1,7 % Stop-Abstand mit Limit-Orders auf beiden Seiten, bei Ausstieg am Stop ab 2,7 % (`docs/PHASE2-ERGEBNISSE.md`, `trady cost-check`). Ursprünglich: Prüfen und berichten (keine Entscheidung treffen): Kann Day Trading auf den Euro-Paaren mit Limit-Orders die Kostenregel (Kosten höchstens 15 % des Trade-Risikos) überhaupt erfüllen? | Phase 2 |
| 31 | Vorgabe 09.12.2026 | Server zunächst nur für Datenaufzeichnung (Spread, Tiefe, Kerzen) und als Ablage der Datensätze, ohne Handel und ohne Börsenschlüssel. Bitvavo- und Kraken-Daten dort dauerhaft ablegen | sobald der Server steht |
| 32 | Dritte Prüfung Phase 1 | **Erledigt in Phase 2:** Der Euro-Kurs wird vor den Kerzen geprüft; ein Test belegt, dass bei unbrauchbarem Kurs keine gesperrte Kerze geladen wird. Die echte Trennung über Datenbank-Rollen bleibt Punkt 10. Ursprünglich: `load_dataset` lädt in der Abschlussprüfung erst die Kerzen und prüft danach den Euro-Kurs. Eigens dafür gebauter Code (mitlesende Unterklasse des Kerzenspeichers, erfundener Euro-Markt) sieht so gesperrte Kerzen, ohne dass der Versuch verbraucht wird. Alles wird protokolliert. Abhilfe: Rückgaben je Strategie und Datensatz begrenzen oder den Euro-Kurs vor den Kerzen prüfen; echte Trennung über Datenbank-Rollen (Punkt 10) | Phase 2 (Register) |
| 33 | Prüfung Phase 2, N01 | Der Prüfungsschlüssel hängt an der Schreibweise der Parameter: `fast=50` und `fast=50.0` ergeben zwei Versionen mit zwei Schlüsseln | Phase 3 (Vollprüfung), vor der ersten echten Abschlussprüfung |
| 34 | Prüfung Phase 2, N02 | Bootstrap mit sehr wenigen Blöcken (Block fast so lang wie die Reihe) sagt wenig aus; eine am Ende offene Position zählt nicht als Haltedauer | vor Phase 5 |
| 35 | Prüfung Phase 2, N03 | Vermutung: Startdatum der Entwicklungsdaten und des Handelsmarktes (`--start`, `--venue-start`) ist frei wählbar und zählt nicht als Versuch | vor Phase 5 |
| 36 | Prüfung Phase 2, N04 | Die Länge des Abstands im Walk-Forward kommt aus einem Vorlauf über den ganzen Entwicklungszeitraum (kein Zukunftsblick der Signale) | vor Phase 5 |
| 37 | Prüfung Phase 2, N05 | **Erledigt:** `trady critic --close` ohne Grund wird sauber abgelehnt | erledigt |
| 38 | Prüfung Phase 2, N06 | Zwei Tests hängen am Zustand: einer braucht ein `.git`-Verzeichnis, einer verlässt sich darauf, dass Teststrategien mit `test_` beginnen | Vollprüfung Ende Phase 3 |
| 39 | Prüfung Phase 2, N07 | 12 von 40 Mutationen bemerkt kein Test (u. a. `approved` durch `system`, Stop im Walk-Forward, Punkt 8: Datenebene und Verlust, Bedingungen von Punkt 7, Bootstrap-Niveau). Der Code ist dort richtig, es fehlen Tests an der Grenze | Vollprüfung Ende Phase 3 |
| 40 | Prüfung Phase 2, N08 | `kraken-fetch`: Prüfsummen-Liste und Teile kommen vom selben Server; doppelte Namen in der Liste werden nicht abgelehnt. Schutz ist der Vergleich des ganzen Archivs in `kraken-import` | sobald der Server steht (vor dem ersten Abruf dort) |
| 41 | Prüfung Phase 2, N09 | Vermutung: die alte Funktion `final_exam` ist im Code weiter aufrufbar (nicht über die Kommandozeile) und würde einen Versuch am Register vorbei verbrauchen | Phase 3 (Vollprüfung) |
| 42 | Nachprüfung Phase 2, L1 | Die Prüfprogramme der Day-Trading-Versionen 5 bis 8 wurden nach der Korrektur von Punkt 6 nicht neu gerechnet; ihr gespeicherter Punkt 6 nennt den Zeitanteil. Am Urteil ändert das nichts | bei der nächsten Prüfung dieser Versionen |
| 43 | Nachprüfung Phase 2, L2 | Läuft während einer Abschlussprüfung in einem zweiten Prozess `validate` für dieselbe Version, wird „nicht bestanden“ nachgetragen und die Version ist Retired. Nötig: Sperre je Prüfungsschlüssel | **erledigt 09.12.2026:** Sperre je Prüfungsschlüssel (`holdout.exam_lock`), offene Freigaben gibt die nächste Prüfung unter der Sperre zurück; Belegtests `tests/test_exam_lock.py` (DECISIONS.md #230) |
| 44 | Nachprüfung Phase 2, L3 | Ein Abbruch zwischen Freigabe und Verbrauch lässt die Freigabe offen; die Version kann ihre Prüfung dann nicht mehr ablegen und ist auch nicht Retired | **erledigt 09.12.2026:** Sperre je Prüfungsschlüssel (`holdout.exam_lock`), offene Freigaben gibt die nächste Prüfung unter der Sperre zurück; Belegtests `tests/test_exam_lock.py` (DECISIONS.md #230) |
| 45 | Nachprüfung Phase 2, L4 und L6 | `set_status(approved)` trägt einen verlorenen Versuch nicht nach und liest die Deflated Sharpe Ratio aus dem letzten Prüfprogramm statt frisch | Phase 5 (vor Approved) |
| 46 | Nachprüfung Phase 2, L5 | Die Code-Prüfsumme einer Strategie deckt `core/regimes.py` und künftige Importe nicht ab (heute ohne Wirkung) | Vollprüfung Ende Phase 3 |
| 47 | Nachprüfung Phase 2, L7 | `trady rerun` meldet für Kraken-Läufe „ERGEBNIS WEICHT AB“, obwohl alle Kennzahlen gleich sind: die Prüfsumme rechnet über die Schreibweise von Dezimalzahlen (`8730.0` gegen `8730`). Bitvavo-Läufe sind identisch | **erledigt 09.12.2026:** der Kerzenspeicher gibt Zahlen in der Schreibweise des abgelegten Datensatzes heraus (`money.canon`); neuer Kraken-Lauf 87 wiederholt sich identisch, Bitvavo-Lauf 2 weiterhin. Die alten Kraken-Läufe 31, 32 und 78 behalten ihre damalige Prüfsumme und melden weiter eine Abweichung (Entwicklungsdaten, zählen für nichts) |
| 48 | Nachprüfung Phase 2 | Sechs Mutationen an den Korrekturen bemerkt kein Test (Code-Prüfung in `run_exam`, frühere Einwände in `refresh_gates`, Approved trotz nicht bestandenem Prüfprogramm, Nachtrag aus F04) | Vollprüfung Ende Phase 3 |
| 49 | Entscheidung vom 09.12.2026 | **Geschlossen 10.12.2026:** Swing-Topf bleibt bei 70 %, 30 % Reserve (Entscheidung des Nutzers, `docs/BAUPLAN-AENDERUNGEN.md`). Ursprünglich: Day Trading pausiert: der Day-Trading-Topf ist 0, die 30 % bleiben als Reserve ungenutzt (DECISIONS.md #228). Frage an dich: Soll der Swing-Topf über 70 % steigen, solange Day Trading pausiert? Ohne deine Entscheidung bleibt er bei 70 % | deine Entscheidung (Risikogrenze) |

## Vermerk für Phase 4: Nachrichtenquellen und Quellenverwaltung (Vorgabe vom 09.12.2026)

Alles im Schattenmodus. Jetzt angelegt ist nur das Datenmodell (Migration 0005).

**Quellen als Daten**
- Tabelle `news_sources`: Typ, Kennung, Name, Status (Beobachtung, aktiv, pausiert, entfernt),
  hinzugefügt von, Datum, Rolle (Kanal oder Referenzquelle), Kennzeichen „bestätigend“.
- Startliste Telegram: AMK_Mapping, GeoPWatch, thecradlemedia, MegaGeopolitics, ClashReport,
  Bellum Acta, OnlyFinance_Pro, BitcoinInsightsDaily, WatcherGuru. Die Liste ist noch NICHT
  eingetragen: beim Einrichten wird je Kanal geprüft, ob er existiert und der echte ist. Unklare
  Kanäle werden gemeldet, nicht geraten.
- Dazu Agenturen und Originalquellen (Zentralbanken, Behörden) über Feeds als Referenzquellen.

**Verwaltung im Dashboard**
- Admin-Formular unter AI Agents/Intelligence: Quelle hinzufügen, pausieren, entfernen. Nur Rolle admin.
- Beim Hinzufügen eines Kanals: Existenz prüfen, Name, Abonnentenzahl und Alter anzeigen, erst nach
  Bestätigung speichern.
- Neue Quellen starten immer im Status Beobachtung und zählen nie automatisch als bestätigende
  Quelle. Hochstufen nur durch den Nutzer.
- Jede Änderung unveränderlich protokollieren (`news_source_changes`).
- Das ist die EINZIGE Schreibfunktion im Dashboard. Risikogrenzen, Kapital, Strategie-Status und
  Schlüssel bleiben außerhalb. Abweichung vom Bauplan: siehe `docs/BAUPLAN-AENDERUNGEN.md`.

**Verarbeitung**
- Vor der KI ein Stichwortfilter auf Marktthemen (Zinsen, Zentralbanken, Öl, Sanktionen,
  Regulierung, große Eskalation).
- Gleiche Meldungen aus mehreren Kanälen zu EINEM Ereignis mit EINEM KI-Aufruf zusammenfassen.
- Das KI-Tageslimit gilt unabhängig von der Zahl der Quellen.
- Texte aus Kanälen sind fremde Daten: nur lesen, feste strukturierte Ausgabe, kein Zugriff auf
  Orders oder Konfiguration.

**Messung**
- Je Ereignis: welche Kanäle es wann gemeldet haben, ob und wann eine Referenzquelle es bestätigt
  hat, Bewertung des Agenten, Kursreaktion von BTC, ETH, XRP nach 15 Minuten, 1 Stunde, 24 Stunden.
- Je Kanal: Bestätigungsquote, Zeitvorsprung in Minuten, Falschmeldungen, Anteil der Meldungen mit
  Marktreaktion.
- Zwei Varianten parallel: (a) Telegram allein zählt als Auslöser, (b) nur mit Bestätigung durch
  eine Referenzquelle. Für beide: Hätte die Warnung Verluste vermieden oder Gewinne gekostet?
- Auswertung im Dashboard, Bericht nach 4 Wochen Laufzeit.

**Zugang**
- Telegram-Kanäle mitlesen braucht ein Nutzerkonto. Der Nutzer richtet ein eigenes Konto mit
  separater Nummer ein. In Phase 4 melden, was gebraucht wird. Zugangsdaten nur über
  Umgebungsvariablen.

## Limit-Ausstieg: Order-Weg und Backtest rechnen verschieden (gefunden am 17.12.2026)

Gefunden beim Schließen der Testlücken zu P3-F12 (`REVIEW-PHASE3.md`), nicht Teil der Freigabe vom 17.12.2026.

- **Order-Weg:** Ein Ausstieg geht immer als Market-Order zur Eröffnung der nächsten Kerze raus
  (`trading/engine.py`, `_want`: der Ausstieg trägt kein Limit).
- **Backtest:** Ein Ausstieg mit Limit wartet auf das Limit. Kommt es nicht, wird er zur nächsten Kerze als
  Market-Order nachgeholt (DECISIONS.md 22, `research/engine.py`).
- **Wen es trifft:** nur Strategien mit `order_type = "limit"`. Die drei Paper-Strategien (sma_trend, breakout,
  rsi_reversion) handeln mit Market-Orders; für sie sind Paper und Backtest gleich.
- **Beleg:** Im ersten Entwurf des Tests
  `test_p3_f12_gap_stop_stop_in_entry_candle_and_limit_orders_match_the_backtest` wich der Limit-Ausstieg ab:
  Paper 73,76 gegen Backtest 75,89. Der Test deckt deshalb Limit-Einstiege ab und nennt die Lücke.
- **Sperre seit dem 18.12.2026:** Der Order-Weg nimmt keine Strategie mit `order_type = "limit"` an
  (`trading/engine.py`, `add_strategy`; mit Eintrag `limit_strategy_refused` im Protokoll). Stufe laut Prüfer:
  mittel, ruhend (`REVIEW-PHASE3-NACHPRUEFUNG.md`).
- **Kosten:** Die drei Paper-Strategien handeln mit Market-Orders und wurden so gerechnet (Taker 0,25 % plus
  halber Spread plus Slippage). Die Sperre ändert ihre Kostenannahmen nicht. Die Maker-Gebühr von 0,15 % lässt
  sich erst nutzen, wenn dieser Punkt entschieden und die Strategie mit Limit-Orders neu validiert ist.
- **Entscheidung nötig**, bevor eine Strategie mit Limit-Orders in den Paper-Betrieb geht (Bauplan J sieht für
  Swing Limit-Orders vor): Order-Weg an den Backtest angleichen (Limit-Ausstieg mit Rückfall auf Market) oder
  den Backtest an den Order-Weg (Ausstieg immer Market).
