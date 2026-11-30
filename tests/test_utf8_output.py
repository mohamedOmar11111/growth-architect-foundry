"""Output must be UTF-8 even when the console default is a legacy code page (Windows cp1252)."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(args, tmp_path, console_encoding):
    env = {**os.environ, "FOUNDRY_WORKSPACE": str(tmp_path), "PYTHONIOENCODING": console_encoding}
    env.pop("PYTHONUTF8", None)
    return subprocess.run([sys.executable, str(ROOT / "foundry.py"), *args], capture_output=True,
                          env=env, stdin=subprocess.DEVNULL, timeout=120)


def test_stdout_is_valid_utf8_when_console_is_cp1252(tmp_path):
    proc = _run(["doctor"], tmp_path, "cp1252")
    assert proc.returncode == 0
    proc.stdout.decode("utf-8")      # strict: a stray cp1252 byte (for example an em dash) would raise
    proc.stderr.decode("utf-8")


def test_arabic_report_does_not_crash_on_a_legacy_console(tmp_path):
    sample = ROOT / "examples" / "sample-export.csv"
    proc = _run(["audit-file", str(sample), "--lang", "ar", "--client", "Utf8Check"], tmp_path, "cp1252")
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    text = proc.stdout.decode("utf-8")
    assert "VERDICT" in text
