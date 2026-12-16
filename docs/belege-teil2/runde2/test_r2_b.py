"""Runde 2, Beleg B: der Lauf aus tests/test_rehearsal.py (16 Tage, synthetische Kerzen) mit Ausgabe des Vergleichs.
Wird einmal unveraendert und einmal mit Mutationen NUR auf der Paper-Seite aufgerufen (siehe r2_b.sh)."""
import os
import uuid

from tests.test_rehearsal import RUN_DAYS, T, WARM_DAYS, source  # noqa: F401
from trady.apps.rehearsal import DAY, Plan, Rehearsal, report_markdown


def _run(source, pg_admin_url, strategies=None):
    start = T + WARM_DAYS * DAY
    plan = Plan(outage_day=1, late_day=2, restart_day=3, db_loss_day=6, backup_day=7, telegram_day=8, pause_day=9,
                pause_days=2, crash_day=12)
    r = Rehearsal(admin_url=pg_admin_url, source_url=source, start=start, end=start + RUN_DAYS * DAY, plan=plan,
                  hang_seconds=0.05, agent_wait=10.0, warm_days=WARM_DAYS, name=f"t_probe_{uuid.uuid4().hex[:8]}",
                  strategies=strategies, log=lambda line: None)
    try:
        res = r.run()
    finally:
        r.drop_databases()
    print("\nStrategien:", strategies or "alle", "| Befunde:", len(res.findings))
    print("Fenster:", res.checks.get("windows"))
    for f in res.findings[:8]:
        print("  BEFUND:", f[:300])
    for name, t in res.trades.items():
        print(name, {k: (v if not isinstance(v, list) or k.startswith("open") else len(v)) for k, v in t.items()})
        for x in t.get("explained", [])[:6]:
            print("   erklaert:", x[:420])
    return res


def test_b_all(source, pg_admin_url):
    res = _run(source, pg_admin_url)
    if os.environ.get("R2_REPORT"):
        open(os.environ["R2_REPORT"], "w").write(report_markdown(res))


def test_b_single(source, pg_admin_url):
    for s in os.environ.get("R2_SINGLE", "rsi_reversion,breakout").split(","):
        _run(source, pg_admin_url, [s])
