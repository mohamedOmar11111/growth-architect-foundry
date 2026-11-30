"""growth_engine.commands.report — the client readout, decision-first.

Deliberately NOT a data dump: the verdict and the decisions needed come
first, evidence after. A report a client can't act on is content, not
reporting.

Output contract:
  1. VERDICT — one line: what changed and what needs a decision
  2. The numbers — signals / tasks / content / spend for the period
  3. Decisions needed — open high-priority work, owner named
  4. Done this period — from log.md, the actual run history
  5. Next up — the cadence that's due

Languages: `en` (default) and `ar` — Arabic is written in MSA with platform
and industry terms kept in English (ROAS, CPA, CTR, Pixel), the way a MENA
media buyer actually talks. `--period week` (default) or `month`.
"""

from __future__ import annotations

import datetime
import sys

from tenant import TenantContext
from utils import append_log
from commands.state import collect_snapshot, operator_name, resolve_target_cpa
from commands import perf, perf_text
from commands.perf_text import ar_count, isolate, rlm_line, rtl_document

PERIOD_DAYS = {"week": 7, "month": 30}

# Known internal names -> Arabic, so the Arabic report carries no English jargon.
NAMES_AR = {"operator": "المشغّل", "manual": "يدوي", "ad-intel": "مراقبة الإعلانات", "meta-ads": "إعلانات ميتا",
            "social-calendar": "جدول النشر", "content-engine": "محرك المحتوى", "creative-brief": "موجز الإبداع",
            "lead-qualify": "تأهيل العملاء المحتملين", "command-chase": "متابعة الأوامر", "ads": "الإعلانات",
            "content": "المحتوى", "seo": "تحسين محركات البحث", "tracking": "التتبع", "sales": "المبيعات", "agent": "الوكيل",
            "report": "التقرير", "audit": "التدقيق", "campaigns-import": "استيراد الحملات", "season-plan": "خطة المواسم",
            "leads-score": "تقييم العملاء المحتملين", "forecast": "التوقعات", "diagnose": "التشخيص",
            "competitive-audit": "تدقيق المنافسين", "campaigns-pull": "سحب الحملات", "campaigns-pause": "إيقاف الحملات",
            "campaigns-optimize": "تحسين الحملات", "campaigns-budget": "ميزانية الحملات"}


def _text_lines(item: dict) -> list[str]:
    """Body lines without blanks and markdown headings ('## Summary' is not a decision)."""
    lines = [ln.strip() for ln in str(item.get("_body") or "").splitlines()]
    return [ln for ln in lines if ln and not ln.startswith("#")]


def _ar_name(value: str) -> str:
    return NAMES_AR.get(str(value), str(value))

