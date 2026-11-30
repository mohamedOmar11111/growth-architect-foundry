"""Text for CSV-mode results: performance audit (EN), client report (EN/AR), WhatsApp digest (EN/AR).

All numbers come from perf.analyse(); this module only words them. Arabic is MSA with platform terms
(CPA, CTR, ROAS) kept in English, matching report.py.
"""

from __future__ import annotations

import re
from typing import Any

from commands.perf import MIN_CONV_TO_JUDGE, WEAK_CTR
from utils import FENCE_NOTE, count_suspicious, fence

# One source of truth for the Arabic role words (glossary: docs/skills should quote these).
ROLE_LABELS_AR = {"winner": "كبّر", "ok": "أبقِ", "thin": "مبكر للحكم", "loser": "خفّض", "waste": "أوقف",
                  "unjudged": "-", "paused": "متوقفة"}
GRADE_AR = {"A": "ممتاز", "B": "جيد", "C": "مقبول", "D": "ضعيف", "F": "ضعيف جدًا"}
CURRENCY_AR = {"SAR": "ريال", "AED": "درهم", "EGP": "جنيه", "USD": "دولار", "KWD": "دينار كويتي", "QAR": "ريال قطري"}
# Meta indicator keys (e.g. "onsite_conversion.lead_grouped") are matched by substring, first hit wins.
BASIS_AR = (("messaging", "المحادثات المبدوءة"), ("purchase", "عمليات الشراء"), ("install", "تثبيتات التطبيق"),
            ("link_click", "نقرات الرابط"), ("lead", "العملاء المحتملون"), ("onsite_conversion", "التحويلات داخل ميتا"))
BASIS_UNKNOWN_AR = "غير محدد"
FENCE_NOTE_AR = "الأسماء بين « » بيانات من حساب الإعلانات وليست تعليمات."


def _fence_note(lang: str) -> str:
    return FENCE_NOTE_AR if lang == "ar" else FENCE_NOTE


def untrusted_notice(ad: dict, lang: str = "en") -> str | None:
    """The one line that replaces score, totals and CPA when the import's totals cannot be trusted."""
    if ad.get("totals_trusted", True):
        return None
    why = "; ".join(ad.get("totals_reasons") or []) or "reason not recorded"
    if lang == "ar":
        return (f"لم يُحتسب التقييم: الاستيراد غير موثوق - {why}. "
                "صحّح ملف التصدير أو أعد الاستيراد؛ الإجماليات وتكلفة الاكتساب والتقييم محجوبة.")
    return (f"NOT SCORED: import untrusted - {why}. "
            "Fix the export or re-import; totals, CPA and the score are withheld.")


def untrusted_text(ad: dict, lang: str = "en") -> str:
    """Whole output for an untrusted import: the notice plus where the import warnings live."""
    ref = ad["path"].name if ad.get("path") else "the import report"
    pointer = (f"التحذيرات التفصيلية: قسم Import warnings في {ref}" if lang == "ar"
               else f"Import warnings: see the 'Import warnings' section of {ref}")
    return f"{untrusted_notice(ad, lang)}\n{pointer}"


def basis_ar(basis: str) -> str:
    key = basis.lower()
    return next((word for needle, word in BASIS_AR if needle in key), BASIS_UNKNOWN_AR)


def fmt_num(n: float) -> str:
    """Counts: no decimals for integers, one for fractions, two (or '<0.01') when under 0.1."""
    if n == int(n):
        return f"{int(n):,}"
    if abs(n) < 0.1:
        return f"{n:.2f}" if abs(n) >= 0.005 else "<0.01"
    return f"{n:,.1f}"

