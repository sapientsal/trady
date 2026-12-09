# Kraken: Kerzen-Archiv als Forschungsdaten

Stand 09.12.2026. Entscheidung des Nutzers: zweite Börse über Krakens Kerzen-Archiv (`docs/BAUPLAN-AENDERUNGEN.md`).
Kraken-Daten sind Forschungsdaten. Die abschließende Validierung läuft auf den Bitvavo-Märkten.

## Quelle

- Hilfe-Artikel „Downloadable historical OHLCVT data“ auf `support.kraken.com` (Stand 02.11.2026, gelesen am 09.12.2026).
- Dateien: `https://assets.kraken.com/marketing/institutions/Kraken_OHLCVT_Full.zip.part00` bis `part04`,
  Prüfsummen in `OHLCVT_Full_PARTS_SHA256SUMS.txt`. Inhalt laut `MANIFEST.json`: 1760 Paare, 12.350 Dateien,
  11.09.2013 bis 30.09.2026.
- Alle fünf Teil-Prüfsummen stimmen. Prüfsumme des zusammengesetzten Archivs:
  `bc273e9027470b07d790a7fa4df9bb43f0dfc527c20c6ecae48402e123e7b1c7` (wie im Artikel veröffentlicht).
- Format: CSV ohne Kopfzeile, `timestamp,open,high,low,close,volume,trades`, Zeit in UNIX-Sekunden. Für ein
  Intervall ohne Handel gibt es keine Zeile (wie bei Bitvavo). Zeitrahmen: 1, 5, 15, 60, 240, 720, 1440 Minuten.
- Krakens Kerzen-Schnittstelle (`/0/public/OHLC`) liefert nur die letzten 720 Kerzen und taugt nicht für Historie.

## Was übernommen wurde

Abruf: `trady kraken-fetch --dest <Ordner>` lädt die Teile, vergleicht jede Teil-Prüfsumme mit Krakens Liste und setzt
das Archiv zusammen (rund 20 GB Platz nötig; schon geladene, richtige Teile werden nicht erneut geladen).

Befehl: `trady kraken-import --zip <Archiv> --sha256 <veröffentlichte Prüfsumme> --dest <Ordner>`. Stimmt die
Prüfsumme nicht, wird nichts übernommen. Jede Datei liegt unverändert im Zielordner und steht mit Prüfsumme in
`source_files` (nur anfügen). Die Kerzen stehen unter der Börse `kraken`.

