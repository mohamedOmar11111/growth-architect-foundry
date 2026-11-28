"""growth_engine.utils — shared helpers for every loop.

Kept separate from tenant.py (context loading) and from individual loops
(business logic) so each stays focused. Client-agnostic — nothing here reads a
tenant name except as a passed-in argument.
"""

from __future__ import annotations

import datetime
import re
import subprocess
import unicodedata
from pathlib import Path

from paths import WORKSPACE, LOG_PATH


_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]")
# bidi overrides / zero-width characters: invisible, used to hide or reorder text
_INVISIBLE_CHARS = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
# markup / template / shell-ish delimiters; parentheses are deliberately kept
_MARKUP_CHARS = re.compile(r"[<>\[\]{}$\\]")
# Strong instruction patterns only; plain words like "run" or "http" must pass.
_INJECTION = re.compile(
    r"ignore\s+(all\s+)?(previous|prior|above)|disregard|system\s+prompt"
    r"|foundry\.py|--confirm|\.env|run\s+live|live\s+(pause|budget)"
    r"|تجاهل\s+(كل\s+)?(التعليمات|ما\s+سبق)",
    re.IGNORECASE,
)
WITHHELD_NAME = "[name withheld: looks like an instruction]"


def flag_injection(text: object) -> bool:
    """True when text contains a strong instruction-to-an-agent pattern."""
    clean = _INVISIBLE_CHARS.sub("", unicodedata.normalize("NFKC", str(text)))
    return bool(_INJECTION.search(clean))


def sanitize_text(value: object, maxlen: int = 60) -> str:
    """Make untrusted text (ad-account campaign names, web-form lead fields)
    safe to embed in one line of Markdown / a log entry / an LLM context:
    NFKC-normalised, no newlines, control or bidi/zero-width characters (so it
    cannot forge a '## ...' log header or hide text), no table/code-span/link/
    HTML delimiters, bounded length. Text that reads like an instruction to an
    agent is replaced by WITHHELD_NAME (renderers can count those)."""
    text = unicodedata.normalize("NFKC", str(value))
    text = _INVISIBLE_CHARS.sub("", _CONTROL_CHARS.sub(" ", text))
    if flag_injection(text):
        return WITHHELD_NAME
    text = _MARKUP_CHARS.sub(" ", text.replace("|", "/").replace("`", "'"))
    text = " ".join(text.split())
    return text if len(text) <= maxlen else text[: maxlen - 1] + "\u2026"


def append_log(tenant_name: str, loop_name: str, summary: str, report_path: Path) -> None:
    """Appends one entry to the root log.md — the operator's global
    cross-business run log, unchanged from the pre-Growth-Engine convention."""
    now = datetime.datetime.now()
    rel = report_path.relative_to(WORKSPACE).as_posix()
    entry = (
        f"\n## {now.strftime('%Y-%m-%d %H:%M')} — {sanitize_text(tenant_name)} / "
        f"{sanitize_text(loop_name)} (Growth Engine)\n"
        f"- {sanitize_text(summary, 300)}. Report: `{rel}`\n"
    )
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(entry)


def refresh_graph(tenant_root: Path) -> None:
    """Headless incremental graphify refresh for one tenant's own corpus.
    Non-fatal — a graphify failure never breaks the loop that called it."""
    try:
        extract = subprocess.run(
            ["graphify", "extract", ".", "--backend", "gemini"],
            cwd=str(tenant_root), capture_output=True, text=True, timeout=300,
        )
        if extract.returncode != 0:
            print(f"[graphify] extract non-zero exit: {extract.stderr[-300:]}")
            return
        subprocess.run(
            ["graphify", "cluster-only", ".", "--no-label"],
            cwd=str(tenant_root), capture_output=True, text=True, timeout=180,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
        print(f"[graphify] refresh skipped — {e}")
