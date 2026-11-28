"""Install Foundry into a coding agent's workspace.

Works for any agent that reads Agent Skills from `.agents/skills/` (OpenCode,
Freebuff/Codebuff, ...) and/or `AGENTS.md` (OpenCode, Codex, Cursor, ...).

    python scripts/install_agent.py                  # install into the current folder
    python scripts/install_agent.py --scope user     # skill for every project (~/.agents/skills)
    python scripts/install_agent.py --workspace DIR

Copies files (no symlinks, so it works on Windows) and patches the Foundry home
path into the installed skill, so the agent knows where `foundry.py` lives.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SKILL = "growth-architect-foundry"
SENTINEL = "@@FOUNDRY_HOME@@"
BEGIN, END = "<!-- foundry:begin -->", "<!-- foundry:end -->"


def _patched(text: str) -> str:
    return text.replace(SENTINEL, REPO.as_posix())


def _refuse_symlink(*paths: Path) -> None:
    """Never write through a symlink: it could redirect the install anywhere."""
    for path in paths:
        if path.is_symlink():
            print(f"Refusing: {path} is a symlink.", file=sys.stderr)
            raise SystemExit(2)


def install_skill(base: Path) -> Path:
    """Copy the skill to <base>/.agents/skills/<name>/ with FOUNDRY_HOME filled in."""
    agents, skills = base / ".agents", base / ".agents" / "skills"
    dest = skills / SKILL
    _refuse_symlink(agents, skills, dest)
    if dest.exists():
        if not (dest / "SKILL.md").is_file() or dest.name != SKILL:
            print(f"{dest} exists and is not a Foundry skill; refusing to overwrite.", file=sys.stderr)
            raise SystemExit(2)
        shutil.rmtree(dest)
    shutil.copytree(REPO / "skills" / SKILL, dest, symlinks=True)
    skill_md = dest / "SKILL.md"
    skill_md.write_text(_patched(skill_md.read_text(encoding="utf-8")), encoding="utf-8")
    return dest


def _managed_block() -> str:
    """The Foundry section of the repo's AGENTS.md: the single source of truth."""
    text = (REPO / "AGENTS.md").read_text(encoding="utf-8")
    start, end = text.index(BEGIN), text.index(END) + len(END)
    return _patched(text[start:end])


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".foundry-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def upsert_agents_md(workspace: Path) -> Path:
    """Add or refresh the managed block in <workspace>/AGENTS.md, keeping user content."""
    path = workspace / "AGENTS.md"
    _refuse_symlink(path, path.with_name(path.name + ".foundry-bak"), path.with_name(path.name + ".foundry-tmp"))
    block = _managed_block()
    if not path.exists():
        _write_atomic(path, block + "\n")
        return path
    text = path.read_text(encoding="utf-8")
    backup = path.with_name(path.name + ".foundry-bak")
    if not backup.exists():
        backup.write_text(text, encoding="utf-8")
    start, end = text.find(BEGIN), text.find(END)
    if 0 <= start < end:
        text = text[:start] + block + text[end + len(END):]
    else:
        text = text.rstrip("\n") + "\n\n" + block + "\n"
    _write_atomic(path, text)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    parser.add_argument("--scope", choices=("project", "user"), default="project")
    parser.add_argument("--workspace", type=Path, default=Path.cwd(),
                        help="Your project folder (default: current directory).")
    args = parser.parse_args(argv)

    workspace = args.workspace.resolve()
    if workspace == REPO:
        print("Run this from YOUR project folder (the workspace), not from the Foundry folder.",
              file=sys.stderr)
        return 2

    base = Path.home() if args.scope == "user" else workspace
    skill_dir = install_skill(base)
    print(f"Installed skill: {skill_dir}")
    if args.scope == "project":
        print(f"Updated context: {upsert_agents_md(workspace)}")
    print(f"Foundry home: {REPO}\nNext: open your agent in {workspace} and say 'run foundry setup doctor'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
