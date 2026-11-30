"""growth_engine.commands.live — live ad account operations.

This module is the ONLY place in the command layer that talks to external
APIs. Every other command reads from files on disk — this one reads from
(and writes to) live ad accounts.

Safety model (non-negotiable):
  - READ verbs (pull, optimize): fail loud if a configured platform's API call
    fails — a failed pull is NEVER reported as "no campaigns". Never modify.
  - WRITE verbs (pause, budget): require --confirm AND a person typing the
    campaign key at an interactive terminal (an AI agent's shell has none, so
    it cannot self-approve). The exact change is printed BEFORE the write. A
    write is refused outright if any platform's fetch failed (stale/partial).
  - Budget changes are capped at 20% CUMULATIVE per campaign over a rolling
    7-day window (ledger in the tenant's 04_Reports/), so repeated small
    steps cannot compound past the learning-phase guardrail.
  - Design choice: the cap is measured against the EARLIEST 'from' in the
    window, not against the current value. So 100->120->80->120 is allowed
    (every point stays within +/-20% of 100, even though 80->120 is a +50% step).
    Add a per-step cap if the learning-phase concern is per step.
  - Mutators return a tri-state outcome: APPLIED (True), FAILED (False: the
    platform definitely did not apply it: HTTP 4xx, Google API refusal with an
    error code, or a failure before any request was sent) or UNKNOWN (None:
    timeout, connection error, 5xx, any other exception). Only FAILED releases
    the cap; UNKNOWN keeps the ledger entry 'pending' (it still counts). Pending
    entries auto-reconcile on the next budget run, or via `live budget-resolve`.

Honest limits (read before trusting this as a security boundary):
  - The campaign key a person must type is PRINTED in the prompt, so an agent
    that wraps the command in a pseudo-terminal can read it and answer.
  - Ad-platform tokens live in the tenant .env, readable by any agent with
    shell access; such an agent can call the platform APIs directly and bypass
    this module entirely. The ledger and budget-log.md raise the bar (tamper /
    delete detection) but an agent with write access can edit both.
  The real control is the human-typed key plus keeping agent permission prompts on.

Platform support: Google Ads (google-ads SDK; MCC via GOOGLE_ADS_LOGIN_CUSTOMER_ID)
and Meta (raw REST). New platforms: add a fetcher + mutator pair.
"""

from __future__ import annotations

import datetime
import json
import contextlib
import math
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from tenant import TenantContext, TenantConfigError
from utils import FENCE_NOTE, append_log, fence, sanitize_text

GRAPH_API_VERSION = "v25.0"  # v21.0 expires 2027-01-21; v25.0 is supported to 2028-07-29
MAX_META_PAGES = 50  # 50 pages x 200 rows; beyond this we refuse rather than report partial data
MAX_BUDGET_CHANGE_PCT = 0.20  # rule 3: respect learning
EXIT_REFUSED = 3  # a safety gate refused the action (distinct from failure=1, bad input=2)
BUDGET_WINDOW_DAYS = 7
LEDGER_NAME = "budget-ledger.json"
BUDGET_LOG_NAME = "budget-log.md"
LOCK_TIMEOUT_S = 10.0
REFUSED_PREFIX = "REFUSED: "  # mutator message prefix meaning "safety refusal", mapped to exit 2
LEDGER_STATUSES = ("pending", "applied", "failed")
CAP_EPSILON = 1e-9  # exact-boundary float noise (7 -> 8.4 computes as 20.000000000000004%)
PENDING_STALE_S = 300  # a pending entry whose budget never moved is 'failed' after 5 minutes
MONEY_TOLERANCE = 0.005  # half a cent: budgets are compared after cent/micro rounding
APPLIED, FAILED, UNKNOWN = True, False, None  # tri-state mutator outcome
UNKNOWN_OUTCOME_MSG = ("Outcome unknown: the platform did not confirm. The change may have been "
                       "applied. Check the account; the cap still counts it.")

GOOGLE_KEYS = ("GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET",
               "GOOGLE_ADS_REFRESH_TOKEN", "GOOGLE_ADS_DEVELOPER_TOKEN",
               "GOOGLE_ADS_CUSTOMER_ID")
META_KEYS = ("META_ACCESS_TOKEN", "META_AD_ACCOUNT_ID")


def _human_approved(target: str) -> bool:
    """Live writes need a person at a terminal, whatever agent launched this.

    --confirm is just a flag, so a prompt-injected agent can add it. Agent
    tool shells run commands without a terminal, so requiring a typed answer
    on a real TTY means the user must run the write themselves. Limit: an
    agent that attaches a pseudo-terminal could still answer; keep agent
    permission prompts on for these commands too.
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("\n   REFUSED: live writes must be approved by a person at a terminal.\n"
              "   This command was not run from an interactive terminal (an AI agent's\n"
              "   shell is not one). Run the same command yourself in a terminal.",
              file=sys.stderr)
        return False
    try:
        typed = input(f"   Type exactly '{target}' (not 'yes') to apply this change: ").strip()
    except EOFError:
        return False
    if typed != target:
        print("   Approval text did not match. No changes made.", file=sys.stderr)
        return False
    return True


class LiveFetchError(RuntimeError):
    """A configured platform's API call failed. Distinct from 'not configured'
    and from 'configured but genuinely has zero campaigns'."""


def _is_configured(tenant: TenantContext, keys: tuple[str, ...]) -> bool:
    try:
        tenant.require(*keys)
        return True
    except TenantConfigError:
        return False


# ── Google Ads ──────────────────────────────────────────────────────────────

def _google_client(tenant: TenantContext):
    """Build a Google Ads client. Raises LiveFetchError if the SDK is missing
    or the credentials are rejected by the SDK."""
    try:
        from google.ads.googleads.client import GoogleAdsClient
    except ImportError as exc:
        raise LiveFetchError(
            "google-ads SDK not installed — run: pip install google-ads") from exc
    config = {
        "client_id": tenant.env["GOOGLE_ADS_CLIENT_ID"],
        "client_secret": tenant.env["GOOGLE_ADS_CLIENT_SECRET"],
        "refresh_token": tenant.env["GOOGLE_ADS_REFRESH_TOKEN"],
        "developer_token": tenant.env["GOOGLE_ADS_DEVELOPER_TOKEN"],
        "use_proto_plus": True,
    }
    login = tenant.env.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID")  # agency MCC
    if login:
        config["login_customer_id"] = login.replace("-", "")
    try:
        return GoogleAdsClient.load_from_dict(config)
    except (ValueError, KeyError, *_google_errors()) as exc:
        raise LiveFetchError(f"Google Ads client init failed: {_gerr(tenant, exc)}") from exc


def _gerr(tenant: TenantContext, exc: Exception) -> str:
    """Google exception text with this tenant's credentials scrubbed."""
    return _safe_error(exc, *(tenant.env.get(k, "") for k in (
        "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN", "GOOGLE_ADS_DEVELOPER_TOKEN")))


