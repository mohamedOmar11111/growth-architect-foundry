"""Council slice A: the CSV importer must never give a confident wrong answer."""
import os
import random

import pytest

from commands.csv_import import explain_export, parse_export, to_number


def write(tmp_path, text, name="export.csv"):
    path = tmp_path / name
    path.write_bytes(text.encode("utf-8"))
    return path


@pytest.mark.parametrize("cell,expected", [
    ("1.5E+03", 1500.0), ("1e3", 1000.0), ("2E5", 200000.0), ("(500)", -500.0), ("−5", -5.0),
    ("–5", -5.0), ("1.234,50", 1234.5), ("1,234.50", 1234.5), ("١٢٣", 123.0),
    ("ر.س 1,200", 1200.0)])
def test_to_number_cases(cell, expected):
    assert to_number(cell) == expected


@pytest.mark.parametrize("cell", ["1e309", "9" * 400, "1e99999", "inf", "nan"])
def test_to_number_never_inf(cell):
    assert to_number(cell) is None


def test_to_number_random_never_raises_or_inf():
    rng = random.Random(1234)
    alphabet = "0123456789.,-+eE()$ −١abcnif"
    for _ in range(2000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 400)))
        value = to_number(text)
        assert value is None or (value == value and abs(value) != float("inf"))


HEAD = "Campaign,Cost,Impressions,Clicks,Conversions\n"


