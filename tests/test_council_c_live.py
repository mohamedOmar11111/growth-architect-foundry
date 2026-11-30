"""Council slice C: live-write hardening (ledger validation, intent recording,
locking, re-fetch, shared budgets, lifetime budgets, money units)."""
import datetime
import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from commands import live
from test_live import make_tenant, META_ENV, GOOGLE_ENV


def camp(budget=100.0, status="ACTIVE"):
    return {"meta:1": {"name": "c", "budget": budget, "status": status, "platform": "meta",
                       "cost": 0.0, "conversions": 0}}


def budget_cmd(tenant, campaigns, new, mutate=None, fresh=None, approved=True):
    mutate = mutate or MagicMock(return_value=(True, "ok"))
    fresh = fresh if fresh is not None else (lambda t, k: dict(campaigns[k]))
    with patch.object(live, "_meta_update_budget", mutate), \
         patch.object(live, "_human_approved", return_value=approved), \
         patch.object(live, "_refetch_campaign", side_effect=fresh), \
         patch.object(live, "append_log"):
        rc = live._cmd_budget(tenant, campaigns,
                              {"campaign_id": "meta:1", "new_budget": new, "confirm": True})
    return rc, mutate


def ledger_of(tenant):
    return json.loads((tenant.reports_dir / live.LEDGER_NAME).read_text())


NOW = datetime.datetime.now().isoformat(timespec="seconds")
GOOD = {"ts": NOW, "key": "meta:1", "from": 100.0, "to": 110.0}


# 1. ledger validation
@pytest.mark.parametrize("bad", [
    "null", "{}", '"str"', "[null]", "[{}]", '[{"x":1}]', "[1]",
    json.dumps([{**GOOD, "from": float("nan")}]),
    json.dumps([{**GOOD, "to": float("inf")}]),
    json.dumps([{**GOOD, "from": 0}]),
    json.dumps([{**GOOD, "from": "100"}]),
    json.dumps([{**GOOD, "key": 5}]),
    json.dumps([{**GOOD, "ts": "yesterday"}]),
    json.dumps([GOOD, {"junk": 1}]),
])
def test_bad_ledger_shapes_fail_closed(tmp_path, bad):
    tenant = make_tenant(tmp_path, META_ENV)
    (tenant.reports_dir / live.LEDGER_NAME).write_text(bad)
    rc, mutate = budget_cmd(tenant, camp(), 110)
    assert rc == 1
    mutate.assert_not_called()


