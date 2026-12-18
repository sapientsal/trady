# Nachprüfung Phase 3, Teil 1 (Order-Weg): dritte Runde (Ausnahme, letzte Runde)

Stand 18.12.2026. Geprüfter Commit: `8187e21` (frischer Checkout). Stand der zweiten Runde: `0fbea96`, Bericht
`REVIEW-PHASE3-NACHPRUEFUNG.md`. Geprüft sind die Commits `bd53114` (P3-N02), `0f34dda` (P3-N01), `bf2839f`
(Sperre für Limit-Strategien) und `8187e21` (Ergänzung zu P3-N02), alle seit Runde 2 geänderten Zeilen unter
`src/` und die volle Suite. Keine neue Vollprüfung. Am Repository `/home/user/trady` wurde nichts geändert, kein
Commit, kein Push.

**Umgebung.** Klon nach `…/scratchpad/review1-r3/co`, `git checkout 8187e21`, eigenes venv mit
`uv sync --all-extras --frozen`, Python 3.13.18, PostgreSQL 16.15 (Wegwerf-Cluster aus `tests/pg.py`).
`import trady` lädt aus `…/review1-r3/co/src/trady/__init__.py`. Mutationen liefen nur im Klon `review1-r3/mut`,
der Vergleich mit dem Stand von Runde 2 im Klon `review1-r3/base` (`0fbea96`), beide mit `PYTHONPATH=<Klon>/src`.
Alles auf synthetischen oder von Hand gebauten Kerzen. Der unberührte Datensatz wurde nicht gelesen, keine
Börsen-, Modell- oder Telegram-Aufrufe.

**Suite.** `timeout 2700 .venv/bin/python -X faulthandler -m pytest -p no:cacheprovider -q -o faulthandler_timeout=600`:
**rc=0, 849 von 849 Tests bestanden, kein Fehlschlag, nichts übersprungen** (849 Punkte in der Ausgabe, kein `F`,
`E` oder `s`). Runde 2: 842; dazu kommen die sieben neuen Tests zu P3-N01, P3-N02 und der Sperre. Ausgabe:
`belege/suite.txt`.

**Belege.** `docs/belege-phase3/runde3/` (Skripte und Ausgaben, unten je Punkt
genannt). Aufruf der Belegtests im Checkout:
`.venv/bin/python -m pytest -p tests.conftest -p no:cacheprovider -s -q <Datei> --rootdir=$PWD`.

## Urteil

**Nicht bestanden. P3-N01, P3-N02 und die Sperre für Limit-Strategien sind an der Ursache behoben, aber die
Korrektur zu P3-N02 hat ein anderes Verhalten verändert: ein neuer Fund der Stufe mittel ist offen (P3-R3-01).**

- **P3-R3-01 (mittel):** Die Freigabe (`trady resume`) verwirft jetzt auch den wartenden Schutzverkauf einer
  Position, deren Stop die Börse abgelehnt hat oder zweimal nicht bekam. Die Position bleibt danach bis zum
  nächsten Kerzenschluss ohne Stop und ohne Verkaufsorder (bei Tageskerzen bis zu 24 Stunden), ohne Meldung, mit
  freigegebenem Handel. Auf `0fbea96` blieb der Schutzverkauf liegen und ging raus, sobald die Börse wieder da war.
- Der Fund braucht eine Börse, die Stops ablehnt oder nicht erreichbar ist. Die Paper-Börse löst ihn nicht aus
  (wie P3-N01 und P3-N02 in Runde 2). Er gehört trotzdem zu Teil 2 des Auftrags („trifft das je eine Order, die
  noch gebraucht wird“) und entscheidet darum über das Urteil.
- Kein Fund der Stufe hoch, weder in den drei Teilen noch außerhalb des Auftrags.

Nach der Regel (`docs/BAUPLAN-AENDERUNGEN.md`, 18.12.2026) wird nicht weitergebaut; es entscheidet der Nutzer.

## Kurzfassung

