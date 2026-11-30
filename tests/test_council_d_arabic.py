"""Council slice D: Arabic quality (plural agreement, RTL marks, wording, glossary, English leaks)."""
import datetime
import re

import pytest

from commands import perf, perf_text, report
from commands.perf_text import (ROLE_LABELS_AR, _money, ar_conversions_phrase, ar_count, ar_join, isolate,
                                rlm_line)
from cov_helpers import make_tenant, import_csv
from signals import write_signal
from tasks import write_task

MARKS = re.compile("[\u200F\u2068\u2069]")


def row(name, cost, conv, impr=10000, clicks=300, **kw):
    return {"name": name, "cost": cost, "conversions": conv, "impressions": impr, "clicks": clicks, **kw}


def strip_marks(text):
    return MARKS.sub("", text)


# --- 1. plural agreement ------------------------------------------------------------------------
@pytest.mark.parametrize("noun, expected", [
    ("تحويل", ["لا تحويلات", "تحويل واحد", "تحويلان", "3 تحويلات", "10 تحويلات", "11 تحويلًا"]),
    ("يوم", ["لا أيام", "يوم واحد", "يومان", "3 أيام", "10 أيام", "11 يومًا"]),
    ("قرار", ["لا قرارات", "قرار واحد", "قراران", "3 قرارات", "10 قرارات", "11 قرارًا"]),
    ("مهمة", ["لا مهام", "مهمة واحدة", "مهمتان", "3 مهام", "10 مهام", "11 مهمةً"]),
    ("إشارة", ["لا إشارات", "إشارة واحدة", "إشارتان", "3 إشارات", "10 إشارات", "11 إشارةً"]),
    ("حملة", ["لا حملات", "حملة واحدة", "حملتان", "3 حملات", "10 حملات", "11 حملةً"]),
    ("مجموعة إعلانية", ["لا مجموعات إعلانية", "مجموعة إعلانية واحدة", "مجموعتان إعلانيتان",
                        "3 مجموعات إعلانية", "10 مجموعات إعلانية", "11 مجموعةً إعلانيةً"]),
])
def test_ar_count_covers_zero_one_two_few_many(noun, expected):
    assert [ar_count(n, noun) for n in (0, 1, 2, 3, 10, 11)] == expected


def test_ar_count_case_and_thousands():
    assert ar_count(2, "يوم", "gen") == "يومين" and ar_count(2, "يوم", "acc") == "يومين"
    assert ar_count(1, "يوم", "acc") == "يومًا واحدًا"
    assert ar_count(1234, "يوم") == "1,234 يومًا"


def test_fractional_counts_use_plural_and_zero_only_when_exactly_zero():
    assert ar_count(0.4, "تحويل") == "0.4 تحويلات"
    assert ar_conversions_phrase(0.4) == "وحققنا 0.4 تحويلات"
    assert ar_conversions_phrase(2.5) == "وحققنا 2.5 تحويلات"
    assert ar_conversions_phrase(0) == "ولم نحقق أي تحويل"


def test_report_uses_agreement_for_days_decisions_and_last_run():
    snap_now = datetime.datetime(2026, 11, 1, 12)
    s = report.STRINGS["ar"]
    snap = {"now": snap_now, "log_entries": [{"when": snap_now - datetime.timedelta(days=2), "loop": "ad-intel"}]}
    assert report._ar_last_run(snap, s) == "منذ يومين"
    snap["log_entries"][0]["when"] = snap_now - datetime.timedelta(days=5)
    assert report._ar_last_run(snap, s) == "منذ 5 أيام"
    snap["log_entries"][0]["when"] = snap_now - datetime.timedelta(hours=3)
    assert report._ar_last_run(snap, s) == "اليوم"


def queue_tenant(mp, tp, decisions=1):
    t = make_tenant(mp, tp)
    write_signal(t, loop="manual", source="manual", type_="risk", priority="high", action_needed=True,
                 summary="CPA doubled on KSA", detail="d", suggested_action="a", slug="cpa")
    if decisions > 1:
        write_task(t, domain="manual", priority="high", task_summary="Fix KSA bidding", context="c",
                   acceptance_criteria=["a", "b"], linked_signal="none", slug="fix")
    return t


