# v1.2.0 Release Evidence & Limitations

**Version:** `1.2.0` · **Recorded:** `2026-12-25` · **Environment:** Linux `x86_64` (`7.3.9-1-cachyos`), Python `3.14.10` (`zlib-ng 2.3.3` / `1.3.1.zlib-ng`), plus isolated Linux Python `3.10.22` (`zlib 1.3.2`) and `3.12.16` (`zlib 1.4`), Bash, `unzip`, `pdfinfo` present, `pwsh`/`powershell` absent.

This document separates **actually executed verification** (CI, Host simulation, deterministic builds, and Linux smoke tests) from **unrun OS, PowerShell, and Live checks** with their residual risks. No unrun check is reported as passed.

---

## 1. Executed Checks (Verified)

### Deterministic Double Build & Cross-Runtime SHA-256 Comparison

Fresh release build (`python3 tools/build_release.py --out-dir dist`) on Linux Python `3.14.10` (`1.3.1.zlib-ng` / `zlib-ng 2.3.3`) using `ZIP_STORED` and pinned ZIP 2.0 metadata (`create_system=3`, `create_version=20`, `extract_version=20`, `internal_attr=0`, `external_attr=0o644 << 16`, `extra=b""`, `comment=b""`, `date_time=(2026, 1, 1, 0, 0, 0)`), with cross-encoder reproducibility verified by `tests/test_release_reproducibility.py` (earlier 6-build cross-runtime byte-equality check across Linux Python `3.10.22`, `3.12.16`, and `3.14.10` is recorded below):

| Artifact | Size (bytes) | SHA-256 |
|---|---:|---|
| `study-plan-v1.2.0.zip` | `1191350` | `288f43d23870ce25a8609899eb7dc855e80cc5b01a87d9d4ce8989b8a9cdb71d` |
| `study-plan-web-skill-v1.2.0.zip` | `14613` | `a46110bed34082f86f51f1472abbe2c17964de7b310fe7d9a0c6d214feb2781c` |
| `STUDY_PLAN_GEMINI.md` | `9440` | `dfe49b1094ba5ba61873bd120432a8a2e83114e7bf469c76ef5946062b30945a` |
| `STUDY_PLAN_BASIC_CHAT.md` | `12481` | `45d44b33503f0d6e9c9bb9809ebd03b7d11e547d16609d3037cb98e93b5c5326` |

#### Cross-Runtime Investigation & Pre-Fix Supplemental Results (`9eec245`)

- **Pre-fix clean checkout `9eec245` (Linux):** Isolated Python `3.10.22` (`zlib 1.3.2`) and `3.12.16` (`zlib 1.4`) each ran `230` tests (`229` passed, `1` PowerShell skip), `audit_repo.py`, and double builds cleanly; both produced identical `ZIP_DEFLATED` archives (`study-plan-v1.2.0.zip` `280645` bytes / `431311cf85b80533315f2370b7cd12c78251e5ca5ca139c85ae55649629d5859`, `study-plan-web-skill-v1.2.0.zip` `7344` bytes / `c184bead58161cfc3e0fc9dba126dbe856410149494f027f2e9f54e0e9394f0c`).
- **Pre-fix system Python `3.14.10` (`1.3.1.zlib-ng` / `zlib-ng 2.3.3`):** Double builds passed with identical raw Markdown hashes, identical CRC-32 values, and identical ZIP metadata (except `compress_size` and resulting `header_offset`), but produced different `ZIP_DEFLATED` bitstreams (`study-plan-v1.2.0.zip` `280778` bytes / `dca1d9cbbac3f6ad143ac5496dc4a7be6f6e729fc7e8f17b9fdb186678d17738`, `study-plan-web-skill-v1.2.0.zip` `7358` bytes / `142a60035ee6916f406acd38b15628a88508fc9f6ac981effda1b3bb47ba88b7`).
- **Fix & trade-off:** Switched `tools/build_release.py` to `zipfile.ZIP_STORED` (portable stdlib, zero runtime dependencies, immune to `zlib` vs `zlib-ng` and library version differences) and explicitly pinned ZIP 2.0 header fields. Local ZIP grows from `280645` bytes (`274.1 KiB`) to `1186278` bytes (`1.13 MiB`); web skill ZIP grows from `7344` bytes (`7.2 KiB`) to `14589` bytes (`14.2 KiB`, well under the 1 MB test budget, 100 MB Gemini limit, and 200 MB Claude limit).
- **Post-fix cross-runtime verification:** Across Linux Python `3.10.22`, `3.12.16`, and `3.14.10`, `audit_repo.py` passed (`AUDIT OK: checked 93 files with 0 issues.`), `tests/test_release_reproducibility.py`, `tests/test_validation.py`, and `tests/test_installers.py` passed (`20` tests: `19` passed, `1` PowerShell skip on each runtime), `unzip -t` validated both ZIPs, `install.sh` smoke-installed/verified/uninstalled the `ZIP_STORED` local ZIP, and `diff -ru` confirmed all 6 build outputs are byte-for-byte identical.