| Punkt | Urteil | Test prüft die Korrektur | Nebenwirkungen |
|---|---|---|---|
| P3-N02 hoch | **behoben** | ja: alle drei Stellen zusammen zurückgenommen ist rot; Freigabe allein zurückgenommen ist rot; `8187e21` zurückgenommen ist rot. Lücke: die Stellen in `_sell_market` und nach der Bestätigung sind einzeln nicht geprüft (L1), „Stop mit Position bleibt“ ist nicht geprüft (L2) | **P3-R3-01 (mittel)**: die Freigabe verwirft auch den wartenden Schutzverkauf aus P3-F03/P3-N01 |
| P3-N01 mittel | **behoben** | ja (6 von 6 Rücknahmen rot) | keine: echte Ablehnung wie vorher, nach zwei verlorenen Stops Alarm, Pause, Verkauf; keine Schleife, keine Meldungsflut. Der Schutzverkauf geht jetzt schon im Abgleich raus (bis zu 60 s statt bis zur nächsten Eröffnung) |
| Sperre für Limit-Strategien | **behoben** für jeden Weg mit `order_type = "limit"`; Limit-Ausstieg für den Paper-Betrieb mit den drei Strategien entschärft | ja (Sperre entfernt: rot). Lücke: die Ablehnung im Nur-Lese-Betrieb prüft kein Test (L3) | keine für die drei Strategien. Rest: niedrig, ruhend (Market-Strategie, die selbst Limit-Signale sendet) |

| Weiteres | Urteil |
|---|---|
| Die 13 Funde aus Runde 1 | unberührt: Suite grün, alle 16 Belegtests aus Runde 1 schlagen weiter an der Zusicherung des alten Verhaltens fehl |
| Befund 3 und 4 | unberührt: `risk/rules.py` und der Code dazu in `engine.py` unverändert, Tests grün, Ausgaben der Versuche aus Runde 2 gleich |
| Versuche aus Runde 2 (`test_r2_probes.py`, 18 Tests) | Ausgabe bis auf zwei Stellen gleich: P3-N01 behoben; in einem Versuch kommt eine Meldung einen Abgleich früher |
| Schutztest | sechs Prüfsummen stimmen; von den geschützten Dateien sind nur `osm.py` und `killswitch.py` geändert, nur für P3-N02 und den Vermerk zu P3-N01 |

## Die drei Punkte

### P3-N02 (hoch): behoben

- **Ursache getroffen.** Drei Stellen verwerfen wartende Orders (`osm.py:81-106`, `discard_stale_orders`):
  vor jeder neuen Verkaufsorder der Glattstellung die älteren desselben Markts (`killswitch.py:252-253`), nach
  bestätigter Glattstellung alle wartenden Verkaufsorders und Stops ohne Position (`killswitch.py:167`), und bei
  jeder Freigabe dasselbe (`osm.py:132-134`). Die Glattstellung hält dabei die Warteschlange.
- **Mein Fall aus Runde 2** (`docs/belege-phase3/runde2/test_r2_flatten_dead_orders.py`, beide Tests unverändert
  gegen `8187e21`; Ausgabe `belege/r2_flatten_dead_orders_neu.txt`):

  ```
  Glattstellungen: incomplete ×5, confirmed
  Orders danach:   (4..8,'flatten','cancelled'), (9,'stop','cancelled'), (10,'flatten','filled')
  wartende (tote) Orders: []
  nach Freigabe und neuem Einstieg: (11,'entry','filled'), (12,'stop','acknowledged')
  Position im Buch 0.52099772 | Boerse BTC 0.52099772 | Stops an der Boerse 1 | Kennzeichen none
  Tagebuch: nur der Verkauf der Glattstellung
  ```

  Runde 2 an derselben Stelle: sofortiger Verkauf von 0,469 BTC aus der alten Glattstellung, Rest ohne Stop,
  Kennzeichen `pause`, vier weitere wartende Orders. Der zweite Test (ein gescheiterter Sendeversuch): die tote
  Stop-Order wird bei der Freigabe verworfen, die neue Position hat genau einen Stop über die volle Menge.
- **Mutationen** (`belege/mutate.py`, `mutationen_ausgabe.txt`, `mutationen_ausgabe_2.txt`):

  | Rücknahme | Ergebnis |
  |---|---|
  | N02a nur `_sell_market` verwirft nicht | **grün** (4 Testdateien) |
  | N02b nur nach Bestätigung wird nicht verworfen | **grün** |
  | N02ab beide zusammen | rot (`test_p3_n02_waiting_flatten_orders_never_sell_the_next_position`) |
  | N02c Freigabe verwirft nicht | rot (`test_p3_n02_resume_discards_whatever_the_flatten_left_waiting`) |
  | N02d Freigabe verwirft auch wartende Stops MIT Position | **grün**; rot erst in meinem Versuch `test_release_keeps_waiting_stop_with_position_and_waiting_exit` |
  | N02e Stops ohne Position bleiben liegen | rot |
  | N02f `8187e21` zurück | rot (`test_p3_n02_a_protective_sale_discarded_by_the_release_is_not_reported_as_failed`) |

  Die Korrektur ist also geprüft; N02a und N02b decken sich gegenseitig, darum fällt keine einzeln auf (L1).