def _google_errors() -> tuple[type[Exception], ...]:
    """API errors AND auth errors (bad/revoked OAuth client or token raise
    GoogleAuthError, not GoogleAdsException)."""
    from google.ads.googleads.errors import GoogleAdsException
    from google.auth.exceptions import GoogleAuthError
    return (GoogleAdsException, GoogleAuthError)


def _google_customer_id(tenant: TenantContext) -> str:
    return tenant.env["GOOGLE_ADS_CUSTOMER_ID"].replace("-", "")


def _google_fetch_campaigns(tenant: TenantContext) -> dict[str, dict]:
    """Pull live Google Ads campaigns. Raises LiveFetchError on any failure."""
    client = _google_client(tenant)
    ga_service = client.get_service("GoogleAdsService")
    try:
        response = ga_service.search(
            customer_id=_google_customer_id(tenant),
            query="""
                SELECT campaign.id, campaign.name, campaign.status,
                       campaign_budget.amount_micros,
                       metrics.impressions, metrics.clicks,
                       metrics.cost_micros, metrics.conversions,
                       segments.date
                FROM campaign
                WHERE campaign.status IN ('ENABLED', 'PAUSED')
                  AND segments.date DURING LAST_7_DAYS
            """,
        )
        rows = list(response)
    except _google_errors() as exc:
        raise LiveFetchError(f"Google Ads API error: {_gerr(tenant, exc)}") from exc

    campaigns: dict[str, dict] = {}
    for row in rows:
        cid = str(row.campaign.id)
        if cid not in campaigns:
            campaigns[cid] = {
                "id": cid, "name": sanitize_text(row.campaign.name),
                "status": row.campaign.status.name,
                "budget": row.campaign_budget.amount_micros / 1_000_000,
                "platform": "google",
                "impressions": 0, "clicks": 0, "cost": 0.0, "conversions": 0.0,
            }
        c = campaigns[cid]
        c["impressions"] += row.metrics.impressions
        c["clicks"] += row.metrics.clicks
        c["cost"] += row.metrics.cost_micros / 1_000_000
        c["conversions"] += row.metrics.conversions
    return _finish_rates(campaigns)


def _google_outcome(exc: Exception) -> bool | None:
    """FAILED only for a Google API refusal that carries an error code; anything
    else (transport error, auth error mid-flight, unknown) may have been applied."""
    errors = getattr(getattr(exc, "failure", None), "errors", None)
    return FAILED if errors else UNKNOWN


def _google_pause_campaign(tenant: TenantContext, campaign_id: str) -> tuple[bool | None, str]:
    """Pause a Google Ads campaign. Returns (outcome, message); see APPLIED/FAILED/UNKNOWN."""
    client = _google_client(tenant)
    customer_id = _google_customer_id(tenant)
    campaign_service = client.get_service("CampaignService")
    operation = client.get_type("CampaignOperation")
    operation.update.resource_name = campaign_service.campaign_path(customer_id, campaign_id)
    operation.update.status = client.enums.CampaignStatusEnum.PAUSED
    mask = client.get_type("FieldMask")
    mask.paths.append("status")
    operation.update_mask.CopyFrom(mask)
    try:
        response = campaign_service.mutate_campaigns(
            customer_id=customer_id, operations=[operation])
    except Exception as exc:  # noqa: BLE001 - transport errors are not Google exception types
        return _google_outcome(exc), f"Failed to pause Google Ads campaign {campaign_id}: {_gerr(tenant, exc)}"
    return APPLIED, f"Google Ads campaign {campaign_id} paused: {response.results[0].resource_name}"


def _google_update_budget(tenant: TenantContext, campaign_id: str,
                          new_budget: float) -> tuple[bool | None, str]:
    """Update a Google Ads campaign budget. Returns (outcome, message)."""
    client = _google_client(tenant)
    customer_id = _google_customer_id(tenant)
    ga_service = client.get_service("GoogleAdsService")
    try:
        found = list(ga_service.search(
            customer_id=customer_id,
            query=("SELECT campaign.campaign_budget, campaign_budget.explicitly_shared, "
                   "campaign_budget.reference_count FROM campaign "
                   f"WHERE campaign.id = {int(campaign_id)}"),
        ))
    except (*_google_errors(), ValueError) as exc:
        return FAILED, f"Could not look up campaign {campaign_id}: {_gerr(tenant, exc)}"  # read-only
    if not found or not found[0].campaign.campaign_budget:
        return FAILED, f"Campaign {campaign_id} not found or has no budget."

    shared = found[0].campaign_budget
    if shared.explicitly_shared or shared.reference_count > 1:
        return FAILED, (f"{REFUSED_PREFIX}campaign {campaign_id} uses a shared budget; changing it would "
                       "change other campaigns too, and the cap/ledger track one campaign. "
                       "Change it in the ad platform UI.")

    budget_service = client.get_service("CampaignBudgetService")
    operation = client.get_type("CampaignBudgetOperation")
    operation.update.resource_name = found[0].campaign.campaign_budget
    operation.update.amount_micros = int(round(new_budget * 1_000_000))
    mask = client.get_type("FieldMask")
    mask.paths.append("amount_micros")
    operation.update_mask.CopyFrom(mask)
    try:
        result = budget_service.mutate_campaign_budgets(
            customer_id=customer_id, operations=[operation])
    except Exception as exc:  # noqa: BLE001 - transport errors are not Google exception types
        return _google_outcome(exc), f"Failed to update budget: {_gerr(tenant, exc)}"
    return APPLIED, f"Google Ads budget updated to {new_budget:.2f}: {result.results[0].resource_name}"