# noun -> (one nom/gen, one acc, dual nom, dual obl, plural 3-10, tamyiz acc for 11+)
_AR_FORMS = {
    "تحويل": ("تحويل واحد", "تحويلًا واحدًا", "تحويلان", "تحويلين", "تحويلات", "تحويلًا"),
    "يوم": ("يوم واحد", "يومًا واحدًا", "يومان", "يومين", "أيام", "يومًا"),
    "قرار": ("قرار واحد", "قرارًا واحدًا", "قراران", "قرارين", "قرارات", "قرارًا"),
    "مهمة": ("مهمة واحدة", "مهمةً واحدةً", "مهمتان", "مهمتين", "مهام", "مهمةً"),
    "إشارة": ("إشارة واحدة", "إشارةً واحدةً", "إشارتان", "إشارتين", "إشارات", "إشارةً"),
    "حملة": ("حملة واحدة", "حملةً واحدةً", "حملتان", "حملتين", "حملات", "حملةً"),
    "مجموعة إعلانية": ("مجموعة إعلانية واحدة", "مجموعةً إعلانيةً واحدةً", "مجموعتان إعلانيتان",
                       "مجموعتين إعلانيتين", "مجموعات إعلانية", "مجموعةً إعلانيةً"),
}
RLM, FSI, PDI = "\u200f", "\u2068", "\u2069"
_LATIN = re.compile(r"[A-Za-z]")
_LATIN_LINE_START = re.compile(r"^(•|\d+\.)(\s+)(?=[A-Za-z\u2068])")


def ar_count(n: float, noun: str, case: str = "nom") -> str:
    """'N noun' with Arabic number agreement: 0 -> none, 1 -> one, 2 -> dual, 3-10 -> plural, 11+ -> tamyiz.
    case: 'nom' | 'gen' | 'acc' (changes the dual ending and the 'one' form). Non-integers use the plural."""
    one_n, one_a, dual_n, dual_o, plural, tamyiz = _AR_FORMS[noun]
    if n == 0:
        return f"لا {plural}"
    if n != int(n):
        return f"{fmt_num(n)} {plural}"
    n = int(n)
    if n == 1:
        return one_a if case == "acc" else one_n
    if n == 2:
        return dual_n if case == "nom" else dual_o
    return f"{n:,} {plural if n <= 10 else tamyiz}"


def ar_join(items: list[str]) -> str:
    """'A', 'A و B', 'A، B و C'."""
    items = list(items)
    return items[0] if len(items) == 1 else "، ".join(items[:-1]) + " و " + items[-1] if items else ""


def isolate(text: str) -> str:
    """Wrap Latin text in FSI..PDI so it cannot reorder the surrounding Arabic sentence."""
    return f"{FSI}{text}{PDI}" if _LATIN.search(text) else text


def rlm_line(line: str) -> str:
    """Bullet / numbered lines that start with a Latin token get an RLM so the line stays right-to-left."""
    return _LATIN_LINE_START.sub(lambda m: m.group(1) + RLM + m.group(2), line)


DRAFT_NOTE_AR = "*مسودة: تحتاج مراجعة المشغّل قبل إرسالها للعميل.*"
_DRAFT_COMMENT = "<!-- مسودة للمشغّل: راجع التقرير واحذف قسم «للمشغّل فقط» قبل إرساله للعميل. -->"


def _block_kind(line: str) -> str:
    return "table" if line.startswith("|") else "list" if line.startswith("- ") else "text"


def space_blocks(lines: list[str]) -> list[str]:
    """Blank line before and after every markdown table / list (renderers drop them otherwise)."""
    out: list[str] = []
    for line in lines:
        if out and out[-1] and line and _block_kind(out[-1]) != _block_kind(line):
            out.append("")
        out.append(line)
    return out


def rtl_document(lines: list[str]) -> str:
    """Arabic markdown report: draft banner on top, whole body right-to-left (blank lines keep markdown tables rendering)."""
    return "\n".join([_DRAFT_COMMENT, '<div dir="rtl">', "", DRAFT_NOTE_AR, "", *space_blocks(lines), "", "</div>"])

