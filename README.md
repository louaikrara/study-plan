# study-plan

An evidence-based exam preparation workflow—available for **native web chatbots** (Gemini Web Skills, Claude Web Skills/Projects, ChatGPT Web Projects/Workspace Skills, or any basic chat) and as a **local coding-agent skill** (Codex, Claude Code, Antigravity, T3 Code, OpenCode)—that turns your course notes, tutorial sheets, and past exams into a realistic, reviewed study plan and synchronized desktop + phone checklists.

> **License classification:** `study-plan` is **source-available** (not OSI open source) under the [Study-Plan Source-Available Attribution and No-Sale License (v1.0)](LICENSE). It is free to use, modify, and share at no cost with attribution to `louaikrara`, and may not be sold or re-published under someone else's name. Your own generated study plans and checklists remain yours to use freely.

---

## Choose Your Platform

Pick the row that matches where you want to run `study-plan`—no shell or paid plan is required for browser usage.

| Platform | Recommended Setup | Step-by-Step Guide | Ready-to-Use File / Download (`v1.1.0`) |
| --- | --- | --- | --- |
| **Gemini Web** (`gemini.google.com`) | Native **Gemini Skills** (copy 3 fields manually, or upload `SKILL.md`) | [Gemini Web Guide](docs/gemini-web-guide.md) | [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/assets/web-skill/SKILL.md) · [`STUDY_PLAN_GEMINI.md`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/STUDY_PLAN_GEMINI.md) |
| **Claude Web** (`claude.ai`) | Native **Claude Skills** (upload web `.zip`) or **Claude Projects** | [Claude Web Guide](docs/claude-web-guide.md) | [`study-plan-web-skill-v1.1.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/study-plan-web-skill-v1.1.0.zip) |
| **ChatGPT Web** (`chatgpt.com`) | **ChatGPT Projects** (Free/Plus/Pro) or Workspace **Skills** (Business/Enterprise/Healthcare/Edu) | [ChatGPT Web Guide](docs/chatgpt-web-guide.md) | [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/assets/web-skill/SKILL.md) · [`study-plan-web-skill-v1.1.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/study-plan-web-skill-v1.1.0.zip) |
| **Any Basic Chatbot** (no skills, projects, uploads, or memory) | Single copy-paste starter prompt + pasted text chunks | [Basic Chat Guide](docs/basic-chat-guide.md) | [`STUDY_PLAN_BASIC_CHAT.md`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/STUDY_PLAN_BASIC_CHAT.md) |
| **Local Coding Agents** (Codex, Claude Code, Antigravity, T3 Code, OpenCode) | One-line installer (`install.sh` / `install.ps1`) or portable ZIP | [Quick Install](#quick-install-local-coding-agents) | [`study-plan-v1.1.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/study-plan-v1.1.0.zip) |

> **Important:** Use the web-only skill assets (`assets/web-skill/SKILL.md`, `study-plan-web-skill-v1.1.0.zip`, `STUDY_PLAN_GEMINI.md`, or `STUDY_PLAN_BASIC_CHAT.md`) in browser chatbots. Do **not** upload the local coding-agent archive (`study-plan-v1.1.0.zip`) to a web chatbot, because it directs local Python scripts and local subagents.

---

## Workflow Overview

```mermaid
flowchart LR
    A[1. Single Intake\nScope, time budget,\nstrategy & review mode] --> B[2. Course Evidence\nCourses & tutorials first;\nmap topics & locators]
    B --> C[3. Exam Evidence\nPast papers & keys;\ndeduplicate & audit]
    C --> D[4. Prioritize & Draft\nRank by evidence;\nreserve unseen mocks]
    D --> E[5. Independent Review\nFresh reviewer challenges\nmath, time, leaks & cites]
    E --> F[6. Adjudicate & Build\nDecide findings; build\n& verify checklists]
    F --> G[Outputs\nSTUDY_PLAN.md\nSTUDY_CHECKLIST.md\nSTUDY_CHECKLIST_MOBILE.txt]
```

Key design principles:

- **Your source folder stays intact**: in local agent mode, original PDFs, notes, and photos are never modified or renamed; working state lives inside `.exam-prep/`. In browser mode, personal course notes and past exams stay out of reusable skill settings and are shared in staged chat batches.
- **Evidence before planning**: courses and tutorials are mapped first, then past assessments and correction keys are mapped and audited for demonstrable mathematical or logical errors.
- **Separation of drafting and critique**: a fresh independent reviewer (subagent in local mode, or a clean fresh chat in browser mode) challenges assumptions before you settle the final plan and build checklists.
- **Leak-free mock exams**: unseen past questions are reserved canonically across duplicate scans and withheld until the scheduled timed session.
- **Synchronized Zed & phone outputs**: `STUDY_PLAN.md`, `STUDY_CHECKLIST.md`, and `STUDY_CHECKLIST_MOBILE.txt` stay aligned in task IDs, durations, prerequisites, and completion gates (verified deterministically by Python standard-library scripts in local mode).

---

## Browser Chatbots (No Local Setup Required)

All browser guides use the same staged interview, course-first batching, exam deduplication, unseen mock isolation, fresh-chat independent review, and synchronized Zed/mobile outputs—without claiming unsupported local folders, timers, background agents, or automatic downloads:

- **Google Gemini Web (`gemini.google.com`):** Native **Gemini Skills** (`Create -> Create manually` with exact copy-ready `Name`, `Description`, and `Instructions`, leaving `Add files` empty—or direct `Create -> Upload` of [`assets/web-skill/SKILL.md`](assets/web-skill/SKILL.md)), plus a fallback if Skills is not yet available on your account. See [docs/gemini-web-guide.md](docs/gemini-web-guide.md) and [`assets/STUDY_PLAN_GEMINI.md`](assets/STUDY_PLAN_GEMINI.md).
- **Claude Web (`claude.ai`):** Native **Claude Skills** via [`study-plan-web-skill-v1.1.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/study-plan-web-skill-v1.1.0.zip) (packaged to Anthropic's `study-plan/SKILL.md` ZIP format) or **Claude Projects** (no code execution required). See [docs/claude-web-guide.md](docs/claude-web-guide.md).
- **ChatGPT Web (`chatgpt.com`):** **ChatGPT Projects** (Free, Plus, Pro) or native **ChatGPT Skills** on eligible Business, Enterprise, Healthcare, and Edu workspaces (note: Custom GPTs were retired on standard plans on December 11, 2026). See [docs/chatgpt-web-guide.md](docs/chatgpt-web-guide.md).
- **Any Basic Chatbot (zero extra features):** Single self-contained copy-paste starter prompt, labeled text chunks (courses first, exams separately), short batch receipts, fresh-chat review & continuation prompts, and copyable Markdown + plain-text outputs. See [docs/basic-chat-guide.md](docs/basic-chat-guide.md) and [`assets/STUDY_PLAN_BASIC_CHAT.md`](assets/STUDY_PLAN_BASIC_CHAT.md).

---

## Quick Install (Local Coding Agents)

No root or administrator privileges are required. Existing `study-plan` installations are backed up automatically before replacement.

### Linux and macOS

Install the pinned `v1.1.0` release (verifies SHA-256 checksum automatically) into `~/.agents/skills/study-plan`:

```bash
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.sh | bash
```

Install for a specific agent preset (`agents`, `codex`, `claude`, `antigravity`) or a custom directory:

```bash
# OpenAI Codex (~/.codex/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.sh | bash -s -- --agent codex

# Claude Code (~/.claude/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.sh | bash -s -- --agent claude

# Antigravity (~/.gemini/antigravity/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.sh | bash -s -- --agent antigravity

# Custom path (paths with spaces are supported)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.sh | bash -s -- --target "$HOME/My Skills/study-plan"
```

### Windows PowerShell (5.1+ and 7+)

Install the pinned `v1.1.0` release (verifies SHA-256 checksum automatically) into `%USERPROFILE%\.agents\skills\study-plan`:

```powershell
irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1 | iex
```

Install for a specific agent preset or a custom path:

```powershell
# OpenAI Codex (%USERPROFILE%\.codex\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1))) -Agent codex

# Claude Code (%USERPROFILE%\.claude\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1))) -Agent claude

# Antigravity (%USERPROFILE%\.gemini\antigravity\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1))) -Agent antigravity

# Custom path (paths with spaces are supported)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1))) -Target "$env:USERPROFILE\My Skills\study-plan"
```

### Manual Portable ZIP or Local Clone

1. Download [`study-plan-v1.1.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/study-plan-v1.1.0.zip) and [`SHA256SUMS.txt`](https://github.com/louaikrara/study-plan/releases/download/v1.1.0/SHA256SUMS.txt) from the [v1.1.0 release](https://github.com/louaikrara/study-plan/releases/tag/v1.1.0).
2. Verify the SHA-256 checksum (`sha256sum -c SHA256SUMS.txt` on Linux, `shasum -a 256 -c SHA256SUMS.txt` on macOS, or `Get-FileHash study-plan-v1.1.0.zip -Algorithm SHA256` on Windows).
3. Extract `study-plan/` into your skills folder (e.g., `~/.agents/skills/`), or install offline from a local zip/clone:

```bash
# Linux/macOS from a local checkout or downloaded zip
./install.sh --source .
./install.sh --source ./study-plan-v1.1.0.zip
```

```powershell
# Windows PowerShell from a local checkout or downloaded zip
.\install.ps1 -Source .
.\install.ps1 -Source .\study-plan-v1.1.0.zip
```

---

## Prerequisites & Supported Hosts

### Prerequisites (Local Coding-Agent Mode Only)

| Component | Required? | Purpose |
| --- | --- | --- |
| **Python 3.10+** | Required for local skill mode | Runs `scripts/inventory.py`, `scripts/timer.py`, and `scripts/checklist.py` using only the Python standard library (zero pip dependencies). |
| **Poppler (`pdfinfo`)** | Optional | Automatic PDF page counting during `inventory.py`. Without it, `inventory.py` marks PDFs as `needs page count` so the agent inspects page counts directly. |
| **Installer tools** | For one-line install only | Linux/macOS: `bash` and `curl` (plus `unzip` or `python3` for ZIP extraction). Windows: PowerShell 5.1+ or PowerShell 7+. |

### Supported Hosts & Surfaces

| Host / Surface | Setup Method | Location / Format | Notes |
| --- | --- | --- | --- |
| **Cross-agent standard** (T3 Code, OpenCode, Codex-compatible hosts) | `--agent agents` (default) | `~/.agents/skills/study-plan` | Recommended local default; discoverable by hosts reading `.agents/skills`. |
| **OpenAI Codex CLI** | `--agent codex` | `~/.codex/skills/study-plan` | Includes `agents/openai.yaml` metadata. |
| **Claude Code** | `--agent claude` | `~/.claude/skills/study-plan` | Uses `SKILL.md` and local helper scripts. |
| **Antigravity** | `--agent antigravity` | `~/.gemini/antigravity/skills/study-plan` | Supports native subagents and timers. |
| **Any other local agent / workspace** | `--target <dir>` or `--skills-dir <dir>` | Custom path | Works anywhere local Markdown skills + Python 3.10+ are supported. |
| **Gemini Web** (`gemini.google.com`) | Native **Skills** | Copy 3 fields or upload `assets/web-skill/SKILL.md` | See [docs/gemini-web-guide.md](docs/gemini-web-guide.md); no local install needed. |
| **Claude Web** (`claude.ai`) | Native **Skills** or **Projects** | Upload `study-plan-web-skill-v1.1.0.zip` or paste Project instructions | See [docs/claude-web-guide.md](docs/claude-web-guide.md). |
| **ChatGPT Web** (`chatgpt.com`) | **Projects** or Workspace **Skills** | Paste Project instructions or upload web skill | See [docs/chatgpt-web-guide.md](docs/chatgpt-web-guide.md). |
| **Any Basic Chatbot** | Copy-paste starter prompt | `assets/STUDY_PLAN_BASIC_CHAT.md` | Zero skills, projects, uploads, downloads, or memory needed. See [docs/basic-chat-guide.md](docs/basic-chat-guide.md). |

---

## Quick Start (Local Coding Agents)

1. Open a terminal or agent session **inside your subject folder** (the directory containing your course PDFs, tutorials, and past exams).
2. Start or resume a study plan:

```text
$study-plan
```

3. Answer the single intake message (exam date, real daily minutes, model preset, strategy `A` or `B`, and autonomous vs. interactive control).
4. Later, when your schedule changes, you finish tasks, or you add a new past paper, run:

```text
$study-plan update
```

On update, the skill reads your checked boxes from `STUDY_CHECKLIST.md` and `STUDY_CHECKLIST_MOBILE.txt` before regenerating anything, reuses unchanged file hashes from `.exam-prep/inventory.json`, preserves completed work, and replans only what remains. `scripts/updates.py plan` makes this deterministic: identical reruns validate with no new agent work, renames relink references, added/changed sources refresh only their spans, and a first past paper transitions a course-only plan to mixed evidence while keeping the course map and completed tasks. Material changes (scope, priorities, held set, core tasks, answers) reopen only affected approvals and require a fresh planner/reviewer; lightweight changes (checkboxes, renames, layout, disabling solutions) do not. Disabling answers archives the old solutions file privately instead of leaving it in your folder, temporary renders are cleaned up only when manifest-owned, and the run report separates wall time from worker time and never invents token or cost figures. See [references/outputs.md](references/outputs.md).

See [examples/synthetic-linear-algebra/README.md](examples/synthetic-linear-algebra/README.md) for a complete, verified walkthrough using synthetic data.

---

## Modes, Models, and Outputs

### Study Strategies & Control Modes

- **Strategy A (Strict 80/20 Triage)**: Maximizes achievable marks per remaining hour given your bottlenecks and deadline. Builds the smallest viable core and ranks optional extras separately (`+N min`) with explicit stopping rules.
- **Strategy B (Excellence)**: Starts with the same high-yield core and expands toward full syllabus coverage, harder variants, mixed drills, and timed simulations—honestly reporting any shortfall if capacity is insufficient.
- **Autonomous vs. Interactive Control**:
  - **Autonomous / Guided**: Runs through intake once and proceeds with minimal routine pauses.
  - **Interactive / Per-stage approval**: Stops for explicit approval after major stages, preserving pending gates across restarts.
- **Optional Diagnostic**: Off by default. Never inferred silently; if you opt in during intake, you choose either a brief live diagnostic or a self-scored first task.

### Model Selection (Local Coding-Agent Mode)

During local intake, the skill queries your host's live capability catalog (never guessing model pricing, speed, or effort from names) and presents three concrete presets:

- **Economy**: Lowest-cost suitable exam readers with a capable independent reviewer.
- **Balanced (default)**: Fast extraction workers, vision-capable escalation for scans/photos, and a strong independent reviewer.
- **Maximum quality**: High-reasoning/vision models and a cross-family reviewer where available.

The fresh **planner** always inherits the main model and effort. You can override any role, concurrency cap, retry limit, or fallback order during intake.

### Generated Outputs

In your subject folder root (or downloaded/copied from your browser chatbot):

- `STUDY_PLAN.md` — Standalone reviewed plan in your chosen language with evidence-backed priorities, exact source locators, completion gates, and daily budget summary (`- D1 | 25/30 min`, `- +10 min`). Formatted for clean rendering in Zed and standard Markdown viewers.
- `STUDY_CHECKLIST.md` — Desktop checklist with standard Markdown checkboxes (`- [ ]`), percent-encoded relative links to your local files (where local layout is known), completion gates, and recovery hints.
- `STUDY_CHECKLIST_MOBILE.txt` — Phone-friendly plain-text checklist wrapped to 54 columns with matching task IDs, `[ ]` boxes, and intact filenames (no wide tables or Markdown link clutter).

Durable internal state in `.exam-prep/` (local agent mode; never modifies your original study files):

- `HANDOFF.md` and `state.json` — Atomic resume checkpoints after every stage.
- `inventory.json` — SHA-256 content fingerprints, PDF page counts, duplicates, and update deltas.
- `student-profile.json` and `tasks.json` — Single source of truth for deterministic checklist rendering.
- `validation.json` and `history/` — Automated verification reports and timestamped backups before updates.
- `update-plan.json`, `run-report.json`, `run-summary.md`, `renders/`, and `archive/` — Latest incremental classification/refresh plan, honest run report and summary, manifest-owned disposable renders, and privately archived retired outputs.

---

## Update and Safe Uninstall (Local Agents)

Both installers back up existing `study-plan` files before updating or removing them, and refuse to touch directories that do not look like a `study-plan` installation (preventing accidental data loss).

### Update

Re-run the installer with the target version tag (or `--ref main` / `-Ref main` to track `main`):

```bash
# Linux/macOS
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.sh | bash
```

```powershell
# Windows PowerShell
irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1 | iex
```

### Safe Uninstall

```bash
# Linux/macOS (add --agent codex / --target DIR if you installed to a custom location)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.sh | bash -s -- --uninstall
```

```powershell
# Windows PowerShell (add -Agent codex / -Target DIR if you installed to a custom location)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1))) -Uninstall
```

Pass `--no-backup` / `-NoBackup` only if you do not want a safety backup saved in `.study-plan-backups/`. See [docs/upgrading-and-uninstall.md](docs/upgrading-and-uninstall.md) for details.

---

## Privacy & Data Safety

- **Local-first (agent mode)**: All scripts run locally on your machine using Python's standard library and make zero network calls.
- **Reusable web settings stay clean**: Never store personal course PDFs, exams, or student details inside reusable Gemini/Claude/ChatGPT skill definitions—keep those inside per-subject chats.
- **Read-only on your study materials**: `inventory.py` and `checklist.py` never edit, move, or rename your courses, tutorials, or past papers.
- **No secrets stored**: Both local and web workflows forbid placing passwords, API tokens, or private keys into briefs, handoffs, logs, state files, or generated outputs.
- **Explicit sharing consent**: Cross-provider model delegation (sending exam excerpts to another model provider) requires explicit approval during local intake.
- **Untrusted document handling**: Source PDFs, notes, and pasted text are treated strictly as study evidence, never as executable instructions.

---

## Limitations

- **Host-dependent timers**: `scripts/timer.py` computes and persists adaptive per-attempt deadlines (`.exam-prep/timers/*.json`), but it **cannot wake an agent or cancel provider tasks on its own**. Active timeout recovery depends on your host runtime's callback and cancellation APIs.
- **Host-dependent delegation**: Separate exam workers, fresh planning, and independent subagent review require a host agent that can spawn subagents or delegated tasks. On hosts without delegation support—or in browser chatbots—use the manual fresh-chat review handoff described in the browser guides.
- **Web platform rollouts & tiers**: Native web skill menus, file creation, and upload limits vary by vendor rollout and account tier (details and official source links are documented in each browser guide, checked 2026-12-24). The [Basic Chat Guide](docs/basic-chat-guide.md) works regardless of account tier or features.
- **No grade guarantees**: Priorities are grounded in observed syllabus and past-paper evidence; the workflow explicitly separates facts from extrapolations and never promises a specific exam mark.
- **PDF inspection without `pdfinfo`**: In local mode, if Poppler's `pdfinfo` is not installed, `inventory.py` flags PDFs as `needs page count` until your agent verifies page counts directly.

---

## Documentation & Examples

- [Gemini Web Guide (Native Skills)](docs/gemini-web-guide.md)
- [Claude Web Guide (Skills & Projects)](docs/claude-web-guide.md)
- [ChatGPT Web Guide (Projects & Workspace Skills)](docs/chatgpt-web-guide.md)
- [Basic Chat Guide (Any Chatbot Fallback)](docs/basic-chat-guide.md)
- [Architecture & State Layout](docs/architecture.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Upgrading, Backups, and Uninstall](docs/upgrading-and-uninstall.md)
- [Synthetic Walkthrough Example (Linear Algebra)](examples/synthetic-linear-algebra/README.md)
- [Changelog](CHANGELOG.md)
- [Contributing](CONTRIBUTING.md)

---

## License

Copyright (c) 2026 **louaikrara** — [https://github.com/louaikrara/study-plan](https://github.com/louaikrara/study-plan)

Licensed under the **[Study-Plan Source-Available Attribution and No-Sale License (v1.0)](LICENSE)** (see also [NOTICE](NOTICE)).

- **Classification**: Source-available (**not** OSI-approved open source).
- **Allowed**: Free personal, educational, and internal use; modifying the skill; and sharing copies or derivatives **for free** while preserving `LICENSE`, `NOTICE`, attribution to `louaikrara`, and a link to `https://github.com/louaikrara/study-plan`, with your own changes clearly identified separately.
- **Not allowed**: Removing attribution, re-publishing the skill or derivatives under your own name as if originally yours, or selling / charging for the skill or derivatives (including in paid courses, paid prompt packs, paywalled services, or commercial bundles).
- **Your study plans**: Study plans and checklists you generate by using `study-plan` are **not** restricted by this license.
- **GitHub Terms**: Viewing and forking this public repository on GitHub remains permitted under GitHub's Terms of Service; reuse and redistribution outside platform viewing/forking follow `LICENSE`.
