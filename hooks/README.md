# deny_env hook

`deny_env.py` is a Claude Code PreToolUse hook (registered in `.claude-plugin/plugin.json`).
It blocks `Read|Edit|Write|MultiEdit|NotebookEdit|Grep|Glob` calls that name a secret file:
`.env`, `.env.*` (not `.env.example`), `*.env`, `.envrc`, `.netrc`, `.npmrc`, `credentials*.json`,
`client_secret*.json`, `token.json`, `service-account*.json`, `*.pem`, `*.key`, `.claude.json`.
Paths are normalised first (case, trailing dots/spaces, `::$DATA`, `..`, symlinks/junctions when the file exists).
It fails closed if it cannot parse a payload that looks like it names such a file.

## What it does NOT do

- **Bash is not guarded.** `cat .env`, `type .env`, `python -c ...` all still work.
- A `Grep` over a directory is allowed (only a `path` that is itself a blocked file, or a
  `glob`/`pattern` aimed at one, is denied), so matches inside `.env` files can still surface.
- If no Python is installed the hook cannot run and does not block.

This is a seatbelt against accidental reads, not a security boundary. The real control is your own
permission deny rules in your Claude Code settings, for example `Read(**/.env*)`, `Read(**/*.pem)`,
and `Bash(cat *.env*)`. Foundry does not create or edit those settings for you.
