# Coding Standards

Authoring and review rules for judgement calls outside automated checks in `tools/audit_repo.py` and `tests/`.

## Audit & validation

- **Companion mutation tests:** Pair every new `tools/audit_repo.py` invariant with a mutation test in `tests/test_validation.py` covering both failing and exempt cases. Construct negative probe strings dynamically when literal text in `tests/test_validation.py` would trigger the guard on itself.
- **Scope tracked-only guards to `tracked_files`:** `tools/audit_repo.py` scans tracked files plus non-ignored untracked files; scope tracked-only guards explicitly to `tracked_files` so local `.scratch/` notes stay exempt.
- **Thin orchestrator `main()`:** Keep `tools/audit_repo.py`'s `main()` as a thin orchestrator; isolate each audit concern in its own `audit_*` helper.
- **Full-text legal checks:** Verify legal artifacts (`LICENSE`) against their full whitespace-normalized canonical text rather than selected substrings; keep `CANONICAL_MIT_LICENSE` intact rather than weakening it to substring checks.

## Runtime scripts (`scripts/`)

- **Fail-closed gate JSON:** Return `None` or raise the module's explicit error on corrupt or missing JSON in approval, review-baseline, legacy-mode, or security/validation gate paths so bad state defaults to strict enforcement; never coerce decode/IO errors into `{}`.
- **Explicit `is not None` for meaningful empty collections:** When `{}` or `[]` differs from omitted (`None`), such as `coverage={}` vs `coverage=None`, check `is not None` instead of truthy `a or b` so an explicit empty payload never silently falls back to another field.
- **Single-pass artifact resolution:** Resolve disk-vs-inline artifacts once and pass that exact object to both consumers and digest/validation checks.
- **Single owning module for shared helpers:** Import shared domain helpers (effort/reasoning ranking, visual-routing predicates, schema constants) from one owning module instead of duplicating lookup tables across sibling scripts.

## Tests & cross-platform installers

- **Real seams in integration tests:** Drive real producer APIs into real consumer APIs rather than seeding intermediate state (`evidence_slices`, `accepted_coverage`, `reviewer-bundle.json`); confine legacy-compatibility helpers strictly to explicit legacy-compatibility tests.
- **Unwrap PowerShell exception stderr:** Route PowerShell `stderr` through `_unwrap_ps_stderr(...)` in `tests/test_installers.py` before substring checks; Windows `pwsh` wraps `|` error boxes at narrower widths than Linux and splits phrases across lines.
- **Resolve temp paths across Python and PowerShell:** Compare `Path(...).resolve()` rather than raw `tempfile` strings when matching PowerShell-reported paths, and match by suffix/leaf name or resolved path in PowerShell test stubs instead of exact full-path string equality because Windows `TEMP` uses 8.3 short names (e.g., `RUNNER~1`) that PowerShell expands to long paths.
- **Strict parity extractors:** Assert the exact shared output contract in cross-platform parity tests instead of optional regex groups that tolerate drift between `install.sh` and `install.ps1`.
