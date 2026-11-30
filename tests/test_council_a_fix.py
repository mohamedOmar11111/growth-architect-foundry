"""Council slice A fixes: no content echo, totals_trusted reasons, totals, number ambiguity, false positives."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from commands.campaigns import _cmd_import
from commands.csv_import import MAX_ROWS, parse_export, to_number

HEAD = "Campaign,Cost,Impressions,Clicks,Conversions\n"
NOW = datetime(2026, 1, 1)


def write(tmp_path, text, name="export.csv"):
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return path


def warns(got):
    return " | ".join(got["warnings"])


@pytest.fixture(autouse=True)
def no_log(monkeypatch):
    import commands.campaigns as campaigns
    monkeypatch.setattr(campaigns, "append_log", lambda *a, **k: None)


def run_import(tmp_path, text):
    opts = {"file": str(write(tmp_path, text))}
    code = _cmd_import(SimpleNamespace(name="T", reports_dir=tmp_path), opts, NOW)
    return code, opts, (tmp_path / "2026-01-01-00-ad-intel-report.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("first", ["sk-live-SECRETVALUE123456,ads,key", "password=hunter2,a,b"])
def test_no_name_column_error_never_echoes(tmp_path, first):
    with pytest.raises(ValueError) as exc:
        parse_export(write(tmp_path, first + "\n1,2,3\n"))
    assert "sk-live" not in str(exc.value) and "hunter2" not in str(exc.value)
    assert "Columns seen: 3" in str(exc.value) and "campaign name" in str(exc.value)


def test_columns_ignored_redacts_unknown_headers(tmp_path):
    got = parse_export(write(tmp_path, "Campaign,Cost,sk-live-ABC,password=hunter2,Status\nA,1,x,y,Active\n"))
    assert "sk-live-ABC" not in warns(got) and "hunter2" not in warns(got) and "<other column>" in warns(got)


def test_import_command_never_leaks_secret(tmp_path, capsys):
    _, _, written = run_import(tmp_path, "Campaign,Cost,sk-live-ABC\nA,1,x\n")
    out = capsys.readouterr()
    assert "sk-live-ABC" not in out.out + out.err + written
    assert "Totals trusted: yes" in written


def test_scope_line_and_data_when_untrusted(tmp_path):
    _, opts, written = run_import(tmp_path, HEAD + "A,nan,100,10,1\nB,10,100,10,1\n")
    assert "Totals trusted: no (1 row(s) excluded for invalid spend)" in written
    assert opts["_extra"]["_data"]["totals_trusted"] is False
    assert opts["_extra"]["_data"]["totals_reasons"] == ["1 row(s) excluded for invalid spend"]


def test_revenue_column_in_report(tmp_path):
    _, _, written = run_import(tmp_path, "Campaign,Cost,Impressions,Clicks,Conversions,Conv. value\nA,10,100,5,2,30\n")
    assert "| CPA | Revenue |" in written and "| 30.00 |" in written


def test_row_cap_untrusted(tmp_path, monkeypatch):
    import commands.csv_import as mod
    monkeypatch.setattr(mod, "MAX_ROWS", 1)
    got = parse_export(write(tmp_path, HEAD + "A,1,100,1,1\nB,1,100,1,1\n"))
    assert got["totals_trusted"] is False and any("truncated" in r for r in got["totals_reasons"])
    assert MAX_ROWS == 200_000


@pytest.mark.parametrize("name", ["الإجمالي: الحساب", "المجموع الكلي", "All campaigns", "إجمالي", "Total"])
def test_total_rows_skipped(tmp_path, name):
    got = parse_export(write(tmp_path, HEAD + f'A,10,100,5,1\n"{name}",10,100,5,1\n'))
    assert [r["name"] for r in got["rows"]] == ["A"] and "Skipped 1 total row(s)." in got["warnings"]


def test_probable_total_row_safety_net(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,10,100,5,1\nB,20,200,5,1\nSummary,30,300,10,2\n"))
    assert got["totals_trusted"] is False and "probable total row" in warns(got)


def test_no_false_total_on_normal_file(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,10,100,5,1\nB,20,5000,5,1\nC,30,900,10,2\n"))
    assert got["totals_trusted"] is True


@pytest.mark.parametrize("cell,expected", [("1,0E+05", 100000.0), ("1e3e3", None), ("e5", None), ("1e", None),
                                            ("(5", None), ("EGP 1,200", 1200.0), ("(500)", -500.0)])
def test_to_number_sci_and_parens(cell, expected):
    assert to_number(cell) == expected


@pytest.mark.parametrize("cell,expected", [("100.000", 100000), ("2.500", 2500), ("٢٫٠٠٠", 2000)])
def test_dot_grouped_counts_are_thousands_with_warning(tmp_path, cell, expected):
    got = parse_export(write(tmp_path, HEAD + f'A,10,"{cell}",1,1\n'))
    assert got["rows"][0]["impressions"] == expected
    assert f"ambiguous thousands separator: read as {expected}" in warns(got)


def test_fractional_and_percent_counts_warn(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,10,1000,1.5,1\nB,10,12%,1,1\n"))
    assert "not a whole number" in warns(got) and "percent" in warns(got)


def test_click_to_message_results_kept(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "WA1,100,50000,0,40\n"))
    assert got["rows"][0]["conversions"] == 40 and "kept as exported" in warns(got)


def test_conversions_far_above_clicks_still_zeroed_when_clicks_exist(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,10,1000,10,5000\n"))
    assert got["rows"][0]["conversions"] == 0


def test_micros_false_positive_skewed_spend(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "Big,3000000,5000000,90000,900\nT1,2,100,1,0\nT2,2,100,1,0\n"))
    assert got["totals_trusted"] is True and "micros" not in warns(got)


def test_micros_nine_digit_sane_cpi_is_trusted(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,123456789,900000000,9000000,900\n"))
    assert "micros" not in warns(got)


def test_true_micros_still_flagged(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,1234560000,20000,100,2\nB,5,1000,10,1\n"))
    assert got["totals_trusted"] is False and "micros" in warns(got)


@pytest.mark.parametrize("dash", ["—", "–", "−", "‒"])
def test_dash_lookalikes_are_empty(tmp_path, dash):
    got = parse_export(write(tmp_path, HEAD + f"A,10,{dash},5,{dash}\n"))
    assert got["rows"][0]["impressions"] == 0 and "unreadable" not in warns(got)


def test_short_row_warns_and_negative_zero(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,10\nB,-0,100,1,1\n"))
    assert "only 2 of 5 columns present" in warns(got)
    assert str(got["rows"][1]["cost"]) == "0.0"