def ar_report(mp, tp, capsys, **opts):
    t = queue_tenant(mp, tp, opts.pop("decisions", 1))
    assert report.run(t, {"lang": "ar", **opts}) == 0
    return capsys.readouterr().out


def test_queue_report_one_and_two_decisions_agree(monkeypatch, tmp_path, capsys):
    one = ar_report(monkeypatch, tmp_path, capsys)
    assert "قرار واحد بانتظارك هذا الأسبوع" in one and "(7 أيام)" in one
    assert "1 قرارات" not in one and "(7 يوم)" not in one
    (tmp_path / "b").mkdir()
    two = ar_report(monkeypatch, tmp_path / "b", capsys, decisions=2)
    assert "قراران بانتظارك" in two


def test_month_period_uses_tamyiz_for_30_days(monkeypatch, tmp_path, capsys):
    out = ar_report(monkeypatch, tmp_path, capsys, period="month")
    assert "(30 يومًا)" in out


# --- 2. right-to-left ---------------------------------------------------------------------------
def test_csv_ar_report_is_wrapped_rtl_with_markdown_intact():
    a = perf.analyse([row("A", 500, 50), row("C", 200, 0)])
    out = perf_text.format_report("Acme", "d", a, "USD", "ar")
    assert out.startswith("<!--") and '<div dir="rtl">' in out.splitlines()[1]
    assert out.rstrip().endswith("</div>")
    assert "\n\n## الأرقام\n\n| المؤشر" in out
    assert "|---|---|---|---|---|---|" in out
    assert out.index("<!--") < out.index("*مسودة") < out.index("# ")


def test_queue_ar_report_is_wrapped_rtl(monkeypatch, tmp_path, capsys):
    out = ar_report(monkeypatch, tmp_path, capsys)
    assert out.splitlines()[1] == '<div dir="rtl">' and "</div>" in out


def test_whatsapp_latin_leading_lines_get_rlm_and_names_are_isolated():
    a = perf.analyse([row("Broad KSA", 500, 0), row("B", 500, 50)])
    out = perf_text.format_whatsapp("Acme", "d", a, "USD", "ar")
    stop = next(x for x in out.splitlines() if "Broad KSA" in x and "أنفقنا" in x)
    assert stop.startswith("•\u200F ") and "\u2068«Broad KSA»\u2069" in stop
    assert strip_marks(stop) == "• «Broad KSA»: أنفقنا 500.00 دولار، بدون تحويلات"
    assert "\u2068Acme\u2069" in out.splitlines()[0]


def test_rlm_helper_only_touches_latin_leading_lines():
    assert rlm_line("• CTR: 2.06%") == "•\u200F CTR: 2.06%"
    assert rlm_line("1. CPA doubled") == "1.\u200F CPA doubled"
    assert rlm_line("• الإنفاق: 5") == "• الإنفاق: 5"
    assert strip_marks(rlm_line("• CTR: 2.06%")) == "• CTR: 2.06%"
    assert isolate("Campaign A") == "\u2068Campaign A\u2069" and isolate("حملة") == "حملة"


def test_queue_whatsapp_numbered_latin_decision_gets_rlm(monkeypatch, tmp_path, capsys):
    t = queue_tenant(monkeypatch, tmp_path)
    assert report.run(t, {"lang": "ar", "format": "whatsapp"}) == 0
    out = capsys.readouterr().out
    assert "1.\u200F \u2068CPA doubled on KSA\u2069" in out
    assert "قرار واحد بانتظار الاعتماد" in out and "|" in out


# --- 3. wording ---------------------------------------------------------------------------------
def test_plural_section_headings_keep_singular_column_header():
    a = perf.analyse([row("A", 500, 50), row("B", 500, 45)])
    out = perf_text.format_report("Acme", "d", a, "USD", "ar")
    assert "## الحملات" in out and "| الحملة |" in out and "## الحملة\n" not in out
    assert perf_text.NOUN_SECTION_AR == {"campaign": "الحملات", "ad set": "المجموعات الإعلانية", "ad": "الإعلانات"}


