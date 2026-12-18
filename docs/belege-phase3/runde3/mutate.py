"""Mutationen Runde 3: je Eintrag (Name, Datei, [(alt, neu)], Tests). Laeuft nur in der Kopie 'mut'."""
import subprocess, sys
R = "/tmp/claude-0/s/999930087801/scratchpad/review1-r3"
MUT, PY = R + "/mut", R + "/co/.venv/bin/python"
E, O, K = "src/trady/trading/engine.py", "src/trady/trading/osm.py", "src/trady/trading/killswitch.py"
P3 = "tests/test_review_phase3.py"
ALL = f"{P3} tests/test_killswitch.py tests/test_osm.py tests/test_trading.py"
DISC_SELL = ("        discard_stale_orders(self.conn, self.account_id, f\"Glattstellung Lauf {run_id}: aeltere wartende Order ersetzt\",\n"
             "                             market=market, purposes=(\"flatten\",))\n", "")
DISC_CONF = ("        stale = discard_stale_orders(self.conn, self.account_id, f\"Glattstellung Lauf {run_id} bestaetigt: nichts mehr zu verkaufen\")\n",
             "        stale = []\n")
DISC_REL = ("            discard_stale_orders(self.conn, self.account_id, \"Freigabe: wartende Order der Notabschaltung verworfen\")\n",
            "            pass\n")
MUTS = [
 ("N02a kein Verwerfen in _sell_market", K, [DISC_SELL], ALL + " -k 'n02 or flatten or kill'"),
 ("N02b kein Verwerfen nach bestaetigter Glattstellung", K, [DISC_CONF], ALL + " -k 'n02 or flatten or kill'"),
 ("N02c kein Verwerfen bei der Freigabe", O, [DISC_REL], ALL + " -k 'n02 or flatten or kill or resume'"),
 ("N02ab kein Verwerfen in _sell_market und nicht nach Bestaetigung", K, [DISC_SELL, DISC_CONF], ALL + " -k 'n02 or flatten or kill'"),
 ("N02d2 wie N02d, gegen den eigenen Versuch des Pruefers", O,
  [("        if row[\"purpose\"] == \"stop\" and dec(row[\"held\"]) > 0:\n            continue\n", "")], "../belege/test_r3_probes.py -p tests.conftest --rootdir=. -k 'release_keeps'"),
 ("N02d Freigabe verwirft auch wartende Stops MIT Position", O,
  [("        if row[\"purpose\"] == \"stop\" and dec(row[\"held\"]) > 0:\n            continue\n", "")], ALL + " -k 'n02 or flatten or kill or resume'"),
 ("N02e Freigabe verwirft keine Stops ohne Position", O,
  [("        if row[\"purpose\"] == \"stop\" and dec(row[\"held\"]) > 0:\n", "        if row[\"purpose\"] == \"stop\":\n")], ALL + " -k 'n02 or flatten or kill or resume'"),
 ("N02f 8187e21 zurueck: verworfener Schutzverkauf gilt als gescheitert", E,
  [("        elif any(r[\"state\"] == \"rejected\" for r in sales) and", "        elif sales and")], f"{P3} -k 'n02 or f03'"),
 ("N01a nie angekommen = Ablehnung (alter Stand)", E,
  [("                if lost == 1:", "                if False:")], f"{P3} -k 'n01 or f03 or f02'"),
 ("N01b auch der zweite verlorene Stop wird neu gesetzt (nie verkaufen)", E,
  [("                if lost == 1:", "                if lost >= 1:")], f"{P3} -k 'n01 or f03 or f02'"),
 ("N01c echte Ablehnung zaehlt als verloren (neuer Versuch)", E,
  [("            if row[\"state\"] != \"rejected\" or row[\"error\"] != NEVER_ARRIVED:", "            if row[\"state\"] != \"rejected\":")], f"{P3} -k 'n01 or f03 or f02'"),
 ("N01d Abgleich sendet den Schutzverkauf nicht (nur Stops)", E,
  [("only=(\"stop\",) if self.osm.flags.level() == \"flatten\" else (\"stop\", \"flatten\"))", "only=(\"stop\",))")], f"{P3} tests/test_trading.py tests/test_runner.py -k 'n01 or f03 or f02 or reconcile'"),
 ("N01e Abgleich sendet flatten auch waehrend der Glattstellung", E,
  [("only=(\"stop\",) if self.osm.flags.level() == \"flatten\" else (\"stop\", \"flatten\"))", "only=(\"stop\", \"flatten\"))")], ALL + " tests/test_runner.py"),
 ("N01f Meldung nennt nach zwei verlorenen Stops wieder 'abgelehnt'", E,
  [("ist zweimal nicht angekommen (Zeitueberschreitung)\" if lost\n", "ist zweimal nicht angekommen (Zeitueberschreitung)\" if False\n")], f"{P3} -k 'n01'"),
 ("LIM a Sperre entfernt", E,
  [("        if getattr(strategy, \"order_type\", OrderType.MARKET) is OrderType.LIMIT:", "        if False:")], f"{P3} -k 'limit'"),
 ("LIM b Sperre nur im schreibenden Betrieb", E,
  [("        if getattr(strategy, \"order_type\", OrderType.MARKET) is OrderType.LIMIT:", "        if not self.read_only and getattr(strategy, \"order_type\", OrderType.MARKET) is OrderType.LIMIT:")], f"{P3} tests/test_cli.py tests/test_dashboard.py -k 'limit or status'"),
]
only = sys.argv[1:] 
for name, path, edits, tests in MUTS:
    if only and not any(name.startswith(o) for o in only):
        continue
    subprocess.run(["git", "checkout", "-q", "--", "src"], cwd=MUT, check=True)
    src = open(f"{MUT}/{path}").read()
    for old, new in edits:
        assert src.count(old) == 1, (name, old, src.count(old))
        src = src.replace(old, new)
    open(f"{MUT}/{path}", "w").write(src)
    r = subprocess.run(f"PYTHONPATH={MUT}/src {PY} -m pytest -p no:cacheprovider -q -x {tests} 2>&1 | tail -4", shell=True, cwd=MUT, capture_output=True, text=True)
    out = r.stdout.strip().splitlines()
    failed = [l for l in out if "FAILED" in l or "failed" in l or "passed" in l or "error" in l.lower()]
    print(f"== {name}\n   Tests: {tests}\n   " + "\n   ".join(failed[-3:]), flush=True)
subprocess.run(["git", "checkout", "-q", "--", "src"], cwd=MUT, check=True)