# ── Meta Ads ────────────────────────────────────────────────────────────────

def _safe_error(exc: Exception, *secrets: str) -> str:
    """Error text with credentials scrubbed. requests embeds the full URL
    (including ?access_token=...) in its exception messages."""
    text = str(exc)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _meta_get(url: str, params: dict) -> dict:
    import requests
    try:
        resp = requests.get(url, params=params, timeout=30)
        resp.raise_for_status()
        return resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise LiveFetchError(
            f"Meta Ads API call failed: {_safe_error(exc, params.get('access_token', ''))}") from exc


def _meta_get_all(url: str, params: dict) -> list[dict]:
    """All rows of a Graph list endpoint, following cursors. Fails closed: if the account has more
    than MAX_META_PAGES pages, raise instead of silently under-reporting spend."""
    rows: list[dict] = []
    page_params = dict(params)
    for _ in range(MAX_META_PAGES):
        page = _meta_get(url, page_params)
        rows.extend(page.get("data", []))
        paging = page.get("paging") or {}
        after = (paging.get("cursors") or {}).get("after")
        if not paging.get("next") or not after:
            return rows
        page_params = {**params, "after": after}
    raise LiveFetchError(f"Meta returned more than {MAX_META_PAGES} pages; refusing to report partial data.")


def _meta_fetch_campaigns(tenant: TenantContext) -> dict[str, dict]:
    """Pull live Meta campaigns + 7d insights. Raises LiveFetchError on failure."""
    access_token, ad_account_id = tenant.require(*META_KEYS)
    base = f"https://graph.facebook.com/{GRAPH_API_VERSION}/act_{ad_account_id}"
    campaign_rows = _meta_get_all(f"{base}/campaigns", {
        "fields": "id,name,status,daily_budget,lifetime_budget",
        "access_token": access_token, "limit": 200})

    campaigns: dict[str, dict] = {}
    for row in campaign_rows:
        # daily_budget only: writes set daily_budget, so a lifetime-only campaign
        # must read as 0 and trip the "no campaign-level budget" fail-closed path.
        budget_cents = row.get("daily_budget") or "0"
        campaigns[row["id"]] = {
            "id": row["id"], "name": sanitize_text(row["name"]), "status": row["status"],
            "budget": int(budget_cents) / 100, "platform": "meta",
            "impressions": 0, "clicks": 0, "cost": 0.0, "conversions": 0.0,
        }

    today = datetime.date.today()
    insight_rows = _meta_get_all(f"{base}/insights", {
        "level": "campaign",
        "fields": "campaign_id,impressions,clicks,spend,actions",
        "time_range": json.dumps({"since": (today - datetime.timedelta(days=7)).isoformat(),
                                  "until": today.isoformat()}),
        "time_increment": 1, "access_token": access_token, "limit": 500})

    from loops.meta_ads import count_conversions
    for row in insight_rows:
        c = campaigns.get(row["campaign_id"])
        if c is None:
            continue
        c["impressions"] += int(row.get("impressions", 0))
        c["clicks"] += int(row.get("clicks", 0))
        c["cost"] += float(row.get("spend", 0))
        c["conversions"] += count_conversions(row.get("actions", []))
    return _finish_rates(campaigns)


def _meta_post(tenant: TenantContext, campaign_id: str, body: dict,
               ok_msg: str, fail_msg: str) -> tuple[bool | None, str]:
    """POST a mutation. 200 -> APPLIED; HTTP 4xx -> FAILED (the platform refused);
    timeout / connection error / 5xx / anything else -> UNKNOWN (may have applied)."""
    import requests
    access_token, _ = tenant.require(*META_KEYS)
    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{campaign_id}"
    try:
        resp = requests.post(url, params={"access_token": access_token},
                             json=body, timeout=30)
    except requests.RequestException as exc:
        return UNKNOWN, f"{fail_msg}: {_safe_error(exc, access_token)}"
    if resp.status_code == 200:
        return APPLIED, ok_msg
    detail = f"{fail_msg}: {_safe_error(Exception(resp.text), access_token)}"
    return (FAILED if 400 <= resp.status_code < 500 else UNKNOWN), detail


def _meta_pause_campaign(tenant: TenantContext, campaign_id: str) -> tuple[bool | None, str]:
    return _meta_post(tenant, campaign_id, {"status": "PAUSED"},
                      f"Meta campaign {campaign_id} paused.",
                      f"Failed to pause Meta campaign {campaign_id}")


def _meta_update_budget(tenant: TenantContext, campaign_id: str,
                        new_budget: float) -> tuple[bool | None, str]:
    """Daily budget, in cents on the wire."""
    return _meta_post(tenant, campaign_id, {"daily_budget": int(round(new_budget * 100))},
                      f"Meta campaign {campaign_id} budget updated to {new_budget:.2f}.",
                      "Failed to update Meta budget")


def _finish_rates(campaigns: dict[str, dict]) -> dict[str, dict]:
    for c in campaigns.values():
        c["ctr"] = (c["clicks"] / c["impressions"] * 100) if c["impressions"] else 0.0
        c["cpa"] = (c["cost"] / c["conversions"]) if c["conversions"] else None
    return campaigns


# ── Cumulative budget guardrail ─────────────────────────────────────────────

def _ledger_path(tenant: TenantContext) -> Path:
    return tenant.reports_dir / LEDGER_NAME


def _bad_ledger(path: Path, why: str) -> LiveFetchError:
    return LiveFetchError(f"Budget ledger invalid ({path}): {why}")