STRINGS = {
    "en": {
        "title": "{tenant} — {period} Report — {date}",
        "verdict": "**VERDICT:** {decisions} decision(s) waiting on you this "
                   "{period}, {open_tasks} open task(s), {signals} signal(s) "
                   "still unprocessed. Last engine run: {last_run}.",
        "numbers": "## The Numbers ({days} days)",
        "table_head": "| Metric | Count |",
        "m_signals_written": "Signals written",
        "m_signals_processed": "Signals processed",
        "m_tasks_opened": "Tasks opened",
        "m_tasks_closed": "Tasks closed",
        "m_briefs_drafted": "Content briefs drafted",
        "m_engine_runs": "Engine runs logged",
        "m_ad_spend": "Ad spend (captured report)",
        "decisions": "## Decisions Needed",
        "no_decisions": "Nothing is waiting on a decision — the queue is clean.",
        "done": "## Done This Period",
        "no_done": "No engine runs logged in this period.",
        "next_up": "## Next Up",
        "footer": "*Generated deterministically from this tenant's kernel state — "
                  "counts come from files on disk. Spend figures come from the last "
                  "captured ad-intel report and may not cover the full period.*",
        "owner": "owner",
        "period_label": {"week": "week", "month": "month"},
        "default_operator": "the operator",
        "last_run_never": "never",
        "last_run_days": "{n} day(s) ago",
        "next_up_line": "{operator}: review the decisions above before the next "
                        "cadence run.",
        "pending_ad": "ad-intel (no captured report yet)",
        "pending_social": "social-calendar (briefs exist, no calendar)",
    },
    "ar": {
        "title": "{tenant} - {period} - {date}",
        "verdict": "**الخلاصة:** {decisions} بانتظارك هذا {period}، و{open_tasks} قيد العمل، "
                   "و{signals} دون معالجة.",
        "numbers": "## الأرقام ({days})",
        "table_head": "| المؤشر | العدد |",
        "m_signals_written": "إشارات جديدة",
        "m_signals_processed": "إشارات تمت معالجتها",
        "m_tasks_opened": "مهام جديدة",
        "m_tasks_closed": "مهام مغلقة",
        "m_briefs_drafted": "موجزات محتوى",
        "m_engine_runs": "عمليات تشغيل للمحرك",
        "m_ad_spend": "الإنفاق الإعلاني (من تقرير محفوظ)",
        "decisions": "## قرارات مطلوبة",
        "no_decisions": "لا توجد قرارات معلقة.",
        "done": "## ما تم تشغيله خلال الفترة",
        "no_done": "لا يوجد تشغيل مسجل خلال هذه الفترة.",
        "next_up": "## الخطوة التالية",
        "footer": "*أُنشئ هذا التقرير آليًا من حالة المحرك، والأرقام مأخوذة من ملفات "
                  "على القرص. أرقام الإنفاق من آخر تقرير لمراقبة الإعلانات محفوظ وقد لا تغطي "
                  "الفترة كاملة.*",
        "owner": "المسؤول",
        "period_label": {"week": "الأسبوع", "month": "الشهر"},
        "title_period": {"week": "التقرير الأسبوعي", "month": "التقرير الشهري"},
        "default_operator": "المشغّل",
        "last_run_never": "لم يُشغَّل بعد",
        "last_run_days": "منذ {n}",
        "last_run_today": "اليوم",
        "next_up_line": "{operator}: راجع القرارات أعلاه قبل دورة التشغيل القادمة.",
        "pending_ad": "مراقبة الإعلانات (لا يوجد تقرير محفوظ بعد)",
        "pending_social": "جدول النشر (توجد موجزات لكن لا يوجد جدول)",
        "operator_head": "## للمشغّل فقط (احذف هذا القسم قبل الإرسال)",
        "last_run": "آخر تشغيل للمحرك: {last_run}.",
        "refs": "مراجع القرارات: {refs}",
    },
}


def _count_in_period(items: list[dict], date_key: str, cutoff: datetime.date) -> int:
    count = 0
    for item in items:
        raw = item.get(date_key)
        try:
            when = datetime.datetime.strptime(str(raw), "%Y-%m-%d")
        except (TypeError, ValueError):
            continue
        if when.date() >= cutoff:
            count += 1
    return count


def build_report_data(snap: dict, days: int, lang: str = "en") -> dict:
    cutoff = (snap["now"] - datetime.timedelta(days=days)).date()
    entries = [e for e in snap["log_entries"] if e["when"].date() >= cutoff]
    opened = _count_in_period(snap["tasks"], "date", cutoff)

    closed = 0
    for task in snap["done_tasks"]:
        try:
            when = datetime.datetime.strptime(str(task.get("date")), "%Y-%m-%d")
        except (TypeError, ValueError):
            continue
        if when.date() >= cutoff:
            closed += 1

    content_dir = snap["tenant"].root / "02_Content"
    briefs = 0
    if content_dir.exists():
        for path in content_dir.glob("*brief*.md"):
            if datetime.datetime.fromtimestamp(path.stat().st_mtime).date() >= cutoff:
                briefs += 1

    decisions = []
    for sig in snap["high_unprocessed"]:
        body_lines = _text_lines(sig)
        decisions.append({
            "what": (isolate(body_lines[0][:120]) if lang == "ar" else body_lines[0][:120]) if body_lines else sig["_path"].name,
            "owner": _ar_name(sig.get("source", "operator")) if lang == "ar" else sig.get("source", "operator"),
            "ref": sig["_path"].name,
        })
    for task in snap["open_tasks"]:
        if task.get("priority") == "high":
            body_lines = _text_lines(task)
            first = body_lines[0][:100] if body_lines else task["_path"].name
            domain = task.get("domain", "manual")
            decisions.append({
                "what": f"مهمة ({_ar_name(domain)}): {isolate(first)}" if lang == "ar" else f"Task: {domain} — {first}",
                "owner": _ar_name(task.get("owner", "operator")) if lang == "ar" else str(task.get("owner", "operator")),
                "ref": task["_path"].name,
            })

    linked = [s for s in snap["signals"] if s.get("linked-task", "none") != "none"]
    ad = snap["ad_report"]
    return {
        "entries": entries,
        "signals_written": _count_in_period(snap["signals"], "date", cutoff),
        "signals_processed": _count_in_period(linked, "date", cutoff),
        "tasks_opened": opened,
        "tasks_closed": closed,
        "briefs": briefs,
        "engine_runs": len(entries),
        "ad_spend": ad["totals"]["cost"] if ad else None,
        "currency": ad.get("currency") if ad else None,
        "decisions": decisions,
    }


