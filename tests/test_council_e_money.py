"""Slice E: money math (calc), seasonal calendar, forecast scaling. Hand-computed numbers."""
import datetime
import json
import subprocess
import sys
from pathlib import Path

import pytest

from cov_helpers import make_tenant, import_csv
from commands import forecast, season, state, calc_commands

import calc

ENGINE = Path(calc.__file__).resolve().parent

# price 499, cogs 150, ship 45, fees 3, confirm .85, deliver .78, return 30:
# delivered .663 -> revenue 330.837; cost .663*198=131.274; failed .187*75=14.025
# contribution 185.538; ROAS delivered 1.7831; ROAS placed 499/185.538 = 2.6895
SAMPLE = ["breakeven", "--price", "499", "--cogs", "150", "--shipping", "45", "--fees", "3",
          "--confirm", "0.85", "--deliver", "0.78", "--return-cost", "30"]


def run_calc(*argv):
    return subprocess.run([sys.executable, str(ENGINE / "calc.py"), *argv],
                          capture_output=True, text=True, encoding="utf-8")


def test_breakeven_prints_both_roas_and_buffer_explanation():
    r = run_calc(*SAMPLE)
    assert r.returncode == 0, r.stderr
    assert "Break-even ROAS on delivered revenue: 1.7831" in r.stdout
    assert "Break-even ROAS as your ad platform shows it (placed orders): 2.6895" in r.stdout
    assert "break-even / 1.2 (a 20% safety margin, a heuristic" in r.stdout
    assert "--margin-buffer" in r.stdout


def test_breakeven_json_values_and_margin_buffer_option():
    data = json.loads(run_calc(*SAMPLE, "--margin-buffer", "1.5", "--json").stdout)
    assert data["break_even_roas_placed"] == pytest.approx(499 / 185.538)
    assert data["working_target_cpa"] == pytest.approx(185.538 / 1.5)


@pytest.mark.parametrize("bad", ["0.9", "nan", "inf"])
def test_margin_buffer_must_be_finite_and_at_least_one(bad):
    r = run_calc(*SAMPLE, "--margin-buffer", bad)
    assert r.returncode == 2 and "margin-buffer" in r.stderr


def test_margin_buffer_via_foundry_opts_path(capsys):
    assert calc_commands.cmd_breakeven({"price": 100, "cogs": 40, "margin_buffer": 1.25, "as_json": True}) == 0
    assert json.loads(capsys.readouterr().out)["working_target_cpa"] == pytest.approx(60 / 1.25)


@pytest.mark.parametrize("argv", [
    ["breakeven", "--price", "100", "--cogs", "-5"],
    ["breakeven", "--price", "100", "--cogs", "10", "--fees", "-1"],
    ["breakeven", "--price", "100", "--cogs", "10", "--shipping", "nan"],
    ["breakeven", "--price", "100", "--cogs", "10", "--return-cost", "inf"],
    ["cod", "--spend", "10", "--orders", "0.5", "--aov", "100", "--cogs", "10"],
    ["cod", "--spend", "-1", "--orders", "5", "--aov", "100", "--cogs", "10"],
    ["learning", "--cpa", "nan"],
    ["learning", "--cpa", "-3"],
    ["leadgen", "--deal-value", "100", "--close-rate", "0.5", "--cogs", "-1"],
    ["leadgen", "--deal-value", "100", "--close-rate", "0.5", "--spend", "5", "--leads", "0.5"],
    ["leadgen", "--deal-value", "inf", "--close-rate", "0.5"],
])
def test_bad_numeric_inputs_exit_2_with_message(argv):
    r = run_calc(*argv)
    assert r.returncode == 2 and r.stderr.startswith("ERROR:")


def test_cod_zero_spend_says_no_spend_yet():
    r = run_calc("cod", "--spend", "0", "--orders", "10", "--aov", "100", "--cogs", "10", "--json")
    assert json.loads(r.stdout)["verdict"].startswith("no spend yet")


def test_leadgen_zero_spend_via_foundry_path_is_not_dropped(capsys):
    assert calc_commands.cmd_leadgen({"deal_value": 100, "close_rate": 0.5, "spend": 0.0,
                                      "leads": 10, "as_json": True}) == 0
    assert json.loads(capsys.readouterr().out)["verdict"].startswith("no spend yet")


def test_kuwait_vat_is_zero_with_informational_caveat():
    assert calc.VAT_RATES["KW"] == 0.0
    assert calc.VAT_RATES["SA"] == 0.15 and calc.VAT_RATES["JO"] == 0.16
    out = run_calc("vat", "--budget", "1000", "--country", "KW").stdout
    assert "rate 0%" in out and "recoverable" in out and "informational" in out


