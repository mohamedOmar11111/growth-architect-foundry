"""Slice G fixes: --days/--margin-buffer/--dry-run, collision-proof audit-file client names, exit codes."""
import hashlib
import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_council_g_cli import ROOT, SAMPLE, run  # noqa: E402

CLIENTS = "02_Active_Clients"
ARABIC_MARCH = "تقرير مارس.csv"
ARABIC_APRIL = "تقرير أبريل.csv"


def _csv(path: Path) -> Path:
    path.write_text(SAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    return path


def _tenants(ws: Path) -> list[str]:
    root = ws / CLIENTS
    return sorted(p.name for p in root.iterdir()) if root.is_dir() else []


def _foundry():
    sys.path.insert(0, str(ROOT))
    return importlib.import_module("foundry")


# -- item 9 flags -----------------------------------------------------------
def test_days_margin_buffer_dry_run_parse():
    args = _foundry().build_parser().parse_intermixed_args(
        ["account", "audit", "--days", "7", "--margin-buffer", "1.25", "--dry-run"])
    assert (args.days, args.margin_buffer, args.dry_run) == (7, 1.25, True)


def test_days_and_margin_buffer_reach_opts(monkeypatch):
    foundry = _foundry()
    seen = {}
    mod = importlib.import_module("commands.calc_commands")
    func = foundry.GROUPS["economics"]["vat"]["func"]
    monkeypatch.setattr(mod, func, lambda o: seen.update(o) or 0)
    assert foundry.main(["economics", "vat", "--days", "9", "--margin-buffer", "1.5"]) == 0
    assert seen["days"] == 9 and seen["margin_buffer"] == 1.5 and seen["dry_run"] is False


def test_days_and_margin_buffer_no_longer_unrecognised(tmp_path):
    r = run(tmp_path, "account", "audit", "--client", "Nope", "--days", "7", "--margin-buffer", "1.2")
    assert "unrecognized" not in r.stderr and r.returncode == 1  # reaches the missing-client message


@pytest.mark.parametrize("flag,value", [("--days", "0"), ("--days", "-3"), ("--days", "x"), ("--days", "2.5"),
                                        ("--margin-buffer", "0.9"), ("--margin-buffer", "abc"),
                                        ("--margin-buffer", "nan"), ("--margin-buffer", "inf")])
def test_bad_days_and_margin_buffer_exit_2(tmp_path, flag, value):
    r = run(tmp_path, "account", "audit", "--client", "X", flag, value)
    assert r.returncode == 2 and r.stderr.startswith("ERROR: argument " + flag)


def test_dry_run_calls_explain_export_and_writes_nothing(tmp_path, monkeypatch, capsys):
    foundry = _foundry()
    csv_import = importlib.import_module("commands.csv_import")
    monkeypatch.setattr(csv_import, "explain_export", lambda p: f"EXPLAIN {Path(p).name}", raising=False)
    monkeypatch.chdir(tmp_path)
    assert foundry.main(["campaigns", "import", "--dry-run", "--file", str(SAMPLE)]) == 0
    assert "EXPLAIN sample-export.csv" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_dry_run_without_explain_export_exits_2(tmp_path, monkeypatch, capsys):
    foundry = _foundry()
    csv_import = importlib.import_module("commands.csv_import")
    monkeypatch.delattr(csv_import, "explain_export", raising=False)
    monkeypatch.chdir(tmp_path)
    assert foundry.main(["campaigns", "import", "--dry-run", "--file", str(SAMPLE)]) == 2
    assert "dry-run not available in this build" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


# -- audit-file client names ------------------------------------------------
def test_two_arabic_filenames_get_distinct_tenants(tmp_path):
    a, b = _csv(tmp_path / ARABIC_MARCH), _csv(tmp_path / ARABIC_APRIL)
    for f in (a, b):
        assert run(tmp_path, "audit-file", str(f)).returncode == 0
    tenants = _tenants(tmp_path)
    assert len(tenants) == 2 and all(t.startswith("Client_") and len(t) == 15 for t in tenants)
    assert "Client_" + hashlib.sha1(a.name.encode("utf-8")).hexdigest()[:8] in tenants


def test_reserved_stem_con_csv_works(tmp_path):
    r = run(tmp_path, "audit-file", str(_csv(tmp_path / "CON.csv")))
    assert r.returncode == 0, r.stderr
    assert "--client" not in r.stderr and (tmp_path / CLIENTS / "CON_file").is_dir()
    assert run(tmp_path, "audit-file", str(_csv(tmp_path / "aux.csv"))).returncode == 0


def test_300_char_stem_is_hashed():
    name = _foundry()._client_name_for(Path("a" * 300 + ".csv"))
    assert name.startswith("Client_") and len(name) == 15


def test_long_stem_over_64_chars_is_hashed_and_works(tmp_path):
    r = run(tmp_path, "audit-file", str(_csv(tmp_path / ("a" * 70 + ".csv"))))
    assert r.returncode == 0, r.stderr
    assert [t.startswith("Client_") for t in _tenants(tmp_path)] == [True]


def test_double_run_is_idempotent_and_reuses(tmp_path):
    f = _csv(tmp_path / "shop.csv")
    first, second = run(tmp_path, "audit-file", str(f)), run(tmp_path, "audit-file", str(f))
    assert "Client: shop (created)" in first.stdout and "Client: shop (reused)" in second.stdout
    assert second.returncode == 0 and "already has an import" not in second.stderr
    assert _tenants(tmp_path) == ["shop"]


def test_csv_path_with_spaces(tmp_path):
    d = tmp_path / "my folder"
    d.mkdir()
    r = run(tmp_path, "audit-file", str(_csv(d / "my export.csv")))
    assert r.returncode == 0, r.stderr
    assert (tmp_path / CLIENTS / "my_export").is_dir()


def test_reused_tenant_with_different_file_warns(tmp_path):
    assert run(tmp_path, "audit-file", str(_csv(tmp_path / "one.csv")), "--client", "Acme").returncode == 0
    r = run(tmp_path, "audit-file", str(_csv(tmp_path / "two.csv")), "--client", "Acme")
    assert r.returncode == 0
    assert "Client Acme already has an import from one.csv; this run replaces it." in r.stderr


# -- exit code 2 for every invalid --client ---------------------------------
@pytest.mark.parametrize("name", ["C:x", "my client", "a/b", "..", "x" * 300])
def test_audit_file_invalid_client_names_exit_2(tmp_path, name):
    assert run(tmp_path, "audit-file", "--sample", "--client", name).returncode == 2


def test_audit_file_case_mismatch_client_exits_2(tmp_path):
    assert run(tmp_path, "audit-file", "--sample").returncode == 0  # creates "Sample"
    r = run(tmp_path, "audit-file", "--sample", "--client", "SAMPLE")
    assert r.returncode == 2 and "must match the folder name exactly" in r.stderr


def test_genuinely_missing_client_stays_exit_1(tmp_path):
    assert run(tmp_path, "setup", "init", "--client", "Acme").returncode == 0
    assert run(tmp_path, "account", "audit", "--client", "Zed").returncode == 1


# -- live-data source line --------------------------------------------------
def test_live_data_source_line():
    _foundry()
    from commands.audit import source_line
    live = {"ad_report": {"source": "live", "report_time": "2026-11-30 10:00", "age_days": 1}}
    assert source_line(live) == "Using live data pulled 2026-11-30 10:00"
    live["ad_report"]["age_days"] = 45
    assert source_line(live).endswith("STALE, 45 days old")