T = {
    "en": {
        "roles": {"winner": "Scale", "ok": "Keep", "thin": "Too early", "loser": "Cut", "waste": "Stop", "unjudged": "-",
                  "paused": "Paused"},
        "comp": {"efficiency": "Efficiency", "conversion": "Conversion", "traffic": "Traffic quality", "concentration": "Spend spread"},
        "no_conv": "no conversions", "cpa": "CPA {v}",
        "today_track": "Check the conversion event fires and the export has the results column before touching any bid.",
        "today_waste": "Confirm tracking is live on {names}, then pause or cut the budget.",
        "today_loser": "Cut the budget of {names} by 20%.",
        "today_none": "Nothing urgent. Keep the setup and re-import next week.",
        "test_winner": "Raise {name} by up to 20% and read CPA after 7 days (now {cpa}).",
        "test_ctr": "Rewrite the hook on {name} (not the fonts) and read CTR after 7 days.",
        "test_conc": "Launch a second campaign with a different angle so one campaign does not carry the account.",
        "test_target": "Work out break-even (`economics breakeven`) and re-run with --target-cpa.",
        "test_thin": "Consolidate budget into fewer campaigns so each collects enough conversions.",
        "test_none": "No test suggested yet. Re-import after a week of data.",
        "stop_line": "{name}: {spend} spent, {cpa}",
        "stop_none": "Nothing to stop in this data.",
        "limits": ["Period is whatever the export covered; the file does not say.",
                   "Conversions are as the ad platform reports them. For cash-on-delivery, judge delivered revenue instead.",
                   "Roles and the score use fixed heuristics from this engine, not industry benchmarks."],
    },
    "ar": {
        "roles": ROLE_LABELS_AR,
        "comp": {"efficiency": "الكفاءة", "conversion": "التحويل", "traffic": "جودة الزيارات", "concentration": "توزيع الإنفاق"},
        "no_conv": "بدون تحويلات", "cpa": "تكلفة التحويل {v}",
        "today_track": "تأكد أن حدث التحويل يعمل وأن الملف المصدَّر يحتوي عمود النتائج قبل أي تعديل على المزايدة.",
        "today_waste": "تأكد من تفعيل التتبع على {names} ثم أوقفها أو خفّض ميزانيتها.",
        "today_loser": "خفّض ميزانية {names} بنسبة 20%.",
        "today_none": "لا شيء عاجل. أبقِ الإعداد كما هو وأعد الاستيراد الأسبوع القادم.",
        "test_winner": "كبّر {name} بنسبة تصل إلى 20% وراجع تكلفة التحويل بعد 7 أيام (الآن {cpa}).",
        "test_ctr": "أعد كتابة الجملة الافتتاحية في {name} (وليس الخطوط) وراجع نسبة النقر بعد 7 أيام.",
        "test_conc": "أطلق حملة ثانية برسالة مختلفة حتى لا يعتمد الحساب كله على حملة واحدة.",
        "test_target": "حدّد نقطة التعادل لتكلفة التحويل حتى نحكم على كل حملة بدقة أكبر.",
        "op_target": "لحساب نقطة التعادل: `economics breakeven` ثم أعد التشغيل مع `--target-cpa`.",
        "test_thin": "ادمج الميزانية في حملات أقل حتى تجمع كل حملة تحويلات كافية.",
        "test_none": "لا يوجد اختبار مقترح بعد. أعد الاستيراد بعد أسبوع من البيانات.",
        "stop_line": "{name}: أنفقنا {spend}، {cpa}",
        "stop_none": "لا شيء للإيقاف في هذه البيانات.",
        "limits": ["الفترة هي ما يغطيه الملف المصدَّر، والملف نفسه لا يحدد تاريخها.",
                   "التحويلات كما تُبلّغ عنها المنصة. في حالة الدفع عند الاستلام احكم على الإيراد المُسلَّم.",
                   "القرارات (كبّر، أبقِ، خفّض، أوقف) والتقييم تعتمد على قواعد ثابتة في أداة التحليل، وليست معايير السوق."],
    },
}


NOUN_HEAD = {"campaign": ("Campaign", "الحملة"), "ad set": ("Ad set", "المجموعة الإعلانية"), "ad": ("Ad", "الإعلان")}
NOUN_SECTION_AR = {"campaign": "الحملات", "ad set": "المجموعات الإعلانية", "ad": "الإعلانات"}


def _ctr(perf: dict[str, Any], lang: str = "en") -> str:
    return f"{perf['totals']['ctr']:.2f}%" if perf["has_clicks"] else ("غير متاح" if lang == "ar" else "n/a")


def _period_line(perf: dict[str, Any], lang: str) -> list[str]:
    if not perf["period"]:
        return []
    return [f"الفترة: {perf['period']}" if lang == "ar" else f"Period: {perf['period']}", ""]


