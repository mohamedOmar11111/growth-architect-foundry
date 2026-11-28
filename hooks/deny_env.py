"""PreToolUse hook: block Read/Edit/Write/MultiEdit on .env files (stdlib only).

Exit 2 + stderr is Claude Code's documented "block this tool call" signal; the reason
is shown to the model. `.env.example` stays readable.
"""
import json
import re
import sys

ENV_PATH = re.compile(r"(^|[\\/])\.env($|\.(?!example$))")
REASON = ("Foundry blocks reading or editing .env files so tokens never reach the model provider. "
          "Edit it yourself.")


def main() -> int:
    try:
        tool_input = json.load(sys.stdin).get("tool_input") or {}
    except (ValueError, AttributeError):
        return 0  # not our payload; never block on a parse error
    path = str(tool_input.get("file_path") or tool_input.get("path") or "")
    if ENV_PATH.search(path):
        print(REASON, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