- **Nimmt sich die Glattstellung die Order weg, die sie braucht?** Nein
  (`test_flatten_does_not_discard_what_it_needs`): zwei Strategien im selben Markt, der erste Verkauf wird
  abgelehnt. Lauf 1: „incomplete“, die Restposition hat ihren Stop wieder (einer an der Börse, einer wartet).
  Lauf 2: „confirmed“, beide Positionen verkauft, nichts wartet. Das Verwerfen in `_sell_market` steht vor dem
  Anlegen der eigenen Orders und trifft nur den Zweck `flatten` des einen Markts; die neue Order hat mit der
  Laufnummer eine neue Kennung.
- **Stop einer Restposition:** bleibt. Verworfen werden Stops nur, wenn die Summe der Ausführungen von Strategie
  und Markt 0 ist (`osm.py:94-95`). Wartender Stop mit Position, wartender Ausstieg: nach der Freigabe noch da, der
  Stop liegt einen Abgleich später an der Börse (Versuch wie oben). Wartende Einstiege fasst die Funktion nicht an.
- **Mehrere Konten und Modi** (`test_release_only_touches_the_own_account`): die Freigabe auf Konto 1 verwirft
  Orders von Konto 1 in jedem Modus (`paper` und `live`), Konto 2 bleibt unberührt. Das passt zum Kennzeichen, das
  je Konto gilt und nicht je Modus.
- **Nebenwirkung: P3-R3-01**, siehe unten.

### P3-N01 (mittel): behoben

- **Ursache getroffen.** `_ensure_stops` unterscheidet jetzt am Vermerk `NEVER_ARRIVED` (`osm.py:49`, gesetzt in
  `osm.py:425-426`): ein Stop, den die Börse nie gesehen hat, wird einmal neu gesetzt (`engine.py:512-522`,
  Protokoll `stop_resent`); `_lost_stops` (`engine.py:530-540`) zählt die verlorenen Stops in Folge seit dem
  Einstieg. Erst beim zweiten gilt wie bei einer Ablehnung: Alarm, Pause, Verkauf.
- **Mein Fall aus Runde 2** (`test_r2_probes.py::test_n01_stop_placement_times_out_once`, Ausgabe
  `belege/r2_probes_neu.txt`, Vergleich `belege/r2_probes_diff.txt`):

  ```
  Runde 2:  +1 min ('stop','rejected'), ('flatten','created') | Kennzeichen pause   +2 min Position verkauft
  jetzt:    +1 min ('stop','rejected'), ('stop','acknowledged') | Kennzeichen none | Positionen 1 | Stops an der Boerse 1
            keine Meldung über eine Ablehnung, Tagebuch leer
  ```

- **Echte Ablehnung (P3-F03) wie vorher:** ja. Mindestwert 45 EUR: ein abgelehnter Stop, Meldung „von der Boerse
  abgelehnt“, Pause, Verkauf (Test im Repository grün; Mutation N01c rot). Erst verloren, dann wirklich abgelehnt
  (`test_n01_lost_then_really_rejected_is_reported_as_a_rejection`): zwei Stops, Meldung nennt die Ablehnung der
  Börse, Position verkauft, Pause.
- **Zwei verlorene Stops in Folge:** „keine Position ohne Stop“ gilt weiter. Position verkauft, Kennzeichen
  `pause`, eine Meldung „ist zweimal nicht angekommen“ (Test im Repository; Mutation N01b rot).
- **Zähler** (`test_n01_counter_is_per_position_and_survives_a_replaced_stop`): Position 1 verliert zwei Stops und
  wird verkauft. Nach der Freigabe verliert Position 2 im selben Markt einen Stop: er wird neu gesetzt, kein
  Verkauf, Kennzeichen `none`. Der Zähler beginnt je Position neu (`created_ts >= entry_ts`) und nach jedem
  angenommenen oder ersetzten Stop wieder bei 0 (er zählt nur die jüngsten in Folge).
