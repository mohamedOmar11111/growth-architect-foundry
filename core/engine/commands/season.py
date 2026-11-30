"""growth_engine.commands.season — seasonal planning.

One verb:
  plan — season-aware content and budget plan based on upcoming dates

The MENA calendar has clear high-stakes periods: Ramadan, Eid al-Fitr,
Eid al-Adha, White Friday (the regional Black Friday equivalent), Saudi
National Day, UAE National Day. This command checks the current date
against the calendar and recommends preparation timelines with concrete
actions — not generic "prepare early" advice.
"""

from __future__ import annotations

import datetime

from tenant import TenantContext
from utils import append_log
from commands.state import collect_snapshot

MOON = " (expected, moon-dependent)"
HEUR = " (heuristic, test first)"

# (name, start, duration_days, lead_days, advice). Lunar dates are expected
# dates and can shift by a day or two with the moon sighting.
# Last verified 2026-11.
SEASONS = [
    ("White Friday 2026", datetime.date(2026, 11, 27), 4, 21,
     f"GCC peak shopping — budget 2x{HEUR}, creative 3 weeks early, Arabic-first."),
    ("Saudi National Day 2026", datetime.date(2026, 9, 23), 3, 14,
     "KSA-specific — patriotic creative, localized offers, 2-week run."),
    ("UAE National Day 2026", datetime.date(2026, 12, 2), 3, 14,
     "UAE-specific — same pattern as Saudi National Day."),
    ("Ramadan 2027" + MOON, datetime.date(2027, 2, 8), 29, 30,
     "Biggest MENA window — shift to evening/night scheduling, Arabic dialect "
     f"copy, food/gifting angles. Budget +30-50%{HEUR}. Creative 4 weeks early."),
    ("Eid al-Fitr 2027" + MOON, datetime.date(2027, 3, 9), 4, 14,
     "Post-Ramadan gifting spike — urgency creative, delivery cut-off dates."),
    ("Eid al-Adha 2027" + MOON, datetime.date(2027, 5, 16), 4, 14,
     "Gifting + family — similar to Eid al-Fitr but shorter window."),
    ("Saudi National Day 2027", datetime.date(2027, 9, 23), 3, 14,
     "KSA-specific — patriotic creative, localized offers, 2-week run."),
    ("White Friday 2027", datetime.date(2027, 11, 26), 4, 21,
     f"GCC peak shopping — budget 2x{HEUR}, creative 3 weeks early, Arabic-first."),
    ("UAE National Day 2027", datetime.date(2027, 12, 2), 3, 14,
     "UAE-specific — same pattern as Saudi National Day."),
]


def _end(start: datetime.date, duration: int) -> datetime.date:
    """Last day the event runs (inclusive): start + duration - 1."""
    return start + datetime.timedelta(days=duration - 1)


def run(tenant: TenantContext, opts: dict | None = None) -> int:
    snap = collect_snapshot(tenant)
    now = snap["now"]
    today = now.date()

    live = sorted((e for e in SEASONS if _end(e[1], e[2]) >= today), key=lambda e: e[1])
    active = [e for e in live if e[1] <= today]
    upcoming = [e for e in live if e[1] > today]

    lines = [
        f"# {tenant.name} — Seasonal Plan — {now.strftime('%Y-%m-%d')}",
        "",
    ]

    if active:
        lines += ["## 🔴 ACTIVE NOW", ""]
        for name, start, duration, _lead, advice in active:
            age = (today - start).days
            when = "today" if age == 0 else f"started {age} day{'s' if age != 1 else ''} ago"
            lines += [f"### {name}",
                      f"Date: {start} ({when})", f"Runs until: {_end(start, duration)}", advice, ""]

    if upcoming:
        lines += ["## Upcoming Seasons", ""]
        for name, start, _duration, lead, advice in upcoming:
            days_until = (start - today).days
            prep_start = start - datetime.timedelta(days=lead)
            prep_status = "PREP WINDOW OPEN" if today >= prep_start else f"prep starts {prep_start}"
            lines += [
                f"### {name}",
                f"- **Date:** {start} ({days_until} days away)",
                f"- **Lead time:** {lead} days — {prep_status}",
                f"- **Action:** {advice}",
                "",
            ]
            if today >= prep_start:
                lines.append(f"⚠️ **Start now:** {days_until} days left — creative and budget should be ready.")
                lines.append("")
    else:
        last = max(_end(e[1], e[2]) for e in SEASONS)
        lines += [f"No upcoming seasons in the calendar. The calendar only extends to {last}; "
                  "add events to SEASONS in season.py with accurate dates."]

    lines += ["", "---",
              "*Lunar dates are expected, moon-dependent (they shift ~10-11 days earlier each "
              "year and by a day or two with the sighting). Budget uplifts are unsourced "
              "heuristics: test first. Verify before committing budget. Last verified: 2026-11.*"]

    report_path = tenant.reports_dir / f"{now.strftime('%Y-%m-%d-%H')}-season-plan.md"
    full = "\n".join(lines)
    report_path.write_text(full, encoding="utf-8")
    print(full)
    print(f"\n[{tenant.name}] season plan: report written -> {report_path}")
    append_log(tenant.name, "season-plan", "Seasonal plan from kernel state", report_path)
    return 0
