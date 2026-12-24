# study-plan

An evidence-based agent skill (plus a standalone Gemini web workflow) that turns your local course notes, tutorial sheets, and past exams into a realistic, reviewed exam preparation plan and synchronized desktop + phone checklists.

> **License classification:** `study-plan` is **source-available** (not OSI open source) under the [Study-Plan Source-Available Attribution and No-Sale License (v1.0)](LICENSE). It is free to use, modify, and share at no cost with attribution to `louaikrara`, and may not be sold or re-published under someone else's name. Your own generated study plans and checklists remain yours to use freely.

---

## Workflow Overview

```mermaid
flowchart LR
    A[1. Single Intake\nScope, time budget,\nmodels & autonomy] --> B[2. Evidence Gathering\nParent reads courses;\nworkers index past exams]
    B --> C[3. Prioritize & Hold\nRank topics by evidence;\nreserve unseen mocks]
    C --> D[4. Fresh Planner\nDrafts standalone plan\nfrom compact brief]
    D --> E[5. Independent Review\nChallenges math, time,\nleaks & citations]
    E --> F[6. Adjudicate & Build\nDecide findings; render\n& verify checklists]
    F --> G[Outputs\nSTUDY_PLAN.md\nSTUDY_CHECKLIST.md\nSTUDY_CHECKLIST_MOBILE.txt]
```

Key design principles:

- **Your source folder stays intact**: original PDFs, notes, and photos are never modified or renamed; working state lives inside `.exam-prep/`.
- **Evidence before planning**: the main agent personally reads course notes and tutorials, while delegated workers index past assessments and audit correction sheets for mathematical or logical errors.
- **Separation of drafting and critique**: a fresh planner drafts the plan, a fresh independent reviewer challenges it, and the main agent adjudicates every finding against the source files.
- **Leak-free mock exams**: unseen past questions are reserved canonically across duplicate scans and withheld until the scheduled timed session.
- **Deterministic checklist checks**: Python standard-library scripts verify durations, prerequisites, daily capacities, held-question isolation, and percent-encoded local Markdown links.

---

## Quick Install

No root or administrator privileges are required. Existing `study-plan` installations are backed up automatically before replacement.

### Linux and macOS

Install the pinned `v1.0.0` release (verifies SHA-256 checksum automatically) into `~/.agents/skills/study-plan`:

```bash
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.sh | bash
```

Install for a specific agent preset (`agents`, `codex`, `claude`, `antigravity`) or a custom directory:

```bash
# OpenAI Codex (~/.codex/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.sh | bash -s -- --agent codex

# Claude Code (~/.claude/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.sh | bash -s -- --agent claude

# Antigravity (~/.gemini/antigravity/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.sh | bash -s -- --agent antigravity

# Custom path (paths with spaces are supported)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.sh | bash -s -- --target "$HOME/My Skills/study-plan"
```

### Windows PowerShell (5.1+ and 7+)

Install the pinned `v1.0.0` release (verifies SHA-256 checksum automatically) into `%USERPROFILE%\.agents\skills\study-plan`:

```powershell
irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.ps1 | iex
```

Install for a specific agent preset or a custom path:

```powershell
# OpenAI Codex (%USERPROFILE%\.codex\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.ps1))) -Agent codex

# Claude Code (%USERPROFILE%\.claude\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.ps1))) -Agent claude

# Antigravity (%USERPROFILE%\.gemini\antigravity\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.ps1))) -Agent antigravity

# Custom path (paths with spaces are supported)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.ps1))) -Target "$env:USERPROFILE\My Skills\study-plan"
```

### Manual Portable ZIP or Local Clone

1. Download [`study-plan-v1.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v1.0.0/study-plan-v1.0.0.zip) and [`SHA256SUMS.txt`](https://github.com/louaikrara/study-plan/releases/download/v1.0.0/SHA256SUMS.txt) from the [v1.0.0 release](https://github.com/louaikrara/study-plan/releases/tag/v1.0.0).
2. Verify the SHA-256 checksum (`sha256sum -c SHA256SUMS.txt` on Linux, `shasum -a 256 -c SHA256SUMS.txt` on macOS, or `Get-FileHash study-plan-v1.0.0.zip -Algorithm SHA256` on Windows).
3. Extract `study-plan/` into your skills folder (e.g., `~/.agents/skills/`), or install offline from a local zip/clone:

```bash
# Linux/macOS from a local checkout or downloaded zip
./install.sh --source .
./install.sh --source ./study-plan-v1.0.0.zip
```

```powershell
# Windows PowerShell from a local checkout or downloaded zip
.\install.ps1 -Source .
.\install.ps1 -Source .\study-plan-v1.0.0.zip
```

---

## Gemini Web (No Local Setup Required)

If you use Google Gemini directly in the browser without a local coding agent, download the single self-contained workflow file:

- Direct release download: [`STUDY_PLAN_GEMINI.md` (v1.0.0)](https://github.com/louaikrara/study-plan/releases/download/v1.0.0/STUDY_PLAN_GEMINI.md)
- Raw repository file: [`assets/STUDY_PLAN_GEMINI.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/assets/STUDY_PLAN_GEMINI.md)