- **Schleife, Meldungsflut** (`test_n01_no_loop_and_no_flood_…`): jeder Stop geht verloren, 180 Abgleiche im
  Minutentakt. Ergebnis: 2 Stop-Orders, 1 Verkauf, Meldungen: 2 × „Ergebnis unbekannt“, 1 × „zweimal nicht
  angekommen“. Keine weiteren Versuche.
- **In der Pause** (`test_n01_stop_lost_during_flatten_level_and_pause`): der verlorene Stop wird auch bei
  Kennzeichen `pause` neu gesetzt.
- **Mutationen:** N01a (nie angekommen = Ablehnung), N01b (nie verkaufen), N01c (echte Ablehnung zählt als
  verloren), N01d (Abgleich sendet den Schutzverkauf nicht), N01e (Abgleich sendet `flatten` auch während der
  Glattstellung), N01f (Meldung nennt wieder „abgelehnt“): alle sechs rot.

### Sperre für Limit-Strategien: behoben, Limit-Ausstieg für den Paper-Betrieb entschärft

- **Jeder Weg mit `order_type = "limit"`** (`engine.py:120-128`; `test_limit_lock_every_way_in`,
  `test_limit_lock_via_build_paper_and_adopted_parameters`, Ausgabe `belege/test_r3_probes_ausgabe.txt`):

  | Weg | Ergebnis |
  |---|---|
  | direkt | abgelehnt |
  | hinter `RegimeGate`, hinter `VolatilityFilter`, beide verschachtelt in beiden Reihenfolgen | abgelehnt (beide Hüllen übernehmen `order_type` der inneren Strategie, `regime_gate.py:46`, `vol_filter.py:33`; weitere Hüllen gibt es nicht) |
  | Nur-Lese-Betrieb (`read_only`) | abgelehnt, ohne Eintrag im Protokoll |
  | `build_paper` aus der Konfiguration | `[paper.strategies]` nennt nur Name und Zeitrahmen; eine Orderart lässt sich dort nicht setzen |
  | `build_paper` mit übernommenen Parametern (`active_params`) | von Hand eingetragener Vorschlag mit `order_type = "limit"`: `build_paper` wirft `ValueError`, der Handel startet nicht. Der Lernkreislauf selbst kann so einen Vorschlag nicht erzeugen: `validate_spec` lehnt ab („Parameter 'order_type' ist nicht einstellbar“, `research/proposals.py:60-63`) |

  `add_strategy` ist der einzige Ort, der `engine.slots` füllt (`engine.py:132`, `:134`).
- **Offengelegter Rest** (`test_market_strategy_that_sends_limit_signals_itself_is_not_covered`): eine Strategie
  mit `order_type = market`, die selbst `Signal(…, OrderType.LIMIT, …)` baut, wird angenommen. Die drei
  Paper-Strategien tun das nicht: `sma_trend`, `breakout`, `rsi_reversion` bauen jedes Signal über
  `self.signal(…)` (`base.py:84-88`), im Quelltext der drei kommt weder `OrderType` noch ein direktes `Signal(`
  vor. Mit Market-Orders liefert `self.signal` nie ein Limit.
- **Beurteilung.** Für den Paper-Betrieb mit den drei Strategien ist der Limit-Ausstieg entschärft: keine von
  ihnen kann ein Limit-Signal senden, und eine Limit-Variante kommt nicht mehr in den Order-Weg. **Rest: niedrig,
  ruhend.** Er braucht eine neue, selbst geschriebene Strategieklasse und fiele im exakten Vergleich auf. Der
  offene Punkt bleibt vor der ersten Limit-Strategie zu entscheiden (`docs/OFFENE-PUNKTE.md`).
- **Mutationen:** Sperre entfernt: rot. Sperre nur im schreibenden Betrieb: grün (L3).

## Neuer Fund

### P3-R3-01 (mittel): Die Freigabe verwirft den wartenden Schutzverkauf; die Position bleibt bis zum nächsten Kerzenschluss ohne Stop