def _positive_finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def _validate_ledger(path: Path, data: Any) -> list[dict]:
    if not isinstance(data, list):
        raise _bad_ledger(path, "top level must be a list")
    for i, e in enumerate(data):
        if not isinstance(e, dict):
            raise _bad_ledger(path, f"entry {i} is not an object")
        if not isinstance(e.get("key"), str):
            raise _bad_ledger(path, f"entry {i} has no string 'key'")
        if not (_positive_finite(e.get("from")) and _positive_finite(e.get("to"))):
            raise _bad_ledger(path, f"entry {i} needs finite 'from'/'to' > 0")
        try:
            datetime.datetime.fromisoformat(e["ts"])
        except (KeyError, TypeError, ValueError):
            raise _bad_ledger(path, f"entry {i} has no valid 'ts'") from None
        if e.get("status", "applied") not in LEDGER_STATUSES:
            raise _bad_ledger(path, f"entry {i} has unknown status")
    return data


def _read_ledger(path: Path) -> list[dict]:
    """Fail closed on anything but a well-formed ledger: a corrupt or doctored
    ledger (e.g. NaN 'from', which makes every cap comparison False) must not
    silently disable the cap."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LiveFetchError(f"Budget ledger unreadable ({path}): {exc}") from exc
    return _validate_ledger(path, data)


def budget_baseline(ledger: list[dict], key: str, current: float,
                    now: datetime.datetime | None = None) -> float:
    """The budget the 20% cap is measured against: the earliest 'from' value
    recorded for this campaign inside the rolling window, else the live budget."""
    now = now or datetime.datetime.now()
    cutoff = now - datetime.timedelta(days=BUDGET_WINDOW_DAYS)
    recent = [e for e in ledger
              if e["key"] == key and e.get("status") != "failed" and datetime.datetime.fromisoformat(e["ts"]) >= cutoff]
    return min(recent, key=lambda e: e["ts"])["from"] if recent else current


def _write_ledger_atomic(path: Path, ledger: list[dict]) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".ledger-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(ledger, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _try_lock(f, msvcrt, fcntl) -> bool:
    try:
        if msvcrt:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(f, msvcrt, fcntl) -> None:
    with contextlib.suppress(OSError):
        if msvcrt:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def _ledger_lock(path: Path, timeout: float = LOCK_TIMEOUT_S):
    """Exclusive lock around ledger read-modify-write (msvcrt / fcntl, else an
    exclusive-create lockfile). Raises LiveFetchError on timeout (fail closed)."""
    try:
        import msvcrt
    except ImportError:
        msvcrt = None
    try:
        import fcntl
    except ImportError:
        fcntl = None
    lock_path = path.with_suffix(".lock")
    deadline = time.monotonic() + timeout
    timed_out = LiveFetchError(f"Timed out waiting for the budget ledger lock ({lock_path}); "
                               "another live command may be running.")
    if msvcrt or fcntl:
        with open(lock_path, "a+b") as f:
            while not _try_lock(f, msvcrt, fcntl):
                if time.monotonic() > deadline:
                    raise timed_out
                time.sleep(0.02)
            try:
                yield
            finally:
                _unlock(f, msvcrt, fcntl)
        return
    while True:  # fallback: exclusive-create lockfile
        try:
            os.close(os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            if time.monotonic() > deadline:
                raise timed_out from None
            time.sleep(0.02)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            os.unlink(lock_path)


def _log_history_keys(log_path: Path, cutoff: datetime.datetime) -> set[str]:
    """Campaign keys with a budget-log.md entry inside the window.
    Line format: '- <iso ts> | <key> | <from> -> <to> | <status>'."""
    if not log_path.exists():
        return set()
    keys: set[str] = set()
    for line in log_path.read_text(encoding="utf-8").splitlines():
        parts = [p.strip() for p in line.lstrip("- ").split("|")]
        if len(parts) < 2:
            continue
        try:
            if datetime.datetime.fromisoformat(parts[0]) >= cutoff:
                keys.add(parts[1])
        except ValueError:
            continue
    return keys


def _check_history(tenant: TenantContext, ledger: list[dict], key: str) -> None:
    """Tamper/delete detection: the audit log remembers a change the ledger has
    forgotten. ponytail: this only raises the bar; a shell agent with write
    access can edit BOTH files. The real control is the human-typed key."""
    cutoff = datetime.datetime.now() - datetime.timedelta(days=BUDGET_WINDOW_DAYS)
    if key in _log_history_keys(tenant.reports_dir / BUDGET_LOG_NAME, cutoff) \
            and not any(e["key"] == key for e in ledger):
        raise LiveFetchError("Budget ledger is missing history (deleted or edited). "
                             "Change this budget in the ad platform UI.")


def _append_budget_log(tenant: TenantContext, key: str, old: float, new: float, status: str) -> None:
    ts = datetime.datetime.now().isoformat(timespec="seconds")
    with open(tenant.reports_dir / BUDGET_LOG_NAME, "a", encoding="utf-8") as f:
        f.write(f"- {ts} | {key} | {old:.2f} -> {new:.2f} | {status}\n")


def _reserve_budget_change(tenant: TenantContext, key: str, current: float,
                           new: float) -> tuple[str | None, float]:
    """Under the lock: re-read the ledger, re-check the cap against it, and write a
    'pending' entry BEFORE the platform call (a crash after this still counts).
    Returns (entry_id, baseline); entry_id is None if the cap now blocks it."""
    path = _ledger_path(tenant)
    with _ledger_lock(path):
        ledger = _read_ledger(path)
        _check_history(tenant, ledger, key)
        baseline = budget_baseline(ledger, key, current)
        if baseline <= 0 or abs(new - baseline) / baseline > MAX_BUDGET_CHANGE_PCT + CAP_EPSILON:
            return None, baseline
        entry_id = uuid.uuid4().hex
        ledger.append({"ts": datetime.datetime.now().isoformat(timespec="seconds"),
                       "key": key, "from": current, "to": new,
                       "status": "pending", "id": entry_id})
        _write_ledger_atomic(path, ledger)
        try:
            _append_budget_log(tenant, key, current, new, "pending")
        except OSError as exc:  # the ledger (source of truth) is written; the log is only the audit trail
            print(f"WARNING: could not write {BUDGET_LOG_NAME}: {exc}", file=sys.stderr)
    return entry_id, baseline


def _finalize_budget_change(tenant: TenantContext, entry_id: str, status: str) -> dict | None:
    """Set the entry's final status (ledger write only). Returns the entry."""
    path = _ledger_path(tenant)
    done = None
    with _ledger_lock(path):
        ledger = _read_ledger(path)
        for e in ledger:
            if e.get("id") == entry_id:
                e["status"] = status
                done = dict(e)
        _write_ledger_atomic(path, ledger)
    return done


