"""foundry.py — the single entry point for the Growth Architect Foundry.

Usage:
    python foundry.py <group> <verb> [--client <tenant>] [options]

One-shot (no setup, no data of your own needed):
    foundry audit-file --sample             audit + client report on the bundled example
    foundry audit-file export.csv [--lang ar] [--client NAME]
    foundry doctor                          Python, workspace, optional deps, clients

Groups and verbs (python foundry.py <group> --help lists one group):

  Account:
    foundry audit --client <t>              0-100 health score + grade + fixes
    foundry diagnose --client <t>           single biggest constraint
    foundry report --client <t> --lang ar   decision-first client readout

  Economics:
    foundry calc breakeven --price 499 ...  break-even CPA / ROAS
    foundry calc cod --spend 20000 ...      real ROAS on COD account
    foundry calc learning --cpa 120         budget to exit learning
    foundry calc vat --budget 10000 ...     VAT split by country

  Campaigns:
    foundry campaigns list --client <t>     all campaigns with status
    foundry campaigns status --client <t>   live vs paused vs zero-spend
    foundry campaigns compare --client <t>  side-by-side performance

  Content:
    foundry content pipeline --client <t>   briefs + calendar overview
    foundry content calendar --client <t>   upcoming publish schedule

  Tracking:
    foundry tracking check --client <t>     credential readiness
    foundry tracking events --client <t>    optimization event audit

  Leads:
    foundry leads score --client <t>        lead task scoring breakdown

  Creative:
    foundry creative hooks --client <t>     angle + hook ideas from signals
    foundry creative angles --client <t>    winning angle matrix

  Competitive:
    foundry competitive audit --client <t>  competitive positioning

  Seasonal:
    foundry season plan --client <t>        season-aware content plan

  Ops:
    foundry ops status --client <t>         engine health + cadence
    foundry ops cadence --client <t>        loop schedule compliance

  Multi-tenant:
    foundry tenants list                    list all configured tenants

  Setup:
    foundry setup init --client <Name>      scaffold a tenant in your workspace
    foundry setup doctor                    check Python, deps, workspace

Workspace: the folder you run from (or $FOUNDRY_WORKSPACE) holds 02_Active_Clients/,
log.md, signals/ and tasks/. The Foundry code itself is never written to.

Every verb is deterministic Python over this tenant's kernel state. No LLM
calls — judgment work belongs to the AI interface layer (skills and agents);
numbers belong to code. Reports write to 04_Reports/ and log.md.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import io
import json
import os
import re
import sys
from importlib import import_module
from pathlib import Path

# Ensure the engine directory is on sys.path so `from commands import ...`
# and `from tenant import ...` resolve without installation.
ENGINE_DIR = Path(__file__).resolve().parent / "core" / "engine"
sys.path.insert(0, str(ENGINE_DIR))

import paths  # noqa: E402
from tenant import TenantConfigError, TenantContext  # noqa: E402
from commands import COMMAND_MODULES  # noqa: E402

# ── calc: standalone, no tenant ────────────────────────────────────────────
from commands import calc_commands  # noqa: E402

# Command modules are imported lazily by _resolve_module, so a minimal Python (no
# PyYAML / requests / google-ads) can still run every read-only command.

# ── Group → verb → module mapping ──────────────────────────────────────────
# Each module exposes: run(tenant, opts) -> int   (tenant commands)
#                      or: run(opts) -> int        (root commands like tenants list)
# Every module has a DESCRIPTION for --help.

GROUPS: dict[str, dict[str, dict]] = {
    "account": {
        "audit":    {"module": COMMAND_MODULES["audit"],    "tenant": True},
        "diagnose": {"module": COMMAND_MODULES["diagnose"], "tenant": True},
        "report":   {"module": COMMAND_MODULES["report"],   "tenant": True},
    },
    "economics": {
        "breakeven": {"module": "calc_commands", "tenant": False, "func": "cmd_breakeven"},
        "cod":       {"module": "calc_commands", "tenant": False, "func": "cmd_cod"},
        "leadgen":   {"module": "calc_commands", "tenant": False, "func": "cmd_leadgen"},
        "learning":  {"module": "calc_commands", "tenant": False, "func": "cmd_learning"},
        "vat":       {"module": "calc_commands", "tenant": False, "func": "cmd_vat"},
    },
    "campaigns": {
        "list":    {"module": "campaigns", "tenant": True},
        "status":  {"module": "campaigns", "tenant": True},
        "compare": {"module": "campaigns", "tenant": True},
        "import":  {"module": "campaigns", "tenant": True},
    },
    "live": {
        "pull":    {"module": "live", "tenant": True},
        "optimize": {"module": "live", "tenant": True},
        "pause":   {"module": "live", "tenant": True},
        "budget":  {"module": "live", "tenant": True},
    },
    "content": {
        "pipeline": {"module": "content", "tenant": True},
        "calendar": {"module": "content", "tenant": True},
    },
    "tracking": {
        "check":  {"module": "tracking", "tenant": True},
        "events": {"module": "tracking", "tenant": True},
    },
    "leads": {
        "score": {"module": "leads", "tenant": True},
    },
    "creative": {
        "hooks":  {"module": "creative", "tenant": True},
        "angles": {"module": "creative", "tenant": True},
    },
    "competitive": {
        "audit": {"module": "competitive", "tenant": True},
    },
    "season": {
        "plan": {"module": "season", "tenant": True},
    },
    "forecast": {
        "project": {"module": "forecast", "tenant": True},
    },
    "ops": {
        "status":  {"module": "ops", "tenant": True},
        "cadence": {"module": "ops", "tenant": True},
    },
    "tenants": {
        "list": {"module": "tenants", "tenant": False},
    },
    "setup": {
        "init":   {"module": "setup", "tenant": False, "func": "cmd_init", "accepts_client": True},
        "doctor": {"module": "setup", "tenant": False, "func": "cmd_doctor"},
    },
}

ECON_KEYS = ("price", "cogs", "shipping", "fees", "deliver", "return_cost", "spend",
             "orders", "aov", "ship_out", "cpa", "events", "budget", "country", "basis",
             "deal_value", "qualify_rate", "close_rate", "leads")

# Flat command count for --version display
TOTAL_COMMANDS = sum(len(verbs) for verbs in GROUPS.values())


def _resolve_module(module_name: str):
    """Import a command module by name.

    COMMAND_MODULES values already include the 'commands.' prefix
    (e.g. 'commands.audit'), so import them directly. calc_commands
    is imported at the top of this file."""
    if module_name == "calc_commands":
        return calc_commands
    # Short names like 'campaigns' need the prefix; full names like
    # 'commands.audit' from COMMAND_MODULES are imported as-is.
    if module_name.startswith("commands."):
        return import_module(module_name)
    return import_module(f"commands.{module_name}")


class _Parser(argparse.ArgumentParser):
    """One short error line instead of argparse's multi-line usage dump."""

    def error(self, message):
        print(f"ERROR: {message}. Full flag list: python foundry.py --help-all", file=sys.stderr)
        raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="foundry", add_help=False,
        description=(
            f"Growth Architect Foundry — {TOTAL_COMMANDS} deterministic commands. "
            "Groups: " + ", ".join(GROUPS)
        ),
    )
    parser.add_argument("group", nargs="?", default=None,
                        help="Command group (or audit-file / doctor).")
    parser.add_argument("verb", nargs="?", default=None,
                        help="Verb within the group (for audit-file: the CSV path).")
    parser.add_argument("-h", "--help", dest="help", action="store_true",
                        help="Short command list (or one group's verbs after a group name).")
    parser.add_argument("--help-all", dest="help_all", action="store_true",
                        help="Full command and flag reference.")
    parser.add_argument("--sample", action="store_true",
                        help="audit-file: run the bundled examples/sample-export.csv.")
    parser.add_argument("--client", default=None,
                        help="Tenant folder name under 02_Active_Clients/.")
    parser.add_argument("--lang", default=None, help="Report language (en|ar).")
    parser.add_argument("--period", default=None, help="Report period (week|month).")
    parser.add_argument("--format", dest="report_format", default=None,
                        help="Report format (markdown|whatsapp).")
    parser.add_argument("--file", dest="file", default=None,
                        help="CSV file path for `campaigns import`.")
    parser.add_argument("--target-cpa", dest="target_cpa", default=None,
                        help="Target CPA override.")
    parser.add_argument("--json", dest="as_json", action="store_true",
                        help="Machine-readable JSON output.")
    parser.add_argument("--campaign-id", dest="campaign_id", default=None,
                        help="Campaign ID for live operations (e.g., 'google:12345').")
    parser.add_argument("--new-budget", dest="new_budget", default=None,
                        help="New daily budget for budget changes.")
    parser.add_argument("--confirm", nargs="?", const=True, default=False,
                        help="Live writes: bare flag required (pause, budget). "
                             "Economics: confirmation rate, e.g. --confirm 0.85.")
    for flag in ("price", "cogs", "shipping", "fees", "deliver", "return-cost",
                 "spend", "orders", "aov", "ship-out", "cpa", "events",
                 "budget", "country", "basis", "deal-value", "qualify-rate",
                 "close-rate", "leads"):
        parser.add_argument(f"--{flag}", dest=flag.replace("-", "_"), default=None,
                            help=f"Economics input ({flag}).")
    return parser