- **Was.** Der Schutzverkauf nach einem abgelehnten oder zweimal verlorenen Stop läuft unter dem Zweck `flatten`
  (`engine.py:578-579`). `StopFlags.set("none")` verwirft seit `bd53114` jede wartende Order mit diesem Zweck
  (`osm.py:132-134`, `:81-106`), also auch diesen Verkauf. Danach ruft jeder Abgleich `_stop_rejected` erneut auf
  und legt den Verkauf mit derselben Kennung an (`nostop-<Einstieg>-<Kerze>`, `engine.py:579`). Die Kennung
  gibt es schon, `submit` legt nichts an (`osm.py:212`, `:217-219`) und liefert die verworfene Order zurück.
  Erst mit der nächsten Kerze entsteht eine neue Kennung. Ein neuer Stop wird nicht versucht
  (`engine.py:520-522`). Die Pause ist durch die Freigabe aufgehoben, eine Meldung kommt nicht.
- **Nachstellung** (`belege/test_r3_probes.py::test_release_while_the_protective_sale_waits_…`, Ausgabe
  `belege/test_r3_probes_ausgabe.txt`): Tageskerze. Kauf, die Börse lehnt den Stop ab, danach ist sie kurz nicht
  erreichbar. Der Nutzer folgt der Meldung („Freigabe mit trady resume“) fünf Minuten nach Kerzenbeginn. Die
  Börse ist wieder da. Abgleich jede Minute.

  ```
  +2 min, Boerse nicht erreichbar: (2,'stop','rejected'), (3,'flatten','created') | Kennzeichen pause
  +5 min, nach der Freigabe:       (2,'stop','rejected'), (3,'flatten','cancelled') | Positionen 1 | Stops 0 | Kennzeichen none
  +65 min, Boerse laengst wieder da: unverändert
  +23 h:                             unverändert
  Meldungen seit der Freigabe:       keine
  Position ohne Stop und ohne wartenden Verkauf, Kennzeichen none: True
  naechster Kerzenschluss:           (86,'flatten','filled')            <- 85 Abgleiche haben nichts angelegt
  ```

  Derselbe Ablauf auf `0fbea96` (`belege/test_r3_probes_release_base_0fbea96.txt`): der Verkauf bleibt nach der
  Freigabe `created` und ist bei „+65 min“ ausgeführt. Ohne Freigabe auf `8187e21`
  (`test_no_release_the_protective_sale_goes_out_…`): verkauft im zweiten Abgleich nach Rückkehr der Börse.
  Nach zwei verlorenen Stops dasselbe (`test_two_lost_stops_then_release_while_sale_waits`): 30 Minuten nach
  Freigabe und Rückkehr der Börse Position 0,469 BTC, kein Stop, keine Order, Kennzeichen `none`.
- **Folge.** Eine Position liegt bis zum nächsten Kerzenschluss ohne Stop und ohne Verkaufsorder an der Börse:
  bei `sma_trend` und `breakout` (Tageskerzen) bis zu 24 Stunden, bei `rsi_reversion` bis zu einer Stunde. Der
  Handel ist freigegeben, der Bot meldet nichts. Das verletzt „keine Position ohne Stop“ (Betriebssicherung 1)
  in genau dem Fall, für den P3-F03 und P3-N01 den Schutzverkauf eingeführt haben. Begrenzt ist die Wirkung auf
  eine Position und eine Kerze; danach wird verkauft. Einen Kursverlust habe ich nicht nachgestellt.
- **Voraussetzungen.** Drei Dinge zusammen: (1) Stop abgelehnt oder zweimal nicht angekommen, (2) der
  Schutzverkauf kann gerade nicht gesendet werden (Börse nicht erreichbar, Anfragesperre, Markt blockiert,
  Bestand fehlt), (3) der Nutzer gibt in dieser Zeit frei. (1) und (2) treten bei einer gestörten Börse gemeinsam
  auf, und die Meldung zu (1) nennt die Freigabe selbst als nächsten Schritt. Die Paper-Börse lehnt keine Stops
  ab und fällt nicht aus; im Paper-Betrieb tritt der Fall nicht ein.
- **Herkunft.** Neu seit `bd53114`. Der Entwickler kennt das Verhalten: der Test zu `8187e21` hält fest, dass
  „zur nächsten Kerze neu verkauft“ wird (`tests/test_review_phase3.py:1076-1079`). Dort liegt die Freigabe aber
  genau auf dem Kerzenschluss, die Lücke ist null. DECISIONS 248 nennt die Folge nicht.