def test_summary_wording_grade_and_currency():
    a = perf.analyse([row("A", 500, 20), row("B", 300, 6), row("C", 200, 0)])
    line = perf_text._score_line(a, "ar")
    assert re.fullmatch(r"التقييم \d+/100 \((ممتاز|جيد|مقبول|ضعيف|ضعيف جدًا)، أولي: بيانات قليلة\)", line)
    assert line.count("(") == 1
    out = perf_text.format_report("Acme", "d", a, "SAR", "ar")
    assert "أنفقنا 1,000.00 ريال وحققنا 26 تحويلًا" in out and "أُنفق" not in out
    assert "(CPA) 38.46 ريال" in strip_marks(out) and "CPA (ريال)" in out
    confident = perf.analyse([row("A", 500, 200), row("B", 500, 200)])
    assert "أولي" not in perf_text._score_line(confident, "ar")


def test_join_names_arabic_style():
    assert ar_join(["A"]) == "A" and ar_join(["A", "B"]) == "A و B" and ar_join(["A", "B", "C"]) == "A، B و C"
    a = perf.analyse([row("X1", 100, 0), row("X2", 100, 0), row("Ok", 600, 60)])
    assert "\u2068«X1»\u2069 و \u2068«X2»\u2069" in perf_text.build_actions(a, "ar")["today"][0]


@pytest.mark.parametrize("code, word", [("SAR", "ريال"), ("AED", "درهم"), ("EGP", "جنيه"), ("USD", "دولار"),
                                       ("KWD", "دينار كويتي"), ("QAR", "ريال قطري"), ("GBP", "GBP")])
def test_currency_words_follow_amount(code, word):
    assert _money(3500, code, "ar") == f"3,500.00 {word}"
    assert _money(3500, code) == f"3,500.00 {code}"  # English unchanged


