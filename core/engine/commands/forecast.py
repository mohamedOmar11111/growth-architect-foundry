"""growth_engine.commands.forecast — budget and performance projections.

One verb:
  project — forward-looking budget projections based on current data

All projections are estimates with stated assumptions (core rule 9). This
command reads the latest ad-intel report and extrapolates trends — never
guarantees, always labeled.
"""

from __future__ import annotations

import datetime
import re

from tenant import TenantContext
from utils import append_log
from commands.state import collect_snapshot


MONTH_DAYS = 30
# "--days N" requires foundry.py parser flag added by slice G (opts['days'] is honoured now).
NO_PERIOD_MSG = ("Cannot forecast: the report period is unknown. "
                 "Re-import with a dated export or pass --days N.")
LIVE_PULL_DAYS = 7  # live pulls query LAST_7_DAYS


def _report_days(ad: dict, opts: dict) -> int | None:
    """Days the report covers: explicit opts['days'], else the dated period,
    else 7 for a live pull; None when unknowable. ponytail: --days is not
    wired in foundry.py's arg parser, so only opts['days'] works for now."""
    explicit = opts.get("days")
    if explicit is not None:
        try:
            n = int(float(explicit))
        except (TypeError, ValueError):
            return None
        return n if n >= 1 else None
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2}) to (\d{4}-\d{2}-\d{2})", ad.get("period") or "")
    if m:
        try:
            a, b = (datetime.date.fromisoformat(x) for x in m.groups())
        except ValueError:
            return None
        return (b - a).days + 1 if b >= a else None
    recorded = ad.get("period_days")
    if recorded is not None:
        return recorded if isinstance(recorded, int) and recorded >= 1 else None
    return LIVE_PULL_DAYS if ad.get("source") == "live" else None


def run(tenant: TenantContext, opts: dict | None = None) -> int:
    opts = opts or {}
    snap = collect_snapshot(tenant)
    now = snap["now"]
    ad = snap["ad_report"]

    if ad is None:
        output = (
            f"# {tenant.name} — Forecast — {now.strftime('%Y-%m-%d %H:%M')}\n\n"
            "No ad-intel report captured yet — projections require real spend data.\n\n"
            "**Next step:** run `foundry campaigns list --client " + tenant.name + "` "
            "once ad-intel has pulled live data."
        )
        print(output)
        return 0

    days = _report_days(ad, opts)
    if days is None:
        print(f"# {tenant.name} — Forecast — {now.strftime('%Y-%m-%d %H:%M')}\n\n{NO_PERIOD_MSG}")
        return 0

    totals = ad["totals"]
    rows = ad["rows"]
    total_spend = totals["cost"]
    total_conv = totals["conversions"]
    cpa = totals["cpa"]

    scale = MONTH_DAYS / days
    monthly_spend = total_spend * scale
    monthly_conv = total_conv * scale

    target_cpa = snap["config"]["target_cpa"]

    lines = [
        f"# {tenant.name} — Forecast — {now.strftime('%Y-%m-%d %H:%M')}",
        "",
        f"**These are extrapolations from the {days} days of captured data, "
        "not guarantees.** Actual results will differ — seasonality, creative "
        "fatigue, budget changes, and market shifts all move numbers. Use these "
        "as a baseline to reason from, not a target to hit.",
        "",
        "## Current Trajectory (from captured report)",
        f"- **Period covered:** {days} days",
        f"- **Spend in period:** {total_spend:,.2f}",
        f"- **Conversions in period:** {total_conv:,.0f}",
        f"- **Observed CPA:** {cpa:.2f}" if cpa else "- **Observed CPA:** n/a (no conversions)",
        f"- **Campaigns active:** {len(rows)}",
        "",
        f"## Monthly Projection (if current pace holds; x{MONTH_DAYS}/{days})",
        f"- **Monthly spend:** ~{monthly_spend:,.2f}",
        f"- **Monthly conversions:** ~{monthly_conv:,.0f}",
        f"- **Monthly CPA:** ~{cpa:.2f}" if cpa else "- **Monthly CPA:** n/a",
    ]

    if target_cpa:
        target_cpa_f = float(target_cpa)
        lines += [
            "",
            "## vs Target CPA",
            f"- **Target CPA:** {target_cpa_f:.2f}",
            f"- **Observed CPA:** {cpa:.2f}" if cpa else "- **Observed CPA:** n/a",
        ]
        if cpa:
            ratio = cpa / target_cpa_f
            if ratio <= 1.0:
                lines.append(f"- **Status:** ✅ CPA is at target ({ratio:.2f}x) — room to scale.")
            elif ratio <= 1.2:
                lines.append(f"- **Status:** ⚠️ CPA is {ratio:.2f}x target — within tolerance but watch it.")
            else:
                lines.append(f"- **Status:** 🔴 CPA is {ratio:.2f}x target — cut waste before scaling.")

    lines += [
        "",
        "## Honest Limits",
        "- Projections assume no budget changes, no creative fatigue, no seasonality.",
        f"- {days} days is a short window — confidence grows with 30+ days of data.",
        "- Every number here is an estimate. Verify with `calc.py` before committing budget.",
    ]

    opts.setdefault("_extra", {})["_data"] = {
        "period_days": days,
        "period_spend": total_spend,
        "period_conversions": total_conv,
        "monthly_spend": monthly_spend,
        "monthly_conversions": monthly_conv,
        "observed_cpa": cpa,
        "target_cpa": float(target_cpa) if target_cpa else None,
        "campaigns_active": len(rows),
    }

    report_path = tenant.reports_dir / f"{now.strftime('%Y-%m-%d-%H')}-forecast.md"
    full = "\n".join(lines)
    report_path.write_text(full, encoding="utf-8")
    print(full)
    print(f"\n[{tenant.name}] forecast: report written -> {report_path}")
    append_log(tenant.name, "forecast", "Budget forecast from captured data", report_path)
    return 0