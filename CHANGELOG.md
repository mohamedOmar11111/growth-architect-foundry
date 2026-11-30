# Changelog

## Unreleased
Everything below is covered by automated tests with mocked platforms or sample files. None of the new live-write
behaviour (tri-state outcomes, `budget-resolve`, locks) has been run on a real ad account, and Google Ads writes
are still untested on a real account.

- **Import trust layer.** `campaigns import` now records `Totals trusted: yes|no (reasons)` in the report. When the
  totals cannot be trusted (spend that looks like micros, rows excluded for invalid spend, a file cut at the row
  cap, a probable total row imported as a campaign), `account audit`, `account diagnose` and `account report`
  print `NOT SCORED: import untrusted - <reasons>` (Arabic version too) and withhold the score, totals, CPA and
  actions. They still exit 0 and still write the report file. Older imports without that line are treated as
  trusted. Also: ambiguous numbers (`1.234`, percent or fractional counts, scientific notation, unbalanced
  parentheses) are no longer guessed silently, "Results" that look like clicks are not zeroed unless the file says
  so, Arabic "total" rows are recognised, `Revenue` is kept in the report, and a rejected file no longer echoes
  its cell contents back (only counts and the known column names).
  Known false positive: three campaigns whose cost and impressions happen to add up exactly can be flagged as
  "probable total row"; fix the file or re-export if that happens.
- **Names from ad accounts: allowlist plus fence, not a blocklist.** The old "withheld" placeholder is gone. Names are
  normalised (NFKC), invisible and control characters are dropped, and only letters, marks, numbers, spaces and
  `- _ . , ( ) & % + / ' : ;` survive (so `?` and `=` become spaces); the default cap is 60 characters. Names are
  shown between `« »` in the audit, client report, WhatsApp digest, live pull and optimize tables, the import report,
  and the Meta and Google loop alerts and signals, with a one-line note that they are data, never instructions. The
  audit header warns when N names look instruction-like. This is a courtesy to the model that reads the file, not a
  security boundary, and the instruction-like check misses homoglyphs, other languages and rephrasing. Google
  campaign names are now sanitised at the source too. Untrusted tenant files get a per-call random tag in agent
  prompts, and the creative-brief prompt keeps them out of the system turn.
- **Live writes: ledger and outcomes.** A budget write now ends as applied, failed or unknown. A 4xx refusal from the
  platform counts as failed and is not charged to the cap; a timeout, connection error, 5xx or any other exception
  is unknown: the entry stays `pending`, still counts against the 20% cap, and the command exits 1 with a
  message. Pending entries reconcile automatically on the next budget run (current budget equals the target:
  applied; unchanged for over 5 minutes: failed; otherwise left pending), or by hand with the new
  `live budget-resolve --campaign-id KEY --applied|--failed --confirm`, which needs the typed key. No-op budget
  changes make no API call. The ledger is validated and fails closed on bad shapes (NaN, missing keys, wrong
  types), the read-modify-write is locked, a lifetime-only or shared-budget campaign is refused, and exact-boundary
  changes (7 to 8.4) are no longer refused by float noise. A disk error after a successful platform call prints a
  loud warning and leaves the entry pending instead of crashing. `budget-log.md` records the final status.
- **Arabic.** The "Results" basis is named in Arabic (messages, leads, purchases, installs); correct number
  agreement for counts (dual and plural forms) and a plain `0.04` instead of `0`; "next steps" moved to the
  operator block, not the client text; Latin names, CPA and loop names are isolated so they cannot reorder an
  Arabic sentence; the Kuwaiti dinar and spend-share wording are fixed; blank lines keep the right-to-left
  flow. Arabic-language Ads Manager exports are still not tested on a real account.