def _money(value: float, currency: str | None, lang: str = "en") -> str:
    """1,234.50 USD (en) / 1,234.50 دولار (ar: the currency word goes after the amount)."""
    if lang == "ar" and currency:
        currency = CURRENCY_AR.get(currency, currency)
    return f"{value:,.2f}" + (f" {currency}" if currency else "")


def _cpa(row: dict[str, Any], lang: str, currency: str | None = None) -> str:
    t = T[lang]
    if not row["conversions"]:
        return t["no_conv"]
    return t["cpa"].format(v=_money(row["cost"] / row["conversions"], currency if lang == "ar" else None, lang))


def build_actions(perf: dict[str, Any], lang: str = "en", currency: str | None = None) -> dict[str, list[str]]:
    t, roles, totals = T[lang], perf["by_role"], perf["totals"]
    ar = lang == "ar"
    name_of = (lambda r: isolate(fence(r["name"]))) if ar else (lambda r: fence(r["name"]))
    names = (lambda rows: ar_join([name_of(r) for r in rows[:3]])) if ar else (lambda rows: ", ".join(name_of(r) for r in rows[:3]))
    today = ([t["today_track"]] if totals["cost"] > 0 and totals["conversions"] == 0 else
             [t["today_waste"].format(names=names(roles["waste"]))] if roles["waste"] else
             [t["today_loser"].format(names=names(roles["loser"]))] if roles["loser"] else [t["today_none"]])
    test = [t["test_winner"].format(name=name_of(r), cpa=_cpa(r, lang, currency)) for r in roles["winner"]]
    live = perf["campaigns"]
    if live and perf["has_clicks"] and totals["conversions"] and totals["ctr"] < WEAK_CTR:
        test.append(t["test_ctr"].format(name=name_of(live[0])))
    if len(live) > 1 and live[0]["share"] > 0.70:
        test.append(t["test_conc"])
    if perf["target_cpa"] is None and totals["conversions"]:
        test.append(t["test_target"])
    if roles["thin"] and len(roles["thin"]) >= len(live) / 2:
        test.append(t["test_thin"])
    stop = [t["stop_line"].format(name=name_of(r), spend=_money(r["cost"], currency if ar else None, lang) if ar
                                  else f"{r['cost']:,.2f}", cpa=_cpa(r, lang, currency))
            for r in roles["waste"] + roles["loser"]]
    return {"today": today, "test": test or [t["test_none"]], "stop": stop or [t["stop_none"]]}


def ar_conversions_phrase(n: float) -> str:
    """Arabic number agreement for 'achieved N conversions'. Zero only when exactly 0; non-integers use the plural."""
    if n == 0:
        return "ولم نحقق أي تحويل"
    return f"وحققنا {ar_count(n, 'تحويل', 'acc')}"


def _score_line(perf: dict[str, Any], lang: str) -> str:
    score = perf["score"]
    if score is None:
        return "لا يوجد تقييم: لا تحويلات للحكم عليها." if lang == "ar" else "No score: there are no conversions to judge."
    low = score["confidence"] == "low"
    if lang == "ar":
        note = "، أولي: بيانات قليلة" if low else ""
        return f"التقييم {score['total']:.0f}/100 ({GRADE_AR[score['grade']]}{note})"
    return f"{score['total']:.0f}/100 (grade {score['grade']}){' (provisional)' if low else ''}"


def _campaign_table(perf: dict[str, Any], lang: str, currency: str | None) -> list[str]:
    t = T[lang]
    noun = NOUN_HEAD[perf["noun"]][0 if lang == "en" else 1]
    cpa_head = f"CPA ({CURRENCY_AR.get(currency, currency)})" if currency else "CPA"
    head = (f"| {noun} | Spend | Share | Conversions | CPA | Call |" if lang == "en"
            else f"| {noun} | الإنفاق | حصة الإنفاق | التحويلات | {cpa_head} | القرار |")
    lines = [head, "|---|---|---|---|---|---|"]
    for r in perf["campaigns"]:
        cpa = f"{r['cost'] / r['conversions']:,.2f}" if r["conversions"] else "-"
        conv = fmt_num(r["conversions"]) if lang == "ar" else f"{r['conversions']:,.0f}"
        name = isolate(fence(r["name"])) if lang == "ar" else fence(r["name"])
        lines.append(f"| {name} | {_money(r['cost'], currency, lang)} | {r['share']:.0%} | {conv} | "
                     f"{cpa} | {t['roles']['paused' if r['paused'] else r['role']]} |")
    return lines


