# Generalprobe

Zeitraum: 2024-08-01 00:00 bis 2024-08-17 00:00 (UTC), 401 Durchlaeufe, Laufzeit 1.2 Minuten, langsamster Durchlauf 0.11 s. Agenten-Bewertungen, die im Zeitraffer nicht rechtzeitig kamen: 0.

## Befunde

- keine

## Ablauf

| Zeit (UTC) | Art | Was |
|---|---|---|
| 2024-08-01 00:00 | start | 3 Strategien, Maerkte BTC/EUR, ETH/EUR, XRP/EUR |
| 2024-08-02 00:00 | stoerfall | Boerse 8 Stunden nicht erreichbar |
| 2024-08-03 00:00 | stoerfall | Stundenkerze BTC/EUR kommt 20 Minuten zu spaet |
| 2024-08-04 00:00 | absturz | mitten im Trade (breakout BTC/EUR offen), 3 Stunden weg |
| 2024-08-04 03:00 | neustart | Abgleich: ohne Abweichung |
| 2024-08-07 00:00 | stoerfall | Datenbankverbindung des Handelsprozesses getrennt |
| 2024-08-07 00:00 | abbruch | Durchlauf bricht ab wie vorgesehen: OperationalError; Verbindung verloren: True |
| 2024-08-07 00:00 | absturz | Datenbank weg, 2 Stunden bis zum Neustart |
| 2024-08-07 02:00 | neustart | Abgleich: ohne Abweichung |
| 2024-08-08 00:00 | absturz | geordnet angehalten fuer Sicherung und Wiederherstellung |
| 2024-08-08 00:00 | sicherung | 209469 Byte, 56 Tabellen, 1864 Zeilen, in neue Datenbank wiederhergestellt und gleich gezaehlt |
| 2024-08-08 00:00 | neustart | auf der wiederhergestellten Datenbank. Abgleich: ohne Abweichung |
| 2024-08-09 00:00 | stoerfall | Telegram: /status aus dem eigenen Chat, /stop aus einem fremden Chat |
| 2024-08-10 00:00 | notabschaltung | trady kill pause (Rueckgabe 0), Stufe pause |
| 2024-08-12 00:00 | freigabe | trady resume (Rueckgabe 0), Stufe none |
| 2024-08-13 00:00 | stoerfall | Kurssturz 30% in der Stundenkerze 2024-08-13 13:00 (BTC/EUR) |

## Trades gegen den Backtest

- **sma_trend** (1d): Paper 0, Backtest 0 abgeschlossene Trades. Gleich (Preise und Ergebnis exakt, Zeit in derselben Kerze): 0, davon mit anderer Menge 0; nur in der letzten Stelle verschieden (Rundung): 0; groesster Zeitversatz 0 s. Durch Stoerfall, Ablehnung oder Ende der Probe erklaert: 0, unerklaert: 0
  - Menge: frei (geteiltes Kapital). Am Ende offen: Paper nichts, Backtest nichts.
- **breakout** (1d): Paper 1, Backtest 1 abgeschlossene Trades. Gleich (Preise und Ergebnis exakt, Zeit in derselben Kerze): 0, davon mit anderer Menge 0; nur in der letzten Stelle verschieden (Rundung): 0; groesster Zeitversatz 0 s. Durch Stoerfall, Ablehnung oder Ende der Probe erklaert: 1, unerklaert: 0
  - Menge: frei (geteiltes Kapital). Am Ende offen: Paper nichts, Backtest nichts.
  - erklaert, 1 mal: Ausfallzeit: Boerse 8 Stunden weg (Einstieg nach dem Ausfall zum aktuellen Kurs nachgeholt)
  - abweichend: BTC/EUR Einstieg 2024-08-02 08:00 zu 16623.178586289000 (Backtest 2024-08-02 00:00 zu 16751.363459715000), Ausstieg 2024-08-13 13:00 zu 14911.519808980276990200 (Backtest 2024-08-13 00:00 zu 15026.5057167223739370000), Ergebnis -10.2968% (Backtest -10.2968%) (Ausfallzeit: Boerse 8 Stunden weg (Einstieg nach dem Ausfall zum aktuellen Kurs nachgeholt))