def test_benchmarks_doc_has_no_false_kuwait_vat_and_labels_heuristics():
    md = (ENGINE.parents[1] / "benchmarks" / "mena-ecom-benchmarks.md").read_text(encoding="utf-8")
    assert "| Kuwait | 0%" in md and "Kuwait Ministry of Finance" not in md
    assert "Smart Bidding recommendation, not a learning-phase rule" in md
    assert "facebook.com/business/help/112167992830700" in md and "unsourced" in md


# ---- season ---------------------------------------------------------------------------------------
def season_out(monkeypatch, tmp_path, capsys, when):
    tmp_path.mkdir(exist_ok=True)
    t = make_tenant(monkeypatch, tmp_path)
    real = state.collect_snapshot
    monkeypatch.setattr(season, "collect_snapshot", lambda tt: {**real(tt), "now": when})
    season.run(t)
    return capsys.readouterr().out


def test_season_2027_dates_sorted_and_labelled(monkeypatch, tmp_path, capsys):
    out = season_out(monkeypatch, tmp_path, capsys, datetime.datetime(2026, 12, 10, 9, 0))
    for needle in ("2027-02-08", "2027-03-09", "2027-05-16", "2027-09-23", "2027-11-26", "2027-12-02"):
        assert needle in out
    assert "2027-02-18" not in out and "2027-03-20" not in out and "2027-05-27" not in out
    assert "(expected, moon-dependent)" in out and "heuristic, test first" in out
    order = [out.index(d) for d in ("2027-02-08", "2027-03-09", "2027-05-16", "2027-09-23", "2027-11-26")]
    assert order == sorted(order)


def test_season_duration_window_replaces_fixed_seven_days(monkeypatch, tmp_path, capsys):
    # White Friday 2026-11-27 lasts 4 days: active through 11-30, gone by 12-01
    on_last_day = season_out(monkeypatch, tmp_path / "a", capsys, datetime.datetime(2026, 11, 30, 9))
    assert "ACTIVE NOW" in on_last_day and "### White Friday 2026" in on_last_day
    after = season_out(monkeypatch, tmp_path / "b", capsys, datetime.datetime(2026, 12, 1, 9))
    assert "### White Friday 2026" not in after


def test_season_ramadan_stays_active_past_day_seven(monkeypatch, tmp_path, capsys):
    out = season_out(monkeypatch, tmp_path, capsys, datetime.datetime(2027, 2, 20, 9))
    assert "ACTIVE NOW" in out and "Date: 2027-02-08 (started 12 days ago)" in out


def test_season_end_of_calendar_says_how_far_it_extends(monkeypatch, tmp_path, capsys):
    out = season_out(monkeypatch, tmp_path, capsys, datetime.datetime(2028, 1, 1, 9))
    assert "No upcoming seasons" in out and "extends to 2027-12-04" in out


# ---- forecast -------------------------------------------------------------------------------------
def test_forecast_scales_by_30_over_period_days_from_dated_export(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    import_csv(t, tmp_path,
               "Campaign name,Delivery,Results,Impressions,Clicks (all),Amount spent (USD),"
               "Reporting starts,Reporting ends\n"
               "A,active,10,1000,50,100,2026-10-01,2026-10-14\n")
    opts = {"_extra": {}}
    forecast.run(t, opts)
    d = opts["_extra"]["_data"]
    assert d["period_days"] == 14                       # inclusive range
    assert d["monthly_spend"] == pytest.approx(100 * 30 / 14)
    assert d["monthly_conversions"] == pytest.approx(10 * 30 / 14)


def test_forecast_refuses_when_period_unknown(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    import_csv(t, tmp_path)                              # undated CSV
    opts = {"_extra": {}}
    assert forecast.run(t, opts) == 0
    out = capsys.readouterr().out
    assert "Cannot forecast: the report period is unknown. Re-import with a dated export or pass --days N." in out
    assert "_data" not in opts["_extra"] and "Monthly Projection" not in out


def test_forecast_days_option_overrides_and_rejects_nonsense(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    import_csv(t, tmp_path)
    opts = {"_extra": {}, "days": 10}
    forecast.run(t, opts)
    assert opts["_extra"]["_data"]["monthly_spend"] == pytest.approx(1000 * 3)
    capsys.readouterr()
    forecast.run(t, {"_extra": {}, "days": 0})
    assert "Cannot forecast" in capsys.readouterr().out