def _log_final(tenant: TenantContext, entry: dict | None, status: str) -> None:
    """Audit line for the final status; never fatal (the ledger already holds it)."""
    if entry is None:
        return
    try:
        _append_budget_log(tenant, entry["key"], entry["from"], entry["to"], status)
    except OSError as exc:
        print(f"WARNING: could not write {BUDGET_LOG_NAME}: {exc}", file=sys.stderr)


def _resolve_pending(tenant: TenantContext, key: str,
                     decide) -> tuple[list[tuple[dict, str]], list[dict]]:
    """Under the lock, settle this campaign's pending entries. `decide(entry)` returns
    a final status or None (leave pending). Returns (settled [(entry, status)], still pending)."""
    path = _ledger_path(tenant)
    settled: list[tuple[dict, str]] = []
    left: list[dict] = []
    with _ledger_lock(path):
        ledger = _read_ledger(path)
        for e in ledger:
            if e["key"] != key or e.get("status") != "pending":
                continue
            status = decide(e)
            if status is None:
                left.append(dict(e))
            else:
                e["status"] = status
                settled.append((dict(e), status))
        if settled:
            _write_ledger_atomic(path, ledger)
    return settled, left


def _reconcile_pending(tenant: TenantContext, key: str, current: float,
                       now: datetime.datetime | None = None) -> None:
    """Settle stuck 'pending' entries against the freshly fetched budget:
    current == to -> applied; current == from and older than 5 minutes -> failed;
    otherwise leave pending (and say so)."""
    now = now or datetime.datetime.now()

    def decide(e: dict) -> str | None:
        if abs(current - e["to"]) <= MONEY_TOLERANCE:
            return "applied"
        age = (now - datetime.datetime.fromisoformat(e["ts"])).total_seconds()
        if abs(current - e["from"]) <= MONEY_TOLERANCE and age > PENDING_STALE_S:
            return "failed"
        return None

    settled, left = _resolve_pending(tenant, key, decide)
    for entry, status in settled:
        print(f"   Reconciled earlier pending change {entry['from']:.2f} -> {entry['to']:.2f} "
              f"({entry['ts']}): marked {status} (account shows {current:.2f}).")
        _log_final(tenant, entry, status)
    for e in left:
        print(f"   Pending change {e['from']:.2f} -> {e['to']:.2f} ({e['ts']}) is unresolved: "
              f"account shows {current:.2f}. Left pending; it still counts against the cap. "
              f"Once checked: live budget-resolve --campaign-id {key} --applied|--failed")


def _refetch_campaign(tenant: TenantContext, key: str) -> dict | None:
    """Fresh state of one campaign (reuses the platform fetch helpers).
    Raises LiveFetchError if the fetch fails; None if the campaign vanished."""
    platform, cid = _parse_platform_key(key)
    fetch = {"google": _google_fetch_campaigns, "meta": _meta_fetch_campaigns}[platform]
    return fetch(tenant).get(cid)


# ── Unified fetch ───────────────────────────────────────────────────────────

def _fetch_all(tenant: TenantContext) -> tuple[dict[str, dict], dict[str, str], list[str]]:
    """Pull from every configured platform.
    Returns (campaigns keyed 'platform:id', errors by platform, configured platforms)."""
    campaigns: dict[str, dict] = {}
    errors: dict[str, str] = {}
    configured: list[str] = []
    for platform, keys, fetch in (("google", GOOGLE_KEYS, _google_fetch_campaigns),
                                  ("meta", META_KEYS, _meta_fetch_campaigns)):
        if not _is_configured(tenant, keys):
            continue
        configured.append(platform)
        try:
            for cid, c in fetch(tenant).items():
                campaigns[f"{platform}:{cid}"] = c
        except LiveFetchError as exc:
            errors[platform] = str(exc)
    return campaigns, errors, configured


def _parse_platform_key(key: str) -> tuple[str, str]:
    """Split 'google:12345' into ('google', '12345')."""
    platform, cid = key.split(":", 1)
    return platform, cid


# ── Command verbs ───────────────────────────────────────────────────────────