- **rsi_reversion** (1h): Paper 12, Backtest 13 abgeschlossene Trades. Gleich (Preise und Ergebnis exakt, Zeit in derselben Kerze): 11, davon mit anderer Menge 11; nur in der letzten Stelle verschieden (Rundung): 0; groesster Zeitversatz 30 s. Durch Stoerfall, Ablehnung oder Ende der Probe erklaert: 2, unerklaert: 0
  - Menge: frei (geteiltes Kapital). Am Ende offen: Paper nichts, Backtest nichts.
  - erklaert, 1 mal: Ausfallzeit: Boerse 8 Stunden weg
  - erklaert, 1 mal: abgelehnt: Risk Manager: offenes Gesamtrisiko erreicht (1.5% des Kapitals, Risikoblock BTC, ETH, XRP)
  - abweichend: ETH/EUR Einstieg 2024-08-01 15:00 zu 1301.812236795600 (Backtest 2024-08-01 15:00 zu 1301.812236795600), Ausstieg 2024-08-02 08:00 zu 1339.733638223400 (Backtest 2024-08-02 01:00 zu 1339.733638223400), Ergebnis 2.9130% (Backtest 2.9130%) (Ausfallzeit: Boerse 8 Stunden weg)
  - nur Backtest: ETH/EUR 2024-08-13 11:00 bis 2024-08-13 21:00, Ergebnis 0.1222% (abgelehnt: Risk Manager: offenes Gesamtrisiko erreicht (1.5% des Kapitals, Risikoblock BTC, ETH, XRP))

## Waechter

- 2024-08-04 00:15: Der Bot meldet sich nicht (letztes Lebenszeichen vor 75 Minuten). Bitte pruefen.
- 2024-08-04 03:00: Der Bot meldet sich wieder.
- 2024-08-07 00:15: Der Bot meldet sich nicht (letztes Lebenszeichen vor 75 Minuten). Bitte pruefen.
- 2024-08-07 02:00: Der Bot meldet sich wieder.

## Meldungen (Telegram)