# ── machine contract ───────────────────────────────────────────────────────
# Exit codes: 0 ok · 1 failure · 2 bad input/usage · 3 refused by a safety gate.
# With --json every command prints ONE JSON object (see _envelope). schema_version
# bumps only on breaking changes to these keys.
SCHEMA_VERSION = 1
EXIT_OK, EXIT_FAILURE, EXIT_USAGE, EXIT_REFUSED = 0, 1, 2, 3


def _envelope(command: str, code: int, out: str, err: str, data: object) -> dict:
    """Stable result shape for agents. `data` is structured when the command has it
    (audit, diagnose, live pull, economics); `output` is the human-readable text."""
    try:
        parsed = json.loads(out)
    except ValueError:
        parsed = None
    report_path = None
    for line in reversed(out.splitlines()):
        if "written -> " in line:
            report_path = line.split("written -> ", 1)[1].strip()
            break
    return {
        "schema_version": SCHEMA_VERSION,
        "command": command,
        "ok": code == EXIT_OK,
        "exit_code": code,
        "data": parsed if parsed is not None else data,
        "output": None if parsed is not None else out,
        "report_path": report_path,
        "stderr": err or None,
    }


# ── help / errors ──────────────────────────────────────────────────────────
ROOT_COMMANDS = {
    "audit-file": "python foundry.py audit-file --sample",
    "doctor": "python foundry.py doctor",
}
EXAMPLE_ARGS = {
    ("economics", "breakeven"): "--price 499 --cogs 150",
    ("economics", "cod"): "--spend 20000 --orders 100 --aov 400",
    ("economics", "leadgen"): "--budget 5000 --deal-value 3000 --qualify-rate 0.3 --close-rate 0.2",
    ("economics", "learning"): "--cpa 120",
    ("economics", "vat"): "--budget 10000 --country KSA",
    ("campaigns", "import"): "--client NAME --file export.csv",
    ("live", "pause"): "--client NAME --campaign-id google:12345 --confirm",
    ("live", "budget"): "--client NAME --campaign-id google:12345 --new-budget 50 --confirm",
    ("account", "report"): "--client NAME --lang ar",
    ("tenants", "list"): "",
    ("setup", "doctor"): "",
}