Web skill ZIP contains strictly 3 plain-text entries (`study-plan/SKILL.md`, `study-plan/LICENSE.txt`, `study-plan/NOTICE.txt`) with zero local scripts and zero hidden files. Local agent ZIP contains strictly the 28 files with `local: true` in [`distribution-manifest.json`](../distribution-manifest.json) (including all 16 Python helpers).

### Repository, Manifest, Archive & Mutation Audit (E11, E12, E17)

- `python3 tools/audit_repo.py --dist-dir dist`: **`AUDIT OK: checked 117 files (96 tracked) with 0 issues.`**
- Automated E17 mutation guards in `tests/test_validation.py::TestValidationAndRelease::test_release_audit_mutation_guards_e17` independently verified failure for:
  1. Omitting `scripts/updates.py` from `install.sh`
  2. Omitting `scripts/updates.py` from `install.ps1`
  3. Omitting `scripts/updates.py` from built `study-plan-v1.2.0.zip` (even after updating `SHA256SUMS.txt`)
  4. Leaving an outdated `v1.1.0` pinned download URL in `docs/gemini-web-guide.md`
  5. Adding an undeclared runtime helper under `scripts/`
  6. Placing `scripts/inventory.py` into `web` membership in `distribution-manifest.json`
  7. Corrupting `SHA256SUMS.txt`
  8. Confirmed exemption: historical `v1.0.0` URL inside `CHANGELOG.md` passes audit.
- Browser instruction budgets and parity (`tests/test_validation.py`): canonical web skill (`assets/web-skill/SKILL.md`) and basic starter (`assets/STUDY_PLAN_BASIC_CHAT.md`) stay `<= 8,000` chars, carry required v1.2.0 directives, omit local-runtime controls, and keep exact 3-field parity across `assets/STUDY_PLAN_GEMINI.md` and `docs/gemini-web-guide.md`.

### Linux Installer Smoke Test (`install.sh`)

- `bash -n install.sh`: passed.
- `./install.sh --source <build>/study-plan-v1.2.0.zip --target "<tmp>/Agent Skills/study-plan"` (path with spaces):
  - Installed **29 files** (exact match to 28 manifest `local` files + `.study-plan-install.json`, zero `__pycache__` clutter).
  - Syntax-verified all **16** Python helpers in staging with `python3`.
- `./install.sh --uninstall --target "<tmp>/Agent Skills/study-plan"`: saved backup and removed target cleanly.
- `tests/test_installers.py::TestBashInstaller`: verified local install, ZIP update with backup, idempotent uninstall, unrelated-folder protection, `--force` backup-then-replace, unsafe root rejection, and rejection of a syntax error in `scripts/updates.py` without clobbering an existing good install.

### Offline Regression Benchmark (Simulation Only — C04)