def test_negative_spend_row_excluded_with_row_and_column_named(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,-5,100,10,1\nB,10,100,10,1\n"))
    assert [r["name"] for r in got["rows"]] == ["B"]
    assert any("Row 2" in w and "'Cost'" in w and "excluded" in w for w in got["warnings"])


def test_nan_spend_excluded(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,nan,100,10,1\nB,10,100,10,1\n"))
    assert len(got["rows"]) == 1 and any("not a finite number" in w for w in got["warnings"])


def test_clicks_over_impressions_and_conversions_absurd(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,10,100,500,1\nB,10,1000,10,5000\n"))
    a, b = got["rows"]
    assert a["clicks"] == 0 and b["conversions"] == 0
    assert any("exceed impressions" in w for w in got["warnings"]) and any("10x clicks" in w for w in got["warnings"])


def test_huge_impressions_never_overflow(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,10,1e309,10,1\n"))
    assert got["rows"][0]["impressions"] == 0 and any("impressions" in w for w in got["warnings"])


def test_micros_warning_and_untrusted(tmp_path):
    got = parse_export(write(tmp_path, HEAD + "A,1400500000,20000,1200,40\n"))
    assert got["totals_trusted"] is False
    assert any(w.startswith("Cost looks like micros (1400500000).") and "NOT trustworthy" in w for w in got["warnings"])


def test_normal_spend_is_trusted(tmp_path):
    assert parse_export(write(tmp_path, HEAD + "A,1400.5,20000,1200,40\n"))["totals_trusted"] is True


def test_google_total_row_does_not_fake_mixed_currency(tmp_path):
    text = "Campaign,Cost,Impr.,Clicks,Conversions,Currency code\nA,10,100,5,1,USD\nTotal: Account,10,100,5,1,--\n"
    got = parse_export(write(tmp_path, text))
    assert got["currency"] == "USD"
    assert not any("mixes currencies" in w for w in got["warnings"])
    assert "Skipped 1 total row(s)." in got["warnings"]


def test_currency_from_cell_symbol_tiktok(tmp_path):
    text = "Campaign name,Total cost,Impressions,Clicks,Primary status\nA,$12.50,1000,50,Active\n"
    got = parse_export(write(tmp_path, text))
    assert got["currency"] == "USD" and got["rows"][0]["cost"] == 12.5 and got["platform"] == "TikTok"
    assert got["rows"][0]["status"] == "ACTIVE"


@pytest.mark.parametrize("word,expected", [("نشطة", "ACTIVE"), ("نشط", "ACTIVE"),
                                           ("متوقفة", "PAUSED"),
                                           ("موقوفة", "PAUSED"),
                                           ("غير نشطة", "PAUSED")])
def test_arabic_status(tmp_path, word, expected):
    head = ("اسم الحملة,المبلغ "
            "المنفق,مرات الظهور,"
            "النقرات على الرابط,"
            "الحالة\n")
    got = parse_export(write(tmp_path, head + f"A,5,100,10,{word}\n"))
    assert got["rows"][0]["status"] == expected and got["rows"][0]["clicks"] == 10


def test_new_aliases_and_looked_for_matches_matcher(tmp_path):
    got = parse_export(write(tmp_path, "Campaign,Cost,Impr.,Swipe Ups,All conv.\nA,5,100,10,2\n"))
    assert got["rows"][0]["clicks"] == 10 and got["rows"][0]["conversions"] == 2
    missing = parse_export(write(tmp_path, "Campaign,Cost,Impr.,Foo\nA,5,100,x\n"))
    text = next(w for w in missing["warnings"] if w.startswith("No clicks column"))
    assert "النقرات على الرابط" in text
    assert "swipe ups" in text


def test_revenue_captured(tmp_path):
    text = 'Campaign,Cost,Impressions,Clicks,Conversions,Conv. value\nA,10,100,10,2,"1,500"\n'
    got = parse_export(write(tmp_path, text))
    assert got["has_revenue"] and got["rows"][0]["revenue"] == 1500.0 and "Revenue column found" in got["notes"]
    assert parse_export(write(tmp_path, HEAD + "A,1,100,10,1\n"))["has_revenue"] is False


def test_roas_column_becomes_revenue(tmp_path):
    text = "Campaign,Cost,Impressions,Clicks,Conversions,Website purchase ROAS\nA,10,100,10,2,3\n"
    assert parse_export(write(tmp_path, text))["rows"][0]["revenue"] == 30.0


@pytest.mark.parametrize("name", ["data.xlsx", ".env", ".env.csv", "x.CSV.exe"])
def test_file_gate_rejects(tmp_path, name):
    with pytest.raises(ValueError):
        parse_export(write(tmp_path, HEAD + "A,1,1,1,1\n", name=name))


def test_file_gate_accepts_uppercase_suffix_and_txt(tmp_path):
    assert parse_export(write(tmp_path, HEAD + "A,1,100,1,1\n", name="X.CSV"))["rows"]
    assert parse_export(write(tmp_path, HEAD + "A,1,100,1,1\n", name="x.txt"))["rows"]


def test_file_gate_rejects_symlink(tmp_path):
    real = write(tmp_path, HEAD + "A,1,100,1,1\n")
    link = tmp_path / "link.csv"
    try:
        os.symlink(real, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted here")
    with pytest.raises(ValueError, match="symlink"):
        parse_export(link)


def test_file_gate_size(tmp_path, monkeypatch):
    import commands.csv_import as mod
    monkeypatch.setattr(mod, "MAX_FILE_BYTES", 10)
    with pytest.raises(ValueError, match="larger than"):
        parse_export(write(tmp_path, HEAD + "A,1,100,1,1\n"))


def test_row_cap(tmp_path, monkeypatch):
    import commands.csv_import as mod
    monkeypatch.setattr(mod, "MAX_ROWS", 2)
    got = parse_export(write(tmp_path, HEAD + "A,1,100,1,1\nB,1,100,1,1\nC,1,100,1,1\n"))
    assert len(got["rows"]) == 2 and f"Imported first {mod.MAX_ROWS:,} rows." in got["warnings"]
    assert got["totals_trusted"] is False


def test_non_csv_error_never_echoes_contents(tmp_path):
    secret = "SUPER_SECRET_KEY=abcdef1234567890abcdef1234567890"
    with pytest.raises(ValueError) as exc:
        parse_export(write(tmp_path, f"{secret}\nTOKEN=zzz\n", name="notes.txt"))
    msg = str(exc.value)
    assert "Could not find a campaign-name column. Columns seen: 1. Expected one of:" in msg
    assert "SUPER_SECRET" not in msg and "TOKEN" not in msg and "Expected one of" in msg


def test_explain_export(tmp_path):
    out = explain_export(write(tmp_path, HEAD + "A,1,100,1,1\n"))
    assert "Platform guess" in out and "| spend | Cost |" in out
