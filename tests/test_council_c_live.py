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
    with pytest.raises(RuntimeError):
        budget_cmd(tenant, camp(100), 120, mutate=MagicMock(side_effect=RuntimeError("boom")))
    assert ledger_of(tenant)[0]["status"] == "pending"
    rc, mutate = budget_cmd(tenant, camp(100), 144)   # would be +44% cumulative
    assert rc == 2
    mutate.assert_not_called()


def test_failed_call_does_not_count_against_cap(tmp_path):
    tenant = make_tenant(tmp_path, META_ENV)
    rc, _ = budget_cmd(tenant, camp(100), 120, mutate=MagicMock(return_value=(False, "nope")))
    assert rc == 1 and ledger_of(tenant)[0]["status"] == "failed"
    rc, _ = budget_cmd(tenant, camp(100), 80)          # baseline still 100 -> -20% ok
    assert rc == 0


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