Command: `python3 tools/benchmark_harness.py --repeats 3 --seed 42 --format markdown`

- **Fixture:** 67 synthetic assessment files / 96 pages + separate 3-file course/TD/TP no-exam control.
- **Cold/warm summary** (`n=3` per phase, median `[min-max]`):
  - `v110_three_group_baseline` (cold): wall `636.714s [635.544-640.844]`, queue wait `10710.586s`, peak `5.0`, checkpoints `36.0`, `67/67` files, `96/96` pages, `95/95` subparts.
  - `v120_rolling_5` (cold): wall `375.801s [372.719-378.143]`, queue wait `5518.565s`, peak `5.0`, checkpoints `36.0`, `67/67` files, `96/96` pages, `95/95` subparts.
  - `v110_three_group_baseline` (warm): wall `565.473s [555.42-566.631]`, peak `5.0`.
  - `v120_rolling_5` (warm): wall `324.399s [320.813-326.321]`, peak `5.0`.
  - `v120_one_worker` (cold/warm): peak `1.0` (`1822.147s` / `1541.891s`).
  - `v120_delayed_worker` (cold/warm): peak `5.0` (`451.567s` / `416.442s`).
  - `v120_retry` (cold/warm): retries `1.0`, retry units `6.0`, checkpoints `37.0`.
  - `v120_duplicate` (cold/warm): identical to `v120_rolling_5` (`0.0` retries, `36.0` checkpoints).
  - `v120_interruption` (cold/warm): `0.0` retries, `67/67` files, `96/96` pages, `95/95` subparts.
- **Ground-truth accuracy:** `span_dispositions 96/96`, `cross_batch_matches 3/3`, `uncertain_matches 1/1`, `exercise_families 3/3` (exact canonical indeterminate IDs `A_UNC_A, A_UNREAD`), `exclusions 2/2`, `hidden_mocks 1/1`, planted errors (`math=1`, `logic=1`, `conventions_preserved=1`), `shared_marks_preserved=True (8.0)`, planted deterministic defects rejected **`10/10`**.
- **No-exam control:** `regime=course_td_tp`, `exam_readers=0`, `exam_timers=0`, `invariants_ok=True`.
- **Tokens / cost:** `unavailable` (no live provider usage observed). Simulation results validate scheduling and runtime invariants only—do **not** cite simulated wall times as live latency speedups.

### Automated Unit & Integration Test Suite (CI + Host Tiers)

Latest full suite: **`Ran 240 tests in 39.471s — OK (skipped=2)`** (`test_powershell_install_update_safety_and_uninstall` and `test_syntax_check_rejects_broken_helper_without_clobbering_existing_install` skipped because `pwsh`/`powershell` is not installed). Baseline before #17 changes: `225 tests` OK (`1 skipped`).

Automated coverage across `tests/`:
- **CI tier:** `test_intake.py`, `test_inventory_root.py`, `test_curriculum.py`, `test_evidence.py`, `test_synthesis.py`, `test_mock_isolation.py`, `test_schedule.py`, `test_markdown_mobile.py`, `test_progress_migration.py`, `test_scripts.py`, `test_installers.py`, `test_validation.py`, `test_release_reproducibility.py`, `test_incremental_updates.py`, `test_cross_module_integration.py`.
- **Host tier (offline simulated host & clock via `tests/sim_host.py`):** `test_queue.py`, `test_checkpoints_recovery.py`, `test_review_flow.py`, `test_benchmark_harness.py`, `test_incremental_updates.py`, `test_cross_module_integration.py` (covers A02/A04/A05/A06/A08/A10/A11/A13, B01/B10/B11, C01–C16, D13/D20/D21, E02/E04/E16).

---

## 2. Unrun Checks & Limitations (Not Verified Here)

