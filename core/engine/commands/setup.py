"""growth_engine.commands.setup — first-run helpers for plugin users.

  setup init --client <Name>   scaffold a new tenant in YOUR workspace
  setup doctor                 check Python, dependencies, workspace, tenants

Both are root commands (no existing tenant required). The workspace is the
folder you run Foundry from (or $FOUNDRY_WORKSPACE) — never the plugin cache,
so plugin updates cannot touch your client data.
"""

from __future__ import annotations

import importlib.util
import os
import platform
import re
import shutil
import sys
import tempfile

from paths import CLIENTS_ROOT, ENGINE_ROOT, WORKSPACE

TEMPLATE_TENANT = ENGINE_ROOT / "02_Active_Clients" / "Aurora_Skincare"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}

# (import name, pip name, needed for) — all optional: the read-only commands run on the stdlib alone
DEPENDENCIES = (
    ("dotenv", "python-dotenv", "richer .env parsing (a built-in parser is used without it)"),
    ("yaml", "pyyaml", "loops / config (optional)"),
    ("requests", "requests", "live Meta Ads pulls (optional)"),
    ("google.ads.googleads", "google-ads", "Google Ads live operations (optional)"),
)


def _write_private(path, text: str) -> None:
    """Create a credentials file owner-read/write only (0o600) from the start,
    so there is no window where it is group/world readable. (No-op for the
    mode bits on Windows, where ACLs apply instead.)"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


def cmd_init(opts: dict) -> int:
    name = opts.get("client")
    if not name or not NAME_RE.fullmatch(name) or name.upper() in RESERVED:
        print("ERROR: --client must be a plain folder name (letters, digits, _ or -), "
              "e.g. `setup init --client Acme_Store`.", file=sys.stderr)
        return 2
    if not TEMPLATE_TENANT.is_dir():
        print(f"ERROR: tenant template missing at {TEMPLATE_TENANT}.", file=sys.stderr)
        return 1

    target = CLIENTS_ROOT / name
    if target.exists():
        print(f"ERROR: {target} already exists — refusing to overwrite.", file=sys.stderr)
        return 1

    shutil.copytree(TEMPLATE_TENANT, target, ignore=shutil.ignore_patterns("signals", ".env"))
    (target / "signals").mkdir()
    _write_private(target / ".env", (target / ".env.example").read_text(encoding="utf-8"))

    print(f"Created tenant '{name}' in {target}\n")
    print("Next:")
    print(f"  1. Edit {target / 'STRATEGY.md'} — the client's goals, offer, constraints.")
    print(f"  2. Edit {target / '.env'} — OPERATOR_NAME, TARGET_CPA, and ad-platform "
          "credentials (leave placeholders for offline use).")
    print(f"  3. Run: foundry account audit --client {name}")
    print("\nThe .env holds secrets: keep it out of git (it is in the Foundry .gitignore; "
          "add `.env` to yours if this workspace is a repo).")
    return 0


_IMPORT_RE = re.compile(r"imported from `([^`]+)`")


def _latest_import(client_dir) -> str:
    """'name.csv (YYYY-MM-DD HH:00)' for the newest imported report, or 'no import yet'."""
    reports = sorted((client_dir / "04_Reports").glob("*-ad-intel-report.md")) if (client_dir / "04_Reports").is_dir() else []
    for path in reversed(reports):
        match = _IMPORT_RE.search(path.read_text(encoding="utf-8", errors="replace"))
        if match:
            return f"{match.group(1)} ({path.name[:10]} {path.name[11:13]}:00)"
    return "no import yet"


def _workspace_state() -> str:
    if not WORKSPACE.exists():
        return f"does not exist yet (`setup init` or `audit-file` will create it; or: mkdir \"{WORKSPACE}\")"
    try:
        with tempfile.TemporaryFile(dir=WORKSPACE):
            return "writable"
    except OSError as exc:
        return f"NOT writable ({exc.strerror or exc})"


def cmd_doctor(opts: dict) -> int:  # pylint: disable=unused-argument
    """Environment report. Exit 0 always, except Python < 3.10 (nothing else is fatal: deps are optional)."""
    print("Foundry doctor")
    print(f"  engine:    {ENGINE_ROOT}")
    print(f"  workspace: {WORKSPACE}  [{_workspace_state()}]")
    print(f"  platform:  {platform.platform()}\n")

    ok = sys.version_info >= (3, 10)
    print(f"[{'ok' if ok else 'FAIL'}] Python {sys.version.split()[0]} (need >= 3.10)")

    for module, pip_name, purpose in DEPENDENCIES:
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        print(f"[{'ok' if found else 'warn'}] {pip_name} — {purpose}"
              + ("" if found else f"   -> pip install {pip_name}"))

    tenants = sorted(p.name for p in CLIENTS_ROOT.iterdir() if p.is_dir()) if CLIENTS_ROOT.is_dir() else []
    if tenants:
        print(f"[ok] {len(tenants)} client(s):")
        for name in tenants:
            print(f"       {name} — latest import: {_latest_import(CLIENTS_ROOT / name)}")
    else:
        print("[warn] no clients yet -> python foundry.py audit-file --sample   (or: setup init --client <Name>)")

    print("\nAll good." if ok else "\nPython is too old — install Python 3.10 or newer.")
    return 0 if ok else 1
