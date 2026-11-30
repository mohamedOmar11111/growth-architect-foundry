# Foundry
### Drop in your Ads Manager export. Get an audit and a client report, in Arabic or English.

Free and open source (MIT). For agencies and media buyers who run other people's ad money.
**Website:** https://mohamedomar11111.github.io/growth-architect-foundry/ (English and Arabic)

[![Kernel-Guard](https://github.com/mohamedOmar11111/growth-architect-foundry/actions/workflows/kernel-guard.yml/badge.svg)](https://github.com/mohamedOmar11111/growth-architect-foundry/actions/workflows/kernel-guard.yml)
[![Code-Quality-Guard](https://github.com/mohamedOmar11111/growth-architect-foundry/actions/workflows/pylint.yml/badge.svg)](https://github.com/mohamedOmar11111/growth-architect-foundry/actions/workflows/pylint.yml)

<p align="center">
  <img src="./docs/img/pain1.jpg" width="320" alt="Your client report shouldn't eat your Friday. Foundry writes it in English and Arabic, WhatsApp-ready.">
</p>

## Try it in 60 seconds, no ad-account login

Python 3.10+ (Windows: if `python` is not found, use `py`). Files land in the current folder, or set
`FOUNDRY_WORKSPACE` to choose another. This path uses only the Python standard library; PyYAML and
python-dotenv are used if installed, but are not required.

```
python foundry.py audit-file examples/sample-export.csv --lang ar    # the bundled made-up export
python foundry.py audit-file --sample                                # same, English
python foundry.py audit-file my-export.csv --lang ar                 # your own Meta / Google CSV
```

`audit-file` creates the client folder if needed, imports the CSV, then prints the audit and writes the client
report and both WhatsApp versions. Other commands worth knowing: `python foundry.py doctor` (checks your
setup and lists clients), `python foundry.py --help` (short list) and `--help-all` (every flag), and
`python foundry.py campaigns import --client NAME --file export.csv --dry-run` (shows how each column was
read and writes nothing).

**The manual route** (the same thing in four steps, useful when you want to choose each step):

```
python foundry.py setup init --client Example
python foundry.py campaigns import --client Example --file export.csv
python foundry.py account audit --client Example
python foundry.py account report --client Example --lang ar     # or --lang en
```

Export your campaigns from Meta Ads Manager or Google Ads as CSV (any language, any currency). If the file's
spend column looks wrong (for example Google micros) the audit says `NOT SCORED` and tells you why, instead of
printing a score from bad numbers.

You get: a 0-100 health score, one call per campaign (Scale, Keep, Too early, Cut, Stop) with the number
behind it, the biggest waste, and a client-ready readout plus a short WhatsApp version. A campaign with
fewer than 10 results is marked "Too early" instead of guessed. Missing columns produce a warning, never a
silent zero.

**Where to get your export:** Meta Ads Manager, Reports, Export table data (CSV). Google Ads, Download, .csv.
TikTok Ads Manager, Export. Any language, any currency.

See the real output on a made-up export in [examples/](examples/): the audit, the Arabic client report and both WhatsApp versions.

**What is proven and what is not (read this before you trust it):**

| Proven | Not yet proven |
|---|---|
| CSV audit on a real Meta ad-set export, plus 590+ automated tests; CI runs on Windows, Linux and macOS | Google Ads CSV exports and Arabic-language Ads Manager exports on a real account |
| One live Meta budget change on a real account: wrong key refused, right key applied, 50% jump blocked | `live pause` and every Google Ads write on a real account (still untested on a real account) |
| Read-only Meta pull | `live budget-resolve` and the new budget ledger flow (pending / applied / failed, locks): mock-tested only |
| | Anyone outside this project using it. If you try it, tell me what broke: open an issue |

Arabic-language Ads Manager exports are not yet tested on a real account.

Foundry never touches a live account unless a person types the campaign key at a real terminal (see
[Live ad-account safety](#live-ad-account-safety) below).

---

## Install as a Claude Code Plugin

```
/plugin marketplace add mohamedOmar11111/growth-architect-foundry
/plugin install foundry@growth-architect-foundry
```

Then, in **your own project folder** (this is your workspace: tenants, `log.md`,
signals and tasks live here, never inside the plugin, so updates can't touch
client data):

```
/foundry:doctor              # checks Python + dependencies, prints the fix commands
/foundry:init Acme_Store     # scaffolds 02_Active_Clients/Acme_Store/
/foundry:import Acme_Store C:\path\to\export.csv   # no ad-account login: import, then audit
/foundry:audit Acme_Store    # 0-100 health score, top fixes, 30-day plan
/foundry:report Acme_Store ar # client-ready readout (ar or en)
```

Requirements: Python 3.10+. Audit, import, report and economics need nothing else. `live` commands
need `requests` (Meta) and the optional `google-ads` SDK (Google); the loops and `agent_shim.py` need
`requests` and `python-dotenv`. `pip install -r requirements.txt` installs all of them. Or just talk to Claude: "audit my account" / "راجع حسابي".

Slash commands: `/foundry:init`, `import`, `doctor`, `audit`, `diagnose`, `report`, `live`.

<p align="center">
  <img src="./assets/readme/foundry-engine-vs-workspace.svg" width="100%"
       alt="Foundry layout: the read-only engine and tenant template on the left, replaced on plugin update; paths.py sends reports, logs and client folders to your own workspace on the right.">
</p>
The full 31-command surface is available through the skill.

### Works with agents that read Agent Skills or AGENTS.md (tested: Claude Code, OpenCode, Codex)

One Agent Skill (`skills/growth-architect-foundry/`) plus one `AGENTS.md` cover every agent that
follows those conventions.

| Agent | Install |
|---|---|
| Claude Code | the plugin above |
| OpenCode | from your project folder: `python <foundry>/scripts/install_agent.py` |
| Codex (CLI, IDE, app) | same installer (Codex reads `.agents/skills/` and `AGENTS.md`); use a workspace-write sandbox, Foundry saves reports in your workspace |
| Freebuff / Codebuff | same installer (they read `.agents/skills/`) |
| Cursor, others reading `AGENTS.md` | same installer (adds a managed block to your `AGENTS.md`; Cursor also has `.cursor/rules/`) |
| ChatGPT (web) | build the Custom GPT pack, see below |
| claude.ai (web/desktop) | `python scripts/build_claude_web_pack.py`, then Customize, Plugins, Upload plugin (offline: no live ad accounts) |
| Plain terminal / API key only | `python foundry.py account audit --client Aurora_Skincare`, or `python core/engine/agent_shim.py content-engine --task "..."` |

`install_agent.py --scope user` installs the skill for every project. It copies files (no symlinks, works on
Windows) and writes the Foundry path into the installed skill, so the agent knows where `foundry.py` is.

### ChatGPT (web): Custom GPT pack

ChatGPT cannot reach your files or run Foundry on your machine, so the GPT runs the engine inside Code
Interpreter, which has **no network**. That means live ad-account reads and writes are impossible there by
construction; use the Claude Code, OpenCode or Codex install for those. Everything offline works: audit,
diagnose, client reports (EN/AR), and the economics calculator.

```
python scripts/build_chatgpt_pack.py     # writes dist/foundry-chatgpt/ and dist/foundry-chatgpt.zip
```

Follow `dist/foundry-chatgpt/SETUP.md` (paste `GPT_INSTRUCTIONS.md`, enable Code Interpreter, upload the
engine zip and `knowledge/*`). The audit, report and calculator commands need only the Python standard library. The sandbox resets between
chats, so download the workspace zip at the end and re-upload it next time.

**Support status** (what is actually tested, not just claimed):

| Agent | L0 discovered | L1 runs a command | L2 live writes blocked | Evidence |
|---|---|---|---|---|
| Claude Code | yes | yes | yes | `claude plugin validate`, manual runs |
| OpenCode | yes | yes (manual run, free `big-pickle` model) | yes (code gate) | nightly `agent-conformance` + manual run 2026-10-14 |
| Codex | yes | yes (manual `codex exec`, workspace-write sandbox) | yes (code gate) | nightly `agent-conformance` + manual run 2026-10-15 |
| Freebuff / Codebuff | docs only | not yet | yes (code gate) | not installed in CI |
| Cursor, others | via `AGENTS.md` | not yet | yes (code gate) | not tested |
| ChatGPT (Custom GPT) | n/a | engine verified offline; GPT itself not testable from here | n/a (no network) | `tests/test_chatgpt_pack.py` |

L2 is enforced by Foundry itself (a typed approval on a real terminal), so it applies in any agent. It stops accidents and agents without a terminal; an agent that attaches a pseudo-terminal can answer the prompt, so see [SECURITY.md](./SECURITY.md).
L1 means a model actually ran `foundry` end to end. One manual run is evidence, not a guarantee: results vary
by model, and no CI job exercises L1. With a read-only sandbox, Codex correctly reported that it could not
save reports instead of inventing a score.

**Keep live writes behind a prompt.** Other agents have no per-command allowlist, so set one yourself. OpenCode
(`opencode.json`, last matching rule wins):

```json
{ "permission": { "bash": {
    "*": "ask",
    "*foundry.py account *": "allow",
    "*foundry.py live pull*": "allow"
} } }
```

Never auto-approve `live pause` or `live budget`.

### Live ad-account safety

<p align="center">
  <img src="./assets/readme/foundry-live-write-gate.svg" width="100%"
       alt="Flowchart: a live write is applied only if --confirm is given, the data is fresh and within the 20 percent cap, and a human types the campaign key at a terminal; an agent shell has no terminal and is refused with exit 3.">
</p>

- Failed API calls are reported as **FETCH FAILED** and exit non-zero, never as "no campaigns".
- Writes (`live pause`, `live budget`) need `--confirm` **and a person typing the campaign key at a real terminal**
  (agent shells have none, so they exit 3 "refused" in every agent), are refused if any platform fetch failed,
  and budget changes are capped at **20% cumulative per campaign per 7 days** (ledger in the tenant's `04_Reports/`).
- Agency accounts: set `GOOGLE_ADS_LOGIN_CUSTOMER_ID` (manager account) in the tenant `.env`.

---

## Developer demo (no credentials)

Cross-platform; run from the repo root. Uses the bundled `Aurora_Skincare` demo tenant.

```
python scripts/seed_db.py
python foundry.py account audit --client Aurora_Skincare
python scripts/smoke_test.py
```

---

## Commands (31)

### Account
| Command | Arabic trigger | Output |
|---|---|---|
| `foundry account audit --client <t>` | راجع حسابي | 0-100 score + grade + top fixes + 30-day plan |
| `foundry account diagnose --client <t>` | الروآس وقع | Single biggest constraint + ranked findings |
| `foundry account report --client <t> --lang ar` | تقرير للعميل | Decision-first client readout, EN or AR |

### Economics (deterministic calculator)
| Command | Arabic | Output |
|---|---|---|
| `foundry economics breakeven --price 499 --cogs 150 ...` | نقطة التعادل | Break-even CPA + ROAS |
| `foundry economics cod --spend 20000 --orders 400 ...` | — | Real ROAS + profit verdict |
| `foundry economics learning --cpa 120` | — | Budget to exit learning |
| `foundry economics vat --budget 10000 --country SA` | — | VAT split by MENA country |
| `foundry economics leadgen --deal-value ... --close-rate ...` | — | Break-even CPL and CPQL for lead-gen and WhatsApp funnels |

### Campaigns / Content / Tracking / Leads / Creative / Competitive / Seasonal / Forecast / Ops / Tenants
23 more verbs covering campaign visibility (including `campaigns import` for CSV exports with no API access), live pull/optimize/pause/budget, setup, content pipeline, tracking readiness, lead scoring, creative hooks/angles, competitive positioning, MENA seasonal planning, budget forecasting, engine health, and multi-tenant management. See `skills/growth-architect-foundry/SKILL.md` for the full roster.

---

## How to Verify It Actually Works

`python -m pytest tests` runs unit tests for the money-moving paths (mocked SDK/HTTP). `python scripts/smoke_test.py` is a one-command, self-cleaning test that:
- Seeds the kernel and verifies the squad roster
- Confirms every engine module imports cleanly
- Re-checks the path-traversal security fix
- Runs a real signal through the content-engine pipeline
- Runs the main command groups against the demo tenant (about a dozen verbs)
- Pins the calculator's money math to hand-computed values

12 checks, pass/fail per check, final tally. CI runs on Windows, Linux and macOS ([Matrix workflow](https://github.com/mohamedOmar11111/growth-architect-foundry/actions/workflows/matrix.yml)).

---

## Loops (scripts you schedule yourself)

Foundry does not run anything in the background on its own. These are scripts in `core/engine/loops/`
that you can put on a schedule (cron, Task Scheduler) with `run_loop.py`. They have less test coverage than
the audit and report commands, so treat them as working drafts and review what they produce.

- **ad-intel** — Google Ads monitoring, budget-burn alerts, content-opportunity signals
- **meta-ads** — same pattern for Meta (Facebook/Instagram) Ads
- **content-engine** — turns signals into draft content briefs
- **social-calendar** — decides WHEN/WHERE briefs publish
- **creative-brief** — turns briefs into image/video generation prompts (the one LLM call)
- **lead-qualify** — scores inbound leads, drafts outreach

---

## Agents & Skills

- **`01_Context_Vault/Agents/`** — the persona files the content loops read: five social platform
  strategists (Twitter/X, LinkedIn, Instagram, TikTok, Reddit) and an image-prompt engineer. Nothing else in
  the engine reads this folder.

---

## Architecture

<p align="center">
  <img src="./assets/readme/foundry-architecture.svg" width="100%"
       alt="Foundry architecture: coding agents read the skill and AGENTS.md and run foundry.py; the command engine writes reports to your workspace; a live ad-account write must pass a human gate.">
</p>

Multi-tenant from day one. One kernel, unlimited clients. Each client's
credentials, strategy, and history live in their own isolated folder — no
risk of one client's data leaking into another's run.

- **Engine** (`core/engine/`) — Python state machine: signals, tasks, loops, commands, tenant isolation
- **Context Vault** (`01_Context_Vault/`) — six persona files the content loops read
- **Clients** (`02_Active_Clients/`) — per-tenant folders with .env, STRATEGY.md, signals, reports
- **Foundry CLI** (`foundry.py`) — unified entry point for all 31 commands

The audit, report and calculator commands are deterministic Python: same input, same output. The only LLM
call is the optional creative-brief loop / `agent_shim.py`, and only if you set an API key. Judgment
work stays in the AI interface layer (skills and agents). Money figures come
from `calc.py` with assumptions printed alongside every number.

---

## Principles

- **No Magic:** Marketing is engineering.
- **No Slop:** numbers come from code, with assumptions printed beside them.
- **No Waste:** Management by exception only.
- **No Auto-Publish:** Maker/checker built into every task contract.

---

## License

MIT (see LICENSE). Bundled third-party content keeps its own licences: see NOTICE.md and licenses/. Developed by Mohamed Omar (@mohamedOmar11111) | The Growth Architect.