def _example(group: str, verb: str) -> str:
    spec = GROUPS[group][verb]
    extra = EXAMPLE_ARGS.get((group, verb))
    if extra is None:
        extra = "--client NAME" if spec.get("tenant", True) or spec.get("accepts_client") else ""
    return f"python foundry.py {group} {verb} {extra}".rstrip()


def _group_verbs_text(group: str) -> str:
    width = max(len(v) for v in GROUPS[group])
    return "\n".join(f"  {verb:<{width}}  {_example(group, verb)}" for verb in GROUPS[group])


def _short_help() -> str:
    lines = ["Foundry — deterministic ad-account audits and client reports.", "",
             "Try first (no data of your own needed):",
             "  python foundry.py audit-file --sample",
             "  python foundry.py audit-file my-export.csv --lang ar",
             "  python foundry.py doctor", "", "Command groups (python foundry.py <group> <verb>):"]
    width = max(len(g) for g in GROUPS)
    lines += [f"  {g:<{width}}: {', '.join(verbs)}" for g, verbs in GROUPS.items()]
    lines += ["", "One group's verbs: python foundry.py <group> --help",
              "Every flag:        python foundry.py --help-all"]
    return "\n".join(lines)


def _usage_error(message: str, group: str | None) -> int:
    """ONE error line, then only the verbs of the relevant group (or a pointer to the group list)."""
    print(f"ERROR: {message}", file=sys.stderr)
    if group in GROUPS:
        print(f"Verbs of '{group}':\n{_group_verbs_text(group)}", file=sys.stderr)
    else:
        print("Run `python foundry.py` for the grouped command list.", file=sys.stderr)
    return EXIT_USAGE


