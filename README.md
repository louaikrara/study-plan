# study-plan

An evidence-based exam preparation workflow—available for **native web chatbots** (Gemini Web Skills, Claude Web Skills/Projects, ChatGPT Web Projects/Workspace Skills, or any basic chat) and as a **local coding-agent skill** (Codex, Claude Code, Antigravity, T3 Code, OpenCode)—that turns your **courses, TDs, TPs, and optional past exams** into a realistic, independently reviewed study plan and synchronized desktop + phone checklists.

> **License classification:** `study-plan` is **source-available** (not OSI open source) under the [Study-Plan Source-Available Attribution and No-Sale License (v1.0)](LICENSE). It is free to use, modify, and share at no cost with attribution to `louaikrara`, and may not be sold or re-published under someone else's name. Your own generated study plans and checklists remain yours to use freely.

---

## Choose Your Platform

Pick the row that matches where you want to run `study-plan`—no shell or paid plan is required for browser usage.

| Platform | Recommended Setup | Step-by-Step Guide | Ready-to-Use File / Download (`v1.2.0`) |
| --- | --- | --- | --- |
| **Gemini Web** (`gemini.google.com`) | Native **Gemini Skills** (copy 3 fields manually, or upload `SKILL.md`) | [Gemini Web Guide](docs/gemini-web-guide.md) | [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/assets/web-skill/SKILL.md) · [`STUDY_PLAN_GEMINI.md`](https://github.com/louaikrara/study-plan/releases/download/v1.2.0/STUDY_PLAN_GEMINI.md) |
| **Claude Web** (`claude.ai`) | Native **Claude Skills** (upload web `.zip`) or **Claude Projects** | [Claude Web Guide](docs/claude-web-guide.md) | [`study-plan-web-skill-v1.2.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.2.0/study-plan-web-skill-v1.2.0.zip) |
| **ChatGPT Web** (`chatgpt.com`) | **ChatGPT Projects** (Free/Plus/Pro) or Workspace **Skills** (Business/Enterprise/Healthcare/Edu) | [ChatGPT Web Guide](docs/chatgpt-web-guide.md) | [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/assets/web-skill/SKILL.md) · [`study-plan-web-skill-v1.2.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.2.0/study-plan-web-skill-v1.2.0.zip) |
| **Any Basic Chatbot** (no skills, projects, uploads, or memory) | Single copy-paste starter prompt + pasted text chunks | [Basic Chat Guide](docs/basic-chat-guide.md) | [`STUDY_PLAN_BASIC_CHAT.md`](https://github.com/louaikrara/study-plan/releases/download/v1.2.0/STUDY_PLAN_BASIC_CHAT.md) |
| **Local Coding Agents** (Codex, Claude Code, Antigravity, T3 Code, OpenCode) | One-line installer (`install.sh` / `install.ps1`) or portable ZIP | [Quick Install](#quick-install-local-coding-agents) | [`study-plan-v1.2.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.2.0/study-plan-v1.2.0.zip) |

> **Important:** Use the web-only skill assets (`assets/web-skill/SKILL.md`, `study-plan-web-skill-v1.2.0.zip`, `STUDY_PLAN_GEMINI.md`, or `STUDY_PLAN_BASIC_CHAT.md`) in browser chatbots. Do **not** upload the local coding-agent archive (`study-plan-v1.2.0.zip`) to a web chatbot, because it directs local Python scripts and local subagents.

---

## Workflow Overview

```mermaid
flowchart LR
    A[1. Numbered Intake\nQuick/Advanced, 4 model setups,\nwindows, strategy & consent] --> B[2. Course, TD & TP Map\nMain agent reads directly;\nno-exam path supported]
    B --> C[3. Optional Past Exams\nRolling 5-slot queue, checkpoints,\ndedup, families & audit]
    C --> D[4. Prioritize & Draft\nFresh matching planner;\nreserve unseen mocks]
    D --> E[5. Independent Review\nFresh reviewer challenges\npriorities, families & leaks]
    E --> F[6. Adjudicate & Verify\nFinal-check policy, window index,\ncode-safe lint & parity]
    F --> G[Outputs\nSTUDY_PLAN.md\nSTUDY_CHECKLIST.md\nSTUDY_CHECKLIST_MOBILE.txt]
```

Key v1.2.0 capabilities:

- **Works with or without past exams**: courses, TDs, and TPs alone produce a complete curriculum-based study plan with practical gates, zero exam-reader dispatches/timers, and no invented historical statistics.
- **Numbered Quick and Advanced intake**: one continuous numbered sequence with visible defaults, independent strategy (`A`/`B`), execution (`autonomous`/`interactive`), solution depth (`economy`/`balanced`/`max`), answer visibility (`none`/`hints`/`hints_and_answers`/`full`), and explicit per-provider sharing consent.
- **Five-slot rolling queue & durable checkpoints**: small batches (`<= 12.0` units, `<= 5` files), immediate per-child slot refill, parent-only shared state writes, adaptive idle/hard deadlines, bounded retries, and `timed_out_unconfirmed` slot reservation.
- **Evidence reconciliation & family audit**: cross-batch duplicate detection, detached continuations/corrections, explicit unknown marks, shared-mark preservation, exercise families with readable denominators, and independent reviewer auditing of family formation and TD/TP transfers.
- **Availability windows & synchronized outputs**: net/gross window accounting, cutoff clipping, language-independent schedule index (`- T01 | D1/W1 | 0–25 | 25 min`), code-safe Markdown, bracketed filenames without alias files, `Revision: <n>` undo safety, and `detailed`/`compact` phone layouts.
- **Safe incremental updates & migration**: classifies material vs. lightweight changes, migrates `v1.1.0` subjects with automatic backup without executing old scratch scripts, and preserves completed tasks, inline notes, and mock exposure.

---

## Browser Chatbots (No Local Setup Required)

All browser guides use the same numbered intake, course/TD/TP-first batching, optional no-exam path, progressive `STUDY_EVIDENCE_<batch>.md` split, spoiler-free `STUDY_HANDOFF.md`, fresh-chat independent review (`STUDY_REVIEW.md`), and synchronized outputs—without claiming unsupported local folders, timers, background agents, or automatic downloads:

- **Google Gemini Web (`gemini.google.com`):** Native **Gemini Skills** (`Create -> Create manually` with exact copy-ready `Name`, `Description`, and `Instructions`, leaving `Add files` empty—or direct `Create -> Upload` of [`assets/web-skill/SKILL.md`](assets/web-skill/SKILL.md)), plus fallback when Skills is unavailable. See [docs/gemini-web-guide.md](docs/gemini-web-guide.md) and [`assets/STUDY_PLAN_GEMINI.md`](assets/STUDY_PLAN_GEMINI.md).
- **Claude Web (`claude.ai`):** Native **Claude Skills** via [`study-plan-web-skill-v1.2.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.2.0/study-plan-web-skill-v1.2.0.zip) (packaged to Anthropic's `study-plan/SKILL.md` ZIP format, zero local scripts) or **Claude Projects** (no code execution required). See [docs/claude-web-guide.md](docs/claude-web-guide.md).
- **ChatGPT Web (`chatgpt.com`):** **ChatGPT Projects** (Free, Plus, Pro) or native **ChatGPT Skills** on eligible Business, Enterprise, Healthcare, and Edu workspaces (note: Custom GPTs were retired on standard plans on December 11, 2026). See [docs/chatgpt-web-guide.md](docs/chatgpt-web-guide.md).
- **Any Basic Chatbot (zero extra features):** Single self-contained copy-paste starter prompt (`<= 8,000` chars), labeled text chunks, short batch receipts, fresh-chat review & continuation prompts, task-boundary output splitting, and copyable Markdown + plain-text outputs. See [docs/basic-chat-guide.md](docs/basic-chat-guide.md) and [`assets/STUDY_PLAN_BASIC_CHAT.md`](assets/STUDY_PLAN_BASIC_CHAT.md).

---

## Quick Install (Local Coding Agents)

No root or administrator privileges are required. Existing `study-plan` installations are backed up automatically before replacement, and every installed Python helper listed in [`distribution-manifest.json`](distribution-manifest.json) is syntax-checked in staging before the target directory is updated.

### Linux and macOS

Install the pinned `v1.2.0` release (verifies SHA-256 checksum automatically) into `~/.agents/skills/study-plan`:

```bash
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.sh | bash
```

Install for a specific agent preset (`agents`, `codex`, `claude`, `antigravity`) or a custom directory:

```bash
# OpenAI Codex (~/.codex/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.sh | bash -s -- --agent codex

# Claude Code (~/.claude/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.sh | bash -s -- --agent claude

# Antigravity (~/.gemini/antigravity/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.sh | bash -s -- --agent antigravity

# Custom path (paths with spaces are supported)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.sh | bash -s -- --target "$HOME/My Skills/study-plan"
```

### Windows PowerShell (5.1+ and 7+)

Install the pinned `v1.2.0` release (verifies SHA-256 checksum automatically) into `%USERPROFILE%\.agents\skills\study-plan`:

```powershell
irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1 | iex
```

Install for a specific agent preset or a custom path:

```powershell
# OpenAI Codex (%USERPROFILE%\.codex\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1))) -Agent codex

# Claude Code (%USERPROFILE%\.claude\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1))) -Agent claude

# Antigravity (%USERPROFILE%\.gemini\antigravity\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1))) -Agent antigravity

# Custom path (paths with spaces are supported)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1))) -Target "$env:USERPROFILE\My Skills\study-plan"
```

### Manual Portable ZIP or Local Clone

1. Download [`study-plan-v1.2.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.2.0/study-plan-v1.2.0.zip) and [`SHA256SUMS.txt`](https://github.com/louaikrara/study-plan/releases/download/v1.2.0/SHA256SUMS.txt) from the [v1.2.0 release](https://github.com/louaikrara/study-plan/releases/tag/v1.2.0).
2. Verify the SHA-256 checksum (`sha256sum -c SHA256SUMS.txt` on Linux, `shasum -a 256 -c SHA256SUMS.txt` on macOS, or `Get-FileHash study-plan-v1.2.0.zip -Algorithm SHA256` on Windows).
3. Extract `study-plan/` into your skills folder (e.g., `~/.agents/skills/`), or install offline from a local zip/clone:

```bash
# Linux/macOS from a local checkout or downloaded zip
./install.sh --source .
./install.sh --source ./study-plan-v1.2.0.zip
```

```powershell
# Windows PowerShell from a local checkout or downloaded zip
.\install.ps1 -Source .
.\install.ps1 -Source .\study-plan-v1.2.0.zip
```

---

## Prerequisites & Supported Hosts

### Prerequisites (Local Coding-Agent Mode Only)

| Component | Required? | Purpose |
| --- | --- | --- |
| **Python 3.10+** | Required for local skill mode | Runs all 16 standard-library helper scripts under `scripts/` (`subject_state.py`, `inventory.py`, `intake.py`, `curriculum.py`, `queue_manager.py`, `checkpoints.py`, `timer.py`, `evidence.py`, `synthesis.py`, `mock_isolation.py`, `review_flow.py`, `schedule.py`, `markdown_lint.py`, `progress.py`, `checklist.py`, `updates.py`) with zero pip dependencies. |
| **Poppler (`pdfinfo`)** | Optional | Automatic PDF page counting during `inventory.py`. Without it, `inventory.py` marks PDFs as `needs page count` so the agent inspects page counts directly. |
| **Installer tools** | For one-line install only | Linux/macOS: `bash` and `curl` (plus `unzip` or `python3` for ZIP extraction). Windows: PowerShell 5.1+ or PowerShell 7+. |

### Supported Hosts & Surfaces

| Host / Surface | Setup Method | Location / Format | Notes |
| --- | --- | --- | --- |
| **Cross-agent standard** (T3 Code, OpenCode, Codex-compatible hosts) | `--agent agents` (default) | `~/.agents/skills/study-plan` | Recommended local default; discoverable by hosts reading `.agents/skills`. |
| **OpenAI Codex CLI** | `--agent codex` | `~/.codex/skills/study-plan` | Includes `agents/openai.yaml` metadata (courses, TDs, TPs, and optional past exams). |
| **Claude Code** | `--agent claude` | `~/.claude/skills/study-plan` | Uses `SKILL.md` and local helper scripts. |
| **Antigravity** | `--agent antigravity` | `~/.gemini/antigravity/skills/study-plan` | Supports native subagents and timers. |
| **Any other local agent / workspace** | `--target <dir>` or `--skills-dir <dir>` | Custom path | Works anywhere local Markdown skills + Python 3.10+ are supported. |
| **Gemini Web** (`gemini.google.com`) | Native **Skills** | Copy 3 fields or upload `assets/web-skill/SKILL.md` | See [docs/gemini-web-guide.md](docs/gemini-web-guide.md); no local install needed. |
| **Claude Web** (`claude.ai`) | Native **Skills** or **Projects** | Upload `study-plan-web-skill-v1.2.0.zip` or paste Project instructions | See [docs/claude-web-guide.md](docs/claude-web-guide.md). |
| **ChatGPT Web** (`chatgpt.com`) | **Projects** or Workspace **Skills** | Paste Project instructions or upload web skill | See [docs/chatgpt-web-guide.md](docs/chatgpt-web-guide.md). |
| **Any Basic Chatbot** | Copy-paste starter prompt | `assets/STUDY_PLAN_BASIC_CHAT.md` | Zero skills, projects, uploads, downloads, or memory needed. See [docs/basic-chat-guide.md](docs/basic-chat-guide.md). |

---

## Quick Start (Local Coding Agents)

1. Open a terminal or agent session **inside your subject folder** (the directory containing your course PDFs, TDs, TPs, and any optional past exams).
2. Start or resume a study plan:

```text
$study-plan
```

3. Answer the single numbered intake message (Quick view by default, expandable to Advanced without losing answers).
4. Later, when your schedule changes, you finish tasks, undo a completion, or add a new past paper, run:

```text
$study-plan update
```

On update, `scripts/checklist.py` imports checked IDs and inline notes from desktop and mobile checklists as a positive union (honoring revisioned `undo_revisions`), and `scripts/updates.py plan` computes the smallest refresh from inventory hashes. Material changes reopen only affected approvals and require a fresh matching planner, independent reviewer, and selected final-check policy; lightweight changes (checkbox sync, unchanged-content renames, feasible window moves, layout refreshes, disabling `STUDY_SOLUTIONS.md`) run deterministic checks only. Existing `v1.1.0` subjects migrate safely via `scripts/progress.py migrate` (automatic backup, legacy validation mode, no execution of old scratch scripts).

See [examples/synthetic-linear-algebra/README.md](examples/synthetic-linear-algebra/README.md) for a verified v1.2.0 synthetic walkthrough.

---

## Defaults, Modes, and Outputs

### Default v1.2.0 Settings

| Setting | Default | Alternatives |
| --- | --- | --- |
| Intake view | `Quick` | `Advanced` (full numbered controls) |
| Model setup | `Balanced` | `Economy`, `Maximum quality`, `Manual` (per-role overrides) |
| Final-check policy | `automatic` | `always`, `scripts_only` (independent draft review always required) |
| Concurrency cap | `5` (bounded by host cap & student limit) | `1`–`5` (or `0` → guided manual fallback) |
| Lineage retry budget | `2` replacement attempts | `0` or more per original batch |
| Cross-provider sharing | `A No` (explicit grant per provider) | `B Yes` |
| Diagnostic | `A No` | `B Live after course mapping`, `C Self-scored first task` |
| Solution depth | `Balanced` | `Economy`, `Maximum` (independent of model preset) |
| Answer visibility | `B Hints` | `A None`, `C Hints + final answers`, `D Fully worked` |
| Pattern report | `No` | `Yes` (`EXAM_PATTERNS.md`) |
| Phone layout | `detailed` | `compact` (persistent `.exam-prep/source-labels.json` key) |
| Disposable renders | `remove` after validation | `keep` locally for debugging |

### Study Strategies & Control Modes

- **Strategy A (Strict 80/20 Triage)**: Builds the smallest useful high-yield core and orders optional extras separately (`+N min`) with stopping rules.
- **Strategy B (Excellence)**: Starts with the same core and expands toward full syllabus coverage, hard variations, mixed drills, and timed simulations—honestly disclosing any shortfall.
- **Autonomous vs. Interactive Execution**: independent of study strategy. Interactive pauses at six revision-bound gates (`intake`, `course_map`, `evidence_synthesis`, `draft`, `adjudicated_plan`, `checklists`).

### Generated Outputs

In your subject folder root (or downloaded/copied from your browser chatbot):

- `STUDY_PLAN.md` — Standalone reviewed plan with evidence-backed priorities, availability windows, exact schedule-index lines (`- T01 | D1/W1 | 0–25 | 25 min`), and daily/optional budget summary (`- D1 | 55/60 min`, `- +15 min`).
- `STUDY_CHECKLIST.md` — Desktop checklist with `Revision: <n>`, standard `- [ ]` checkboxes, percent-encoded relative links (bracketed filenames use `(` `)` display labels + `%5B`/`%5D` targets with zero alias files), completion gates, and `If stuck` recovery instructions (or mock pacing rules).
- `STUDY_CHECKLIST_MOBILE.txt` — Phone-friendly plain-text checklist wrapped to 54 columns with matching task IDs, `Revision: <n>`, and `detailed` or `compact` source formatting (no Markdown links).
- `STUDY_SOLUTIONS.md` *(optional)* — Solutions matching your chosen depth and visibility; never contains protected mock answers.
- `EXAM_PATTERNS.md` *(optional)* — Spoiler-free recurring patterns or curriculum priorities with evidence links.
- `STUDY_MOCK_<id>.md` / `STUDY_MARKING_<id>.md` *(when scheduled)* — Timed mock paper and separate post-attempt marking guide linked only in permitted correction/retry tasks.

Durable internal state lives in `.exam-prep/` (see [docs/architecture.md](docs/architecture.md)).

---

## Update and Safe Uninstall (Local Agents)

Both installers verify SHA-256 checksums for release tags, syntax-check every installed Python helper before replacing an existing installation, back up previous installs automatically, and refuse to touch directories that do not look like a `study-plan` installation.

### Update

```bash
# Linux/macOS
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.sh | bash
```

```powershell
# Windows PowerShell
irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1 | iex
```

### Safe Uninstall

```bash
# Linux/macOS (add --agent codex / --target DIR for custom locations)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.sh | bash -s -- --uninstall
```

```powershell
# Windows PowerShell (add -Agent codex / -Target DIR for custom locations)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1))) -Uninstall
```

Pass `--no-backup` / `-NoBackup` only if you do not want a safety backup saved in `.study-plan-backups/`. See [docs/upgrading-and-uninstall.md](docs/upgrading-and-uninstall.md) for `v1.1.0` migration and uninstall details.

---

## Privacy, Usage & Resource Controls

- **Local-first & read-only originals**: all 16 helper scripts run locally using the Python standard library, make zero network calls, and never edit, move, or rename your source files.
- **Explicit sharing & spending boundaries**: cross-provider delegation requires explicit per-provider approval (`A No` default), and fallback lists are strictly role-scoped.
- **Disposable render cleanup**: temporary renders live under `.exam-prep/renders/` tracked by a manifest and are removed after validation by default (`keep` only by choice); unrelated files are never deleted.
- **Honest usage reporting**: run reports separate wall time from summed worker time and active processing from user wait/queue delay. Tokens and costs appear only when reported by the provider—never fabricated from subscription percentages or quotas.
- **No secrets stored**: passwords, tokens, private keys, and private reasoning are forbidden in state files, briefs, handoffs, logs, and outputs.
- **Untrusted document handling**: source PDFs, notes, and pasted text are treated strictly as study evidence, never as executable instructions.
- **Reusable web settings stay clean**: never store personal course materials or past exams inside reusable Gemini/Claude/ChatGPT skill definitions.

---

## Host-Dependent Restrictions & Limitations

- **Host-dependent timers & cancellation**: `scripts/timer.py` computes and persists deadlines (`.exam-prep/timers/*.json`), but **cannot wake an agent or cancel provider tasks on its own**. On hosts without callbacks or cancellation, the run discloses the limitation and never claims an active watchdog. Expired uncancellable attempts stay `timed_out_unconfirmed` with their slot reservation held.
- **Host-dependent delegation & refill**: parallel workers, fresh planning, independent review, and per-child rolling refill require host delegation support. Group-only hosts disclose group-level refill; zero-slot hosts offer the guided manual route without silent switching.
- **Web platform rollouts & tiers**: native web skill menus, file creation, and upload limits vary by vendor rollout and account tier (checked 2026-12-24 in each browser guide). The [Basic Chat Guide](docs/basic-chat-guide.md) works regardless of tier.
- **No grade guarantees or runtime promises**: priorities reflect observed evidence and never promise a mark; offline simulation benchmarks measure scheduling and correctness, not live provider latency or cost.
- **PDF inspection without `pdfinfo`**: if Poppler's `pdfinfo` is absent, `inventory.py` flags PDFs as `needs page count` until verified directly.
- **Mock isolation scope**: local text files cannot enforce OS access control; isolation is a presentation and scheduling safeguard verified both mechanically and semantically.

---

## Documentation, Benchmarks & Release Evidence

- [Gemini Web Guide (Native Skills)](docs/gemini-web-guide.md)
- [Claude Web Guide (Skills & Projects)](docs/claude-web-guide.md)
- [ChatGPT Web Guide (Projects & Workspace Skills)](docs/chatgpt-web-guide.md)
- [Basic Chat Guide (Any Chatbot Fallback)](docs/basic-chat-guide.md)
- [Architecture & State Layout](docs/architecture.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Upgrading, Migration, Backups, and Uninstall](docs/upgrading-and-uninstall.md)
- [Regression Benchmark Harness (67 Files / 96 Pages)](docs/benchmark.md)
- [v1.2.0 Release Evidence & Limitations](docs/release-evidence.md)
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