def test_queue_report_spend_uses_money_helper(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    import_csv(t, tmp_path)
    assert report.run(t, {"lang": "ar"}) == 0  # CSV mode path
    out = capsys.readouterr().out
    assert "دولار" in out and "1,000.00 دولار" in out
    data = {"ad_spend": 3500.0, "currency": "SAR", "decisions": [], "entries": [], "signals_written": 0,
            "signals_processed": 0, "tasks_opened": 0, "tasks_closed": 0, "briefs": 0, "engine_runs": 0}
    snap = {"now": datetime.datetime(2026, 11, 1), "open_tasks": [], "unprocessed": [], "log_entries": [],
            "ad_report": {"currency": "SAR"}, "content": {"briefs": 0, "calendar": 0}}
    md = report.format_report(t, snap, data, "ar", "week", 7)
    wa = report.format_whatsapp_report(t, snap, data, "ar", "week", 7)
    assert "| 3,500.00 ريال |" in md and "3,500.00 ريال" in wa


# --- 4. glossary --------------------------------------------------------------------------------
def test_role_labels_single_source_and_glossary():
    assert ROLE_LABELS_AR == {"winner": "كبّر", "ok": "أبقِ", "thin": "مبكر للحكم", "loser": "خفّض",
                              "waste": "أوقف", "unjudged": "-", "paused": "متوقفة"}
    assert perf_text.T["ar"]["roles"] is ROLE_LABELS_AR
    a = perf.analyse([row("A", 500, 50), row("B", 300, 6), row("C", 200, 0)])
    out = perf_text.format_report("Acme", "d", a, "USD", "ar")
    assert "| أبقِ |" in out or "| كبّر |" in out
    assert "| مبكر للحكم |" in out and "| أوقف |" in out
    for old in ("وسّع", "قلّل", "بيانات قليلة |"):
        assert old not in out
    assert "نسبة النقر (CTR)" in out and "تكلفة التحويل (CPA)" in out and "مرات الظهور" in out


# --- 5. English leaks ---------------------------------------------------------------------------
def test_queue_ar_client_part_has_no_english_jargon_and_operator_block_holds_internals(monkeypatch, tmp_path, capsys):
    out = ar_report(monkeypatch, tmp_path, capsys, decisions=2)
    client, operator = out.split("## للمشغّل فقط")
    for leak in ("Task:", "ad-intel", "social-calendar", "owner:", "operator", "manual"):
        assert leak not in client, leak
    for internal in ("إشارات تمت معالجتها", "عمليات تشغيل للمحرك", "موجزات محتوى", "آخر تشغيل للمحرك"):
        assert internal not in client and internal in operator
    assert "مهمة (يدوي): Fix KSA bidding" in strip_marks(client) and "المسؤول: يدوي" in client
    assert "لا توجد قرارات معلقة." not in client
    assert "الخطوة التالية" not in client and "المشغّل: راجع" not in client
    assert "مراقبة الإعلانات (لا يوجد تقرير محفوظ بعد)" in operator and "المشغّل: راجع القرارات" in operator


def test_known_internal_names_are_translated():
    got = {k: report._ar_name(k) for k in ("ad-intel", "social-calendar", "content-engine", "operator")}
    assert got == {"ad-intel": "مراقبة الإعلانات", "social-calendar": "جدول النشر",
                   "content-engine": "محرك المحتوى", "operator": "المشغّل"}
    assert report._ar_name("something-new") == "something-new"


def test_clean_queue_wording_and_spelling(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    report.run(t, {"lang": "ar"})
    out = capsys.readouterr().out
    assert "لا توجد قرارات معلقة." in out and "قراراً" not in out and "آلياً" not in out and "آليًا" in out
    report.run(t, {"lang": "ar", "format": "whatsapp"})
    wa = capsys.readouterr().out
    assert "حالياً" not in wa and "لا توجد قرارات معلقة." in wa


def test_draft_note_is_a_top_banner_and_cli_hints_are_operator_only():
    a = perf.analyse([row("A", 500, 50), row("C", 200, 0)])
    out = perf_text.format_report("Acme", "d", a, "USD", "ar")
    assert out.splitlines()[0].startswith("<!-- ") and out.splitlines()[0].endswith("-->")
    assert out.splitlines()[3] == perf_text.DRAFT_NOTE_AR
    assert not out.rstrip().replace("</div>", "").rstrip().endswith("للعميل.*")
    client, operator = out.split("## للمشغّل فقط")
    assert "economics breakeven" not in client and "--target-cpa" not in client
    assert "economics breakeven" in operator and "--target-cpa" in operator
    wa = perf_text.format_whatsapp("Acme", "d", a, "USD", "ar")
    assert "economics" not in wa and "--target-cpa" not in wa


def test_basis_note_is_translated():
    assert perf_text._basis_note("mobile_app_install", "ar") == ["المحتسب كنتيجة (عمود النتائج في ميتا): تثبيتات التطبيق"]
    assert "leads" not in perf_text._basis_note("leads", "ar")[0]


# --- 6. titles ----------------------------------------------------------------------------------
def test_titles_use_hyphen_and_weekly_label(monkeypatch, tmp_path, capsys):
    out = ar_report(monkeypatch, tmp_path, capsys)
    title = next(x for x in out.splitlines() if x.startswith("# "))
    assert "—" not in title and "التقرير الأسبوعي" in title
    wa = perf_text.format_whatsapp("Acme", "d", perf.analyse([row("A", 500, 50)]), "USD", "ar")
    assert "—" not in wa.splitlines()[0]


def test_decision_text_skips_markdown_headings():
    assert report._text_lines({"_body": "## Summary\n\nCPA doubled on KSA\nmore"}) == ["CPA doubled on KSA", "more"]


# --- council D fixes ----------------------------------------------------------------------------
@pytest.mark.parametrize("basis, word", [
    ("onsite_conversion", "التحويلات داخل ميتا"), ("onsite_conversion.lead_grouped", "العملاء المحتملون"),
    ("actions:onsite_conversion.lead_grouped", "العملاء المحتملون"), ("lead", "العملاء المحتملون"),
    ("messaging_conversation_started_7d", "المحادثات المبدوءة"), ("purchase", "عمليات الشراء"),
    ("omni_purchase", "عمليات الشراء"), ("link_click", "نقرات الرابط"), ("weird_new_key", "غير محدد")])
def test_basis_note_maps_real_meta_indicators_never_raw_english(basis, word):
    note = perf_text._basis_note(basis, "ar")[0]
    assert note == f"المحتسب كنتيجة (عمود النتائج في ميتا): {word}"
    assert not re.search(r"[A-Za-z]", note)


def test_no_unisolated_cpa_ctr_in_arabic_sentences():
    a = perf.analyse([row("Gamma", 500, 60), row("B", 300, 6, clicks=3000), row("C", 200, 0)])
    acts = perf_text.build_actions(a, "ar", "KWD")
    text = strip_marks("\n".join(x for v in acts.values() for x in v))
    assert "تكلفة التحويل" in text and "CPA" not in text and "CTR" not in text
    assert "(الآن تكلفة التحويل" in text
    assert "راجع نسبة النقر" in perf_text.T["ar"]["test_ctr"] and "CTR" not in perf_text.T["ar"]["test_ctr"]
    out = perf_text.format_report("Acme", "d", a, "KWD", "ar")
    assert "دينار كويتي" in out and "حصة الإنفاق" in out and "| النسبة |" not in out
    assert "\u2068CPA\u2069" in out


def test_loop_names_are_translated_and_unknown_ones_isolated(monkeypatch, tmp_path, capsys):
    expected = {"report": "التقرير", "audit": "التدقيق", "campaigns-import": "استيراد الحملات",
                "season-plan": "خطة المواسم", "leads-score": "تقييم العملاء المحتملين", "forecast": "التوقعات",
                "diagnose": "التشخيص", "competitive-audit": "تدقيق المنافسين", "campaigns-pull": "سحب الحملات",
                "campaigns-pause": "إيقاف الحملات", "campaigns-optimize": "تحسين الحملات",
                "campaigns-budget": "ميزانية الحملات"}
    assert {k: report._ar_name(k) for k in expected} == expected
    t = queue_tenant(monkeypatch, tmp_path)
    assert report.run(t, {"lang": "ar"}) == 0
    operator = capsys.readouterr().out.split("## للمشغّل فقط")[1]
    assert "· report" not in operator and "· audit" not in operator


def test_fractional_conversions_consistent_everywhere():
    assert perf_text.fmt_num(3) == "3" and perf_text.fmt_num(0.4) == "0.4" and perf_text.fmt_num(0.04) == "0.04"
    assert perf_text.fmt_num(0.001) == "<0.01"
    assert ar_count(0.04, "تحويل") == "0.04 تحويلات"
    a = perf.analyse([row("A", 100, 0.4)])
    out = perf_text.format_report("Acme", "d", a, "USD", "ar")
    assert "وحققنا 0.4 تحويلات" in out and "| التحويلات | 0.4 |" in out
    assert re.search(r"\| 100% \| 0\.4 \|", out)
    assert "• التحويلات: 0.4" in perf_text.format_whatsapp("Acme", "d", a, "USD", "ar")
    whole = perf.analyse([row("A", 100, 5)])
    assert "| التحويلات | 5 |" in perf_text.format_report("Acme", "d", whole, "USD", "ar")


def test_rtl_blank_lines_around_every_table_and_list():
    a = perf.analyse([row("A", 500, 50), row("B", 300, 6), row("C", 200, 0)])
    lines = perf_text.format_report("Acme", "d", a, "USD", "ar").splitlines()
    for i, ln in enumerate(lines):
        kind = perf_text._block_kind(ln) if ln else "text"
        if kind == "text":
            continue
        for j in (i - 1, i + 1):
            if 0 <= j < len(lines) and lines[j]:
                assert perf_text._block_kind(lines[j]) == kind, (ln, lines[j])
    out = "\n".join(lines)
    assert "**افعل اليوم:**\n\n- " in out and "\n\n**اختبر هذا الأسبوع:**\n\n- " in out and "\n\n## الحملات\n\n| " in out


def test_queue_report_blank_lines_and_isolated_decisions(monkeypatch, tmp_path, capsys):
    out = ar_report(monkeypatch, tmp_path, capsys, decisions=2)
    assert "## الأرقام (7 أيام)\n\n| المؤشر" in out
    assert "\n\n## قرارات مطلوبة\n\n- " in out and "\n\n---\n" in out
    assert "- \u2068CPA doubled on KSA\u2069 - المسؤول: يدوي" in out
