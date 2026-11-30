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


def _is_redirected(path: Path) -> bool:
    """Symlink, or a Windows junction (realpath differs from abspath)."""
    # os.path.isjunction exists on Python 3.12+; older versions fall through to the realpath comparison below.
    is_junction = getattr(os.path, "isjunction", lambda _path: False)
    if path.is_symlink() or is_junction(path):
        return True
    return os.path.realpath(path) != os.path.abspath(path)


def _refuse(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(2)


def _refuse_symlink(*paths: Path) -> None:
    """Never write through a symlink/junction: it could redirect the install anywhere."""
    for path in paths:
        if _is_redirected(path):
            _refuse(f"Refusing: {path} is a symlink or junction.")


def _check_skill(base: Path) -> Path:
    agents, skills = base / ".agents", base / ".agents" / "skills"
    dest = skills / SKILL
    _refuse_symlink(base, agents, skills, dest)
    if dest.exists() and not (dest / "SKILL.md").is_file():
        _refuse(f"{dest} exists and is not a Foundry skill; refusing to overwrite.")
    return dest


def _check_agents_md(workspace: Path) -> Path:
    path = workspace / "AGENTS.md"
    _refuse_symlink(path, path.with_name(path.name + ".foundry-bak"), path.with_name(path.name + ".foundry-tmp"))
    if path.exists():
        text = path.read_text(encoding="utf-8")
        if BEGIN in text or END in text:
            start, end = text.find(BEGIN), text.find(END)
            if not 0 <= start < end or text.count(BEGIN) != 1 or text.count(END) != 1:
                _refuse(f"Refusing: the foundry:begin/foundry:end markers in {path} are missing, "
                        "duplicated or out of order. Fix or remove them by hand, then re-run.")
    return path


def install_skill(base: Path) -> Path:
    """Copy the skill to <base>/.agents/skills/<name>/ with FOUNDRY_HOME filled in."""
    dest = _check_skill(base)
    if dest.exists():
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
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        _refuse(f"Could not write {path}: {exc}. Is it read-only?")


def upsert_agents_md(workspace: Path) -> Path:
    """Add or refresh the managed block in <workspace>/AGENTS.md, keeping user content."""
    path = _check_agents_md(workspace)
    block = _managed_block()
    if not path.exists():
        _write_atomic(path, block + "\n")
        return path
    text = path.read_text(encoding="utf-8")
    backup = path.with_name(path.name + ".foundry-bak")
    if not backup.exists():
        try:
            backup.write_text(text, encoding="utf-8")
        except OSError as exc:
            _refuse(f"Could not write backup {backup}: {exc}")
    start = text.find(BEGIN)
    if start >= 0:
        text = text[:start] + block + text[text.index(END) + len(END):]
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
    _check_skill(base)  # validate every target before touching anything
    if args.scope == "project":
        _check_agents_md(workspace)
    skill_dir = install_skill(base)
    print(f"Installed skill: {skill_dir}")
    if args.scope == "project":
        print(f"Updated context: {upsert_agents_md(workspace)}")
    print(f"Foundry home: {REPO}\nNext: open your agent in {workspace} and say 'run foundry setup doctor'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
