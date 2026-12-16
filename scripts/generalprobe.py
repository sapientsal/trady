"""Generalprobe: der ganze Paper-Betrieb im Zeitraffer auf echten, vergangenen Kerzen, mit Stoerfaellen.

Aufruf (Quelle: eine Datenbank mit den gespeicherten Kerzen; die Probe legt eigene Wegwerf-Datenbanken auf dem
Server von ``--admin`` an und liest die Quelle nur):

    TRADY_ENV=dev python scripts/generalprobe.py --admin postgresql://postgres@127.0.0.1:52379/postgres \\
        --source postgresql://postgres@127.0.0.1:52379/trady_dev --start 2025-06-09 --days 360 --report docs/GENERALPROBE.md

``--short``: alle Stoerfaelle in den ersten Tagen (zum Ausprobieren). ``--plan``: Tage einzeln setzen.
Der Zeitraum muss vor dem unberuehrten Datensatz enden, sonst bricht die Probe ab.
"""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from trady.core.models import to_ms
from trady.apps.rehearsal import DAY, Plan, Rehearsal, report_markdown


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--admin", required=True)
    ap.add_argument("--source", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--days", type=int, required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--short", action="store_true")
    ap.add_argument("--strategy", action="append", help="nur diese Strategie (mehrfach moeglich); mit genau einer wird auch die Menge exakt verglichen")
    ap.add_argument("--tick-offset", type=int, default=30, help="Sekunden nach Kerzenschluss bis zum Durchlauf")
    ap.add_argument("--name", default="trady_generalprobe", help="Name der Wegwerf-Datenbanken")
    ap.add_argument("--plan", default="", help="Tage der Stoerfaelle, z. B. outage_day=10,crash_day=110")
    args = ap.parse_args()
    start = to_ms(datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc))
    plan = Plan()
    if args.short:
        plan = Plan(outage_day=2, late_day=3, restart_day=4, db_loss_day=6, backup_day=8, telegram_day=9, pause_day=10,
                    pause_days=2, crash_day=14)
    for item in filter(None, args.plan.split(",")):
        key, value = item.split("=")
        if key not in Plan.__dataclass_fields__ or not key.endswith(("_day", "_days", "_hours")):
            raise SystemExit(f"Unbekannter Eintrag im Plan: {key}")
        setattr(plan, key, float(value) if key.endswith("_day") else int(value))
    rehearsal = Rehearsal(admin_url=args.admin, source_url=args.source, start=start, end=start + args.days * DAY,
                          plan=plan, name=args.name, tick_offset_ms=args.tick_offset * 1000, strategies=args.strategy, log=lambda line: print(line, flush=True))
    result = rehearsal.run()
    Path(args.report).write_text(report_markdown(result))
    print(f"Bericht: {args.report}. Befunde: {len(result.findings)}")
    return 1 if result.findings else 0


if __name__ == "__main__":
    sys.exit(main())
