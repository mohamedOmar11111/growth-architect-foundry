# Security policy

## Reporting a vulnerability
Please report vulnerabilities privately through GitHub: Security tab, "Report a vulnerability"
(https://github.com/mohamedOmar11111/growth-architect-foundry/security/advisories/new).
Do not open a public issue for security problems. Expect an acknowledgement within 7 days.

## Supported versions
Only the latest release (see CHANGELOG.md) receives security fixes.

## What the project protects
- **Live ad-account writes** (`live pause`, `live budget`) need `--confirm` and a person typing the
  campaign key at a real terminal. AI agent shells have no terminal, so they exit 3 (refused).
  Budget changes are capped at 20% per campaign per 7 days.
- **Tenant isolation**: client names must match their folder exactly; symlinks and paths that
  resolve outside the client folder are refused.
- **Secrets**: `.env` files are created with owner-only permissions and are never printed;
  API errors are scrubbed of access tokens before display.
- **Untrusted data**: campaign names and lead-form text are sanitised before they reach reports,
  logs or prompts.

## Known limits
- An agent that attaches a pseudo-terminal could in principle answer the approval prompt. Keep
  your agent's own permission prompts on for the two live-write commands.
- Live writes are covered by mocked tests. One real-account check has been done (28 Oct 2026, Meta): a budget
  change on a paused, zero-spend campaign was refused on wrong approval text (exit 3, no change), applied with the
  correct key (10 to 11), verified on Meta, reverted (11 to 10), and a 50% change was blocked by the 20% cap.
  Not yet run on a real account: `live pause` and every Google Ads write.
- The engine runs locally and sends no telemetry. `core/engine/agent_shim.py` is the only part that
  calls an LLM provider, and only when you configure a key.

## Threat model and honest limits
Red-team review 2026-11-28; fixes tracked in the CHANGELOG.

- **The typed key gate stops accidents and agents without a terminal.** An agent that attaches a
  pseudo-terminal can answer, because the prompt prints the key. Keep your agent's own permission prompts on.
- **Tokens are stored in plaintext** in the client's `.env`. A shell-capable agent can read them and call the
  platform API directly, bypassing Foundry's gate and cap. Give agent sessions a READ-ONLY token. Keep the
  write-scoped token to yourself, and run `live` writes yourself in a separate terminal.
- **The 20% ledger lives in the workspace.** Anything with write access to the workspace can edit it.
- **A timeout leaves a budget change `pending`, and it still counts against the 20% cap.** Check the ad account,
  then settle it with `live budget-resolve --campaign-id KEY --applied|--failed --confirm` (needs the typed key too).
- **Campaign names and client files are untrusted input.** Foundry sanitises them, and names from ad accounts are
  fenced as data (`« »`) in reports, alerts and signals. That is a courtesy to the model reading them, not a security boundary.
- **Never put real client names, tokens or personal data in public issues.** Anonymise exports first.
