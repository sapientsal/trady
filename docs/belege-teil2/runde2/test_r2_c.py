"""Runde 2, Beleg C: eine Strategie allein (Menge exakt), der Ausfall der Boerse liegt auf einem faelligen Einstieg.
Frage: meldet die strenge Mengenregel danach Folgen des Stoerfalls als Befund?"""
import uuid

from tests.test_rehearsal import RUN_DAYS, T, WARM_DAYS, source  # noqa: F401
from trady.apps.rehearsal import DAY, Plan, Rehearsal


def test_c_single_with_outage_on_an_entry(source, pg_admin_url):
    start = T + WARM_DAYS * DAY
    for outage in (4.125, 3.5):
        plan = Plan(outage_day=outage, late_day=2, restart_day=100, db_loss_day=100, backup_day=100, telegram_day=100,
                    pause_day=100, crash_day=12)
        r = Rehearsal(admin_url=pg_admin_url, source_url=source, start=start, end=start + RUN_DAYS * DAY, plan=plan,
                      hang_seconds=0.05, agent_wait=10.0, warm_days=WARM_DAYS, name=f"t_probe_{uuid.uuid4().hex[:8]}",
                      strategies=["rsi_reversion"], log=lambda line: None)
        try:
            res = r.run()
        finally:
            r.drop_databases()
        t = res.trades["rsi_reversion"]
        print("\nAusfall Tag", outage, "| Fenster:", res.checks.get("windows"))
        print({k: (v if not isinstance(v, list) or k.startswith("open") else len(v)) for k, v in t.items()})
        for x in t["explained"]:
            print("   erklaert:", x[:330])
        for x in t["unexplained"]:
            print("   UNERKLAERT:", x[:330])
