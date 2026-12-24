# Changelog

All notable changes to `study-plan` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