def _ar_last_run(snap: dict, s: dict) -> str:
    last_entry = max((e["when"] for e in snap["log_entries"]), default=None)
    if not last_entry:
        return s["last_run_never"]
    n = (snap["now"] - last_entry).days
    return s["last_run_today"] if n == 0 else s["last_run_days"].format(n=ar_count(n, "يوم", "gen"))


def _format_report_ar(tenant: TenantContext, snap: dict, data: dict, period: str, days: int) -> str:
    """Arabic client report. Engine internals (processed signals, runs, briefs, refs) go to the operator block."""
    s = STRINGS["ar"]
    operator = operator_name(tenant) or s["default_operator"]
    decisions = data["decisions"]
    spend = data["ad_spend"]
    lines = [
        f"# {isolate(tenant.name)} - {s['title_period'][period]} - {snap['now'].strftime('%Y-%m-%d')}", "",
        s["verdict"].format(decisions=ar_count(len(decisions), "قرار"), period=s["period_label"][period],
                            open_tasks=ar_count(len(snap["open_tasks"]), "مهمة"),
                            signals=ar_count(len(snap["unprocessed"]), "إشارة")), "",
        s["numbers"].format(days=ar_count(days, "يوم")), s["table_head"], "|---|---|",
    ]
    for key, value in (("m_signals_written", data["signals_written"]), ("m_tasks_opened", data["tasks_opened"]),
                       ("m_tasks_closed", data["tasks_closed"])):
        lines.append(f"| {s[key]} | {value} |")
    money = perf_text._money(spend, data["currency"], "ar") if spend is not None else "-"
    lines.append(f"| {s['m_ad_spend']} | {money} |")

    lines += ["", s["decisions"]]
    lines += ([f"- {d['what']} - {s['owner']}: {d['owner']}" for d in decisions[:8]] if decisions else [s["no_decisions"]])
    pending = [f"- {s['pending_ad']}"] if not snap["ad_report"] else []
    if snap["content"]["briefs"] and not snap["content"]["calendar"]:
        pending.append(f"- {s['pending_social']}")
    lines += ["", "---", s["footer"], "", s["operator_head"],
              "- " + s["next_up_line"].format(operator=operator), *pending,
              "- " + s["last_run"].format(last_run=_ar_last_run(snap, s)),
              f"- {s['m_signals_processed']}: {data['signals_processed']}", f"- {s['m_briefs_drafted']}: {data['briefs']}",
              f"- {s['m_engine_runs']}: {data['engine_runs']}"]
    if decisions:
        lines.append("- " + s["refs"].format(refs="، ".join(f"`{d['ref']}`" for d in decisions[:8])))
    lines += [f"- {e['when'].strftime('%Y-%m-%d %H:%M')} · {isolate(_ar_name(e['loop']))}" for e in data["entries"]] or [f"- {s['no_done']}"]
    return rtl_document(lines)


