"""Slice G: CLI usability for a first-time user (audit-file, source line, --lang, errors, workspace, doctor)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "sample-export.csv"


def run(cwd, *args, workspace=True, env_extra=None):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", **(env_extra or {})}
    env.pop("FOUNDRY_CLIENT", None) if not env_extra or "FOUNDRY_CLIENT" not in env_extra else None
    if workspace:
        env["FOUNDRY_WORKSPACE"] = str(cwd)
    else:
        env.pop("FOUNDRY_WORKSPACE", None)
    return subprocess.run([sys.executable, str(ROOT / "foundry.py"), *args], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=120, encoding="utf-8")


@pytest.fixture()
def acme(tmp_path):
    assert run(tmp_path, "setup", "init", "--client", "Acme").returncode == 0
    return tmp_path


# ── 1. audit-file ──────────────────────────────────────────────────────────
def test_audit_file_sample_writes_audit_report_and_whatsapp(tmp_path):
    r = run(tmp_path, "audit-file", "--sample")
    assert r.returncode == 0, r.stderr
    assert "VERDICT:" in r.stdout and "Using import: sample-export.csv (3 campaigns" in r.stdout
    reports = tmp_path / "02_Active_Clients" / "Sample" / "04_Reports"
    names = sorted(p.name for p in reports.iterdir())
    assert any(n.endswith("-audit.md") for n in names)
    assert any(n.endswith("-report-en.md") for n in names)
    assert any(n.endswith("-report-en-whatsapp.txt") for n in names)
    for line in r.stdout.splitlines():
        if line.startswith(("Audit:", "Report:", "WhatsApp:")):
            assert Path(line.split(":", 1)[1].split("  (")[0].strip()).exists()


def test_audit_file_arabic_file_and_sanitised_client_name(tmp_path):
    src = tmp_path / "my export (Q4).csv"
    src.write_text(SAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    r = run(tmp_path, "audit-file", str(src), "--lang", "ar")
    assert r.returncode == 0, r.stderr
    client = tmp_path / "02_Active_Clients" / "my_export_Q4"
    assert client.is_dir()
    ar = next(client.glob("04_Reports/*-report-ar.md")).read_text(encoding="utf-8")
    assert "الخلاصة" in ar
    assert next(client.glob("04_Reports/*-report-ar-whatsapp.txt")).exists()


def test_audit_file_reuses_existing_client_and_honours_client_flag(acme):
    r = run(acme, "audit-file", str(SAMPLE), "--client", "Acme")
    assert r.returncode == 0 and "Client: Acme (reused)" in r.stdout
    assert any((acme / "02_Active_Clients" / "Acme" / "04_Reports").glob("*-report-en.md"))


@pytest.mark.parametrize("args", [
    ("audit-file",),                                  # nothing to audit
    ("audit-file", "nope.csv"),                       # missing file
    ("audit-file", "--sample", "--lang", "fr"),       # bad language
    ("audit-file", "--sample", "--client", "a/b"),    # unsafe client name
])
def test_audit_file_bad_input_exits_2(tmp_path, args):
    r = run(tmp_path, *args)
    assert r.returncode == 2 and r.stderr.startswith("ERROR")


def test_audit_file_unparsable_csv_exits_2(tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("this,is,not\nan,ad,export\n", encoding="utf-8")
    assert run(tmp_path, "audit-file", str(bad)).returncode == 2


# ── 2 + 3. source line and --lang on audit/diagnose ────────────────────────
def test_audit_and_diagnose_start_with_the_data_source(acme):
    run(acme, "campaigns", "import", "--client", "Acme", "--file", str(SAMPLE))
    for verb in ("audit", "diagnose"):
        r = run(acme, "account", verb, "--client", "Acme")
        assert r.stdout.splitlines()[0].startswith("Using import: sample-export.csv (3 campaigns, imported ")


def test_source_line_without_any_data_says_so(acme):
    assert run(acme, "account", "audit", "--client", "Acme").stdout.splitlines()[0].startswith("Using no ad data")


def test_lang_ar_on_audit_hints_on_stderr_and_still_runs(acme):
    r = run(acme, "account", "audit", "--client", "Acme", "--lang", "ar")
    assert r.returncode == 0
    assert "Arabic is available for `account report`; audit/diagnose print English." in r.stderr


def test_unknown_lang_rejected_for_audit_and_diagnose(acme):
    for verb in ("audit", "diagnose"):
        r = run(acme, "account", verb, "--client", "Acme", "--lang", "fr")
        assert r.returncode == 2 and "unsupported --lang 'fr' — use 'en' or 'ar'" in r.stderr


# ── 4. errors and help ─────────────────────────────────────────────────────
def test_unknown_group_one_error_line_then_group_verbs(tmp_path):
    r = run(tmp_path, "acount", "audit")
    lines = r.stderr.splitlines()
    assert r.returncode == 2
    assert lines[0].startswith('ERROR: unknown command group "acount". Groups: account, ')
    assert "Verbs of 'account':" in r.stderr and "python foundry.py account audit" in r.stderr
    assert len(lines) < 10          # not the 25-line usage dump


def test_missing_and_unknown_verb_list_that_groups_verbs(tmp_path):
    for args, head in ((("account",), "ERROR: missing verb"), (("account", "zzz"), 'ERROR: unknown verb "zzz"')):
        r = run(tmp_path, *args)
        assert r.returncode == 2 and r.stderr.startswith(head)
        assert "diagnose" in r.stderr and "creative" not in r.stderr


def test_bare_invocation_prints_grouped_list_and_examples(tmp_path):
    r = run(tmp_path)
    assert r.returncode == 0
    assert "account    : audit, diagnose, report" in r.stdout
    assert r.stdout.count("python foundry.py audit-file") == 2 and "doctor" in r.stdout


def test_group_help_prints_only_that_group(tmp_path):
    r = run(tmp_path, "campaigns", "--help")
    assert r.returncode == 0 and "import" in r.stdout and "diagnose" not in r.stdout


def test_help_all_keeps_the_full_flag_reference(tmp_path):
    r = run(tmp_path, "--help-all")
    assert r.returncode == 0 and "--target-cpa" in r.stdout and "--confirm" in r.stdout and "audit-file" in r.stdout


# ── 5. wrong-tenant message ────────────────────────────────────────────────
def test_nonexistent_client_gets_helpful_message(acme):
    r = run(acme, "account", "audit", "--client", "Nope")
    assert r.returncode == 1
    assert "No client folder 'Nope' in " in r.stderr and "02_Active_Clients. Existing: Acme." in r.stderr
    assert "Create it: python foundry.py setup init --client Nope" in r.stderr
    assert "case-sensitive" not in r.stderr


def test_case_mismatch_still_refused_with_security_message(acme):
    r = run(acme, "account", "audit", "--client", "acme")
    assert r.returncode == 2 and "must match the folder name exactly" in r.stderr
    assert "No client folder" not in r.stderr


@pytest.mark.parametrize("name", ["../Acme", "..", "a\\b", str(Path("C:/Windows"))])
def test_traversal_names_still_refused(acme, name):
    r = run(acme, "account", "audit", "--client", name)
    assert r.returncode == 2 and "No client folder" not in r.stderr


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_symlinked_tenant_still_refused(acme):
    (acme / "02_Active_Clients" / "Link").symlink_to(acme / "02_Active_Clients" / "Acme", target_is_directory=True)
    r = run(acme, "account", "audit", "--client", "Link")
    assert r.returncode == 2 and "must match the folder name exactly" in r.stderr


# ── 6. workspace ───────────────────────────────────────────────────────────
def test_unset_workspace_noted_once_on_writing_commands_only(tmp_path):
    env = {"FOUNDRY_WORKSPACE": ""}
    r = run(tmp_path, "setup", "init", "--client", "Acme", workspace=False)
    assert r.stderr.count(f"Workspace: {tmp_path.resolve()} (set FOUNDRY_WORKSPACE to change)") == 1
    quiet = run(tmp_path, "tenants", "list", workspace=False, env_extra=env)
    assert "Workspace:" not in quiet.stderr
    assert "Workspace:" not in run(tmp_path, "economics", "learning", "--cpa", "120",
                                   workspace=False, env_extra=env).stderr


def test_nonexistent_workspace_refused_with_mkdir_hint(tmp_path):
    missing = tmp_path / "not_there"
    env = {"FOUNDRY_WORKSPACE": str(missing)}
    r = subprocess.run([sys.executable, str(ROOT / "foundry.py"), "account", "audit", "--client", "Acme"],
                       env={**os.environ, **env}, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 2 and "does not exist" in r.stderr and "mkdir" in r.stderr
    assert not missing.exists()


def test_nonexistent_workspace_created_by_init_and_audit_file(tmp_path):
    for name, args in (("w1", ("setup", "init", "--client", "Acme")), ("w2", ("audit-file", "--sample"))):
        target = tmp_path / name
        r = subprocess.run([sys.executable, str(ROOT / "foundry.py"), *args],
                           env={**os.environ, "FOUNDRY_WORKSPACE": str(target)},
                           capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == 0, r.stderr
        assert "creating it" in r.stderr and (target / "02_Active_Clients").is_dir()


# ── 7. doctor ──────────────────────────────────────────────────────────────
def test_doctor_reports_environment_clients_and_latest_import(tmp_path):
    run(tmp_path, "audit-file", "--sample")
    r = run(tmp_path, "doctor")
    assert r.returncode == 0
    for needle in ("Python ", "platform:", "writable", "pyyaml", "requests", "google-ads",
                   "Sample", "latest import: sample-export.csv"):
        assert needle in r.stdout, needle


def test_doctor_on_missing_workspace_exits_0_and_says_how_to_create(tmp_path):
    r = subprocess.run([sys.executable, str(ROOT / "foundry.py"), "doctor"],
                       env={**os.environ, "FOUNDRY_WORKSPACE": str(tmp_path / "nope")},
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0 and "does not exist yet" in r.stdout and "mkdir" in r.stdout


# ── 8. client defaulting ───────────────────────────────────────────────────
def test_single_client_is_used_by_default(acme):
    r = run(acme, "account", "audit")
    assert r.returncode == 0 and "Using client: Acme" in r.stderr


def test_foundry_client_env_wins_over_the_only_client_rule(acme):
    run(acme, "setup", "init", "--client", "Beta")
    r = run(acme, "account", "audit", env_extra={"FOUNDRY_CLIENT": "Beta"})
    assert r.returncode == 0 and "Using client: Beta" in r.stderr


def test_several_clients_without_flag_lists_them(acme):
    run(acme, "setup", "init", "--client", "Beta")
    r = run(acme, "account", "audit")
    assert r.returncode == 2 and "Acme, Beta" in r.stderr


def test_no_clients_and_no_flag_points_to_sample(tmp_path):
    r = run(tmp_path, "account", "audit")
    assert r.returncode == 2 and "audit-file --sample" in r.stderr


def test_json_mode_for_audit_file_keeps_one_envelope(tmp_path):
    r = run(tmp_path, "audit-file", "--sample", "--json")
    env = json.loads(r.stdout)
    assert r.returncode == 0 and env["command"] == "audit-file" and env["data"]["client"] == "Sample"


# ── integrator: live budget-resolve routing, import --dry-run end to end ───
def test_live_budget_resolve_is_routed_and_refuses_without_a_tty(acme):
    import datetime
    reports = acme / "02_Active_Clients" / "Acme" / "04_Reports"
    reports.mkdir(exist_ok=True)
    ts = datetime.datetime.now().isoformat(timespec="seconds")
    ledger = reports / "budget-ledger.json"
    ledger.write_text(json.dumps([{"ts": ts, "key": "meta:1", "from": 100.0, "to": 120.0,
                                   "status": "pending", "id": "abc"}]))
    r = run(acme, "live", "budget-resolve", "--client", "Acme", "--campaign-id", "meta:1",
            "--applied", "--confirm")
    assert r.returncode == 3, r.stdout + r.stderr
    assert json.loads(ledger.read_text())[0]["status"] == "pending"
    r = run(acme, "live", "budget-resolve", "--client", "Acme", "--campaign-id", "meta:1", "--confirm")
    assert r.returncode == 2  # neither --applied nor --failed


def test_campaigns_import_dry_run_explains_and_writes_nothing(acme):
    reports = acme / "02_Active_Clients" / "Acme" / "04_Reports"
    before = sorted(p.name for p in reports.rglob("*")) if reports.exists() else []
    r = run(acme, "campaigns", "import", "--client", "Acme", "--file", str(SAMPLE), "--dry-run")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "campaign" in r.stdout.lower() and "Traceback" not in r.stderr
    assert (sorted(p.name for p in reports.rglob("*")) if reports.exists() else []) == before == []