def _full_help(parser: argparse.ArgumentParser) -> str:
    sections = [f"{g}:\n{_group_verbs_text(g)}" for g in GROUPS]
    return ((__doc__ or "").strip() + "\n\nEvery verb with an example:\n\n" + "\n\n".join(sections)
            + "\n\nFlags:\n" + parser.format_help())


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_intermixed_args(argv)
    if args.help_all:
        print(_full_help(parser))
        return EXIT_OK
    if args.group is None:
        if args.help or not argv:
            print(_short_help())
            return EXIT_OK
        return _usage_error("missing command group", None)
    if args.help:
        if args.group in GROUPS:
            print(f"Verbs of '{args.group}':\n{_group_verbs_text(args.group)}")
            return EXIT_OK
        if args.group in ROOT_COMMANDS:
            print(f"Example: {ROOT_COMMANDS[args.group]}")
            return EXIT_OK
    if not args.as_json:
        return _execute(args, {})

    out, err, extra = io.StringIO(), io.StringIO(), {}
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = _execute(args, extra)
    command = " ".join(x for x in (args.group, args.verb) if x)
    print(json.dumps(_envelope(command, code, out.getvalue(), err.getvalue(), extra.get("_data")),
                     indent=2, default=str))
    return code


# ── workspace, client selection, tenant lookup ─────────────────────────────
def _workspace_gate(may_create: bool) -> int | None:
    """Called only by commands that write. Returns an exit code to stop with, or None to continue."""
    workspace = paths.WORKSPACE
    if not paths.WORKSPACE_FROM_ENV:
        print(paths.workspace_notice(), file=sys.stderr)
        return None
    if workspace.exists():
        return None
    if may_create:
        print(f"Note: workspace {workspace} does not exist yet; creating it.", file=sys.stderr)
        return None
    print(f"ERROR: FOUNDRY_WORKSPACE points to {workspace}, which does not exist.\n"
          f"Create it first:  mkdir \"{workspace}\"\n"
          "(`setup init` and `audit-file` create it for you.)", file=sys.stderr)
    return EXIT_USAGE


def _existing_clients() -> list[str]:
    root = paths.CLIENTS_ROOT
    return sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []


