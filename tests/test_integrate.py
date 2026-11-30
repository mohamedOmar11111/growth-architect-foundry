"""Integrator tests: totals_trusted wiring, name fence wiring, NAME_RE, examples."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "sample-export.csv"
MICROS = "Campaign,Cost,Impressions,Clicks,Conversions\nA,1234560000,20000,100,2\nB,5,1000,10,1\n"


def run(ws, *args):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "FOUNDRY_WORKSPACE": str(ws)}
    env.pop("FOUNDRY_CLIENT", None)
    return subprocess.run([sys.executable, str(ROOT / "foundry.py"), *args], cwd=ws, env=env,
                          capture_output=True, text=True, timeout=120, encoding="utf-8")


def imported(tmp_path, text=None, name="x.csv"):
    f = tmp_path / name
    if text is None:
        f.write_bytes(SAMPLE.read_bytes())
    else:
        f.write_text(text, encoding="utf-8")
    assert run(tmp_path, "setup", "init", "--client", "Acme").returncode == 0
    r = run(tmp_path, "campaigns", "import", "--client", "Acme", "--file", str(f))
    assert r.returncode == 0, r.stderr
    return tmp_path


@pytest.mark.parametrize("cmd", [("account", "audit"), ("account", "diagnose"),
                                 ("account", "report"), ("account", "report", "--lang", "ar"),
                                 ("account", "report", "--format", "whatsapp")])
def test_untrusted_import_is_not_scored(tmp_path, cmd):
    ws = imported(tmp_path, MICROS)
    r = run(ws, *cmd, "--client", "Acme")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert ("NOT SCORED: import untrusted" in out) or ("لم يُحتسب التقييم" in out)
    assert "cost looks like micros" in out or "ملف" in out
    assert "VERDICT" not in out and "/100" not in out and "1,234,560,000" not in out
    assert "Do today" not in out and "1234560000" not in out
    written = list((ws / "02_Active_Clients" / "Acme" / "04_Reports").glob("*"))
    assert any(("NOT SCORED" in p.read_text(encoding="utf-8") or "لم يُحتسب" in p.read_text(encoding="utf-8"))
               for p in written if "audit" in p.name or "report" in p.name or "diagnose" in p.name)


def test_trusted_import_scores_as_before(tmp_path):
    ws = imported(tmp_path)
    out = run(ws, "account", "audit", "--client", "Acme").stdout
    assert "45/100" in out and "grade F" in out and "NOT SCORED" not in out


def test_old_import_without_trust_line_is_trusted(tmp_path):
    ws = imported(tmp_path)
    rep = next((ws / "02_Active_Clients" / "Acme" / "04_Reports").glob("*ad-intel-report.md"))
    rep.write_text(re.sub(r"^Totals trusted:.*\n", "", rep.read_text(encoding="utf-8"), flags=re.M), encoding="utf-8")
    assert "45/100" in run(ws, "account", "audit", "--client", "Acme").stdout