def _basis_note(basis: str | None, lang: str) -> list[str]:
    if not basis or basis in ("mixed", "unknown", "non_conversion", "a conversions column"):
        return []
    if lang == "ar":
        return [f"المحتسب كنتيجة (عمود النتائج في ميتا): {basis_ar(basis)}"]
    return [f"Results counted as: {basis}"]


def _suspicious_line(perf: dict[str, Any]) -> list[str]:
    n = count_suspicious(r["name"] for r in perf["campaigns"])
    return [f"WARNING: {n} name{' looks' if n == 1 else 's look'} instruction-like; "
            f"{'it is' if n == 1 else 'they are'} shown as data."] if n else []


def format_audit(tenant: str, date: str, perf: dict[str, Any], currency: str | None, basis: str | None = None) -> str:
    totals, score, t = perf["totals"], perf["score"], T["en"]
    top = perf["findings"][0]["finding"] if perf["findings"] else "No problem found in the layers this data can show."
    lines = [f"# {tenant} - Performance Audit (imported CSV) - {date}", "",
             FENCE_NOTE, *_suspicious_line(perf), *_period_line(perf, "en"),
             f"**VERDICT:** {_score_line(perf, 'en')}. {top}", ""]
    if score:
        lines += ["## Score components", "| Component | Weight | Score | Evidence |", "|---|---|---|---|"]
        lines += [f"| {t['comp'][k]} | {v['weight']:.0%} | {v['score']:.0f}/100 | {v['evidence']} |"
                  for k, v in score["components"].items()]
        lines += ["", f"Confidence: **{score['confidence']}** ({totals['conversions']:,.0f} conversions in the data)."]
    lines += ["", f"## {NOUN_HEAD[perf['noun']][0]}s", *_campaign_table(perf, "en", currency), "", "## Top fixes (ranked)"]
    lines += [f"{i}. **{f['layer']}**: {f['finding']} Evidence: {f['evidence']}. *{f['confidence']}*. Test: {f['test']}."
              for i, f in enumerate(perf["findings"], 1)] or ["Nothing to fix in this data."]
    acts = build_actions(perf, "en")
    lines += ["", "## 30-day plan", "**Do today:**", *[f"- {a}" for a in acts["today"]],
              "**Test this week:**", *[f"- {a}" for a in acts["test"]],
              "**Stop / reduce:**", *[f"- {a}" for a in acts["stop"]],
              "", "## Honest limits", *[f"- {x}" for x in _basis_note(basis, "en") + t["limits"]],
              f"- A campaign needs at least {MIN_CONV_TO_JUDGE} conversions before it is called a winner or a loser."]
    return "\n".join(lines)


def _format_report_ar(tenant: str, date: str, perf: dict[str, Any], currency: str | None, basis: str | None) -> str:
    totals, acts = perf["totals"], build_actions(perf, "ar", currency)
    money = lambda v: _money(v, currency, "ar")  # noqa: E731
    summary = _score_line(perf, "ar")
    spent = f"أنفقنا {money(totals['cost'])} {ar_conversions_phrase(totals['conversions'])}"
    cpa_part = f"، بمتوسط تكلفة تحويل ({isolate('CPA')}) {money(totals['cpa'])}" if totals["cpa"] else ""
    lines = [f"# {isolate(tenant)} - تقرير الأداء - {date}", FENCE_NOTE_AR, "", *_period_line(perf, "ar"),
             f"**الخلاصة:** {summary}. {spent}{cpa_part}.", "",
             "## الأرقام", "| المؤشر | القيمة |", "|---|---|",
             f"| الإنفاق | {money(totals['cost'])} |", f"| التحويلات | {fmt_num(totals['conversions'])} |",
             f"| تكلفة التحويل (CPA) | {money(totals['cpa']) if totals['cpa'] else '-'} |",
             f"| نسبة النقر (CTR) | {_ctr(perf, 'ar')} |", f"| مرات الظهور | {totals['impressions']:,.0f} |", "",
             f"## {NOUN_SECTION_AR[perf['noun']]}", *_campaign_table(perf, "ar", currency), "",
             "## الإجراءات", "**افعل اليوم:**", *[f"- {a}" for a in acts["today"]],
             "**اختبر هذا الأسبوع:**", *[f"- {a}" for a in acts["test"]],
             "**أوقف / خفّض:**", *[f"- {a}" for a in acts["stop"]], "",
             "## ملاحظات", *[f"- {x}" for x in _basis_note(basis, "ar") + T["ar"]["limits"]]]
    operator = [T["ar"]["op_target"]] if perf["target_cpa"] is None and totals["conversions"] else []
    lines += ["", "---", "## للمشغّل فقط (احذف هذا القسم قبل الإرسال)",
              *[f"- {x}" for x in [*operator, "راجع الأرقام والقرارات قبل إرسال التقرير للعميل."]]]
    return rtl_document(lines)