| Check / Tier | Status | Reason | Residual Risk |
|---|---|---|---|
| **Python 3.10 & 3.12 (Linux vs other OSes)** | Linux verified; macOS/Windows unrun | Full `230`-test suite (`229` passed, `1` skip) passed on clean `9eec245` with isolated Linux Python `3.10.22` and `3.12.16`; post-fix bounded checks (`20` tests, `audit_repo.py`, double builds, cross-runtime byte diff) passed on Linux `3.10.22`, `3.12.16`, and `3.14.10`. | Post-fix full suite on `3.10`/`3.12` and cross-OS matrix (`macos-latest`, `windows-latest`) still require GitHub Actions CI before tagging. |
| **macOS (`macos-latest`)** | Unrun locally | Executed on Linux `x86_64` only. | Case-insensitive FS, `shasum`, and macOS path quoting require CI verification. |
| **Windows (`windows-latest`) & `install.ps1`** | Unrun locally | `pwsh` / `powershell` is not installed (`test_powershell_install_update_safety_and_uninstall` and `test_syntax_check_rejects_broken_helper_without_clobbering_existing_install` skipped). | PowerShell parser syntax, staged `compile()` quoting, and Windows ZIP extraction/backup/uninstall must pass on Windows CI before release. |
| **Remote HTTPS release download & checksum check** | Unrun | No `v1.2.0` release published yet (local `--source` ZIP installs verified). | Remote URL availability and `SHA256SUMS.txt` fetch depend on publishing the GitHub Release matching `v1.2.0`. |
| **Live Zed preview rendering** | Unrun | No GUI Zed session available. | Percent-encoded bracketed links and Unicode tables are linted offline (`markdown_lint.py`), not visually rendered in Zed. |
| **Live web chatbot runs (E07–E10, E18, E19)** | Unrun | No live Gemini/ChatGPT/Claude/plain-chat vendor calls in offline verification. | Prompt adherence, UI menus (last checked `2026-12-24`), and copy/download handling remain unverified live. |
| **Live coding-agent runs (A01–A03, A07–A10, A12–A13, B01–B09, B12, D02, D04–D07, D09–D12, D15, D17–D18, E06)** | Unrun | Offline CI/Host only; no live model API calls. | Live model instruction-following, real latency, token counts, and costs are unverified. |

---

## 3. Definition of Done Status

- **Verified (CI / Host):**
  - Quick and Advanced stable number map, deterministic reply resolution, visible inherited settings and consent boundaries (`test_intake.py`).
  - Window index, breaks, hard cutoffs, localized parsing, and equal-total timing-drift rejection (`test_schedule.py`).
  - Parent-only shared-state writes, `timed_out_unconfirmed` slot retention, and `group_only` host disclosure (`test_queue.py`, `test_checkpoints_recovery.py`).
  - Independent reviewer family-formation audit, source eligibility, TD/TP transfers, and `unverified_final_check` blocking (`test_review_flow.py`).
  - Source/artifact registry surviving rescans, code-safe Markdown rendering, undo preserving exposure and notes, and safe `v1.1.0` migration (`test_inventory_root.py`, `test_markdown_mobile.py`, `test_progress_migration.py`, `test_incremental_updates.py`).
  - Authoritative `distribution-manifest.json` driving `build_release.py`, `audit_repo.py`, `install.sh`, and `install.ps1` with E17 mutation guards, deterministic double builds, and Linux smoke tests (`test_validation.py`, `test_installers.py`).
  - 67-file / 96-page ground-truth regression benchmark + no-exam control (`tools/benchmark_harness.py`, `test_benchmark_harness.py`).
  - License and attribution intact (`LICENSE`, `NOTICE`, `README.md` source-available label).
- **Pending external verification (recorded honestly as unrun above):**
  - Cross-OS GitHub Actions CI matrix run (macOS and Windows PowerShell `install.ps1`) and post-fix full-suite runs on Python `3.10`/`3.12`.
  - Live Zed preview and live browser/coding-agent acceptance scenarios (rubrics documented in each browser guide and spec Testing Decisions).
