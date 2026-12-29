# study-plan

Turn course notes, TDs, TPs and optional past papers into a checklist you can follow from the first reading to the last exam question. Each topic starts with a short account of what appeared in comparable papers. Open the linked source to study, then check the task on either device.

## Start with one module

Install the local skill, open your module folder in your agent and ask:

> $study-plan — Use 80/20. Write in Arabic and keep French technical terms. My instructor excluded chapter 4.

Answer one numbered form. Confirm the module name, choose autonomous or interactive execution, and accept the suggested readers and reviewers or override each model and effort. Check provider permissions before sharing documents. The local skill uses Python 3.10+ and the standard library. Poppler's `pdfinfo` is optional. A host with independent agents can run the full review workflow. Browser users can transfer work between chats manually.

**80/20** puts a small core first and ranks optional practice. **Excellence** extends the same core through the in-scope syllabus, including harder variations. Both place prerequisites before dependent tasks. Instructor guidance changes priorities while the historical counts stay intact.

| File for a module named POO | What you get |
| --- | --- |
| `POO plan.md` | Ordered readings and practice with local links, page ranges and question identifiers |
| `POO plan mobile.txt` | Same task IDs and progress, readable as plain text |
| `POO exam patterns.md` | Question types, typical wording, variations, priorities and linked evidence |

Without past papers you get the first two files, with priorities based on your course. Unreadable papers appear as evidence gaps. Repeated subparts and duplicate copies count once per sitting. Different assessment types stay separate.

Default outputs are 100% portable with standard relative links and visible filenames, page ranges, and locators requiring zero desktop setup. On **Linux with Zed and Okular** (v1 scope; Windows and macOS are not supported), you can optionally opt in to one-click PDF page jumps via `scripts/native_pdf.py` (`setup`, `register` / `relink`, `unregister`, `uninstall`, `status`) and `scripts/checklist.py publish-module --native-pdf` without changing your default `application/pdf` handler or mobile plain-text output.

See the [worked linear algebra example](examples/synthetic-linear-algebra/README.md).

## Resume or upgrade

Return edited copies to the agent and ask for `$study-plan update`. It imports checks and notes before republishing. Request an explicit undo by task ID to reopen a completed task. No background device sync is required.

**Breaking change in v2.0.0.** The module plan replaces `STUDY_PLAN.md` and `STUDY_CHECKLIST.md`. Keep your old files and hidden `.exam-prep/` directory together for [progress migration](docs/upgrading-and-uninstall.md). Schedules, mocks, diagnostics, solutions and model presets have left the active workflow.

## Choose your platform

| Platform | Recommended Setup | Step-by-Step Guide | Ready-to-Use File / Download (`v2.0.0`) |
| --- | --- | --- | --- |
| **Gemini Web** (`gemini.google.com`) | Native **Gemini Skills** (copy 3 fields manually, or upload `SKILL.md`) | [Gemini Web Guide](docs/gemini-web-guide.md) | [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/assets/web-skill/SKILL.md) · [`STUDY_PLAN_GEMINI.md`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/STUDY_PLAN_GEMINI.md) |
| **Claude Web** (`claude.ai`) | Native **Claude Skills** (upload web `.zip`) or **Claude Projects** | [Claude Web Guide](docs/claude-web-guide.md) | [`study-plan-web-skill-v2.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/study-plan-web-skill-v2.0.0.zip) |
| **ChatGPT Web** (`chatgpt.com`) | Projects or workspace skills where enabled | [ChatGPT Web Guide](docs/chatgpt-web-guide.md) | [`assets/web-skill/SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/assets/web-skill/SKILL.md) · [`study-plan-web-skill-v2.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/study-plan-web-skill-v2.0.0.zip) |
| **Any Basic Chatbot** (no skills, projects, uploads, or memory) | Single copy-paste starter prompt + pasted text chunks | [Basic Chat Guide](docs/basic-chat-guide.md) | [`STUDY_PLAN_BASIC_CHAT.md`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/STUDY_PLAN_BASIC_CHAT.md) |
| **Local Coding Agents** (Codex, Claude Code, Antigravity, T3 Code, OpenCode) | One-line installer (`install.sh` / `install.ps1`) or portable ZIP | [Quick Install](#quick-install-local-coding-agents) | [`study-plan-v2.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/study-plan-v2.0.0.zip) |