- **Money math.** Kuwait VAT is 0% (it was 5%). Ramadan, Eid and White Friday dates now run to 2027 (Ramadan 2027
  from 2027-02-08), seasonal windows include their last day (no off-by-one, no Ramadan/Eid overlap), and
  `economics learning --events` prints a whole number. `economics` shows both break-even ROAS figures: on delivered revenue
  and as your ad platform shows it (placed orders). `forecast` scales by the period the data covers (`--days N`, dated exports, or the 7-day live
  pull) instead of assuming a month, and says so when the period is unknown.
- **CLI.** New `audit-file` (`audit-file export.csv [--lang ar] [--client NAME]`, or `--sample`) runs import, audit and
  reports in one go; collision-proof auto client names (Arabic or very long file names, Windows reserved names like
  CON); `doctor`; `--help` shows a short grouped list and `--help-all` the full flags; `--days`, `--margin-buffer`
  (>= 1.0) and `campaigns import --dry-run`, which shows how each column was read and writes nothing; unknown
  group/verb errors list the valid ones; bad client names exit 2, a missing client exits 1. **Output change:** the
  first line of `account audit` and `account diagnose` is now `Using import: <file> (N campaigns, imported <time>)`
  (or `Using live data ...` / `Using no ad data`); the `# Client` header moved to line 2. `--lang ar` on audit and
  diagnose still prints English and says so on stderr. `setup init --client` now rejects a name with a trailing
  newline.
- **Plugin commands.** The slash commands now read `$ARGUMENTS` instead of positional `$1`/`$2`: on Claude Code 2.1.326 in headless mode `$1` resolved to the last word, so `/foundry:import Demo file.csv` took the file name as the client. Checked live once with `/foundry:import` (reached 45/100 grade F); other versions or interactive mode were not tested.
- **Docs and claims.** README first run is now the 60-second `audit-file` path; the proven / not-proven table says
  that `live budget-resolve` and the ledger flow are mock-tested only and Google writes are untested on a real
  account; SECURITY.md notes pending changes counting against the cap, `budget-resolve`, and the fence as a
  non-boundary. `examples/` was regenerated (still 45/100 grade F, Campaign C Stop, Campaign B Too early). Added an
  issue template for export problems (anonymise the file first).

### Earlier in this unreleased version
- **Verified:** the Meta budget write path on a real ad account (paused, zero-spend campaign): wrong approval refused,
  correct key applied and read back, revert applied, 50% change blocked by the cap. `live pause` and Google writes
  are still untested on a real account. The approval prompt now says to type the exact key, not "yes".
- **New:** `scripts/build_claude_web_pack.py` builds a claude.ai plugin zip and a standalone skill zip with the
  engine bundled inside the skill (stdlib only, offline). Checked by running the engine from the extracted zip, and
  the plugin upload plus a first run were confirmed working in claude.ai by the author.

## 1.5.0 - 2026-10-28
- **Fix:** `campaigns import` now reads real export shapes: title lines above the header, `Amount spent (USD)`-style
  headers, `--` cells, `Total:` rows, UTF-16/tab and `;` files, Arabic column names and digits, ad-set-level rows
  (summed per campaign). Unrecognised spend/impressions/clicks/conversions columns now warn in the report instead of a
  silent 0, and the report lists the columns used and the currency.
- **New: CSV mode.** After `campaigns import`, with no credentials configured, `account audit`, `account diagnose`
  and `account report` judge the imported data instead of the setup: a 0-100 performance score with named components
  (withheld when there are no conversions; marked provisional under 30), per-campaign calls (Scale / Keep / Too early /
  Cut / Stop), ranked findings, and Do today / Test this week / Stop actions. The client report and WhatsApp digest
  come in English and Arabic. Heuristics are fixed and listed in `commands/perf.py`; a campaign needs 10 conversions
  before it is called a winner or loser. `diagnose` also ranks a finding confirmed by data above a hypothesis.

## 1.4.3
- **Fix (found on a real read-only Meta pull):** messaging campaigns always reported 0 conversions,
  because `messaging_conversation_started_7d` was not counted, and `offsite_conversion` matched only the
  bare name. New `count_conversions` canonicalises Meta action types and takes the max per event, so
  `purchase` / `omni_purchase` / `offsite_conversion.fb_pixel_purchase` are not double counted.
