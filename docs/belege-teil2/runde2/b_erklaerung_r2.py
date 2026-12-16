"""Runde 2, Beleg B: dieselbe Rechnung wie docs/belege-teil2/b_erklaerung.py, mit der neuen Regel (_downtime_at).
Fenster wie im Standardplan (Plan(), 360 Tage); die verspaetete Kerze hat kein Fenster mehr."""
from trady.apps.rehearsal import DAY, HOUR, Plan, Rehearsal

p = Plan()
start = 1_749_427_200_000
r = Rehearsal.__new__(Rehearsal)
at = lambda day: start + int(day * DAY) // HOUR * HOUR
r.windows = [
    (at(p.outage_day), at(p.outage_day) + p.outage_hours * HOUR, "Boerse 8 Stunden weg"),
    (at(p.restart_day), at(p.restart_day) + p.restart_hours * HOUR, "Absturz und Neustart"),
    (at(p.db_loss_day), at(p.db_loss_day) + p.db_loss_hours * HOUR, "Datenbank weg"),
    (at(p.pause_day), at(p.pause_day + p.pause_days), "Pause durch einen Menschen"),
]
gestoert = sum(b - a for a, b, _ in r.windows) / HOUR
print(f"Gestoerte Zeit im Jahr: {gestoert:.1f} Stunden von {360 * 24} ({gestoert / (360 * 24):.1%})")
print("Anteil aller moeglichen Einstiege, bei denen die Abweichung als erklaert gilt:")
for step, name in ((HOUR, "1h"), (DAY, "1d")):
    for hold_days in (0.5, 2, 10, 30, 60):
        hold = int(hold_days * DAY)
        starts = range(start, start + 360 * DAY - hold, step)
        n = len(starts)
        price = sum(r._downtime_at([s], 0) is not None for s in starts)                 # anderer Einstiegspreis
        exit_ = sum(r._downtime_at([s + hold], step) is not None for s in starts)       # gleicher Einstieg, anderer Ausstieg
        only = sum(r._downtime_at([s], step) is not None for s in starts)               # Trade fehlt / nur Paper
        print(f"  {name}, Haltedauer {hold_days:>4} Tage: anderer Einstiegspreis {price / n:.1%} | anderer Ausstieg "
              f"{exit_ / n:.1%} | fehlt oder nur Paper (ohne Ablehnung) {only / n:.1%}")
late = at(p.late_day) + 10 * HOUR
e_entry, e_exit = at(p.late_day - 20), at(p.late_day + 15)
print("Beispiel Runde 1: ETH/EUR 1d, Einstieg Tag 40, Ausstieg Tag 75, Preis weicht ab ->",
      r._downtime_at([e_entry], 0), "/ Ausstieg:", r._downtime_at([e_exit, e_exit], DAY))
print("XRP/EUR 1h, 2 Stunden nach Ende der Boersenstoerung eroeffnet, fehlt im Paper ->", r._downtime_at([at(p.outage_day) + 10 * HOUR], HOUR))
print("1d-Einstieg um 00:00 am Tag NACH einem Ausfall 08:00-16:00 des Vortags, nur Paper ->",
      Rehearsal._downtime_at(type("X", (), {"windows": [(start + 8 * HOUR, start + 16 * HOUR, "Boerse 8 Stunden weg")]})(), [start + DAY], DAY))