> **Important:** Use the web-only skill assets (`assets/web-skill/SKILL.md`, `study-plan-web-skill-v2.0.0.zip`, `STUDY_PLAN_GEMINI.md`, or `STUDY_PLAN_BASIC_CHAT.md`) in browser chatbots. Do **not** upload the local coding-agent archive (`study-plan-v2.0.0.zip`) to a web chatbot, because it directs local Python scripts and local subagents.

## Quick Install (Local Coding Agents)

No root or administrator privileges are required. Existing `study-plan` installations are backed up automatically before replacement, and every installed Python helper listed in [`distribution-manifest.json`](distribution-manifest.json) is syntax-checked in staging before the target directory is updated.

### Linux and macOS

Install the pinned `v2.0.0` release (verifies SHA-256 checksum automatically) into `~/.agents/skills/study-plan`:

```bash
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh | bash
```

Install for a specific agent preset (`agents`, `codex`, `claude`, `antigravity`) or a custom directory:

```bash
# OpenAI Codex (~/.codex/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh | bash -s -- --agent codex

# Claude Code (~/.claude/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh | bash -s -- --agent claude

# Antigravity (~/.gemini/antigravity/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh | bash -s -- --agent antigravity

# Custom path (paths with spaces are supported)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh | bash -s -- --target "$HOME/My Skills/study-plan"
```

### Windows PowerShell (5.1+ and 7+)

Install the pinned `v2.0.0` release (verifies SHA-256 checksum automatically) into `%USERPROFILE%\.agents\skills\study-plan`:

```powershell
irm https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1 | iex
```

Install for a specific agent preset or a custom path:

```powershell
# OpenAI Codex (%USERPROFILE%\.codex\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1))) -Agent codex

# Claude Code (%USERPROFILE%\.claude\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1))) -Agent claude

# Antigravity (%USERPROFILE%\.gemini\antigravity\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1))) -Agent antigravity

# Custom path (paths with spaces are supported)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1))) -Target "$env:USERPROFILE\My Skills\study-plan"
```

### Manual Portable ZIP or Local Clone

1. Download [`study-plan-v2.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/study-plan-v2.0.0.zip) and [`SHA256SUMS.txt`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/SHA256SUMS.txt) from the [v2.0.0 release](https://github.com/louaikrara/study-plan/releases/tag/v2.0.0).
2. Verify the SHA-256 checksum (`sha256sum --ignore-missing -c SHA256SUMS.txt` on Linux, `shasum -a 256 study-plan-v2.0.0.zip` on macOS, or `Get-FileHash study-plan-v2.0.0.zip -Algorithm SHA256` on Windows).
3. Extract `study-plan/` into your skills folder (e.g., `~/.agents/skills/`), or install offline from a local zip/clone:

```bash
# Linux/macOS from a local checkout or downloaded zip
./install.sh --source .
./install.sh --source ./study-plan-v2.0.0.zip
```

```powershell
# Windows PowerShell from a local checkout or downloaded zip
.\install.ps1 -Source .
.\install.ps1 -Source .\study-plan-v2.0.0.zip
```

---


## More information

- [Troubleshooting](docs/troubleshooting.md) and [safe uninstall](docs/upgrading-and-uninstall.md)
- [Architecture](docs/architecture.md), [verification evidence](docs/release-evidence.md) and [benchmark](docs/benchmark.md)
- [Changes](CHANGELOG.md) and [contributing](CONTRIBUTING.md)

This project is **source-available** under the [Study-Plan Source-Available Attribution and No-Sale License](LICENSE). Credit louaikrara when sharing. See [NOTICE](NOTICE).
