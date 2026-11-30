"""PreToolUse hook: block tools that name secret files (stdlib only).

Exit 2 + stderr is Claude Code's documented "block this tool call" signal; the reason
is shown to the model. `.env.example` stays readable. Seatbelt, not a boundary: Bash is
not inspected (see hooks/README.md).
"""
import json
import os
import re
import sys

# Basename patterns (matched case-insensitively on the normalised name).
BLOCKED_NAME = re.compile(
    r"^(\.env(\.(?!example$).*)?|.*\.env|\.envrc|\.netrc|\.npmrc|credentials[^/]*\.json"
    r"|client_secret[^/]*\.json|token\.json|service-account[^/]*\.json|.*\.(pem|key)|\.claude\.json)$",
    re.I)
# Fallback for unparseable payloads: coarse scan of the raw text.
RAW_HINT = re.compile(r"\.env(?!\.example)|\.netrc|\.npmrc|\.pem|\.key|credentials|client_secret"
                      r"|token\.json|service-account|\.claude\.json", re.I)
PATH_KEYS = ("file_path", "path", "notebook_path")
PATTERN_KEYS = ("pattern", "glob")
REASON = ("Foundry blocks reading or editing .env files so tokens never reach the model provider. "
          "Edit it yourself.")


def _names(path: str) -> list:
    """Candidate basenames for a path: as written, normalised, and symlink/junction-resolved."""
    path = path.strip().replace("::$DATA", "").replace("::$data", "")
    path = path.rstrip(" .") or path
    norm = os.path.normpath(path.replace("\\", "/"))
    out = [os.path.basename(norm)]
    for cand in (path, norm):
        real = os.path.realpath(cand) if os.path.exists(cand) else ""
        if real:
            out.append(os.path.basename(real))
    return [n.rstrip(" .") for n in out if n]


def _pattern_blocked(pattern: str) -> bool:
    last = re.split(r"[\/]", pattern.strip())[-1].rstrip(" .")
    if re.search(r"[*?\[]", last):
        return last.lower().startswith(".env") or bool(BLOCKED_NAME.match(last.replace("*", "x")))
    return bool(BLOCKED_NAME.match(last))


def _blocked(tool_input: dict) -> bool:
    for key in PATH_KEYS:
        value = tool_input.get(key)
        if value and any(BLOCKED_NAME.match(n) for n in _names(str(value))):
            return True
    return any(tool_input.get(k) and _pattern_blocked(str(tool_input[k])) for k in PATTERN_KEYS)


def main() -> int:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
        tool_input = payload.get("tool_input") or {}
        if not isinstance(tool_input, dict):
            raise ValueError("tool_input is not an object")
    except (ValueError, AttributeError):
        # Fail CLOSED when the unparseable payload looks like it names a secret file.
        if RAW_HINT.search(raw):
            print(REASON + " (hook could not parse the request, so it blocked to be safe.)",
                  file=sys.stderr)
            return 2
        return 0
    if _blocked(tool_input):
        print(REASON, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