def _cmd_pull(tenant: TenantContext, campaigns: dict[str, dict]) -> int:
    now = datetime.datetime.now()
    if not campaigns:
        print(f"[{tenant.name}] campaigns pull: no campaigns found. Check credentials "
              "in .env (Google Ads and/or Meta).")
        return 0

    lines = [
        f"# {tenant.name} — Live Campaigns — {now.strftime('%Y-%m-%d %H:%M')}",
        FENCE_NOTE,
        "",
        f"**Source:** live API pull ({len(campaigns)} campaign(s) across "
        f"{len({v['platform'] for v in campaigns.values()})} platform(s))",
        "",
        "| Platform | Campaign | Status | Budget | Spend (7d) | Impr. | Clicks | CTR | Conv. | CPA |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for key, c in sorted(campaigns.items(), key=lambda x: x[1]["cost"], reverse=True):
        platform, cid = _parse_platform_key(key)
        cpa_str = f"{c['cpa']:.2f}" if c["cpa"] is not None else "—"
        lines.append(
            f"| {platform} | {fence(c['name'])} | {c['status']} | {c['budget']:.2f} | "
            f"{c['cost']:.2f} | {c['impressions']:,} | {c['clicks']:,} | "
            f"{c['ctr']:.2f}% | {c['conversions']:.0f} | {cpa_str} |"
        )

    report = "\n".join(lines)
    report_path = tenant.reports_dir / f"{now.strftime('%Y-%m-%d-%H')}-live-pull.md"
    report_path.write_text(report, encoding="utf-8")
    print(report)
    print(f"\n[{tenant.name}] campaigns pull: {len(campaigns)} campaign(s) pulled -> {report_path}")
    append_log(tenant.name, "campaigns-pull",
               f"Live pull: {len(campaigns)} campaign(s) from "
               f"{len({v['platform'] for v in campaigns.values()})} platform(s)",
               report_path)
    return 0


def _cmd_optimize(tenant: TenantContext, campaigns: dict[str, dict],
                  opts: dict) -> int:
    now = datetime.datetime.now()
    target_cpa_raw = opts.get("target_cpa") or tenant.env.get("TARGET_CPA")
    target_cpa = float(target_cpa_raw) if target_cpa_raw else None

    if not campaigns:
        print(f"[{tenant.name}] campaigns optimize: no campaigns to analyze.")
        return 0

    lines = [
        f"# {tenant.name} — Optimize Recommendations — {now.strftime('%Y-%m-%d %H:%M')}",
        FENCE_NOTE,
        "",
        "Every recommendation below is an estimate. No changes are made "
        "without --confirm. Budget changes are capped at 20% per action "
        "(rule: respect learning).",
        "",
    ]

    if target_cpa:
        lines.append(f"**Target CPA:** {target_cpa:.2f}")
    else:
        lines.append("**Target CPA:** not set — optimization is spend-based only. "
                     "Set TARGET_CPA in .env or pass --target-cpa for CPA-aware recommendations.")
    lines.append("")

    recommendations: list[dict[str, Any]] = []

    for key, c in sorted(campaigns.items(), key=lambda x: x[1]["cost"], reverse=True):
        platform, cid = _parse_platform_key(key)
        action = "hold"
        reason = ""
        budget_change = 0.0

        if c["status"] == "PAUSED":
            action = "hold"
            reason = "already paused"
        elif c["cost"] == 0 and c["status"] == "ENABLED":
            action = "investigate"
            reason = "ENABLED with zero spend — check ad approval status"
        elif c["conversions"] == 0 and c["cost"] > 0:
            action = "reduce"
            reason = f"spend {c['cost']:.2f} with zero conversions — tracking or offer problem"
            budget_change = -c["budget"] * 0.20
        elif target_cpa and c["cpa"] and c["cpa"] > target_cpa * 1.5:
            action = "reduce"
            reason = f"CPA {c['cpa']:.2f} is {c['cpa']/target_cpa:.1f}× target {target_cpa:.2f}"
            budget_change = -c["budget"] * 0.20
        elif target_cpa and c["cpa"] and c["cpa"] < target_cpa * 0.8:
            action = "scale"
            reason = f"CPA {c['cpa']:.2f} is below target {target_cpa:.2f} — room to scale"
            budget_change = c["budget"] * 0.15
        elif c["ctr"] < 1.0 and c["impressions"] > 1000:
            action = "test"
            reason = f"CTR {c['ctr']:.2f}% is weak on {c['impressions']:,} impressions — rewrite the angle"

        recommendations.append({
            "platform": platform, "name": c["name"], "id": cid,
            "action": action, "reason": reason,
            "current_budget": c["budget"],
            "proposed_budget": c["budget"] + budget_change,
            "budget_change": budget_change,
        })

    lines += [
        "## Recommendations",
        "| Campaign | Action | Reason | Current Budget | Proposed Budget | Change |",
        "|---|---|---|---|---|---|",
    ]
    for r in recommendations:
        change_str = f"{r['budget_change']:+.2f}" if r["budget_change"] else "—"
        proposed_str = f"{r['proposed_budget']:.2f}" if r["budget_change"] else "—"
        lines.append(
            f"| {r['platform']}:{fence(r['name'])} | **{r['action'].upper()}** | "
            f"{r['reason']} | {r['current_budget']:.2f} | {proposed_str} | {change_str} |"
        )

    scale_count = sum(1 for r in recommendations if r["action"] == "scale")
    reduce_count = sum(1 for r in recommendations if r["action"] == "reduce")
    lines += [
        "",
        "## Summary",
        f"- **Scale:** {scale_count} campaign(s)",
        f"- **Reduce:** {reduce_count} campaign(s)",
        f"- **Hold:** {len(recommendations) - scale_count - reduce_count} campaign(s)",
        "",
        "## Next Step",
        "Review the recommendations above. To apply budget changes, run:",
        "`foundry campaigns budget --client <t> --campaign-id <id> --new-budget <value> --confirm`",
        "",
        "No changes are made automatically. Every write requires --confirm.",
    ]

    report = "\n".join(lines)
    report_path = tenant.reports_dir / f"{now.strftime('%Y-%m-%d-%H')}-optimize.md"
    report_path.write_text(report, encoding="utf-8")
    print(report)
    print(f"\n[{tenant.name}] campaigns optimize: report written -> {report_path}")
    append_log(tenant.name, "campaigns-optimize",
               f"Optimize: {scale_count} scale, {reduce_count} reduce, "
               f"{len(recommendations) - scale_count - reduce_count} hold",
               report_path)
    return 0


def _cmd_pause(tenant: TenantContext, campaigns: dict[str, dict],
              opts: dict) -> int:
    campaign_key = opts.get("campaign_id")
    if not campaign_key:
        print("ERROR: --campaign-id is required for pause (e.g., 'google:12345' or 'meta:67890').",
              file=sys.stderr)
        return 2

    if campaign_key not in campaigns:
        available = ", ".join(sorted(campaigns.keys()))
        print(f"ERROR: campaign '{campaign_key}' not found. Available: {available}",
              file=sys.stderr)
        return 2

    c = campaigns[campaign_key]
    platform, cid = _parse_platform_key(campaign_key)

    if c["status"] == "PAUSED":
        print(f"Campaign '{c['name']}' is already paused.")
        return 0

    # Show the exact change BEFORE executing
    print(f"⚠️  ABOUT TO PAUSE: {platform} campaign '{c['name']}' (ID: {cid})")
    print(f"   Current status: {c['status']}")
    print(f"   7-day spend: {c['cost']:.2f}")
    print(f"   7-day conversions: {c['conversions']:.0f}")

    if opts.get("confirm") is not True:
        print("\n   No --confirm flag passed. No changes made.")
        print("   To execute: add --confirm to the command.")
        return 0
    if not _human_approved(campaign_key):
        return EXIT_REFUSED
    try:
        fresh = _refetch_campaign(tenant, campaign_key)
    except LiveFetchError as exc:
        print(f"ERROR: could not re-verify the campaign before writing: {exc}", file=sys.stderr)
        return 1
    if fresh is not None and fresh["status"] == "PAUSED":
        print(f"Campaign '{c['name']}' is already paused.")
        return 0
    if fresh is None or fresh["status"] != c["status"]:
        print("ERROR: Account changed while waiting for approval. Re-run.", file=sys.stderr)
        return EXIT_REFUSED

    if platform == "google":
        outcome, msg = _google_pause_campaign(tenant, cid)
    elif platform == "meta":
        outcome, msg = _meta_pause_campaign(tenant, cid)
    else:
        print(f"ERROR: unsupported platform '{platform}'", file=sys.stderr)
        return 2

    print(f"\n{'✅' if outcome is APPLIED else '❌'} {msg}")
    if outcome is UNKNOWN:
        print(f"⚠️  {UNKNOWN_OUTCOME_MSG.replace('; the cap still counts it', '')}", file=sys.stderr)
    if outcome is APPLIED:
        append_log(tenant.name, "campaigns-pause",
                   f"Paused {platform} campaign '{c['name']}' (ID: {cid})",
                   tenant.reports_dir / "pause-log.md")
    return 0 if outcome is APPLIED else 1


def _cmd_budget(tenant: TenantContext, campaigns: dict[str, dict],
               opts: dict) -> int:
    campaign_key = opts.get("campaign_id")
    new_budget_raw = opts.get("new_budget")

    if not campaign_key or new_budget_raw is None:
        print("ERROR: --campaign-id and --new-budget are required for budget changes.",
              file=sys.stderr)
        return 2

    try:
        new_budget = float(new_budget_raw)
    except (TypeError, ValueError):
        print(f"ERROR: --new-budget must be a number, got '{new_budget_raw}'.", file=sys.stderr)
        return 2
    # float("nan") parses fine and `nan > cap` is False, which would silently
    # bypass the cap; inf/negative/zero are never a valid daily budget either.
    if not math.isfinite(new_budget) or new_budget <= 0:
        print(f"ERROR: --new-budget must be a finite number > 0, got '{new_budget_raw}'.",
              file=sys.stderr)
        return 2

    if campaign_key not in campaigns:
        available = ", ".join(sorted(campaigns.keys()))
        print(f"ERROR: campaign '{campaign_key}' not found. Available: {available}",
              file=sys.stderr)
        return 2

    c = campaigns[campaign_key]
    platform, cid = _parse_platform_key(campaign_key)
    current = c["budget"]
    if not math.isfinite(current):
        print(f"ERROR: campaign '{c['name']}' reports a non-finite budget; refusing.",
              file=sys.stderr)
        return 2
    if abs(new_budget - current) < CAP_EPSILON:
        print(f"No change: budget already {current:.2f}")
        return 0
    try:
        _reconcile_pending(tenant, campaign_key, current)
        ledger = _read_ledger(_ledger_path(tenant))
        _check_history(tenant, ledger, campaign_key)
    except (LiveFetchError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    baseline = budget_baseline(ledger, campaign_key, current)
    if baseline <= 0:
        # No known starting budget (e.g. budget lives on ad sets, or lifetime
        # budget): the 20% cap cannot be evaluated, so fail closed.
        print(f"ERROR: campaign '{c['name']}' reports no campaign-level budget ({baseline:.2f}); "
              "the cumulative cap cannot be verified. Change it in the ad platform UI.",
              file=sys.stderr)
        return 2
    change_pct = abs(new_budget - baseline) / baseline

    # Show the exact change BEFORE executing
    print(f"⚠️  ABOUT TO CHANGE BUDGET: {platform} campaign '{c['name']}' (ID: {cid})")
    print(f"   Current budget: {current:.2f}")
    print(f"   Proposed budget: {new_budget:.2f}")
    print(f"   Change: {new_budget - current:+.2f}")
    if baseline != current:
        print(f"   {BUDGET_WINDOW_DAYS}-day baseline: {baseline:.2f} (earlier changes in the window count)")
    print(f"   Cumulative vs baseline: {(new_budget - baseline) / baseline * 100:+.1f}%")

    if change_pct > MAX_BUDGET_CHANGE_PCT + CAP_EPSILON:
        print(f"\n   ❌ BLOCKED: cumulative change is {change_pct * 100:.1f}% — exceeds the "
              f"{MAX_BUDGET_CHANGE_PCT * 100:.0f}% cap per {BUDGET_WINDOW_DAYS} days (rule: respect learning).")
        print(f"   Allowed range: {baseline * (1 - MAX_BUDGET_CHANGE_PCT):.2f} "
              f"to {baseline * (1 + MAX_BUDGET_CHANGE_PCT):.2f}")
        return 2

    if opts.get("confirm") is not True:
        print("\n   No --confirm flag passed. No changes made.")
        print("   To execute: add --confirm to the command.")
        return 0
    if not _human_approved(campaign_key):
        return EXIT_REFUSED

    if platform not in ("google", "meta"):
        print(f"ERROR: unsupported platform '{platform}'", file=sys.stderr)
        return 2
    try:
        fresh = _refetch_campaign(tenant, campaign_key)
    except LiveFetchError as exc:
        print(f"ERROR: could not re-verify the campaign before writing: {exc}", file=sys.stderr)
        return 1
    if fresh is None or fresh["status"] != c["status"] or abs(fresh["budget"] - current) > 1e-9:
        print("ERROR: Account changed while waiting for approval. Re-run.", file=sys.stderr)
        return EXIT_REFUSED

    # Record INTENT first (pending counts against the cap even if we crash).
    try:
        entry_id, _ = _reserve_budget_change(tenant, campaign_key, current, new_budget)
    except (LiveFetchError, OSError) as exc:
        print(f"ERROR: could not record the change in the ledger; nothing was sent to the "
              f"platform: {exc}", file=sys.stderr)
        return 1
    if entry_id is None:
        print("ERROR: the cumulative cap no longer allows this change (ledger updated "
              "while waiting). Re-run.", file=sys.stderr)
        return 2

    outcome, msg = _mutate_budget(tenant, platform, cid, new_budget)
    print(f"\n{'✅' if outcome is APPLIED else '❌'} {msg}")
    if outcome is UNKNOWN:
        # Not finalised: the entry stays 'pending' and keeps counting against the cap.
        print(f"⚠️  {UNKNOWN_OUTCOME_MSG}", file=sys.stderr)
        return 1

    status = "applied" if outcome is APPLIED else "failed"
    try:
        _log_final(tenant, _finalize_budget_change(tenant, entry_id, status), status)
    except (LiveFetchError, OSError) as exc:
        print(f"⚠️  WARNING: the platform call {'SUCCEEDED' if outcome is APPLIED else 'failed'} but the "
              f"ledger could not be updated ({exc}). The entry stays 'pending' and still counts "
              f"against the cap; resolve it with: live budget-resolve --campaign-id {campaign_key} "
              f"--{status}", file=sys.stderr)
    if outcome is APPLIED:
        try:
            append_log(tenant.name, "campaigns-budget",
                       f"Budget {platform} campaign '{c['name']}' (ID: {cid}): "
                       f"{current:.2f} -> {new_budget:.2f} ({change_pct * 100:+.1f}%)",
                       tenant.reports_dir / BUDGET_LOG_NAME)
        except OSError as exc:
            print(f"⚠️  WARNING: the change was applied but the audit log could not be written: {exc}",
                  file=sys.stderr)
        return 0
    return 2 if msg.startswith(REFUSED_PREFIX) else 1


def _mutate_budget(tenant: TenantContext, platform: str, cid: str,
                   new_budget: float) -> tuple[bool | None, str]:
    """Run the platform mutator and never let it raise: a client-side failure
    before any request (LiveFetchError) is FAILED; any other exception is UNKNOWN."""
    mutate = _google_update_budget if platform == "google" else _meta_update_budget
    try:
        return mutate(tenant, cid, new_budget)
    except LiveFetchError as exc:
        return FAILED, f"Budget change not sent: {exc}"
    except Exception as exc:  # noqa: BLE001 - outcome genuinely unknown
        secrets = [tenant.env.get(k, "") for k in (*GOOGLE_KEYS, "META_ACCESS_TOKEN")]
        return UNKNOWN, f"Budget change errored ({type(exc).__name__}): {_safe_error(exc, *secrets)}"


def _cmd_budget_resolve(tenant: TenantContext, opts: dict) -> int:
    """Manually settle a stuck 'pending' budget entry after checking the account:
    --applied (the change took effect) or --failed (it did not). Needs --confirm
    and the typed campaign key, like every write."""
    key = opts.get("campaign_id")
    applied, failed = opts.get("applied") is True, opts.get("failed") is True
    if not key or applied == failed:
        print("ERROR: budget-resolve needs --campaign-id and exactly one of --applied / --failed.",
              file=sys.stderr)
        return 2
    status = "applied" if applied else "failed"
    try:
        pending = [e for e in _read_ledger(_ledger_path(tenant))
                   if e["key"] == key and e.get("status") == "pending"]
    except (LiveFetchError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if not pending:
        print(f"No pending budget entries for {key}.")
        return 0
    print(f"⚠️  ABOUT TO MARK {len(pending)} PENDING BUDGET ENTRIES AS {status.upper()} for {key}:")
    for e in pending:
        print(f"   {e['ts']}  {e['from']:.2f} -> {e['to']:.2f}")
    print("   Check the ad account first. 'failed' releases these changes from the 20% cap.")
    if opts.get("confirm") is not True:
        print("\n   No --confirm flag passed. No changes made.")
        return 0
    if not _human_approved(key):
        return EXIT_REFUSED
    try:
        settled, _ = _resolve_pending(tenant, key, lambda e: status)
    except (LiveFetchError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    for entry, st in settled:
        _log_final(tenant, entry, st)
    print(f"Marked {len(settled)} pending entries as {status}.")
    return 0


# ── Dispatch ────────────────────────────────────────────────────────────────

def run(tenant: TenantContext, opts: dict | None = None) -> int:
    opts = opts or {}
    verb = opts.get("verb", "pull")
    if verb == "budget-resolve":  # ledger-only: needs no (possibly failing) platform fetch
        return _cmd_budget_resolve(tenant, opts)

    campaigns, errors, configured = _fetch_all(tenant)
    if not configured:
        print(f"[{tenant.name}] campaigns {verb}: no ad platform configured. "
              "Add Google Ads and/or Meta credentials to the tenant .env.", file=sys.stderr)
        return 1
    for platform, msg in errors.items():
        print(f"❌ {platform} FETCH FAILED: {msg}", file=sys.stderr)
    if errors and verb in ("pause", "budget"):
        print("Refusing to write with stale/partial account state. Fix the error above and retry.",
              file=sys.stderr)
        return 1

    if errors and not campaigns:
        return 1  # nothing usable fetched: don't render an "empty account" report

    opts.setdefault("_extra", {})["_data"] = {"campaigns": campaigns, "fetch_errors": errors}
    code = _dispatch(tenant, verb, campaigns, opts)
    return 1 if errors and code == 0 else code


def _dispatch(tenant: TenantContext, verb: str, campaigns: dict[str, dict], opts: dict) -> int:
    if verb == "pull":
        return _cmd_pull(tenant, campaigns)
    elif verb == "optimize":
        return _cmd_optimize(tenant, campaigns, opts)
    elif verb == "pause":
        return _cmd_pause(tenant, campaigns, opts)
    elif verb == "budget":
        return _cmd_budget(tenant, campaigns, opts)
    elif verb == "budget-resolve":
        return _cmd_budget_resolve(tenant, opts)
    else:
        print(f"ERROR: unknown live verb '{verb}'", file=sys.stderr)
        return 1