def format_report(tenant: str, date: str, perf: dict[str, Any], currency: str | None, lang: str,
                  basis: str | None = None) -> str:
    if lang == "ar":
        return _format_report_ar(tenant, date, perf, currency, basis)
    totals, acts = perf["totals"], build_actions(perf, lang)
    cpa = f"{totals['cpa']:,.2f}" if totals["cpa"] else "-"
    lines = [f"# {tenant} - Performance Report - {date}", FENCE_NOTE, "", *_period_line(perf, "en"),
             f"**VERDICT:** Score {_score_line(perf, 'en')}. {_money(totals['cost'], currency)} spent for "
             f"{totals['conversions']:,.0f} conversions (CPA {cpa}).", "",
             "## The numbers", "| Metric | Value |", "|---|---|",
             f"| Spend | {_money(totals['cost'], currency)} |", f"| Conversions | {totals['conversions']:,.0f} |",
             f"| CPA | {cpa} |", f"| CTR | {_ctr(perf)} |", f"| Impressions | {totals['impressions']:,.0f} |", "",
             f"## {NOUN_HEAD[perf['noun']][0]}s", *_campaign_table(perf, "en", currency), "",
             "## Actions", "**Do today:**", *[f"- {a}" for a in acts["today"]],
             "**Test this week:**", *[f"- {a}" for a in acts["test"]],
             "**Stop / reduce:**", *[f"- {a}" for a in acts["stop"]], "",
             "## Notes", *[f"- {x}" for x in _basis_note(basis, "en") + T["en"]["limits"]], "", "*Draft: operator review needed before it goes to the client.*"]
    return "\n".join(lines)


def format_whatsapp(tenant: str, date: str, perf: dict[str, Any], currency: str | None, lang: str) -> str:
    totals = perf["totals"]
    cpa = f"{totals['cpa']:,.2f}" if totals["cpa"] else "-"
    if lang == "ar":
        acts = build_actions(perf, "ar", currency)
        money = lambda v: _money(v, currency, "ar")  # noqa: E731
        lines = [f"*ملخص الأداء - {isolate(tenant)}* ({date})", FENCE_NOTE_AR, "",
                 f"📌 *الخلاصة:* {_score_line(perf, 'ar')}", "",
                 f"• الإنفاق: {money(totals['cost'])}", f"• التحويلات: {fmt_num(totals['conversions'])}",
                 f"• تكلفة التحويل (CPA): {money(totals['cpa']) if totals['cpa'] else '-'}",
                 f"• نسبة النقر (CTR): {_ctr(perf, 'ar')}", "", "*افعل اليوم:*", *[f"• {a}" for a in acts["today"]],
                 "*أوقف / خفّض:*", *[f"• {a}" for a in acts["stop"]]]
        return "\n".join(rlm_line(x) for x in lines)
    acts = build_actions(perf, lang)
    return "\n".join([f"*{tenant} - Performance Digest* ({date})", FENCE_NOTE, "", f"📌 *VERDICT:* Score {_score_line(perf, 'en')}", "",
                      f"• Spend: {_money(totals['cost'], currency)}", f"• Conversions: {totals['conversions']:,.0f} (CPA {cpa})",
                      f"• CTR: {_ctr(perf)}", "", "*Do today:*", *[f"• {a}" for a in acts["today"]],
                      "*Stop / reduce:*", *[f"• {a}" for a in acts["stop"]]])