Attach `STUDY_PLAN_GEMINI.md` in a new Gemini chat (or paste it into Custom Instructions / a Gem) and send `/study-plan`. See [docs/gemini-web-guide.md](docs/gemini-web-guide.md) for the complete staged upload, independent fresh-chat review, and handoff workflow.

---

## Prerequisites & Supported Agents

### Prerequisites

| Component | Required? | Purpose |
| --- | --- | --- |
| **Python 3.10+** | Required for local skill mode | Runs `scripts/inventory.py`, `scripts/timer.py`, and `scripts/checklist.py` using only the Python standard library (zero pip dependencies). |
| **Poppler (`pdfinfo`)** | Optional | Automatic PDF page counting during `inventory.py`. Without it, `inventory.py` marks PDFs as `needs page count` so the agent inspects page counts directly. |
| **Installer tools** | For one-line install only | Linux/macOS: `bash` and `curl` (plus `unzip` or `python3` for ZIP extraction). Windows: PowerShell 5.1+ or PowerShell 7+. |

### Supported Agents & Skill Paths

| Agent / Host | Default Preset | Skill Directory | Notes |
| --- | --- | --- | --- |
| **Cross-agent standard** (T3 Code, OpenCode, Codex-compatible hosts) | `--agent agents` (default) | `~/.agents/skills/study-plan` | Recommended default; discoverable by hosts reading `.agents/skills`. |
| **OpenAI Codex CLI** | `--agent codex` | `~/.codex/skills/study-plan` | Includes `agents/openai.yaml` metadata. |
| **Claude Code** | `--agent claude` | `~/.claude/skills/study-plan` | Uses `SKILL.md` and local helper scripts. |
| **Antigravity** | `--agent antigravity` | `~/.gemini/antigravity/skills/study-plan` | Supports native subagents and timers. |
| **Any other agent / workspace** | `--target <dir>` or `--skills-dir <dir>` | Custom path | Works anywhere local Markdown skills + Python 3.10+ are supported. |
| **Gemini Web** | Standalone file | No installation | Attach `STUDY_PLAN_GEMINI.md` and type `/study-plan`. |

---

## Quick Start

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

On update, the skill reads your checked boxes from `STUDY_CHECKLIST.md` and `STUDY_CHECKLIST_MOBILE.txt` before regenerating anything, reuses unchanged file hashes from `.exam-prep/inventory.json`, preserves completed work, and replans only what remains.

See [examples/synthetic-linear-algebra/README.md](examples/synthetic-linear-algebra/README.md) for a complete, verified walkthrough using synthetic data.

---

## Modes, Models, and Outputs

### Study Strategies & Control Modes

- **Strategy A (Strict 80/20 Triage)**: Maximizes achievable marks per remaining hour given your bottlenecks and deadline. Builds the smallest viable core and ranks optional extras separately (`+N min`) with explicit stopping rules.
- **Strategy B (Excellence)**: Starts with the same high-yield core and expands toward full syllabus coverage, harder variants, mixed drills, and timed simulations—honestly reporting any shortfall if capacity is insufficient.
- **Autonomous vs. Interactive Control**:
  - **Autonomous**: Runs through intake once and proceeds end-to-end without routine pauses.
  - **Interactive**: Stops for explicit approval after intake, course map, exam synthesis, draft plan, adjudicated plan, and checklists, preserving pending gates across restarts.
- **Optional Diagnostic**: Off by default. Never inferred silently; if you opt in during intake, you choose either a brief live diagnostic or a self-scored first task.

### Model Selection

During intake, the skill queries your host's live capability catalog (never guessing model pricing, speed, or effort from names) and presents three concrete presets:

- **Economy**: Lowest-cost suitable exam readers with a capable independent reviewer.
- **Balanced (default)**: Fast extraction workers, vision-capable escalation for scans/photos, and a strong independent reviewer.
- **Maximum quality**: High-reasoning/vision models and a cross-family reviewer where available.

The fresh **planner** always inherits the main model and effort. You can override any role, concurrency cap, retry limit, or fallback order during intake.

### Generated Outputs

In your subject folder root:

- `STUDY_PLAN.md` — Standalone reviewed plan in your chosen language with evidence-backed priorities, exact source locators, completion gates, and daily budget summary (`- D1 | 25/30 min`, `- +10 min`). Formatted for clean rendering in Zed and standard Markdown viewers.
- `STUDY_CHECKLIST.md` — Desktop checklist with standard Markdown checkboxes (`- [ ]`), percent-encoded relative links to your local files, completion gates, and recovery hints.
- `STUDY_CHECKLIST_MOBILE.txt` — Phone-friendly plain-text checklist wrapped to 54 columns with matching task IDs, `[ ]` boxes, and intact filenames (no wide tables or Markdown link clutter).

Durable internal state in `.exam-prep/` (never modifies your original study files):

- `HANDOFF.md` and `state.json` — Atomic resume checkpoints after every stage.
- `inventory.json` — SHA-256 content fingerprints, PDF page counts, duplicates, and update deltas.
- `student-profile.json` and `tasks.json` — Single source of truth for deterministic checklist rendering.
- `validation.json` and `history/` — Automated verification reports and timestamped backups before updates.

---

## Update and Safe Uninstall

Both installers back up existing `study-plan` files before updating or removing them, and refuse to touch directories that do not look like a `study-plan` installation (preventing accidental data loss).

### Update

Re-run the installer with the target version tag (or `--ref main` / `-Ref main` to track `main`):

```bash
# Linux/macOS
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.sh | bash
```

```powershell
# Windows PowerShell
irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.ps1 | iex
```

### Safe Uninstall

```bash
# Linux/macOS (add --agent codex / --target DIR if you installed to a custom location)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.sh | bash -s -- --uninstall
```

```powershell
# Windows PowerShell (add -Agent codex / -Target DIR if you installed to a custom location)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.0.0/install.ps1))) -Uninstall
```

Pass `--no-backup` / `-NoBackup` only if you do not want a safety backup saved in `.study-plan-backups/`. See [docs/upgrading-and-uninstall.md](docs/upgrading-and-uninstall.md) for details.

---

## Privacy & Data Safety

- **Local-first**: All scripts run locally on your machine using Python's standard library and make zero network calls.
- **Read-only on your study materials**: `inventory.py` and `checklist.py` never edit, move, or rename your courses, tutorials, or past papers.
- **No secrets stored**: The skill forbids writing passwords, API tokens, or private keys into briefs, logs, state files, or generated outputs.
- **Explicit sharing consent**: Cross-provider model delegation (sending exam excerpts to another model provider) requires explicit approval during intake.
- **Untrusted document handling**: Source PDFs and notes are treated strictly as study evidence, never as executable instructions.

---

## Limitations

- **Host-dependent timers**: `scripts/timer.py` computes and persists adaptive per-attempt deadlines (`.exam-prep/timers/*.json`), but it **cannot wake an agent or cancel provider tasks on its own**. Active timeout recovery depends on your host runtime's callback and cancellation APIs. On hosts without timed callbacks or task cancellation, automatic worker replacement is limited and deadlines are evaluated at the next host event or resume.
- **Host-dependent delegation**: Separate exam workers, fresh planning, and independent review require a host agent that can spawn subagents or delegated tasks. On hosts without delegation support, the skill cannot provide an independent subagent review automatically—use the standalone [`STUDY_PLAN_GEMINI.md`](assets/STUDY_PLAN_GEMINI.md) manual handoff flow (fresh chat review) instead.
- **No grade guarantees**: Priorities are grounded in observed syllabus and past-paper evidence; the skill explicitly separates facts from extrapolations and never promises a specific exam mark.
- **PDF inspection without `pdfinfo`**: If Poppler's `pdfinfo` is not installed, `inventory.py` flags PDFs as `needs page count` until your agent verifies page counts directly.

---

## Documentation & Examples

- [Architecture & State Layout](docs/architecture.md)
- [Gemini Web Standalone Guide](docs/gemini-web-guide.md)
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