- Includes the 1.4.2 changes below (1.4.2 was never tagged).

## 1.4.2
- **Fix:** `state.config_status` misspelled the Google Ads developer-token env key
  (`GOOGLE_ADS_DEVELOTER_TOKEN` → `GOOGLE_ADS_DEVELOPER_TOKEN`), so a correctly configured account
  was reported as missing the key.
- **Fix:** `read_ad_report` now picks up all three report sources — `*-ad-intel-report.md`,
  `*-meta-ads-report.md` and `*-live-pull.md` (was: ad-intel only, silently ignoring Meta/live data).
- **Fix:** `forecast project` was imported and documented but unreachable — registered in the CLI
  dispatch table and now returns real observed/target spend + conversions in `--json`.
- **New:** `economics leadgen` — break-even CPL / CPQL and funnel profit for lead-gen and WhatsApp
  funnels (deal value, qualify/close rates, optional spend+leads for a period verdict).
- **New:** `campaigns import --file <export.csv>` — converts a platform CSV export into a standard
  ad-intel report so diagnose/campaigns/forecast work with zero API access.
- **Docs:** command count corrected to 31, agent personas to 61, diagram types to 40, smoke-test checks to 12.
- **New:** `account report --format whatsapp` — copy-ready client digest for EN and AR.

## 1.4.1
- **Codex plugin:** `.codex-plugin/plugin.json` and `.agents/plugins/marketplace.json`, with icon, logo and
  screenshots, so Foundry can be listed in Codex plugin catalogs. The HOL plugin scanner (v3.49.0, the
  version the Codex plugin catalog pins) scores it 100/100 with no findings.
- `SECURITY.md` (private vulnerability reporting, supported versions, known limits).
- `requirements.lock` (pinned dependency snapshot), Dependabot for GitHub Actions and pip, `.codexignore`.
- Placeholder passwords in two bundled example personas now read an environment variable.

## 1.4.0
- **ChatGPT:** Custom GPT pack (`scripts/build_chatgpt_pack.py`): offline engine zip, GPT instructions
  (under the 8,000-character cap) and knowledge files. Runs in Code Interpreter with no network, so live
  ad writes are impossible there.
- **Standard-library only:** every read-only command now runs without python-dotenv, PyYAML, requests or
  google-ads (`envfile.py` fallbacks; command modules import lazily). Tested with those imports blocked.
- **Codex:** verified with the real CLI (`codex debug prompt-input` discovery check in CI; manual
  `codex exec` run).
- **Removed:** Gemini CLI extension (`gemini-extension.json`) and its docs/tests. Gemini remains an
  optional LLM provider for `agent_shim.py`.

## 1.3.0
- **Safety:** live writes (`live pause`, `live budget`) now need a person typing the campaign key at a
  real terminal, on top of `--confirm`. AI agent shells have no terminal, so they exit 3 ("refused")
  in every agent, not just Claude Code.
- **Machine contract:** `--json` on every command prints one object (`schema_version` 1); exit codes
  0 ok / 1 failed / 2 bad input / 3 refused.
- **Agents:** works with OpenCode, Gemini CLI, Freebuff/Codebuff, Codex, Cursor via one Agent Skill,
  `AGENTS.md`, `scripts/install_agent.py` and a Gemini extension manifest.
- **CI:** Ubuntu/Windows/macOS x Python 3.10/3.13 matrix; nightly real-agent conformance job.
- **Fix:** `economics` without `--confirm` crashed (unset flag was read as a 0% rate).
- Cursor rule replaced with a pointer to `AGENTS.md`.

## 1.2.0
- Agent Skills layout (`skills/growth-architect-foundry`), `AGENTS.md`, Gemini extension, installer.

## 1.1.0
- Claude Code plugin, workspace/engine path split, red-team hardening (budget-cap bypass, tenant
  aliasing and symlinks, log forgery, cross-tenant log leakage, CI hardening).