- **Stufe.** Mittel: falsches Verhalten mit begrenzter Wirkung. Nicht hoch, weil drei Bedingungen zusammenkommen
  müssen, eine davon eine Handlung des Nutzers, und die Lücke nach einer Kerze endet.
- **Vorschlag.** Die Freigabe verwirft nur Orders der Notabschaltung (Kennung `run…`), nicht den Schutzverkauf
  einer Position, die es noch gibt. Oder: `_stop_rejected` legt nach einem verworfenen Verkauf sofort einen neuen
  mit neuer Kennung an. Test: Freigabe mitten in der Kerze, danach ein Abgleich, Position verkauft.

## Geänderte Zeilen (`git diff 0fbea96..8187e21 -- src/`)

Geändert sind nur `trading/engine.py` (+39/−8), `trading/osm.py` (+33/−1) und `trading/killswitch.py` (+9/−2).
Ich habe jede Zeile gelesen.

| Stelle | Was sich ändert | Anderes Verhalten betroffen? | Wie geprüft |
|---|---|---|---|
| `osm.py:49`, `:425-426` `NEVER_ARRIVED` | Der Text „nie angekommen“ ist jetzt eine Konstante | nein, derselbe Text | gelesen; N01c rot |
| `osm.py:81-106` `discard_stale_orders` (neu) | Setzt wartende Orders (`created`) mit Zweck `flatten` und Stops ohne Position auf `cancelled`, mit Ereignis und Protokoll | Trifft nie Einstiege, Ausstiege oder Stops mit Position. Filtert nach Konto, nicht nach Modus. Prüft nicht, ob die Zeile wirklich geändert wurde (siehe „nicht belegt“) | Versuche zu Freigabe, Glattstellung, Konten; N02d, N02e |
| `osm.py:132-134` `StopFlags.set("none")` | Jede Freigabe verwirft wie oben, auch wenn vorher nur `pause` galt | **ja: P3-R3-01.** Sonst nein: wartender Stop mit Position und wartender Ausstieg bleiben, Einstiege unberührt, anderes Konto unberührt | `test_release_…` (4 Versuche), `test_release_only_touches_the_own_account` |
| `killswitch.py:252-253` `_sell_market` | Vor dem Anlegen der Verkaufsorders: ältere wartende `flatten`-Orders dieses Markts weg | nein: steht vor dem eigenen Anlegen, unter der Warteschlange; verwirft auch einen wartenden Schutzverkauf, den die Glattstellung im selben Schritt ersetzt | `test_flatten_does_not_discard_what_it_needs`; Fall aus Runde 2 |
| `killswitch.py:166-169` `_flatten_locked` | Nach „bestätigt“: alle wartenden `flatten`-Orders und Stops ohne Position weg; Schritt 6 nennt die Zahl | nein: nur wenn die Börse keinen verkäuflichen Bestand mehr hat; ein Stop mit Position im Buch bliebe | Fall aus Runde 2; Tests zur Notabschaltung grün |
| `engine.py:120-128` `add_strategy` | Limit-Strategien abgelehnt, Protokoll `limit_strategy_refused` (nicht im Nur-Lese-Betrieb) | nein für Market-Strategien. `trady status` und der tägliche Vergleich (`research/jobs.py:62`) würfen denselben Fehler, falls ein Limit-Parameter übernommen wäre; über `validate_spec` nicht erreichbar | Versuche zur Sperre; Vergleichstests grün |
| `engine.py:512-522` `_ensure_stops` | Letzter Stop `rejected`: bei genau einem verlorenen neu setzen, sonst `_stop_rejected` | nein: echte Ablehnung (`lost == 0`) und zwei verlorene gehen denselben Weg wie in Runde 2. P3-F04 (Stop ersetzen) unberührt, nie zwei aktive Stops | Versuche zu P3-N01; Tests `p3_f03`, `p3_f04` grün; N01a bis N01c |
| `engine.py:530-540` `_lost_stops` (neu) | Zählt die jüngsten Stops in Folge mit Zustand `rejected` und Vermerk „nie angekommen“ seit dem Einstieg | nein; zählt auch einen bestätigten Stop, den die Börse später nicht mehr kennt (`osm.py:408-411`, danach „nie angekommen“): der wird dann einmal neu gesetzt, was richtig ist | `test_n01_counter_…` |
| `engine.py:542`, `:557-558` `_stop_rejected` | Eigener Meldungstext nach zwei verlorenen Stops | nein | N01f rot |
| `engine.py:568-569` `_stop_rejected` (`8187e21`) | „Schutzverkauf gescheitert“ nur noch, wenn ein Verkauf wirklich `rejected` ist, nicht bei einem verworfenen | P3-F03 unberührt: ein abgelehnter Verkauf wird weiter gemeldet und je Kerze wiederholt (Test `p3_f03_a_failed_protective_sale…` grün). Die Änderung nimmt aber auch die einzige Meldung weg, die in P3-R3-01 noch gekommen wäre | N02f rot; P3-R3-01 |
| `engine.py:979-981` `reconcile` | Der Abgleich sendet neben Stops auch Orders mit Zweck `flatten`, außer bei Kennzeichen `flatten` | Der Schutzverkauf geht bis zu 60 s nach der Ablehnung raus statt erst zur nächsten Eröffnung (auch bei echter Ablehnung, P3-F03): sicherer, in einem Versuch aus Runde 2 kommt dadurch eine Meldung einen Abgleich früher. Orders der Notabschaltung sendet der Abgleich nicht: sie liegen nur bei Kennzeichen `flatten` (senken geht nur über die Freigabe, die sie verwirft) | `test_reconcile_never_sends_flatten_orders_of_a_running_flatten_…`; N01d, N01e rot; `r2_probes_diff.txt` |

