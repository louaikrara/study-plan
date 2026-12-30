# Release Verification & Evidence

This guide explains how to reproduce deterministic release builds and audits against the current repository `VERSION` (`v3.0.0`, open source under the [MIT License](../LICENSE)), and records both historical baseline live acceptance evidence and current v3 verification scope.

## Reproduce Locally

Run from the repository root with Python 3.10+ (and PowerShell available for installer tests). Use two empty build directories to confirm bit-reproducible release artifacts:

```sh
python3 -m unittest discover -s tests
python3 tools/build_release.py --out-dir dist/v3.0.0
python3 tools/build_release.py --out-dir build/repeat
cmp dist/v3.0.0/SHA256SUMS.txt build/repeat/SHA256SUMS.txt
(cd dist/v3.0.0 && sha256sum -c SHA256SUMS.txt)
python3 tools/audit_repo.py --dist-dir dist/v3.0.0
```

- The local ZIP (`study-plan-v3.0.0.zip`) contains 30 files: the skill, references, all 19 Python helpers (including `doc_prep.py` and `native_pdf.py`), metadata, browser assets, and `LICENSE`.
- The web ZIP (`study-plan-web-skill-v3.0.0.zip`) contains strictly 2 plain-text files: `study-plan/SKILL.md` and `study-plan/LICENSE.txt`.
- `SHA256SUMS.txt` covers both ZIPs and both standalone prompts (`STUDY_PLAN_GEMINI.md` and `STUDY_PLAN_BASIC_CHAT.md`). Check [`distribution-manifest.json`](../distribution-manifest.json) for exact membership.

## v3 Verification Status

Current v3 work (progressive **Essential (80/20) → Road to Excellence** plan, zero-prior-knowledge targeted reading, Track 3 eight differentiated roles / `scripts/doc_prep.py` / five mandatory audits / distinct learning value / SHA-256 semantic digest invalidation, Track 4 installer progress bar and diagnostics, opt-in Linux + Zed + Okular PDF navigation via `scripts/native_pdf.py`, and MIT licensing) is verified locally via the automated unit, integration, installer, web-asset parity, and `tools/audit_repo.py` suites.

The `v3.0.0` version/manifest/URL alignment, reproducible release archives, checksums, and full unit, integration, installer, web-asset parity, and `tools/audit_repo.py --dist-dir` suites are verified locally. Live Zed/Okular/hosted-browser end-to-end acceptance runs remain separate from automated local verification.

## Historical `v2.0.0` Live Acceptance Baseline

The following observations record the historical `v2.0.0` local autonomous baseline run (not a live v3 Track 3/4/5 acceptance run):

- Run used Arabic with original technical vocabulary. Antigravity Gemini Neon Medium ran the main session and fresh planner; Gemini Helium Medium ran the readers, independent review, and mandatory final check. These choices apply only to that acceptance run.
- After corrections, recurrence matched distinct sittings within each comparison group. The desktop and mobile checklists agreed on all 62 tasks. All 251 local links resolved and five representative targets were opened on the final pass.
- Cross-device progress import and task reopening (replaced by 100% manual on-disk editing in v3) were exercised. An unchanged resume left published files intact. All 67 original file hashes matched.
- Mixed-direction text was inspected in an offline Qt reader at desktop and phone widths. An adjacent pair of colons could appear at a direction boundary in the report.
- Physical phones, Zed, and hosted browser integrations were **not** tested in that run. Unknown instructor or syllabus continuity limits comparisons. Live documents and private execution records are excluded from distribution.
