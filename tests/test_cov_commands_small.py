"""In-process coverage for forecast, season, tracking, tenants, leads (kept together: each is small)."""
import datetime

import pytest

from cov_helpers import make_tenant, import_csv, patch_workspace
from commands import forecast, season, tracking, tenants, leads, state
from tasks import write_task

READY = ("GOOGLE_ADS_CLIENT_ID=a1\nGOOGLE_ADS_CLIENT_SECRET=a2\nGOOGLE_ADS_REFRESH_TOKEN=a3\n"
         "GOOGLE_ADS_DEVELOPER_TOKEN=a4\nGOOGLE_ADS_CUSTOMER_ID=a5\n")
META = "META_ACCESS_TOKEN=b1\nMETA_AD_ACCOUNT_ID=b2\n"


# ---- forecast -------------------------------------------------------------------------------------
def test_forecast_without_report_says_so(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    assert forecast.run(t) == 0
    assert "No ad-intel report captured yet" in capsys.readouterr().out
    assert not list(t.reports_dir.glob("*-forecast.md"))


def test_forecast_projects_and_judges_against_target(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path, env="TARGET_CPA=10\n")   # observed CPA 1000/58 = 17.24 -> 1.72x
    import_csv(t, tmp_path)
    opts = {"_extra": {}, "days": 7}
    assert forecast.run(t, opts) == 0
    out = capsys.readouterr().out
    data = opts["_extra"]["_data"]
    assert data["period_spend"] == 1000 and data["period_conversions"] == 58
    assert data["monthly_spend"] == pytest.approx(1000 * 30 / 7) and data["campaigns_active"] == 3
    assert data["observed_cpa"] == pytest.approx(1000 / 58) and data["target_cpa"] == 10.0
    assert "1.72x target — cut waste before scaling" in out and "not guarantees" in out


@pytest.mark.parametrize("target,needle", [("20", "at target"), ("15", "within tolerance")])
def test_forecast_target_bands(monkeypatch, tmp_path, capsys, target, needle):
    t = make_tenant(monkeypatch, tmp_path, env=f"TARGET_CPA={target}\n")
    import_csv(t, tmp_path)
    forecast.run(t, {"days": 7})
    assert needle in capsys.readouterr().out


def test_forecast_zero_conversions_has_no_cpa(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path, env="TARGET_CPA=10\n")
    import_csv(t, tmp_path, "Campaign name,Delivery,Results,Impressions,Clicks (all),Amount spent (USD)\n"
                            "A,active,0,1000,10,50\n")
    opts = {"_extra": {}, "days": 7}
    forecast.run(t, opts)
    assert opts["_extra"]["_data"]["observed_cpa"] is None
    assert "Observed CPA:** n/a" in capsys.readouterr().out


# ---- season ---------------------------------------------------------------------------------------
def freeze(monkeypatch, when):
    real = state.collect_snapshot
    monkeypatch.setattr(season, "collect_snapshot", lambda t: {**real(t), "now": when})


def test_season_active_and_prep_window(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    freeze(monkeypatch, datetime.datetime(2026, 11, 29, 9, 0))
    assert season.run(t) == 0
    out = capsys.readouterr().out
    assert "ACTIVE NOW" in out and "White Friday" in out
    assert "UAE National Day" in out and "(3 days away)" in out and "PREP WINDOW OPEN" in out
    assert "Start now:** 3 days left" in out
    assert "### Saudi National Day 2026" not in out          # already past
    assert "Ramadan 2027 (expected, moon-dependent)" in out and "prep starts 2027-01-09" in out
    assert list(t.reports_dir.glob("*-season-plan.md"))


def test_season_active_label_is_not_always_today(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    freeze(monkeypatch, datetime.datetime(2026, 11, 29, 9, 0))   # White Friday started 2026-11-27
    season.run(t)
    out = capsys.readouterr().out
    assert "Date: 2026-11-27 (started 2 days ago)" in out
    assert "(today)" not in out


def test_season_calendar_exhausted(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    freeze(monkeypatch, datetime.datetime(2028, 1, 1, 9, 0))
    assert season.run(t) == 0
    out = capsys.readouterr().out
    assert "No upcoming seasons in the calendar" in out and "ACTIVE NOW" not in out


# ---- tracking -------------------------------------------------------------------------------------
def test_tracking_check_placeholders_means_nothing_configured(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    assert tracking.run(t, {"verb": "check"}) == 0
    out = capsys.readouterr().out
    assert "No integrations configured" in out and "INCOMPLETE (0/5)" in out and "INCOMPLETE (0/2)" in out
    assert "Operator name: not set" in out and "Target CPA: not set" in out
    assert list(t.reports_dir.glob("*-tracking-check.md"))


def test_tracking_check_partial_and_full(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path, env="OPERATOR_NAME=Sam\nTARGET_CPA=9\n" + META)
    tracking.run(t)                                   # default verb is check
    out = capsys.readouterr().out
    assert "| meta-ads | 2/2 | READY |" in out and "Partial setup:** google-ads" in out
    assert "Operator name: set" in out and "Target CPA: set" in out
    t2 = make_tenant(monkeypatch, tmp_path, name="Full", env=READY + META)
    tracking.run(t2, {"verb": "check"})
    assert "All integrations configured" in capsys.readouterr().out


def test_tracking_events(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path, env=META)
    assert tracking.run(t, {"verb": "events"}) == 0
    out = capsys.readouterr().out
    assert "| Meta (Pixel/Conversions API) | ✓ | YES — keys configured |" in out
    assert "| Google Ads (Pixel/CAPI) | ✗ | NO — keys missing |" in out and "COD note" in out


def test_tracking_unknown_verb_fails(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    assert tracking.run(t, {"verb": "bogus"}) == 1
    assert "unknown tracking verb 'bogus'" in capsys.readouterr().err
    assert not list(t.reports_dir.glob("*-tracking-*.md"))


# ---- tenants --------------------------------------------------------------------------------------
def test_tenants_no_clients_folder(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(tenants, "CLIENTS_ROOT", tmp_path / "nope")
    assert tenants.run() == 0
    assert "No clients folder at" in capsys.readouterr().out


def test_tenants_empty_folder(monkeypatch, tmp_path, capsys):
    patch_workspace(monkeypatch, tmp_path)
    assert tenants.run() == 0
    assert "No tenants configured yet" in capsys.readouterr().out


def test_tenants_lists_readiness(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path, name="Alpha", env=META)
    (t.root / "02_Content").mkdir()
    (t.reports_dir / "r.md").write_text("x", encoding="utf-8")
    (t.signals_dir / "s.md").write_text("x", encoding="utf-8")
    (tmp_path / "02_Active_Clients" / "Bare").mkdir()      # folder with neither .env nor STRATEGY.md
    assert tenants.run({}) == 0
    out = capsys.readouterr().out
    assert "# Tenants — 1 configured" in out
    assert "| Alpha | ✓ | ✓ | 1/2 | 1 | 1 | ✓ |" in out
    assert "| Bare | ✗ | ✗ | 0/2 | 0 | 0 | ✗ |" in out


# ---- leads ----------------------------------------------------------------------------------------
def lead_task(t, slug):
    return write_task(t, domain="lead-qualify", priority="high", task_summary=f"Call {slug}", context="c",
                      acceptance_criteria=["a", "b"], linked_signal="none", slug=slug)


def test_leads_none_yet(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    write_task(t, domain="ads", priority="low", task_summary="x", context="c",
               acceptance_criteria=["a", "b"], linked_signal="none", slug="other")   # not a lead task
    assert leads.run(t) == 0
    assert "No lead-qualify tasks yet" in capsys.readouterr().out
    assert not list(t.reports_dir.glob("*-leads-score.md"))


def test_leads_counts_open_and_done(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    lead_task(t, "one")
    done = lead_task(t, "two")
    done.write_text(done.read_text(encoding="utf-8").replace("status: open", "status: done"), encoding="utf-8")
    assert leads.run(t) == 0
    out = capsys.readouterr().out
    assert "**Total lead tasks:** 2" in out and "**Open:** 1" in out and "**Done:** 1" in out
    assert "| high |" in out and "Task" in out
    assert list(t.reports_dir.glob("*-leads-score.md"))


def test_leads_truncates_after_twenty(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    for i in range(22):
        lead_task(t, f"lead-{i:02d}")
    leads.run(t)
    out = capsys.readouterr().out
    assert "**Total lead tasks:** 22" in out and "... and 2 more" in out


# ---- slice E review fixes -------------------------------------------------------------------------
@pytest.mark.parametrize("day,active", [
    (datetime.datetime(2026, 11, 26, 9, 0), False),   # day before start
    (datetime.datetime(2026, 11, 27, 9, 0), True),    # first day
    (datetime.datetime(2026, 11, 30, 9, 0), True),    # last day (start + 4 - 1)
    (datetime.datetime(2026, 12, 1, 9, 0), False),    # day after
])
def test_season_white_friday_boundaries(monkeypatch, tmp_path, capsys, day, active):
    t = make_tenant(monkeypatch, tmp_path)
    freeze(monkeypatch, day)
    season.run(t)
    out = capsys.readouterr().out
    active_block = out.split("## Upcoming Seasons")[0]
    assert ("### White Friday 2026" in active_block) is active


def test_season_runs_until_is_inclusive_last_day(monkeypatch, tmp_path, capsys):
    t = make_tenant(monkeypatch, tmp_path)
    freeze(monkeypatch, datetime.datetime(2026, 11, 28, 9, 0))
    season.run(t)
    assert "Runs until: 2026-11-30" in capsys.readouterr().out


def test_season_ramadan_does_not_overlap_eid(monkeypatch, tmp_path, capsys):
    ramadan = next(e for e in season.SEASONS if e[0].startswith("Ramadan 2027"))
    eid = next(e for e in season.SEASONS if e[0].startswith("Eid al-Fitr 2027"))
    assert season._end(ramadan[1], ramadan[2]) < eid[1]


def test_learning_events_integer_formatting(capsys):
    from commands import calc_commands
    assert calc_commands.cmd_learning({"cpa": 10}) == 0
    default_out = capsys.readouterr().out
    assert calc_commands.cmd_learning({"cpa": 10, "events": 50}) == 0
    assert capsys.readouterr().out == default_out
    assert "50.0" not in default_out


def test_direct_opts_margin_buffer_and_days(monkeypatch, tmp_path, capsys):
    from commands import calc_commands
    base = {"price": 500, "cogs": 150}
    assert calc_commands.cmd_breakeven({**base, "margin_buffer": 1.2}) == 0
    capsys.readouterr()
    assert calc_commands.cmd_breakeven({**base, "margin_buffer": 0.9}) == 2   # <1.0 buffer rejected
    t = make_tenant(monkeypatch, tmp_path)
    import_csv(t, tmp_path)
    assert forecast.run(t, {"days": 10}) == 0
    assert "10 days" in capsys.readouterr().out


def test_live_pull_records_period_days(monkeypatch, tmp_path):
    t = make_tenant(monkeypatch, tmp_path)
    t.reports_dir.mkdir(parents=True, exist_ok=True)
    (t.reports_dir / "2026-11-01-09-live-pull.md").write_text(
        "| Google | C1 | ENABLED | 10 | 5 | 100 | 5 | 50 | 4 | 12.5 |\n", encoding="utf-8")
    ad = state.read_ad_report(t)
    assert ad["source"] == "live" and ad["period_days"] == 7
    assert forecast._report_days(ad, {}) == 7
    assert forecast._report_days({"source": "live", "period_days": 14}, {}) == 14
    assert forecast._report_days({"source": "live"}, {}) == 7   # legacy report without the key
