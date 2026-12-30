# study-plan

Turn course notes, TDs, TPs, and optional past papers into one progressive, evidence-backed checklist you can study from first principles to the last exam question.

[![Release](https://img.shields.io/github/v/release/louaikrara/study-plan?label=release)](https://github.com/louaikrara/study-plan/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](SKILL.md)
[![Dependencies: stdlib only](https://img.shields.io/badge/deps-stdlib%20only-green)](distribution-manifest.json)

[Overview](#how-it-works) · [Platforms](#choose-your-platform) · [Install](#quick-install-local-coding-agents) · [Worked Example](examples/synthetic-linear-algebra/README.md) · [Docs](#documentation)

---

## How it works

Instead of asking you to pick between separate study modes, `study-plan` builds **one progressive plan**:

1. **Essential (80/20)** puts the highest-priority recurring or instructor-emphasized question types first, together with every prerequisite needed from **zero prior knowledge**.
2. A plain manual **Essential milestone** checkbox separates the core from the rest — no task ID, no script-computed counter, no sync engine. Stop there or keep going.
3. **Road to Excellence** (`Beyond 80/20 — Road to Excellence`) continues through the remaining in-scope syllabus, harder variations, and past-paper gaps without repeating Section 1 prerequisites.

Every plan also follows three core design choices:

- **Disjoint targeted reading**: splits non-contiguous passages into separate checkable `read` tasks, places prerequisites immediately before dependent tasks, and adds bold inline missing-foundation callouts wherever a source gap appears.
- **Standalone Arabic, English, or French**: choose one output language while preserving original source titles and labels **verbatim**, relying on native reader text direction with zero generated Unicode bidi controls.
- **Evidence-first counting**: repeated subparts and duplicate copies count once per sitting, different assessment types stay separate, and unreadable papers surface explicitly as evidence gaps.

### What you get (for a module named `POO`)

| File | Contents |
| --- | --- |
| `POO plan.md` | Desktop checklist with relative local links, page ranges, question locators, and inline-code Unicode math |
| `POO plan mobile.txt` | Matching grouped 44-character plain-text copy with plain Unicode formulas and identical task IDs |
| `POO exam patterns.md` | Question types, typical wording, variations, recurrence denominators, and linked evidence (when past papers exist) |

Without past papers, you get the first two files prioritized from your course, TDs, and TPs without fabricated counts or years.

> [!NOTE]
> Default outputs are 100% portable and target **Zed** Markdown preview with standard relative `#page=N` links and visible filenames. On **Linux with Zed and Okular** (Windows and macOS are not supported), you can optionally opt in to one-click PDF page navigation via `scripts/native_pdf.py` (`setup` and `register`, plus `relink`, `unregister`, `uninstall`, `status`) using the dedicated `study-plan-pdf://` scheme before running `scripts/checklist.py publish-module --native-pdf` — without changing your default `application/pdf` handler or mobile plain-text output. See [outputs and checks](references/outputs.md).

See the [worked Linear Algebra example](examples/synthetic-linear-algebra/README.md) to inspect synthetic illustrative outputs.

### Built-in workflow guarantees

- **Single numbered intake**: confirms the module name, execution mode (`autonomous` or `interactive`), language, scope, and a compact role-assignment table with explicit per-provider sharing consent.
- **Zero-dependency document prep**: `scripts/doc_prep.py` uses Python 3.10+ stdlib only (with optional Poppler tools), SHA-256 cached per-page text, bounded splits above 20 pages, and disposable visual renders.
- **Five mandatory audits**: an independent reviewer verifies `evidence`, `foundations`, `minimality`, `coverage`, and `progression` against persisted prerequisite graphs and selection rationales.
- **Digest-locked review gates**: canonical **SHA-256 semantic digest** checks automatically invalidate approvals if the plan, graph, selection, synthesis, or planning profile changes.
- **Recoverable execution & honest metrics**: bounded slice retries, approved-model escalation, incremental `$study-plan update` refreshes, and run summaries distinguishing wall time, summed worker time, cache hits, retries, and provider-reported usage.

## Start with one module

Open your module folder in your coding agent and run:

```text
$study-plan — Write in English. My instructor excluded chapter 4.
```

Answer one numbered form to confirm the module name, execution mode, and suggested reader/reviewer roles. Check and uncheck tasks (including the manual Essential milestone) directly in Zed or on your phone. To incorporate updated notes or changed scope later, ask for `$study-plan update`.

> [!TIP]
> Upgrading from v1.x or a retired checklist layout? Keep your old files and `.exam-prep/` folder together and follow the [migration guide](docs/upgrading-and-uninstall.md).

## Choose your platform

- **Local Coding Agents** (Codex, Claude Code, Antigravity, T3 Code, OpenCode)
  One-line installer (`install.sh` / `install.ps1`) or portable ZIP — [Quick Install](#quick-install-local-coding-agents) · [`study-plan-v2.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/study-plan-v2.0.0.zip)
- **Gemini Web** (`gemini.google.com`)
  Native Gemini Skills (3 fields or upload `SKILL.md`) — [Guide](docs/gemini-web-guide.md) · [`SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/assets/web-skill/SKILL.md) · [`STUDY_PLAN_GEMINI.md`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/STUDY_PLAN_GEMINI.md)
- **Claude Web** (`claude.ai`)
  Native Claude Skills (web `.zip` upload) or Projects — [Guide](docs/claude-web-guide.md) · [`study-plan-web-skill-v2.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/study-plan-web-skill-v2.0.0.zip)
- **ChatGPT Web** (`chatgpt.com`)
  Projects or workspace skills where enabled — [Guide](docs/chatgpt-web-guide.md) · [`SKILL.md`](https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/assets/web-skill/SKILL.md) · [`study-plan-web-skill-v2.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/study-plan-web-skill-v2.0.0.zip)
- **Any Basic Chatbot** (no skills, projects, uploads, or memory)
  Copy-paste starter prompt + pasted text chunks — [Guide](docs/basic-chat-guide.md) · [`STUDY_PLAN_BASIC_CHAT.md`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/STUDY_PLAN_BASIC_CHAT.md)

> [!IMPORTANT]
> Browser chatbots must use the web-only assets above. Do **not** upload `study-plan-v2.0.0.zip` to a web chatbot — it directs local Python scripts and local subagents.

## Quick Install (Local Coding Agents)

Both installers require **no root or administrator privileges**, back up existing installs automatically, verify SHA-256 checksums for release ZIPs (warning if falling back to a source tag archive), and syntax-check every Python helper listed in [`distribution-manifest.json`](distribution-manifest.json) in staging when Python 3.10+ is available.

They feature a unified monotonic **progress bar** (`0% → 100%`) with UTF-8, ASCII, piped, `NO_COLOR`, and `TERM=dumb` (Bash) fallbacks, PowerShell download/extraction overlay suppression, and actionable diagnostics for Python 3.10+, network, checksum, extraction, and target errors.

> [!NOTE]
> Pinned download URLs below match the current repository `VERSION` (`v2.0.0`).

### Linux and macOS

Install into `~/.agents/skills/study-plan`:

```bash
curl -fsSL \
  https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh \
  | bash
```

<details>
<summary>Agent presets and custom paths (Linux &amp; macOS)</summary>

OpenAI Codex (`~/.codex/skills/study-plan`):

```bash
curl -fsSL \
  https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh \
  | bash -s -- --agent codex
```

Claude Code (`~/.claude/skills/study-plan`):

```bash
curl -fsSL \
  https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh \
  | bash -s -- --agent claude
```

Antigravity (`~/.gemini/antigravity/skills/study-plan`):

```bash
curl -fsSL \
  https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh \
  | bash -s -- --agent antigravity
```

Custom path (spaces supported):

```bash
curl -fsSL \
  https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh \
  | bash -s -- --target "$HOME/My Skills/study-plan"
```

</details>

### Windows PowerShell (5.1+ and 7+)

Install into `%USERPROFILE%\.agents\skills\study-plan`:

```powershell
irm "https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1" |
  iex
```

<details>
<summary>Agent presets and custom paths (Windows PowerShell)</summary>

OpenAI Codex (`%USERPROFILE%\.codex\skills\study-plan`):

```powershell
& ([scriptblock]::Create((
  irm "https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1"
))) -Agent codex
```

Claude Code (`%USERPROFILE%\.claude\skills\study-plan`):

```powershell
& ([scriptblock]::Create((
  irm "https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1"
))) -Agent claude
```

Antigravity (`%USERPROFILE%\.gemini\antigravity\skills\study-plan`):

```powershell
& ([scriptblock]::Create((
  irm "https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1"
))) -Agent antigravity
```

Custom path (spaces supported):

```powershell
& ([scriptblock]::Create((
  irm "https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1"
))) -Target "$env:USERPROFILE\My Skills\study-plan"
```

</details>

<details>
<summary>Manual portable ZIP or local clone</summary>

1. Download [`study-plan-v2.0.0.zip`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/study-plan-v2.0.0.zip) and [`SHA256SUMS.txt`](https://github.com/louaikrara/study-plan/releases/download/v2.0.0/SHA256SUMS.txt) from the [v2.0.0 release](https://github.com/louaikrara/study-plan/releases/tag/v2.0.0).
2. Verify automatically on Linux with `sha256sum --ignore-missing -c SHA256SUMS.txt`, or print and compare the hash with `shasum -a 256 study-plan-v2.0.0.zip` (macOS) or `Get-FileHash study-plan-v2.0.0.zip -Algorithm SHA256` (Windows).
3. Extract `study-plan/` into your skills folder, or install offline from a local checkout or archive:

```bash
# Linux and macOS
./install.sh --source .
./install.sh --source ./study-plan-v2.0.0.zip
```

```powershell
# Windows PowerShell
.\install.ps1 -Source .
.\install.ps1 -Source .\study-plan-v2.0.0.zip
```

</details>

## Documentation

- [Troubleshooting](docs/troubleshooting.md) · [Upgrading & Safe Uninstall](docs/upgrading-and-uninstall.md)
- [Architecture](docs/architecture.md) · [Release Evidence](docs/release-evidence.md) · [Benchmark](docs/benchmark.md)
- [Gemini Web](docs/gemini-web-guide.md) · [Claude Web](docs/claude-web-guide.md) · [ChatGPT Web](docs/chatgpt-web-guide.md) · [Basic Chat](docs/basic-chat-guide.md)

---

[MIT License](LICENSE) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
