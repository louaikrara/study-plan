# Changelog

All notable changes to `study-plan` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
