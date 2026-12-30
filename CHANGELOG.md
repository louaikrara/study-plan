# Changelog

All notable changes to `study-plan` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [3.0.0] - 2026-12-30

### Added
- **Zero-dependency document preparation (`scripts/doc_prep.py`)**: Python 3.10+ stdlib-only PDF tool detection (optional Poppler and already-installed Python PDF libraries), document classification, SHA-256 cached per-page extracted text under `.exam-prep/prep/<sha256>/`, bounded splitting for PDFs above 20 pages (up to 12 pages / 12 units per slice), and disposable scan/diagram page rendering (`remove` by default) (#51, #60).
- **Recursive prerequisite graph and selection rationale stages (`scripts/synthesis.py`)**: persisted `prerequisite-graph.json` modeling zero-prior-knowledge chains (#49) and `selection-rationale.json` recording private reading justifications and per-exercise **distinct learning value** while rejecting unexcused repetitive drills (#57).
- **Unified five mandatory audits and semantic digest review (`scripts/review_flow.py`)**: concrete-evidence gating across `evidence`, `foundations`, `minimality`, `coverage`, and `progression` (#67), with canonical SHA-256 semantic-digest approval invalidation and schema-aware incremental verified reuse (#68).
- **Prepared slices, approved escalation, and honest run metrics**: content-hash deduplication, non-exam visual routing, slice-level retries (#62), approved-only adaptive escalation to stronger models, and run summaries reporting provider usage, missing counters (`unavailable`), cache hits, skipped duplicates, retries, escalations, and worker time alongside elapsed wall time (#69).
- **Opt-in Linux + Zed + Okular native PDF page navigation (`scripts/native_pdf.py`)**: dedicated `study-plan-pdf://` scheme with explicit `setup`, `register`/`relink`, `unregister`, `uninstall`, and `status` commands, strict subject/inventory/symlink/page-bound validation, direct `okular --page <N>` dispatch, `publish-module --native-pdf` / `--portable-only`, and `markdown_lint.py --allow-native-pdf-links` while keeping default output 100% portable and leaving `application/pdf` and pre-existing handlers untouched (#43, PR #45).
- **Non-packaged contributor agent docs and policy audit guard**: tracked `AGENTS.md`, `CODING_STANDARDS.md`, `docs/agents/domain.md`, and `docs/agents/issue-tracker.md` classified under `non_packaged` in `distribution-manifest.json` and excluded from student packages and installers, backed by an automated `/writing-for-agents` policy audit guard and companion mutation tests in `tools/audit_repo.py` and `tests/test_validation.py` (#55).
- **Zed preview verification CLI (`scripts/zed_preview.py`)**: records preview verdicts in `.exam-prep/planning/zed-preview.json` with completion gating and honest disclosure of `unverified` checks (#34).

### Changed
- **MIT License relicense**: relicensed the repository from the custom source-available no-sale license to the MIT License (`SPDX: MIT`), removed `NOTICE`, updated packaging, installers, documentation, assets, and GitHub metadata, and added canonical full-text MIT license consistency audit checks with mutation tests (PR #31).
- **Progressive two-section study plan (Track 2)**: replaced separate selectable study modes with one progressive **Essential (80/20) → Road to Excellence** plan built from zero prior knowledge with separate `mastered_topics`, inline missing-foundation callouts, disjoint targeted reading tasks, reading-minimality review, and a plain manual **Essential milestone** checkbox (#32, #33, #35, #37, PR #44).
- **Standalone languages, verbatim titles, and native bidi**: simplified output languages to standalone Arabic, English, or French while preserving original source titles and labels verbatim and emitting zero generated Unicode bidi controls (#36).
- **Variant B mobile layout, portable PDF refs, and split preview gate**: adopted grouped 44-character mobile checklists with 28-character divider rules, combined `filename · pages` lines at `<=44` characters (splitting at `>=45`), plain Unicode dedicated formula lines preserving literal student backticks, and a concise two-line manual Essential milestone; showed visible literal filenames with extensions, exact page ranges, and passage/question locators alongside percent-encoded relative `#page=N` links; consolidated duplicate student-facing missing-TD/TP gaps while keeping private records separate; used evidence-backed topic, sitting, and variant labels; and split Zed preview gating into independent required `ordinary_links` and `portable_pdf_references` checks plus optional `native_pdf_navigation` (#38, #42, PR #44).
- **Track 3 workflow, intake, and domain alignment**: added exact effort-label matching, capability ranking, and broadened difficult-scan defaults (#52); fresh planner intake default matching and explicit override dispatch (#56); a compact intake role-assignment table and one-line override parser (#64); aligned local/browser workflow directives, `GLOSSARY.md` (`Question type`, `Evidence gap`), ADRs `0004`–`0005`, and audit guards (#71); and hardened fresh review/planning gates, domain record filtering, empty-slice partial retry, fail-closed gate init, and shared concept/mastery graph checks (#48, PR #72).
- **Track 2 parity, glossary, ADRs, and examples**: brought browser/chat assets to Track 2 parity with audit guards and `tests/test_web_assets_audit.py` (#40); added `GLOSSARY.md` and ADRs `0001`–`0003`, refreshed `examples/synthetic-linear-algebra/`, and added local Track 2 audit guards in `tools/audit_repo.py` (#41).
- **Installer UX and cross-platform diagnostics (Track 4)**: upgraded `install.sh` and `install.ps1` with a unified monotonic progress bar (`0% → 100%`), UTF-8/ASCII/pipe/`NO_COLOR`/`TERM=dumb` (Bash) console fallbacks, PowerShell download/extraction overlay suppression, actionable Python 3.10+, network, checksum, extraction, and target errors, cross-platform parity tests, and Windows PowerShell stderr-wrapping and 8.3 temp-path fixes (#46, #50, #54, #59, #66, PR #74).
- **Desktop/mobile landing page, guides, and `/writing-for-agents` rewrite (Track 5)**: redesigned `README.md` with `/create-readme` (replacing the wide 4-column platform table with scannable sections and `<details>` presets) (#53); refreshed `CONTRIBUTING.md` and human-facing user guides for v3 (#58); and performed lossless `/writing-for-agents` rewrites of `SKILL.md` and `agents/openai.yaml` (#61), browser/basic-chat assets (`assets/web-skill/SKILL.md`, `assets/STUDY_PLAN_GEMINI.md`, `assets/STUDY_PLAN_BASIC_CHAT.md`) and `docs/gemini-web-guide.md` (#63), and local workflow reference guides (`references/*.md`) (#65).
- **v3.0.0 release alignment**: bumped `VERSION`, `distribution-manifest.json`, default installer refs (`install.sh`, `install.ps1`), pinned GitHub release/raw URLs across docs, and `docs/release-evidence.md` to `v3.0.0`, with reproducible archives and `SHA256SUMS.txt` (#70).

### Breaking changes and migration
- **Retired selectable study strategies**: saved `strategy` values are ignored on upgrade and migrate automatically to the progressive **Essential (80/20) → Road to Excellence** plan. See [migration](docs/upgrading-and-uninstall.md).
- **Retired custom mixed-language options**: saved `"custom"` language profiles resolve silently to their base standalone language (`arabic`, `english`, or `french`) with disclosure, dropping legacy mixing fields (prompting only if unresolvable).
- **Retired generated Unicode bidi markers**: legacy `RLM`/`LRM`/`LRI`/`RLI`/`FSI`/`PDI` controls are stripped on read inside `scripts/progress.py`; new outputs rely on native reader text direction.
- **100% manual on-disk progress**: retired `checklist.py undo` and script-driven checkbox toggling from the active workflow; upgrades and rebuilds import on-disk checkmarks (including the manual Essential milestone) and inline notes directly without re-checking boxes unchecked on disk (#39).
- **Split preview gate & five-audit schema**: fresh runs enforce `ordinary_links`, `portable_pdf_references`, optional `native_pdf_navigation`, the five mandatory audits, and semantic-digest validation, while historical `v2.0.0` review records and `links_and_pdf_jumps` verdicts remain readable.
- **Terminology**: use `question type` (not `question family` / `exercise family`) across active docs and schemas (`GLOSSARY.md`).

## [2.0.0] - 2026-12-28

### Changed
- Configure the module, language, instructor guidance, strategy and per-role model choices in one reply. Resume with settled answers.
- Read courses, TDs, TPs and past exams in recoverable batches. Count distinct comparable sittings by skill and topic, with independent review and final verification.
- Follow an 80/20 core or extend it with Excellence. Open original material from the plan and compare variations in the exam pattern report. Arabic, English, French and mixed-language output are supported.

### Breaking changes and migration
- Replace `STUDY_PLAN.md` and `STUDY_CHECKLIST.md` with `<Module> plan.md`, `STUDY_CHECKLIST_MOBILE.txt` with `<Module> plan mobile.txt`, and `EXAM_PATTERNS.md` with `<Module> exam patterns.md` when papers exist.
- Keep previous checklists, notes and private state for [migration](docs/upgrading-and-uninstall.md). Ambiguous progress is retained for reconciliation. Unrelated files are protected.
- Retire time budgets, daily schedules, presets, diagnostics, generated solutions, mocks and marking guides from active runs.

## [1.2.0] - 2026-12-25

### Added
- Authoritative `distribution-manifest.json` declaring explicit `local`, `web`, `release`, and `disposition` memberships for all 28 packaged files (including all 16 Python helpers) and explicit non-packaged rules for docs, examples, tests, tools, and CI config.
- Full v1.2.0 Python 3.10+ standard-library helper suite under `scripts/`: `subject_state.py`, `intake.py`, `curriculum.py`, `queue_manager.py`, `checkpoints.py`, `evidence.py`, `synthesis.py`, `mock_isolation.py`, `review_flow.py`, `schedule.py`, `markdown_lint.py`, `progress.py`, and `updates.py` (alongside upgraded `inventory.py`, `timer.py`, and `checklist.py`).
- Numbered Quick and Advanced intake (`scripts/intake.py`) with stable key-to-number map, read-only inherited main/planner rows, four model setups (`Economy`, `Balanced`, `Maximum quality`, `Manual`), role-scoped fallbacks, explicit cross-provider sharing consent, independent strategy/execution/depth/visibility/diagnostic choices, and complete no-exam TD/TP routing.
- Rolling five-slot queue (`scripts/queue_manager.py`), 12-unit / 5-file batch ceilings, parent-only durable checkpoints (`scripts/checkpoints.py`), cold-start/calibrated adaptive timers (`scripts/timer.py`), bounded lineage retries, `timed_out_unconfirmed` slot reservation, and group-only / zero-slot host disclosures.
- Two-stage evidence validation and cross-batch reconciliation (`scripts/evidence.py`), exercise families with readable denominators and shared-mark preservation (`scripts/synthesis.py`), canonical mock isolation (`scripts/mock_isolation.py`), fresh matching planner + independent family-formation reviewer + adjudication + `automatic`/`always`/`scripts_only` final-check routing (`scripts/review_flow.py`).
- Availability windows (net/gross, cutoff clipping, overlap rejection), language-independent schedule index (`- T01 | D1/W1 | 0–25 | 25 min`), code-safe Markdown linter (`scripts/markdown_lint.py`), bracketed filename handling without alias files, `Revision: <n>` positive-union progress sync with revisioned undo and inline-note preservation (`scripts/progress.py`), compact/detailed mobile layouts with persistent `.exam-prep/source-labels.json`, and safe `v1.1.0` migration without executing old scratch scripts.
- Incremental update classification and smallest-refresh planning, private artifact retirement (`STUDY_SOLUTIONS.md`), compact spoiler-free `HANDOFF.md`, manifest-owned disposable render cleanup (`remove` default), and honest usage reporting separating wall time from summed worker time (`scripts/updates.py`).
- Reproducible 67-file / 96-page synthetic regression benchmark harness (`tools/benchmark_harness.py`, `tests/fixtures/regression-67-file/`, `docs/benchmark.md`) and frozen `v1.1.0` migration fixture (`tests/fixtures/v1.1.0-synthetic-linear-algebra/`).
- Release audit mutation guards (E17) verifying `install.sh`, `install.ps1`, built archives (`--dist-dir`), web isolation, `SHA256SUMS.txt`, and pinned download URLs against `VERSION` (exempting `CHANGELOG.md` and `tests/fixtures/`).
- Release evidence ledger (`docs/release-evidence.md`) separating CI, Host, and Live verification tiers and residual limitations.

### Changed
- Bumped `VERSION` to `1.2.0` and updated `agents/openai.yaml` and `SKILL.md` to explicitly support courses, TDs, TPs, and optional past exams.
- Updated `tools/build_release.py` and `tools/audit_repo.py` to load from `distribution-manifest.json` and verify built release archives, web isolation, installer parity, and pinned download URLs.
- Updated `install.sh` and `install.ps1` to `v1.2.0`, aligned `SKILL_FILES` / `$SkillFiles` to all 28 manifest entries (all 16 helpers), and syntax-check every staged Python helper before replacing an existing installation (without leaving `__pycache__` clutter).
- Synchronized browser cores (`assets/web-skill/SKILL.md`, `assets/STUDY_PLAN_GEMINI.md`, `assets/STUDY_PLAN_BASIC_CHAT.md`) and all four platform guides with v1.2.0 rules, `<= 8,000`-character budgets, progressive `STUDY_EVIDENCE_<batch>.md` splits, task-boundary continuation, and pinned `v1.2.0` download URLs.
- Updated `examples/synthetic-linear-algebra/` to v1.2.0 (isolated held Question 2, window coordinates, schedule index, recovery hints).
- Updated `README.md`, `docs/architecture.md`, `docs/troubleshooting.md` (removed legacy bracket alias-file guidance), `docs/upgrading-and-uninstall.md`, `CONTRIBUTING.md`, and `.github/workflows/ci.yml` (deterministic double build + checksum compare + `--dist-dir` audit + manifest-matching smoke tests).

## [1.1.0] - 2026-12-24

### Added
- Canonical web-compatible Agent Skill (`assets/web-skill/SKILL.md`) designed for browser chatbots without local scripts, shell access, or subagent delegation.
- Packaged web skill archive (`study-plan-web-skill-v1.1.0.zip`, containing `study-plan/SKILL.md`, `study-plan/LICENSE.txt`, and `study-plan/NOTICE.txt`) for native ZIP upload on Claude Web (`claude.ai`) and eligible ChatGPT workspaces.
- Dedicated platform guides citing current first-party documentation (checked 2026-12-24):
  - `docs/claude-web-guide.md` (Claude Web native Skills ZIP upload and Claude Projects).
  - `docs/chatgpt-web-guide.md` (ChatGPT Projects for Free/Plus/Pro, Workspace Skills for Business/Enterprise/Healthcare/Edu, and explicit note on the December 11, 2026 retirement of Custom GPTs).
  - `docs/basic-chat-guide.md` and `assets/STUDY_PLAN_BASIC_CHAT.md` (no-features fallback for any chatbot without skills, custom instructions, projects, attachments, downloads, or persistent memory).
- Automated validation tests in `tests/test_validation.py` checking web-skill frontmatter and size limits, web ZIP packaging structure, exact parity between `assets/web-skill/SKILL.md`, `assets/STUDY_PLAN_GEMINI.md`, and `docs/gemini-web-guide.md`, version coherence across installers/docs, and relative Markdown link resolution.

### Changed
- Rewrote `docs/gemini-web-guide.md` and `assets/STUDY_PLAN_GEMINI.md` to prioritize native **Gemini Web Skills** (manual 3-field copy-paste for `Name`, `Description`, and `Instructions` with `Add files` left optional, plus direct `SKILL.md` upload and fallback when Skills is unavailable) instead of legacy Gems.
- Added a top-level **Choose Your Platform** table to `README.md` separating Gemini Web Skills, Claude Web, ChatGPT Web, Basic Chat, and Local Coding Agents.
- Updated `tools/build_release.py`, `tools/audit_repo.py`, `install.sh`, `install.ps1`, `SKILL.md`, `references/intake.md`, `docs/troubleshooting.md`, and `docs/upgrading-and-uninstall.md` for `v1.1.0` and the new web assets.

## [1.0.0] - 2026-12-24

### Added
- Core `study-plan` agent skill (`SKILL.md`, `agents/openai.yaml`, `references/intake.md`, `references/delegation.md`, `references/planning.md`, `references/outputs.md`).
- Standalone Gemini web workflow (`assets/STUDY_PLAN_GEMINI.md`) requiring no local scripts or CLI tools.
- Python 3.10+ standard-library helper scripts:
  - `scripts/inventory.py` for non-destructive file fingerprinting, PDF page discovery (optional `pdfinfo`), duplicate detection, and delta tracking.
  - `scripts/timer.py` for persistent adaptive per-attempt deadline calculations.
  - `scripts/checklist.py` for deterministic generation and verification of synchronized `STUDY_CHECKLIST.md` and `STUDY_CHECKLIST_MOBILE.txt` files.
- Cross-platform noninteractive installers with backup and safe uninstall support:
  - `install.sh` (Linux and macOS)
  - `install.ps1` (Windows PowerShell 5.1+ and PowerShell 7+)
- Cross-platform portability fixes in Python helpers (explicit UTF-8 I/O, LF normalization, POSIX relative path normalization, symlink/short-path safe containment checks, and UTF-8 safe console output).
- Comprehensive documentation (`README.md`, `docs/architecture.md`, `docs/gemini-web-guide.md`, `docs/troubleshooting.md`, `docs/upgrading-and-uninstall.md`) and a synthetic Linear Algebra walkthrough example (`examples/synthetic-linear-algebra/`).
- Automated test suite (`tests/`) and GitHub Actions CI workflow covering Ubuntu, macOS, and Windows.
- Release packaging tooling (`tools/build_release.py`) and repository audit script (`tools/audit_repo.py`).
- Custom source-available attribution and no-sale license (`LICENSE`, `NOTICE`).