def test_nan_baseline_bypass_is_closed(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    (tenant.reports_dir / live.LEDGER_NAME).write_text(json.dumps([{**GOOD, "from": float("nan")}]))
    rc, mutate = budget_cmd(tenant, camp(), 5000)
    assert rc == 1
    mutate.assert_not_called()


def test_nonfinite_or_zero_current_budget_refused(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    for bad in (float("nan"), float("inf"), 0.0):
        rc, mutate = budget_cmd(tenant, camp(bad), 10)
        assert rc == 2
        mutate.assert_not_called()
    assert not (tenant.reports_dir / live.LEDGER_NAME).exists()


# 2. tamper / delete detection, atomic write, audit trail
def test_deleted_ledger_detected_via_budget_log(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    rc, _ = budget_cmd(tenant, camp(100), 120)
    assert rc == 0
    assert "meta:1" in (tenant.reports_dir / live.BUDGET_LOG_NAME).read_text()
    (tenant.reports_dir / live.LEDGER_NAME).unlink()
    rc, mutate = budget_cmd(tenant, camp(120), 140)
    assert rc == 1
    mutate.assert_not_called()


def test_other_campaign_in_log_does_not_trip_detection(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    (tenant.reports_dir / live.BUDGET_LOG_NAME).write_text(
        f"- {NOW} | meta:999 | 1.00 -> 1.10 | applied\n")
    rc, _ = budget_cmd(tenant, camp(100), 110)
    assert rc == 0


def test_ledger_write_is_atomic_replace(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    with patch.object(live.os, "replace", wraps=live.os.replace) as rep:
        budget_cmd(tenant, camp(100), 110)
    assert rep.called
    assert not list(tenant.reports_dir.glob(".ledger-*"))


# 3. intent recorded before the call
def test_pending_entry_exists_during_platform_call(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    seen = {}

    def mutate(t, cid, new):
        seen["ledger"] = ledger_of(tenant)
        return True, "ok"
    rc, _ = budget_cmd(tenant, camp(100), 110, mutate=mutate)
    assert rc == 0 and seen["ledger"][0]["status"] == "pending"
    assert ledger_of(tenant)[0]["status"] == "applied"


def test_crash_during_call_still_counts(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    rc, _ = budget_cmd(tenant, camp(100), 120, mutate=MagicMock(side_effect=RuntimeError("boom")))
    assert rc == 1
    assert ledger_of(tenant)[0]["status"] == "pending"
    rc, mutate = budget_cmd(tenant, camp(100), 144)   # would be +44% cumulative
    assert rc == 2
    mutate.assert_not_called()


def test_success_with_ledger_finalize_failure_still_exit_0(tmp_path, capsys):
    tenant = make_tenant(tmp_path, META_ENV)
    with patch.object(live, "_finalize_budget_change", side_effect=live.LiveFetchError("disk")):
        rc, _ = budget_cmd(tenant, camp(100), 110)
    assert rc == 0
    assert "WARNING" in capsys.readouterr().err


# 4. concurrency
def test_second_thread_sees_first_entry(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    results = []
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait()
        results.append(live._reserve_budget_change(tenant, "meta:1", 100.0, 120.0)[0])
    ts = [threading.Thread(target=worker) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    # no lost update: both entries are in the ledger
    assert all(results)
    assert len(ledger_of(tenant)) == 2


def test_lock_serialises_read_modify_write(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    path = live._ledger_path(tenant)
    order = []

    def worker(n):
        with live._ledger_lock(path):
            order.append(("in", n))
            threading.Event().wait(0.05)
            order.append(("out", n))
    ts = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert [o[0] for o in order] == ["in", "out", "in", "out"]


# 5. re-fetch before write
def test_budget_changed_while_waiting_refuses_exit_3(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    rc, mutate = budget_cmd(tenant, camp(100), 110, fresh=lambda t, k: camp(150)[k])
    assert rc == live.EXIT_REFUSED
    mutate.assert_not_called()
    assert not (tenant.reports_dir / live.LEDGER_NAME).exists()


def test_status_changed_while_waiting_refuses_exit_3(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    rc, mutate = budget_cmd(tenant, camp(100), 110, fresh=lambda t, k: camp(100, "PAUSED")[k])
    assert rc == live.EXIT_REFUSED
    mutate.assert_not_called()


def test_pause_already_paused_after_approval_exits_0(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    with patch.object(live, "_meta_pause_campaign") as pause, \
         patch.object(live, "_human_approved", return_value=True), \
         patch.object(live, "_refetch_campaign", return_value=camp(100, "PAUSED")["meta:1"]):
        rc = live._cmd_pause(tenant, camp(100), {"campaign_id": "meta:1", "confirm": True})
    assert rc == 0
    pause.assert_not_called()


def test_pause_campaign_vanished_refuses_exit_3(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    with patch.object(live, "_meta_pause_campaign") as pause, \
         patch.object(live, "_human_approved", return_value=True), \
         patch.object(live, "_refetch_campaign", return_value=None):
        rc = live._cmd_pause(tenant, camp(100), {"campaign_id": "meta:1", "confirm": True})
    assert rc == live.EXIT_REFUSED
    pause.assert_not_called()


# 6. google shared budgets
def _google_row(shared, refs):
    return SimpleNamespace(campaign=SimpleNamespace(campaign_budget="customers/1/campaignBudgets/7"),
                           campaign_budget=SimpleNamespace(explicitly_shared=shared, reference_count=refs))


@pytest.mark.parametrize("shared,refs", [(True, 1), (False, 2)])
def test_google_shared_budget_refused(tmp_path, shared, refs):
    tenant = make_tenant(tmp_path, GOOGLE_ENV)
    client = MagicMock()
    client.get_service.return_value.search.return_value = [_google_row(shared, refs)]
    with patch.object(live, "_google_client", return_value=client):
        ok, msg = live._google_update_budget(tenant, "42", 10)
    assert ok is False and "shared budget" in msg
    client.get_service.return_value.mutate_campaign_budgets.assert_not_called()


def test_google_shared_budget_maps_to_exit_2(tmp_path):
    tenant = make_tenant(tmp_path, GOOGLE_ENV)
    campaigns = {"google:42": {"name": "g", "budget": 100.0, "status": "ENABLED", "platform": "google"}}
    with patch.object(live, "_google_update_budget",
                      return_value=(False, live.REFUSED_PREFIX + "shared budget")), \
         patch.object(live, "_human_approved", return_value=True), \
         patch.object(live, "_refetch_campaign", return_value=dict(campaigns["google:42"])), \
         patch.object(live, "append_log"):
        rc = live._cmd_budget(tenant, campaigns,
                              {"campaign_id": "google:42", "new_budget": 110, "confirm": True})
    assert rc == 2
    assert ledger_of(tenant)[0]["status"] == "failed"


# 7. meta lifetime budgets
def test_lifetime_only_campaign_has_zero_budget_and_fails_closed(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    payloads = [{"data": [{"id": "1", "name": "m", "status": "ACTIVE", "lifetime_budget": "500000"}]},
                {"data": []}]
    with patch.object(live, "_meta_get", side_effect=payloads):
        out = live._meta_fetch_campaigns(tenant)
    assert out["1"]["budget"] == 0
    campaigns = {"meta:1": {**out["1"]}}
    rc, mutate = budget_cmd(tenant, campaigns, 10)
    assert rc == 2
    mutate.assert_not_called()


# 8. money units
@pytest.mark.parametrize("amount,cents", [(20.29, 2029), (19.99, 1999), (0.07, 7)])
def test_meta_budget_cents_rounded_not_truncated(tmp_path, amount, cents):
    tenant = make_tenant(tmp_path, META_ENV)
    with patch("requests.post") as post:
        post.return_value = SimpleNamespace(status_code=200, text="")
        live._meta_update_budget(tenant, "9", amount)
    assert post.call_args.kwargs["json"] == {"daily_budget": cents}


@pytest.mark.parametrize("amount,micros", [(20.29, 20_290_000), (19.99, 19_990_000), (0.07, 70_000)])
def test_google_budget_micros_rounded(tmp_path, amount, micros):
    tenant = make_tenant(tmp_path, GOOGLE_ENV)
    client = MagicMock()
    client.get_service.return_value.search.return_value = [_google_row(False, 1)]
    with patch.object(live, "_google_client", return_value=client):
        assert live._google_update_budget(tenant, "42", amount)[0] is True
    assert client.get_type.return_value.update.amount_micros == micros


# ── council fix round: tri-state outcome, reconcile, resolve, no-op, boundary ──

import requests  # noqa: E402


def _resp(code, text=""):
    return SimpleNamespace(status_code=code, text=text)


def test_http_4xx_is_failed_and_not_counted(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    with patch("requests.post", return_value=_resp(400, "bad")):
        outcome, _ = live._meta_update_budget(tenant, "1", 120)
    assert outcome is live.FAILED
    rc, _ = budget_cmd(tenant, camp(100), 120, mutate=MagicMock(return_value=(live.FAILED, "nope")))
    assert rc == 1 and ledger_of(tenant)[0]["status"] == "failed"
    rc, _ = budget_cmd(tenant, camp(100), 80)          # baseline still 100 -> -20% ok
    assert rc == 0


@pytest.mark.parametrize("exc_or_resp", [requests.Timeout("slow"), requests.ConnectionError("x"),
                                         _resp(500, "oops"), _resp(502)])
def test_meta_timeout_conn_5xx_are_unknown(tmp_path, exc_or_resp):
    tenant = make_tenant(tmp_path, META_ENV)
    kw = {"side_effect": exc_or_resp} if isinstance(exc_or_resp, Exception) else {"return_value": exc_or_resp}
    with patch("requests.post", **kw):
        assert live._meta_update_budget(tenant, "1", 120)[0] is live.UNKNOWN
        assert live._meta_pause_campaign(tenant, "1")[0] is live.UNKNOWN


def test_timeout_keeps_pending_and_counts_against_cap(tmp_path, capsys):
    """HIGH regression: 100->120 times out but applied server-side; 144 must still be blocked."""
    tenant = make_tenant(tmp_path, META_ENV)
    with patch("requests.post", side_effect=requests.Timeout("slow")):
        rc, _ = budget_cmd(tenant, camp(100), 120, mutate=live._meta_update_budget)
    assert rc == 1
    assert ledger_of(tenant)[0]["status"] == "pending"
    assert "Outcome unknown: the platform did not confirm." in capsys.readouterr().err
    rc, mutate = budget_cmd(tenant, camp(120), 144)    # account at 120 (it applied): +44% of 100
    assert rc == 2
    mutate.assert_not_called()


def test_mutator_exception_is_unknown_not_traceback(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    rc, _ = budget_cmd(tenant, camp(100), 120, mutate=MagicMock(side_effect=RuntimeError("boom")))
    assert rc == 1 and ledger_of(tenant)[0]["status"] == "pending"


def test_google_api_refusal_failed_transport_unknown(tmp_path):
    tenant = make_tenant(tmp_path, GOOGLE_ENV)
    client = MagicMock()
    client.get_service.return_value.search.return_value = [_google_row(False, 1)]
    svc = client.get_service.return_value.mutate_campaign_budgets
    refusal = Exception("refused")
    refusal.failure = SimpleNamespace(errors=[SimpleNamespace(error_code="X")])
    with patch.object(live, "_google_client", return_value=client):
        svc.side_effect = refusal
        assert live._google_update_budget(tenant, "42", 10)[0] is live.FAILED
        svc.side_effect = TimeoutError("deadline")
        assert live._google_update_budget(tenant, "42", 10)[0] is live.UNKNOWN
        client.get_service.return_value.mutate_campaigns.side_effect = TimeoutError("deadline")
        assert live._google_pause_campaign(tenant, "42")[0] is live.UNKNOWN


def _pending(tenant, frm, to, age_s):
    ts = (datetime.datetime.now() - datetime.timedelta(seconds=age_s)).isoformat(timespec="seconds")
    (tenant.reports_dir / live.LEDGER_NAME).write_text(json.dumps(
        [{"ts": ts, "key": "meta:1", "from": frm, "to": to, "status": "pending", "id": "abc"}]))


def test_reconcile_current_equals_to_marks_applied(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    _pending(tenant, 100.0, 120.0, 10)
    rc, _ = budget_cmd(tenant, camp(120), 110)
    assert rc == 0
    assert ledger_of(tenant)[0]["status"] == "applied"


def test_reconcile_unchanged_and_old_marks_failed(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    _pending(tenant, 100.0, 120.0, 600)
    rc, _ = budget_cmd(tenant, camp(100), 80)
    assert rc == 0
    assert ledger_of(tenant)[0]["status"] == "failed"


def test_reconcile_unchanged_but_recent_stays_pending(tmp_path, capsys):
    tenant = make_tenant(tmp_path, META_ENV)
    _pending(tenant, 100.0, 120.0, 30)
    budget_cmd(tenant, camp(100), 80)
    assert ledger_of(tenant)[0]["status"] == "pending"
    assert "unresolved" in capsys.readouterr().out


def test_reconcile_unrelated_value_stays_pending(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    _pending(tenant, 100.0, 120.0, 900)
    budget_cmd(tenant, camp(110), 105)
    assert ledger_of(tenant)[0]["status"] == "pending"


def resolve(tenant, flag, approved=True, confirm=True):
    with patch.object(live, "_human_approved", return_value=approved) as ap:
        rc = live._dispatch(tenant, "budget-resolve", {}, {"campaign_id": "meta:1", flag: True,
                                                          "confirm": confirm})
    return rc, ap


@pytest.mark.parametrize("flag", ["applied", "failed"])
def test_budget_resolve_settles_pending(tmp_path, flag):
    tenant = make_tenant(tmp_path, META_ENV)
    _pending(tenant, 100.0, 120.0, 10)
    rc, ap = resolve(tenant, flag)
    assert rc == 0 and ap.called
    assert ledger_of(tenant)[0]["status"] == flag
    assert flag in (tenant.reports_dir / live.BUDGET_LOG_NAME).read_text()


def test_budget_resolve_needs_typed_key_and_confirm(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    _pending(tenant, 100.0, 120.0, 10)
    rc, _ = resolve(tenant, "failed", approved=False)
    assert rc == live.EXIT_REFUSED and ledger_of(tenant)[0]["status"] == "pending"
    rc, ap = resolve(tenant, "failed", confirm=False)
    assert rc == 0 and not ap.called and ledger_of(tenant)[0]["status"] == "pending"


def test_budget_resolve_requires_exactly_one_flag(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    assert live._cmd_budget_resolve(tenant, {"campaign_id": "meta:1", "confirm": True}) == 2
    assert live._cmd_budget_resolve(tenant, {"campaign_id": "meta:1", "applied": True,
                                             "failed": True, "confirm": True}) == 2


def test_noop_budget_makes_no_api_or_ledger_call(tmp_path, capsys):
    tenant = make_tenant(tmp_path, META_ENV)
    rc, mutate = budget_cmd(tenant, camp(100), 100)
    assert rc == 0 and "No change: budget already 100.00" in capsys.readouterr().out
    mutate.assert_not_called()
    assert not (tenant.reports_dir / live.LEDGER_NAME).exists()


def test_finalize_oserror_after_success_exits_0_with_warning(tmp_path, capsys):
    tenant = make_tenant(tmp_path, META_ENV)
    with patch.object(live, "_finalize_budget_change", side_effect=OSError("disk full")):
        rc, mutate = budget_cmd(tenant, camp(100), 110)
    assert rc == 0 and mutate.called
    err = capsys.readouterr().err
    assert "SUCCEEDED" in err and "pending" in err
    assert ledger_of(tenant)[0]["status"] == "pending"


def test_budget_log_append_oserror_after_success_exits_0(tmp_path, capsys):
    tenant = make_tenant(tmp_path, META_ENV)
    mutate = MagicMock(return_value=(True, "ok"))
    with patch.object(live, "_append_budget_log", side_effect=OSError("ro")), \
         patch.object(live, "append_log", side_effect=OSError("ro")), \
         patch.object(live, "_meta_update_budget", mutate), \
         patch.object(live, "_human_approved", return_value=True), \
         patch.object(live, "_refetch_campaign", side_effect=lambda t, k: dict(camp(100)[k])):
        rc = live._cmd_budget(tenant, camp(100), {"campaign_id": "meta:1", "new_budget": 110,
                                                 "confirm": True})
    assert rc == 0 and "WARNING" in capsys.readouterr().err


def test_pending_write_oserror_no_api_call_clean_exit_1(tmp_path, capsys):
    tenant = make_tenant(tmp_path, META_ENV)
    with patch.object(live, "_write_ledger_atomic", side_effect=OSError("ro")):
        rc, mutate = budget_cmd(tenant, camp(100), 110)
    assert rc == 1
    mutate.assert_not_called()
    assert "nothing was sent" in capsys.readouterr().err


@pytest.mark.parametrize("cur,new", [(7, 8.4), (3, 3.6), (9, 10.8), (100, 120), (100, 80)])
def test_exact_boundary_not_false_blocked(tmp_path, cur, new):
    tenant = make_tenant(tmp_path, META_ENV)
    rc, mutate = budget_cmd(tenant, camp(cur), new)
    assert rc == 0 and mutate.called


def test_just_over_boundary_still_blocked(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    rc, mutate = budget_cmd(tenant, camp(100), 120.01)
    assert rc == 2
    mutate.assert_not_called()


def test_final_status_logged_to_budget_log(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    budget_cmd(tenant, camp(100), 110)
    lines = (tenant.reports_dir / live.BUDGET_LOG_NAME).read_text().splitlines()
    assert lines[0].endswith("| pending") and lines[-1].endswith("| applied")


def test_lock_timeout_message_names_lock_and_other_command(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    path = live._ledger_path(tenant)
    errs = []

    def contend():
        try:
            with live._ledger_lock(path, timeout=0.2):
                pass
        except live.LiveFetchError as e:
            errs.append(str(e))
    with live._ledger_lock(path):
        th = threading.Thread(target=contend)
        th.start()
        th.join()
    assert errs and ".lock" in errs[0] and "another live command may be running" in errs[0]


def test_cap_is_cumulative_against_earliest_from_documented():
    assert "EARLIEST 'from'" in live.__doc__ and "100->120->80->120" in live.__doc__