- 2024-08-01 00:00: [info] Bot gestartet (paper), 3 Strategien, bereit.
- 2024-08-01 15:00: [trade] PAPER rsi_reversion: buy 0.057860 ETH/EUR zu 1298.57 (erwartet 1297.53, Abweichung +0.08%) - RSI 28 unter 30
- 2024-08-01 16:00: [stopp] Waechter exchange_limit ausgeloest: {'on_exchange_eur': '1000.427780586475640352000000', 'limit_eur': '1000', 'amount_over_eur': '0.42778058647564035200
- 2024-08-02 00:00: [fehler] Datenquelle nicht erreichbar (1d): Boerse nicht erreichbar (Generalprobe)
- 2024-08-02 08:00: [info] Datenquelle wieder erreichbar.
- 2024-08-02 08:00: [trade] PAPER breakout: buy 0.002809 BTC/EUR zu 16581.7 (erwartet 16696.2, Abweichung -0.69%) - Schluss ueber 20-Kerzen-Hoch
- 2024-08-02 08:00: [trade] PAPER rsi_reversion: sell 0.057860 ETH/EUR zu 1343.09 (erwartet 1344.17, Abweichung -0.08%) - Ausstieg: immer erlaubt (Zeit-Ausstieg nach 10 Kerzen)
- 2024-08-03 05:00: [stopp] Waechter exchange_limit ausgeloest: {'on_exchange_eur': '1000.110971195348523194000000', 'limit_eur': '1000', 'amount_over_eur': '0.11097119534852319400
- 2024-08-03 07:00: [stopp] Waechter exchange_limit ausgeloest: {'on_exchange_eur': '1000.558993294021523194000000', 'limit_eur': '1000', 'amount_over_eur': '0.55899329402152319400
- 2024-08-04 03:00: [info] Bot gestartet (paper), 3 Strategien, bereit.
- 2024-08-04 03:00: [stopp] Waechter exchange_limit ausgeloest: {'on_exchange_eur': '1002.185142042791523194000000', 'limit_eur': '1000', 'amount_over_eur': '2.18514204279152319400
- 2024-08-04 14:00: [trade] PAPER rsi_reversion: buy 0.058568 ETH/EUR zu 1282.86 (erwartet 1281.84, Abweichung +0.08%) - RSI 29 unter 30
- 2024-08-05 00:00: [trade] PAPER rsi_reversion: sell 0.058568 ETH/EUR zu 1265.57 (erwartet 1266.59, Abweichung -0.08%) - Ausstieg: immer erlaubt (Zeit-Ausstieg nach 10 Kerzen)
- 2024-08-05 05:00: [trade] PAPER rsi_reversion: buy 0.060425 ETH/EUR zu 1243.44 (erwartet 1242.45, Abweichung +0.08%) - RSI 28 unter 30
- 2024-08-05 15:00: [trade] PAPER rsi_reversion: sell 0.060425 ETH/EUR zu 1267.86 (erwartet 1268.87, Abweichung -0.08%) - Ausstieg: immer erlaubt (Zeit-Ausstieg nach 10 Kerzen)
- 2024-08-06 09:00: [trade] PAPER rsi_reversion: buy 215.485290 XRP/EUR zu 0.348679 (erwartet 0.3484, Abweichung +0.08%) - RSI 28 unter 30
- 2024-08-06 19:00: [trade] PAPER rsi_reversion: sell 215.485290 XRP/EUR zu 0.360411 (erwartet 0.3607, Abweichung -0.08%) - Ausstieg: immer erlaubt (Zeit-Ausstieg nach 10 Kerzen)
- 2024-08-07 02:00: [info] Bot gestartet (paper), 3 Strategien, bereit.
- 2024-08-07 02:00: [stopp] Waechter exchange_limit ausgeloest: {'on_exchange_eur': '1006.015776920166010830000000', 'limit_eur': '1000', 'amount_over_eur': '6.01577692016601083000
- 2024-08-08 00:00: [info] Bot gestartet (paper), 3 Strategien, bereit.
- 2024-08-08 00:00: [stopp] Waechter exchange_limit ausgeloest: {'on_exchange_eur': '1008.154534008617010830000000', 'limit_eur': '1000', 'amount_over_eur': '8.15453400861701083000
- 2024-08-08 00:00: [bericht] Lernbericht (paper)
- 2024-08-08 11:00: [trade] PAPER rsi_reversion: buy 0.030598 ETH/EUR zu 1202.66 (erwartet 1201.70, Abweichung +0.08%) - RSI 29 unter 30
- 2024-08-08 21:00: [trade] PAPER rsi_reversion: sell 0.030598 ETH/EUR zu 1219.64 (erwartet 1220.61, Abweichung -0.08%) - Ausstieg: immer erlaubt (Zeit-Ausstieg nach 10 Kerzen)
- 2024-08-09 00:00: [info] Modus paper, Kapital 1012.42 (Start 1000.00)
- 2024-08-13 14:00: [trade] PAPER breakout: sell 0.002809 BTC/EUR zu 14948.9 (erwartet 14960.9, Abweichung -0.08%) - Stop-Loss an der Boerse
- 2024-08-13 14:00: [stopp] Stop-Loss ausgeloest: breakout BTC/EUR zu 14948.9
- 2024-08-13 14:00: [trade] PAPER rsi_reversion: buy 0.004389 BTC/EUR zu 17109.8 (erwartet 17096.2, Abweichung +0.08%) - RSI 21 unter 30
- 2024-08-13 15:00: [stopp] Waechter exchange_limit ausgeloest: {'on_exchange_eur': '1013.862313899143509388559154', 'limit_eur': '1000', 'amount_over_eur': '13.8623138991435093885
- 2024-08-13 15:00: [trade] PAPER rsi_reversion: sell 0.004389 BTC/EUR zu 20390.9 (erwartet 20407.2, Abweichung -0.08%) - Ausstieg: immer erlaubt (RSI 55 erholt)
- 2024-08-14 04:00: [trade] PAPER rsi_reversion: buy 222.115607 XRP/EUR zu 0.338270 (erwartet 0.3380, Abweichung +0.08%) - RSI 30 unter 30
- 2024-08-14 14:00: [trade] PAPER rsi_reversion: sell 222.115607 XRP/EUR zu 0.326838 (erwartet 0.3271, Abweichung -0.08%) - Ausstieg: immer erlaubt (Zeit-Ausstieg nach 10 Kerzen)
- 2024-08-14 20:00: [trade] PAPER rsi_reversion: buy 234.536317 XRP/EUR zu 0.320356 (erwartet 0.3201, Abweichung +0.08%) - RSI 28 unter 30
- 2024-08-15 00:00: [bericht] Lernbericht (paper)
- 2024-08-15 06:00: [trade] PAPER rsi_reversion: sell 234.536317 XRP/EUR zu 0.319944 (erwartet 0.3202, Abweichung -0.08%) - Ausstieg: immer erlaubt (Zeit-Ausstieg nach 10 Kerzen)
- 2024-08-15 06:00: [trade] PAPER rsi_reversion: buy 0.066341 ETH/EUR zu 1132.57 (erwartet 1131.66, Abweichung +0.08%) - RSI 29 unter 30
- 2024-08-15 11:00: [trade] PAPER rsi_reversion: buy 240.163388 XRP/EUR zu 0.312850 (erwartet 0.3126, Abweichung +0.08%) - RSI 29 unter 30
- 2024-08-15 15:00: [trade] PAPER rsi_reversion: sell 0.066341 ETH/EUR zu 1170.58 (erwartet 1171.52, Abweichung -0.08%) - Ausstieg: immer erlaubt (RSI 55 erholt)
- 2024-08-15 21:00: [trade] PAPER rsi_reversion: sell 240.163388 XRP/EUR zu 0.310651 (erwartet 0.3109, Abweichung -0.08%) - Ausstieg: immer erlaubt (Zeit-Ausstieg nach 10 Kerzen)
- 2024-08-15 22:00: [trade] PAPER rsi_reversion: buy 0.004049 BTC/EUR zu 18557.8 (erwartet 18543.0, Abweichung +0.08%) - RSI 29 unter 30
- 2024-08-15 23:00: [trade] PAPER rsi_reversion: buy 247.201433 XRP/EUR zu 0.303943 (erwartet 0.3037, Abweichung +0.08%) - RSI 29 unter 30
- 2024-08-16 08:00: [trade] PAPER rsi_reversion: sell 0.004049 BTC/EUR zu 18890.0 (erwartet 18905.1, Abweichung -0.08%) - Ausstieg: immer erlaubt (Zeit-Ausstieg nach 10 Kerzen)
- 2024-08-16 09:00: [trade] PAPER rsi_reversion: sell 247.201433 XRP/EUR zu 0.297262 (erwartet 0.2975, Abweichung -0.08%) - Ausstieg: immer erlaubt (Zeit-Ausstieg nach 10 Kerzen)
- 2024-08-17 00:00: [stopp] Glattstellung bestaetigt.
- 2024-08-17 00:00: [stopp] Notabschaltung ausgefuehrt (Glattstellung confirmed), Bot gestoppt.

## Zahlen

```json
{
  "after_stop": {
    "balances": {
      "EUR": "1010.366513861067578768559154"
    },
    "open_positions": 0,
    "stop_level": "flatten"
  },
  "agent_calls": {
    "fehler": 1,
    "ok": 13
  },
  "agents": {
    "analyse:ablehnen": 13,
    "analyse:kein_urteil": 1,
    "sentiment:ablehnen": 14
  },
  "approved_entries": 25,
  "audit": {
    "agent_error": 1,
    "flatten_started": 1,
    "login": 1,
    "no_trade_candle": 1,
    "orderpath_v11_start": 1,
    "reserve_set": 1,
    "risk_config_seeded": 1,
    "risk_limits_seeded": 1,
    "source_error": 16,
    "stop_flag": 3,
    "telegram_foreign_chat": 1,
    "user_created": 1,
    "warm_anchor_set": 3
  },
  "dashboard": {
    "/": 200,
    "/infrastructure": 200,
    "/journal": 200,
    "/risk": 200,
    "/strategies": 200
  },
  "duplicate_client_order_ids": 0,
  "equity_end": {
    "breakout": "228.5248216800032570435924873",
    "rsi_reversion": "248.5083588477309883916333333",
    "sma_trend": "233.3333333333333333333333333"
  },
  "guard_events": {
    "exchange_limit:ausgeloest": 7,
    "exchange_limit:ok": 3
  },
  "journal": 13,
  "journal_with_opinion": 13,
  "open_positions_before_stop": [],
  "orders_by_state": {
    "entry/filled": 13,
    "exit/filled": 12,
    "stop/cancelled": 12,
    "stop/filled": 1
  },
  "reconcile_before_stop": [],
  "refusals": {
    "Risk Manager: offenes Gesamtrisiko erreicht (1.5% des Kapitals, Risikoblock BTC, ETH, XRP)": 1
  },
  "risk_stopped": [],
  "stop_exits": 1,
  "windows": [
    [
      "2024-08-02 00:00",
      "2024-08-02 08:00",
      "Boerse 8 Stunden weg"
    ],
    [
      "2024-08-04 00:00",
      "2024-08-04 03:00",
      "Absturz und Neustart"
    ],
    [
      "2024-08-07 00:00",
      "2024-08-07 02:00",
      "Datenbank weg"
    ],
    [
      "2024-08-10 00:00",
      "2024-08-12 00:00",
      "Pause durch einen Menschen"
    ]
  ]
}
```