def format_report(tenant: TenantContext, snap: dict, data: dict,
                  lang: str, period: str, days: int) -> str:
    if lang == "ar":
        return _format_report_ar(tenant, snap, data, period, days)
    s = STRINGS[lang]
    operator = operator_name(tenant) or s["default_operator"]
    period_label = s["period_label"][period]
    last_entry = max((e["when"] for e in snap["log_entries"]), default=None)
    last_run = (
        s["last_run_days"].format(n=(snap["now"] - last_entry).days)
        if last_entry else s["last_run_never"]
    )

    lines = [
        s["title"].format(tenant=tenant.name, period=period_label,
                          date=snap["now"].strftime("%Y-%m-%d")),
        "",
        s["verdict"].format(
            decisions=len(data["decisions"]), period=period_label,
            open_tasks=len(snap["open_tasks"]), signals=len(snap["unprocessed"]),
            last_run=last_run,
        ),
        "",
        s["numbers"].format(days=days),
        s["table_head"],
        "|---|---|",
    ]
    rows = [
        ("m_signals_written", data["signals_written"]),
        ("m_signals_processed", data["signals_processed"]),
        ("m_tasks_opened", data["tasks_opened"]),
        ("m_tasks_closed", data["tasks_closed"]),
        ("m_briefs_drafted", data["briefs"]),
        ("m_engine_runs", data["engine_runs"]),
    ]
    for key, value in rows:
        lines.append(f"| {s[key]} | {value} |")
    spend = data["ad_spend"]
    lines.append(f"| {s['m_ad_spend']} | {spend:.2f} |" if spend is not None
                 else f"| {s['m_ad_spend']} | — |")

    lines += ["", s["decisions"]]
    if data["decisions"]:
        for d in data["decisions"][:8]:
            lines.append(f"- {d['what']} — {s['owner']}: {d['owner']} (`{d['ref']}`)")
    else:
        lines.append(s["no_decisions"])

    lines += ["", s["done"]]
    if data["entries"]:
        for e in data["entries"]:
            lines.append(f"- {e['when'].strftime('%Y-%m-%d %H:%M')} · {e['loop']}")
    else:
        lines.append(s["no_done"])

    lines += ["", s["next_up"],
              "- " + s["next_up_line"].format(operator=operator)]
    pending_loops = []
    if not snap["ad_report"]:
        pending_loops.append(s["pending_ad"])
    if snap["content"]["briefs"] and not snap["content"]["calendar"]:
        pending_loops.append(s["pending_social"])
    for loop in pending_loops:
        lines.append(f"- {loop}")

    lines += ["", "---", s["footer"]]
    return "\n".join(lines)


def format_whatsapp_report(tenant: TenantContext, snap: dict, data: dict,
                           lang: str, period: str, days: int) -> str:
    s = STRINGS[lang]
    period_label = s["period_label"][period]
    date_str = snap["now"].strftime("%Y-%m-%d")
    spend = data["ad_spend"]
    spend_str = f"{spend:,.2f}" if spend is not None else "—"

    if lang == "ar":
        money = perf_text._money(spend, data["currency"], "ar") if spend is not None else "-"
        decisions = data["decisions"]
        lines = [
            f"*ملخص الأداء - {isolate(tenant.name)}* ({period_label} · {date_str})",
            "",
            f"📌 *الخلاصة:* {ar_count(len(decisions), 'قرار')} بانتظار الاعتماد | "
            f"{ar_count(len(snap['open_tasks']), 'مهمة')} قيد العمل | "
            f"{ar_count(len(snap['unprocessed']), 'إشارة')} دون معالجة",
            "",
            f"*الأرقام ({ar_count(days, 'يوم')}):*",
            f"• الإنفاق الإعلاني: {money}",
            f"• المهام المنجزة: {data['tasks_closed']}/{data['tasks_opened']}",
            "",
            "*قرارات تحتاج موافقتك (رد بـ OK للاعتماد):*",
        ]
        lines += ([f"{i}. {d['what']}" for i, d in enumerate(decisions[:5], 1)] if decisions
                  else [f"• {STRINGS['ar']['no_decisions']}"])
        return "\n".join(rlm_line(x) for x in lines)
    lines = [
        f"*{tenant.name} — {period_label.title()} Executive Digest* ({date_str})",
        "",
        f"📌 *VERDICT:* {len(data['decisions'])} decision(s) waiting on you | "
        f"{len(snap['open_tasks'])} open task(s) | {len(snap['unprocessed'])} unprocessed signal(s)",
        "",
        f"*The Numbers ({days}d):*",
        f"• Ad Spend: {spend_str}",
        f"• Signals Processed: {data['signals_processed']}/{data['signals_written']}",
        f"• Tasks Closed: {data['tasks_closed']}/{data['tasks_opened']}",
        f"• Content Briefs: {data['briefs']}",
        "",
        "*Decisions Needed (Reply OK to approve):*",
    ]
    if data["decisions"]:
        for i, d in enumerate(data["decisions"][:5], 1):
            lines.append(f"{i}. {d['what']}")
    else:
        lines.append("• Queue is clean — no pending decisions.")
    return "\n".join(lines)