| Datei | Markt | Zeitrahmen | Zeilen | von | bis | Ausreißer | längste Pause (Kerzen) | SHA-256 |
|---|---|---|---|---|---|---|---|---|
| `XBTEUR_1.csv` | BTC/EUR | 1m | 5956936 | 2013-09-10 | 2026-09-30 | 4 | 4467 | `0774a1b9504dc9461c64628b39223cc1337d2ea938792118b7ed5adc6479b2e8` |
| `XBTEUR_5.csv` | BTC/EUR | 5m | 1310154 | 2013-09-10 | 2026-09-30 | 2 | 893 | `062d42ffb1aa72d2d7ed8896dbb0b3089aee9ca92b79b539a050d5049c86bb9c` |
| `XBTEUR_15.csv` | BTC/EUR | 15m | 448136 | 2013-09-10 | 2026-09-30 | 2 | 297 | `99a9dbbc1011bdb6faf188345734975eadae235f11c76c09f0df2a1338309bfa` |
| `XBTEUR_60.csv` | BTC/EUR | 1h | 113180 | 2013-09-10 | 2026-09-30 | 2 | 73 | `3133c50ca3beaf0bbb452cac5199a1de1bcaa0be75e1b38864c422311d9796c6` |
| `XBTEUR_240.csv` | BTC/EUR | 4h | 28430 | 2013-09-10 | 2026-09-30 | 3 | 17 | `85caa725efa3fa69d6a8c34dc1d47627dcdd16355e01955107f534d5fca87319` |
| `XBTEUR_720.csv` | BTC/EUR | 12h | 9508 | 2013-09-10 | 2026-09-30 | 0 | 5 | `b159e6479120b00db1e6433263a7158f5fd9aab4d1ed2144b453f5dc7cbbe376` |
| `XBTEUR_1440.csv` | BTC/EUR | 1d | 4764 | 2013-09-10 | 2026-09-30 | 2 | 2 | `f37a290dd265f1b2dc9572668a6afac91ac2fae28ba293311076a816fba52c96` |
| `ETHEUR_1.csv` | ETH/EUR | 1m | 4797026 | 2015-08-07 | 2026-09-30 | 15 | 1013 | `17427316f60ec1016c1563d57acd935b8f6dfec8ca9e08f21dedae96a0c5d56c` |
| `ETHEUR_5.csv` | ETH/EUR | 5m | 1101925 | 2015-08-07 | 2026-09-30 | 8 | 202 | `81bc3b0812fbaf79724f9d489acc8a26278eedc24ec68783d890a7af10010e49` |
| `ETHEUR_15.csv` | ETH/EUR | 15m | 378903 | 2015-08-07 | 2026-09-30 | 6 | 67 | `74255c54e3a4ffc0ce5ca5dbde9504a12077554d09477083400764a43e3bb15f` |
| `ETHEUR_60.csv` | ETH/EUR | 1h | 96688 | 2015-08-07 | 2026-09-30 | 2 | 16 | `8e84090f1031eba9c708108cabd1d3ea5f3c88eb1eec293fa097cb95b479e5d0` |
| `ETHEUR_240.csv` | ETH/EUR | 4h | 24390 | 2015-08-07 | 2026-09-30 | 2 | 3 | `b712a710e0a15b0cfcaaf1161b9173d9d04aff81b830886887c8d509c76b739d` |
| `ETHEUR_720.csv` | ETH/EUR | 12h | 8146 | 2015-08-07 | 2026-09-30 | 4 | 0 | `f5aca94c9b22a17b075c0aadc0c871f1bf67a9891dc2eaff557888eca35943cf` |
| `ETHEUR_1440.csv` | ETH/EUR | 1d | 4073 | 2015-08-07 | 2026-09-30 | 4 | 0 | `a5b1ba68f1ec6883c3de0feefad08c3baa1d09e4d718e198bac5c7868520ddc0` |
| `XRPEUR_1.csv` | XRP/EUR | 1m | 3578306 | 2017-05-18 | 2026-09-30 | 1 | 2632 | `b1d06dcfcf1b443cd2c4db0b3940f3b570b077dcfeeea24a8b102c5ef91fe39e` |
| `XRPEUR_5.csv` | XRP/EUR | 5m | 951450 | 2017-05-18 | 2026-09-30 | 1 | 526 | `ea5d3b94dea8e1a7ca8cfce2caecf0f5532d59046e6b1cf5b06f1893b2199a56` |
| `XRPEUR_15.csv` | XRP/EUR | 15m | 327057 | 2017-05-18 | 2026-09-30 | 1 | 175 | `3f9133fd7e1682c96dad1ec473a1d613921aea1af887afeb88481956573f4b14` |
| `XRPEUR_60.csv` | XRP/EUR | 1h | 82047 | 2017-05-18 | 2026-09-30 | 0 | 43 | `96234c43ddc4b6a1ab3e2e3d9aea544160ed3bd12dda769bc9f7eef6db4fd9b5` |
| `XRPEUR_240.csv` | XRP/EUR | 4h | 20521 | 2017-05-18 | 2026-09-30 | 1 | 10 | `c9ce21d5416f956616b4feb3f149751d4f6d5e43182fd16554039a42709209ac` |
| `XRPEUR_720.csv` | XRP/EUR | 12h | 6843 | 2017-05-18 | 2026-09-30 | 7 | 2 | `56a89aab30c1dd478e64168acb96f90148a23022a3a2917f2b4464b8f1919a78` |
| `XRPEUR_1440.csv` | XRP/EUR | 1d | 3422 | 2017-05-18 | 2026-09-30 | 12 | 1 | `ed12e288cdbb06c2dd129781e5dd96b39a0c08536c2f7dc70b5e4ac6a812ce24` |

Datenprüfung: keine doppelten Zeitstempel, kein falsches Raster, keine unmöglichen Kerzen, alle 21 Dateien
übernommen. Ausreißer (Kurssprung über 35 % zwischen zwei Kerzen) sind gemeldet und nicht entfernt. Bei den
Minutenkerzen fehlen 13 bis 27 % der Intervalle (kein Handel, vor allem in den frühen Jahren); bei Stundenkerzen
rund 1 %.

## Stichprobe gegen die Handelshistorie

Befehl: `trady kraken-sample --days 3 --seed 1`. Je Markt drei zufällige Tage; alle Trades des Tages aus
`/0/public/Trades` geladen, daraus Minuten-, Stunden- und Tageskerzen gebildet und mit dem Archiv verglichen
(Eröffnung, Hoch, Tief, Schluss exakt; Umsatz auf 1e-8; Zahl der Trades).

| Markt | Tage | Trades | Ergebnis |
|---|---|---|---|
| BTC/EUR | 02.12.2015, 10.07.2022, 26.04.2023 | 5.757 / 18.791 / 43.393 | 9 von 9 Vergleichen gleich |
| ETH/EUR | 04.04.2016, 14.07.2024, 05.01.2026 | 1.618 / 10.974 / 15.179 | 9 von 9 gleich |
| XRP/EUR | 07.02.2022, 22.03.2023, 22.01.2024 | 14.227 / 8.862 / 4.517 | 8 von 9 gleich |

Die eine Abweichung: XRP/EUR, Tageskerze 07.02.2022, Umsatz im Archiv 18613773.58790173, aus der Handelshistorie
18613773.58790170 (Unterschied 0,00000003 XRP, Rundung beim Summieren). Kurse und Zahl der Trades sind gleich.
Nichts wurde angepasst. Urteil: Die Stichprobe ist gut; das Archiv wird als Forschungsdaten benutzt.

## Grenzen

- Die Daten liegen in der Arbeitsumgebung dieser Sitzung, nicht im Repository (rund 1,5 GB CSV). Auf dem Server
  werden sie in Phase 4 mit denselben zwei Befehlen neu geladen; die Prüfsummen oben belegen, dass es dieselben sind.
- Das Archiv endet am 30.09.2026. Kraken veröffentlicht je Quartal eine Ergänzungsdatei.