def _pick_client(args: argparse.Namespace, label: str) -> str | None:
    """--client, else $FOUNDRY_CLIENT, else the only client in the workspace. None = error already printed."""
    if args.client:
        return args.client
    chosen = os.environ.get("FOUNDRY_CLIENT")
    existing = _existing_clients()
    if not chosen and len(existing) == 1:
        chosen = existing[0]
    if chosen:
        print(f"Using client: {chosen}", file=sys.stderr)
        return chosen
    if existing:
        print(f"ERROR: '{label}' requires --client. Clients in {paths.CLIENTS_ROOT}: {', '.join(existing)}.",
              file=sys.stderr)
    else:
        print(f"ERROR: '{label}' requires --client and {paths.CLIENTS_ROOT} has no clients yet. "
              "Create one: python foundry.py setup init --client NAME  "
              "(or try: python foundry.py audit-file --sample)", file=sys.stderr)
    return None


def _missing_client_message(name: str) -> str | None:
    """Friendly text when `name` simply does not exist. None means 'not a plain missing name' (a case or
    symlink mismatch, or a path-like name): then TenantContext's own security refusal is the right message."""
    if not name or any(c in name for c in "/\\:\x00") or name in (".", ".."):
        return None
    root = paths.CLIENTS_ROOT
    existing = _existing_clients()
    if name.rstrip(" .").casefold() in {e.casefold() for e in existing} or os.path.lexists(root / name):
        return None
    return (f"No client folder '{name}' in {root}. Existing: {', '.join(existing) or '(none yet)'}. "
            f"Create it: python foundry.py setup init --client {name}")


def _open_tenant(name: str) -> tuple[TenantContext | None, int]:
    missing = _missing_client_message(name)
    if missing:
        print(f"ERROR: {missing}", file=sys.stderr)
        return None, 1
    try:
        return TenantContext(name), 0
    except TenantConfigError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return None, 1


# ── audit-file: the one-shot path for a first-time user ────────────────────
def _quiet(func, *call_args) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = func(*call_args)
    return code, buf.getvalue()


def _written_path(output: str) -> str | None:
    match = re.search(r"written -> (.+?)(?: — |$)", output, re.MULTILINE)
    return match.group(1).strip() if match else None


def _client_name_for(src: Path) -> str:
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", src.stem).strip("_-")[:64].strip("_-")
    return name or "Client"


def _audit_file(args: argparse.Namespace, extra: dict) -> int:
    from commands import audit, campaigns, report, setup  # noqa: PLC0415

    lang = (args.lang or "en").lower()
    if lang not in ("en", "ar"):
        print(f"ERROR: unsupported --lang '{lang}' — use 'en' or 'ar'.", file=sys.stderr)
        return EXIT_USAGE
    if args.sample:
        src = Path(__file__).resolve().parent / "examples" / "sample-export.csv"
    elif args.verb:
        src = Path(args.verb)
    else:
        return _usage_error("audit-file needs a CSV file or --sample. "
                            "Example: python foundry.py audit-file export.csv --lang ar", None)
    if not src.is_file():
        print(f"ERROR: CSV file not found: {src}", file=sys.stderr)
        return EXIT_USAGE
    name = args.client or ("Sample" if args.sample else _client_name_for(src))
    if "/" in name or "\\" in name or name in (".", ".."):
        print("ERROR: --client must be a plain folder name (letters, digits, _ or -).", file=sys.stderr)
        return EXIT_USAGE
    stop = _workspace_gate(True)
    if stop is not None:
        return stop

    created = _missing_client_message(name) is not None
    if created:
        code, _ = _quiet(setup.cmd_init, {"client": name})
        if code:
            return code
    tenant, code = _open_tenant(name)
    if tenant is None:
        return code

    code, _ = _quiet(campaigns.run, tenant, {"verb": "import", "file": str(src), "_extra": {}})
    if code:
        return code
    code, audit_out = _quiet(audit.run, tenant, {"_extra": {}})
    if code:
        return code
    results = {"audit": _written_path(audit_out)}
    for key, fmt in (("report", "markdown"), ("whatsapp", "whatsapp")):
        code, out = _quiet(report.run, tenant, {"lang": lang, "format": fmt, "_extra": {}})
        if code:
            return code
        results[key] = _written_path(out)

    lines = audit_out.splitlines()
    verdict = next((ln.replace("**", "").strip() for ln in lines if "VERDICT" in ln), "VERDICT: (none)")
    print(f"Client: {name} ({'created' if created else 'reused'})")
    print(lines[0] if lines else "")
    print(verdict)
    print(f"Audit:    {results['audit']}  (English)")
    print(f"Report:   {results['report']}  ({lang})")
    print(f"WhatsApp: {results['whatsapp']}  ({lang})")
    print("These are DRAFTS: review before anything goes to a client.")
    extra["_data"] = {"client": name, "created": created, "verdict": verdict, **results}
    return EXIT_OK


