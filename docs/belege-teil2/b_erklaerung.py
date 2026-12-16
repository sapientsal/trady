"""Beleg B: Wie grosszuegig erklaert Rehearsal._explain? Reine Rechnung auf dem Code des Werkzeugs, ohne Kerzen.
Fenster wie im Standardplan eines Jahreslaufs (Plan(), 360 Tage), so wie run()/_scenarios() sie anlegen."""
from trady.apps.rehearsal import DAY, HOUR, Plan, Rehearsal

p = Plan()
start = 1_749_427_200_000            # 2025-06-09 00:00 UTC
r = Rehearsal.__new__(Rehearsal)
at = lambda day: start + int(day * DAY) // HOUR * HOUR
late = at(p.late_day) + 10 * HOUR
r.windows = [
    (at(p.outage_day), at(p.outage_day) + p.outage_hours * HOUR, "Boerse 8 Stunden weg"),
    (late + HOUR, late + HOUR + p.late_minutes * 60_000, "verspaetete Kerze"),
    (at(p.restart_day), at(p.restart_day) + p.restart_hours * HOUR, "Absturz und Neustart"),
    (at(p.db_loss_day), at(p.db_loss_day) + p.db_loss_hours * HOUR, "Datenbank weg"),
    (at(p.pause_day), at(p.pause_day + p.pause_days), "Pause durch einen Menschen"),
]
gestoert = sum(b - a for a, b, _ in r.windows) / HOUR
print(f"Gestoerte Zeit im Jahr: {gestoert:.1f} Stunden von {360 * 24} ({gestoert / (360 * 24):.1%})")
for step, name in ((HOUR, "1h"), (DAY, "1d")):
    for hold_days in (0.5, 2, 10, 30, 60):
        hold = int(hold_days * DAY)
        starts = range(start, start + 360 * DAY - hold, step)
        hit = sum(r._explain(s, s + hold, step) is not None for s in starts)
        print(f"Zeitrahmen {name}, Haltedauer {hold_days:>4} Tage: jede beliebige Abweichung gilt als erklaert bei "
              f"{hit / len(starts):.0%} aller moeglichen Einstiege")
# Beispiel: verspaetete BTC-Stundenkerze (20 Minuten) "erklaert" einen ETH-Tages-Trade mit anderem Preis
e_entry, e_exit = at(p.late_day - 20), at(p.late_day + 15)
print("ETH/EUR 1d, Einstieg Tag 40, Ausstieg Tag 75, Preis weicht ab ->", r._explain(e_entry, e_exit, DAY))
print("XRP/EUR 1h, 2 Stunden nach Ende der Boersenstoerung eroeffnet ->", r._explain(at(p.outage_day) + 9 * HOUR, at(p.outage_day) + 12 * HOUR, HOUR))
