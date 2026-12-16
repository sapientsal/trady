"""Beleg B: Der Lauf aus tests/test_rehearsal.py (16 Tage, synthetische Kerzen), mit Ausgabe des Vergleichs.
Einmal unveraendert, einmal mit einer Mutation NUR auf der Paper-Seite (Kaufpreis der Paper-Boerse mit doppelter
Slippage): der Backtest rechnet richtig, jeder Paper-Einstieg hat einen anderen Preis."""
import uuid

from tests.test_rehearsal import RUN_DAYS, T, WARM_DAYS, source  # noqa: F401  (Fixture)
from trady.apps.rehearsal import DAY, Plan, Rehearsal


def test_b_rehearsal_summary(source, pg_admin_url):
    start = T + WARM_DAYS * DAY
    plan = Plan(outage_day=1, late_day=2, restart_day=3, db_loss_day=6, backup_day=7, telegram_day=8, pause_day=9,
                pause_days=2, crash_day=12)
    r = Rehearsal(admin_url=pg_admin_url, source_url=source, start=start, end=start + RUN_DAYS * DAY, plan=plan,
                  hang_seconds=0.05, agent_wait=10.0, warm_days=WARM_DAYS, name=f"t_probe_{uuid.uuid4().hex[:8]}",
                  log=lambda line: None)
    try:
        res = r.run()
    finally:
        r.drop_databases()
    print("\nBefunde:", len(res.findings))
    for f in res.findings[:6]:
        print("  BEFUND:", f[:230])
    for name, t in res.trades.items():
        print(name, {k: (v if not isinstance(v, list) else len(v)) for k, v in t.items()})
        for x in t.get("explained", [])[:4]:
            print("   erklaert:", x[:260])