def _execute(args: argparse.Namespace, extra: dict) -> int:
    group = args.group
    verb = args.verb
    if group == "doctor":
        from commands import setup  # noqa: PLC0415
        return setup.cmd_doctor({})
    if group == "audit-file":
        try:
            return _audit_file(args, extra)
        except Exception as e:  # noqa: BLE001
            print(f"ERROR: audit-file failed: {e}", file=sys.stderr)
            return EXIT_FAILURE

    group_map = GROUPS.get(group)
    if group_map is None:
        known = [*GROUPS, *ROOT_COMMANDS]
        near = difflib.get_close_matches(group, known, n=1)
        return _usage_error(f"unknown command group \"{group}\". Groups: {', '.join(known)}",
                            near[0] if near else None)
    if verb is None:
        return _usage_error(f"missing verb for group \"{group}\".", group)

    spec = group_map.get(verb)
    if spec is None:
        return _usage_error(f"unknown verb \"{verb}\" for group \"{group}\".", group)

    mod = _resolve_module(spec["module"])

    # Determine if this verb needs a tenant
    needs_tenant = spec.get("tenant", True)
    writes = needs_tenant or (group, verb) == ("setup", "init")
    if writes:
        stop = _workspace_gate(may_create=not needs_tenant)
        if stop is not None:
            return stop
    client = args.client
    if needs_tenant:
        client = _pick_client(args, f"{group} {verb}")
        if client is None:
            return EXIT_USAGE
    if not needs_tenant and args.client and not spec.get("accepts_client"):
        print(f"ERROR: '{group} {verb}' does not accept --client.", file=sys.stderr)
        return EXIT_USAGE

    # Build options dict for the command
    opts = {
        "lang": args.lang,
        "period": args.period,
        "format": args.report_format,
        "file": args.file,
        "target_cpa": args.target_cpa,
        "campaign_id": args.campaign_id,
        "new_budget": args.new_budget,
        "confirm": args.confirm,
        "as_json": args.as_json,
        "verb": verb,
        "client": client,
    }
    for key in ECON_KEYS:
        opts[key] = getattr(args, key)
    opts["_extra"] = extra  # commands put structured results in extra["_data"]
    if group == "economics" and opts["confirm"] is False:
        opts["confirm"] = None  # unset flag means "use the default rate", not 0%

    try:
        if needs_tenant:
            tenant, code = _open_tenant(client)
            if tenant is None:
                return code
            return mod.run(tenant, opts)
        else:
            # Root commands (calc, tenants list)
            func_name = spec.get("func")
            if func_name:
                return getattr(mod, func_name)(opts)
            return mod.run(opts)
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: {group} {verb} failed: {e}", file=sys.stderr)
        return EXIT_FAILURE


if __name__ == "__main__":
    raise SystemExit(main())