**Abgleich aus `trady status` oder dem Dashboard:** `engine.reconcile` rufen nur der Runner (`runner.py:155`,
`:177`) und die Generalprobe (`apps/rehearsal.py`) auf. Status und Dashboard rufen ihn nicht auf. Im
Nur-Lese-Betrieb überspringt `reconcile` Stops und Senden (`engine.py:977`); in meinem Versuch blieb die Liste
der Orders gleich.

**Die 13 Funde und Befund 3/4.** Über die Suite hinaus nachgestellt: alle Belegtests aus Runde 1
(`docs/belege-phase3/test_a_orderweg.py`, `test_a_orderweg2.py`, `test_d_kurssprung.py`,
`test_f1_stop_same_candle.py`, `test_f2_restart_runner.py`; dort „grün = Fund besteht“) schlagen weiter fehl,
dieselben 16 wie in Runde 2 (`belege/r1_belege_neu.txt`). Die 18 Versuche aus Runde 2 laufen durch; ihre Ausgabe
weicht nur an den zwei genannten Stellen ab (`belege/r2_probes_diff.txt`), darunter die Versuche zu Befund 3 und
4 ohne Abweichung.

**Schutztest.** Die sechs Prüfsummen in `tests/test_cli.py` stimmen mit `sha256sum` überein.
`git diff 0fbea96..8187e21` zeigt für `risk/rules.py`, `risk/config.py`, `portfolio.py` und `core/sizing.py`
keine Änderung. `osm.py`: nur `NEVER_ARRIVED`, `discard_stale_orders` und der Aufruf in `StopFlags.set`.
`killswitch.py`: nur die zwei Aufrufe und der Import. Das deckt sich mit der Freigabe vom 18.12.2026. Die Sperre
für Limit-Strategien liegt in `engine.py`, das der Test nicht schützt.

## Liste „niedrig“

| Nr. | Ort | Punkt |
|---|---|---|
| L1 | `killswitch.py:167`, `:252-253` | Die zwei Stellen in der Notabschaltung sind einzeln nicht geprüft: jede für sich zurückgenommen bleiben `test_review_phase3.py`, `test_killswitch.py`, `test_osm.py`, `test_trading.py` grün (N02a, N02b). Zusammen zurückgenommen: rot |
| L2 | `osm.py:94-95` | „Ein wartender Stop MIT Position bleibt“ prüft kein Test: der Test dazu hat einen bestätigten, keinen wartenden Stop (N02d grün). Folge der Rücknahme wäre gering, der Abgleich setzt den Stop neu |
| L3 | `engine.py:120-128` | Die Ablehnung im Nur-Lese-Betrieb prüft kein Test (Mutation grün). Wäre ein Limit-Parameter übernommen, brächen `trady status` und der tägliche Vergleich mit `ValueError` ab |
| L4 | `engine.py:120`, DECISIONS 248 | Rest des Limit-Ausstiegs: eine Market-Strategie, die selbst Limit-Signale sendet, wird angenommen. Ruhend, keine der drei Paper-Strategien |
| L5 | `engine.py:979-980` | Der Kommentar „Während einer Glattstellung sendet nur die Notabschaltung selbst ihre Verkäufe“ gilt nur für den Abgleich. `on_close` (`engine.py:676`) und `_execute` senden `flatten`-Orders auch bei Kennzeichen `flatten` (`osm.py:266`), wie schon in Runde 2 |
| L6 | `osm.py:212`, `engine.py:579` | In P3-R3-01 verbraucht jeder Abgleich eine Order-Nummer, ohne eine Order anzulegen (Nummer 86 nach 85 Abgleichen) |

