# Bitvavo: geprüfte Fakten

Stand 09.12.2026. Jede Angabe stammt aus der offiziellen Doku (`docs.bitvavo.com`, REST API v2) oder aus
einem eigenen Lese-Test gegen `api.bitvavo.com`. Was nicht geprüft ist, steht ausdrücklich dabei.
Vor dem Bau der Order-Anbindung (Phase 3/4) wird die Doku erneut gelesen.

## Aus der Doku

| Thema | Fakt | Wo im Code |
|---|---|---|
| Kerzen `GET /{market}/candles` | Höchstens 1440 Kerzen je Anfrage, Antwort von der jüngsten zur ältesten, Gewicht 1 | `intelligence/bitvavo_public.py` |
| Kein Handel | Für ein Intervall ohne Handel gibt es keine Kerze | Regel „keine Kerze = kein Handel“, siehe unten |
| Intervalle | 1m, 5m, 15m, 30m, 1h, 2h, 4h, 6h, 8h, 12h, 1d | `INTERVALS` |
| Orderbuch `GET /{market}/book` | Gewicht 1 | Spread-Aufzeichnung |
| Kurs `GET /ticker/price?market=…` | Letzter gehandelter Kurs. Per Lese-Test geprüft (Antwort `{"market","price"}`, Gewicht 1 laut Kopfzeile) | `fetch_prices`, Paper-Betrieb |
| Ratenlimit | 1000 Gewichtspunkte je Minute. Ohne Anmeldung darüber: IP 15 Minuten gesperrt (HTTP 429, Fehlercode 105) | Client liest `bitvavo-ratelimit-remaining` und `-resetat`, lässt 200 Punkte Reserve, wiederholt bei 429 nicht |

## Aus dem Lese-Test (09.12.2026)

**Historie reicht bis zum Start des jeweiligen Marktes, auch bei Minutenkerzen.**

| Markt | Älteste Kerze |
|---|---|
| BTC/EUR, ETH/EUR, XRP/EUR (1h, 1d) | 08.03.2019 |
| BTC/EUR 1m | 01.08.2019 |
| BTC/EUR 15m | 20.02.2021 (davor aus 1m-Kerzen bildbar) |
| BTC/USDC, ETH/USDC, XRP/USDC | Juli 2024 |
| USDC/EUR | 10.12.2020 |

**Handelspausen (Stundenkerzen):**

- Euro-Paare: 99,0 bis 99,7 % der Stunden haben eine Kerze. Längste Pause 6 Stunden (23.07.2023, alle Märkte
  gleichzeitig, also ein Ausfall der Börse).
- USDC-Paare: im zweiten Halbjahr 2024 fehlen 20 bis 47 % der Stunden (Pausen bis 67 Stunden). Ab 2025 noch
  1 bis 4 %. XRP/USDC hat auch 2026 rund 3 % Stunden ohne Handel.

**Umsatz (Median je Stunde, letzte 90 Tage):** BTC/EUR 1,25 Mio., BTC/USDC 28.000, ETH/USDC 18.000,
XRP/USDC 6.300 (jeweils in der Quote-Währung).

**Spread und Tiefe (Probelauf 5 Minuten, 11 Messungen je Markt, Order 250):** Spread USDC-Paare 0,03 bis
0,05 %, Euro-Paare unter 0,01 %. Kauf plus Verkauf einschließlich Gebühr: USDC rund 0,14 %, Euro rund 0,50 %.
Das ist ein Funktionstest, keine Messung. Die verlangte Woche läuft erst auf dem Server (`trady record-spread --forever`).

## Regel „keine Kerze = kein Handel“

Eine fehlende Kerze ist kein Datenfehler. Sie wird überall gleich behandelt: flache Kerze zum letzten
Schlusskurs mit Umsatz 0.

- Download: fehlende Kerzen sind eine Angabe im Bericht. Ein Fehler ist nur, wenn die Daten vor dem
  angeforderten Ende aufhören.
- Datensatz für Backtests: Pausen bis `data.max_no_trade_hours` (8 Stunden) werden aufgefüllt. Längere Pausen
  lehnen den Datensatz ab. Die Meldung nennt das Ende der letzten zu langen Pause; ab dort kann mit `--start`
  gerechnet werden.
- Laufender Betrieb: fehlt die Kerze 60 Sekunden nach Kerzenschluss noch, rechnet der Bot mit der flachen
  Kerze weiter (nicht gespeichert, im Protokoll vermerkt). Über 8 Stunden: kein Signal für diesen Markt.
- Verspätete Kerzen trägt jeder Download nach (`data.refresh_days`, 3 Tage).

Folge für die USDC-Märkte: Mit der 8-Stunden-Grenze beginnt die nutzbare Stundenhistorie praktisch 2025.