def _run_csv(tenant: TenantContext, opts: dict, snap: dict, lang: str, fmt: str) -> int:
    """CSV mode: a client-facing performance readout from the imported export, not the operator queue."""
    ad = snap["ad_report"]
    if not ad["totals_trusted"]:
        report = f"# {tenant.name}\n\n{perf_text.untrusted_text(ad, lang)}\n"
        suffix = f"-report-{lang}-whatsapp.txt" if fmt == "whatsapp" else f"-report-{lang}.md"
        report_path = tenant.reports_dir / f"{snap['now'].strftime('%Y-%m-%d-%H')}{suffix}"
        report_path.write_text(report, encoding="utf-8")
        print(report)
        print(f"\n[{tenant.name}] report: written -> {report_path} — NOT SCORED, import untrusted.")
        append_log(tenant.name, "report", "CSV report NOT SCORED: import untrusted", report_path)
        return 0
    analysis = perf.analyse_report(ad, resolve_target_cpa(tenant, opts))
    date = snap["now"].strftime("%Y-%m-%d")
    if fmt == "whatsapp":
        report, suffix = perf_text.format_whatsapp(tenant.name, date, analysis, ad["currency"], lang), f"-report-{lang}-whatsapp.txt"
    else:
        report, suffix = perf_text.format_report(tenant.name, date, analysis, ad["currency"], lang, ad["conversions_basis"]), f"-report-{lang}.md"
    report_path = tenant.reports_dir / f"{snap['now'].strftime('%Y-%m-%d-%H')}{suffix}"
    report_path.write_text(report, encoding="utf-8")
    print(report)
    print(f"\n[{tenant.name}] report: written -> {report_path} — DRAFT, needs operator review before it goes to the client.")
    append_log(tenant.name, "report", f"CSV performance report generated ({lang})", report_path)
    return 0


def run(tenant: TenantContext, opts: dict | None = None) -> int:
    opts = opts or {}
    lang = str(opts.get("lang") or "en").lower()
    if lang not in STRINGS:
        print(f"ERROR: unsupported --lang '{lang}' — use 'en' or 'ar'.")
        return 1
    period = str(opts.get("period") or "week").lower()
    days = PERIOD_DAYS.get(period)
    if days is None:
        print(f"ERROR: unsupported --period '{period}' — use 'week' or 'month'.")
        return 1
    fmt = str(opts.get("format") or "markdown").lower()
    if fmt not in ("markdown", "md", "whatsapp"):
        print(f"ERROR: unsupported --format '{fmt}' — use 'markdown' or 'whatsapp'.", file=sys.stderr)
        return 2

    snap = collect_snapshot(tenant)
    if snap["csv_mode"]:
        return _run_csv(tenant, opts, snap, lang, fmt)
    data = build_report_data(snap, days, lang)
    if fmt == "whatsapp":
        report = format_whatsapp_report(tenant, snap, data, lang, period, days)
        suffix = f"-report-{period}-{lang}-whatsapp.txt"
    else:
        report = format_report(tenant, snap, data, lang, period, days)
        suffix = f"-report-{period}-{lang}.md"

    report_path = tenant.reports_dir / f"{snap['now'].strftime('%Y-%m-%d-%H')}{suffix}"
    report_path.write_text(report, encoding="utf-8")

    print(report)
    print(f"\n[{tenant.name}] report: written -> {report_path} — "
          "DRAFT, needs operator review before it goes to the client.")
    append_log(tenant.name, "report",
               f"{period} report generated ({lang}) with "
               f"{len(data['decisions'])} decision(s) pending",
               report_path)
    return 0