Die Listen aus Runde 1 und 2 gelten weiter. Erledigt aus Runde 2: L9 (Beschreibung des Schutztests nennt jetzt
die erlaubten Punkte), zum Teil L4 (die tote Stop-Order wird bei der Freigabe verworfen; die falsche Meldung
„unvollständig“ bleibt).

## Außerhalb des Auftrags, für die Vollprüfung in Phase 5

Nichts der Stufe hoch oder mittel gefunden. Ich habe außerhalb der drei Teile nicht gesucht.

## Nicht belegt (Vermutungen, nicht nachgestellt)

- **Freigabe ohne Warteschlange.** `trady resume` läuft in einem eigenen Prozess und hält die Warteschlange nicht.
  `discard_stale_orders` prüft nicht, ob das `UPDATE` die Zeile getroffen hat (`osm.py:97-100`), und schreibt
  Ereignis und Protokoll in jedem Fall. Sendet der Handelsprozess im selben Augenblick genau diese Order
  (`osm.py:348`, `_move` ohne Bedingung), stünde „verworfen“ im Protokoll und die Order wäre gesendet. Das Fenster
  ist Millisekunden breit, und die Order müsste gerade dann sendbar werden.
- **Reihenfolge in `StopFlags.set`.** Das Kennzeichen `none` wird gespeichert, bevor verworfen wird
  (`osm.py:129-134`). Ein Abgleich des Handelsprozesses genau dazwischen könnte eine alte `flatten`-Order senden.
- **Stop kommt verspätet doch an.** Kennt die Börse einen Stop erst nach der Wartezeit von 60 s (Runde 2, L2),
  setzt der Bot seit P3-N01 einen zweiten. An einer echten Börse wäre der Bestand dann schon gebunden, der zweite
  Stop würde abgelehnt, und der Schutzverkauf ebenfalls. Wartezeit beim Bitvavo-Adapter prüfen.
- **Uhren.** `_lost_stops` und `_stop_rejected` wählen Orders über `created_ts >= entry_ts`. Der Einstieg trägt
  die Zeit der Ausführung, die Order die Zeit des Bots. Im Paper-Betrieb ist das dieselbe Uhr. Geht die Uhr des
  Bots an einer echten Börse nach, könnte ein Stop vor dem Einstieg liegen und nicht mitzählen.
- **Teilweise Glattstellung.** `_stop_rejected` kehrt zurück, sobald eine `flatten`-Order der Position weder
  `rejected` noch `cancelled` ist (`engine.py:553`), also auch bei einer ausgeführten. Nach einem Teilverkauf der
  Notabschaltung und einem danach abgelehnten Stop gäbe es keinen Schutzverkauf. Die Zeile ist seit Runde 2
  unverändert.

## Nicht geprüft

- Der Jahreslauf der Generalprobe (folgt laut Auftrag des Nutzers nach dieser Runde).
- Ein Kursverlust in der Lücke von P3-R3-01: die Paper-Börse füllt Market-Orders zum gesetzten Kurs der
  Eröffnung, ein Verlauf innerhalb der Kerze ließ sich nicht sauber nachstellen. Belegt ist der Zustand ohne Stop.
- Echte Börse, echte Kerzen, der unberührte Datensatz, Docker, zwei echte Prozesse gleichzeitig (darum die beiden
  ersten Punkte unter „nicht belegt“).
- Alles außerhalb der drei Teile: keine neue Vollprüfung; Teil 2 (Dashboard, Sicherung, Agenten) nicht.