## Kraken (zweite Börse für Forschungsdaten)

`GET /0/public/OHLC` liefert unabhängig von `since` nur die letzten 720 Kerzen: bei 1m 12 Stunden, bei 1h
30 Tage, bei 1d zwei Jahre. Das reicht nicht für mehrere Jahre. `GET /0/public/Trades` reicht zurück
(geprüft bis 2019, 1000 Trades je Anfrage). Entschieden am 09.12.2026: Krakens Kerzen-Archiv, siehe
`docs/BAUPLAN-AENDERUNGEN.md`.

## Nicht erneut geprüft

- Gebühren (Bauplan J: Euro 0,15/0,25 %, USDC 0,05/0,05 %, Tausch USDC/EUR 0,10 %): nicht von hier aus prüfbar.
  Der Nutzer hat sie am 09.12.2026 an der offiziellen Gebührenseite geprüft; sie gelten als Kostenmodell.

## Orders (Doku gelesen am 09.12.2026, für den Order State Manager)

Quellen: `docs.bitvavo.com/docs/rest-api/create-order/`, `get-order/`, `cancel-order/`, `get-open-orders/`,
`get-orders/`, `get-account-balance/`, `get-markets/`, `get-asset-data/`, `docs/order-lifecycle/`,
`docs/rate-limits/`, `docs/errors/`. Die Anbindung selbst bleibt gesperrt, bis ein Lese-Test mit Schlüssel
gelaufen ist (offener Punkt 3).

| Thema | Fakt | Folge im Bot |
|---|---|---|
| `POST /order` | Pflicht: `market`, `side`, `orderType`, `operatorId` (Ganzzahl). Typen: market, limit, stopLoss, stopLossLimit, takeProfit, takeProfitLimit. Market braucht `amount` oder `amountQuote` (nicht beides, Fehler 236). Stops: `triggerAmount`, `triggerType=price`, `triggerReference` (lastTrade, bestBid, bestAsk, midPrice). Gewicht 1 | simulierte Börse prüft dieselben Pflichtfelder |
| `clientOrderId` | UUID, „eindeutig unter den offenen Orders“; doppelt: Fehler 220 | eigene Order-ID ist eine UUID, aus dem Anlass abgeleitet (uuid5) |
| Zustände | `new`, `awaitingTrigger`, `partiallyFilled` (aktiv); `filled`, `canceled`, `expired` (fertig). Kein Zustand „abgelehnt“: eine Ablehnung ist eine Fehlerantwort | Zustand „abgelehnt“ entsteht im Bot aus der Fehlerantwort |
| `GET /order` | nach `orderId` oder `clientOrderId` (bei beiden gilt `clientOrderId`), mit `fills`; Gewicht 1. Nicht gesagt: wie lange abgeschlossene Orders abfragbar sind | nach Timeout mit eigener ID nachfragen |
| `DELETE /order` | Antwort nur `orderId`, `clientOrderId`, `operatorId`, kein Zustand; Gewicht 1 | nach dem Stornieren den Zustand abfragen |
| `GET /ordersOpen` | Gewicht 5 mit `market`, 100 ohne | nur je Markt abfragen |
| `GET /orders` | abgeschlossene Orders, Gewicht 5 | |
| Ausführungen (`fills`) | `id`, `timestamp`, `amount`, `price`, `taker`, `settled`; `fee` und `feeCurrency` fehlen, solange `settled` falsch ist | Gebühr erst verbuchen, wenn abgerechnet |
| `GET /trades` (Konto) | laut Spezifikation nur die letzten 24 Stunden, Gewicht 5 (Seite nicht gefunden, nur aus der Spezifikation) | Abgleich stützt sich auf `GET /order` je Order, nicht auf die Handelshistorie |
| `GET /balance` | `symbol`, `available`, `inOrder`; Gewicht 5 | Bestand = available + inOrder |
| Ratenlimit | 1000 Punkte je Minute je Schlüssel; darüber HTTP 429, Fehler 105, Sperre 1 Minute | Zähler mit Reserve |
| Zeitüberschreitung | Fehler 109: „kann ausgeführt sein oder nicht“, vor einer Wiederholung Zustand prüfen | Zustand „unbekannt“, Nachfrage mit eigener ID |
| Andere 5xx | 101, 107, 108, 111, 419, 400 | Börse gestört: Pause, Alarm |
| Marktstatus | `GET /markets` Feld `status`: trading, halted, auction, auctionMatching, cancelOnly | Börsen-Wächter |
| Auszahlungen | `GET /assets` Feld `withdrawalStatus`: OK, MAINTENANCE, DELISTED | Börsen-Wächter |
| Obergrenze | höchstens 100 offene Orders je Markt (Fehler 235) | |
