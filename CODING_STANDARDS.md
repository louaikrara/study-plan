# Coding Standards

Review-only rules for judgement calls not enforced by `tools/audit_repo.py` or `tests/`.

## Audit & validation

- **Companion mutation tests:** Every new invariant added to `tools/audit_repo.py` must have a matching mutation test in `tests/test_validation.py` exercising both failure and exemption paths. Build negative probe strings dynamically when `tests/test_validation.py` would otherwise trigger the guard on itself.
- **Orchestrator `main()`:** Keep `tools/audit_repo.py`'s `main()` as a thin orchestrator; place each distinct audit concern in its own `audit_*` helper.
- **Full-text legal checks:** Verify legal artifacts (`LICENSE`) against their full whitespace-normalized canonical text rather than a handful of substrings.

## Runtime scripts (`scripts/`)

- **Fail-closed on corrupt or missing JSON in gate paths:** Never coerce decode/IO errors into `{}` when checking approvals, review baselines, legacy-mode detection, or security/validation gates; return `None` or raise the module's explicit error so corrupt state defaults to strict enforcement.
- **Explicit `is not None` over truthy `or` for meaningful empty collections:** When `{}` or `[]` carries distinct meaning (e.g., explicit empty `coverage={}` vs omitted `coverage=None`), test `is not None` rather than `a or b` so an explicit empty payload never silently falls back to another field.
- **Single-source-of-truth helpers and inputs:** Resolve disk-vs-inline artifacts once and pass the exact same object to both consumers and digest/validation checks; import shared domain helpers (effort/reasoning ranking, visual-routing predicates, schema constants) from one owning module instead of copying lookup tables across sibling scripts.
- **No seeded seam shortcuts in integration tests:** Drive real producer APIs into real consumer APIs rather than manually seeding intermediate state (e.g., `evidence_slices`, `accepted_coverage`, or `reviewer-bundle.json`), and confine legacy-compatibility helpers strictly to explicit legacy-compatibility tests.

## Installers & cross-platform tests

- **Unwrap PowerShell exception stderr before substring checks:** Route PowerShell `stderr` through `_unwrap_ps_stderr(...)` in `tests/test_installers.py`; Windows `pwsh` wraps `|` error boxes at narrower widths than Linux and splits long phrases across lines.
- **Resolve temp paths across Python and PowerShell:** Compare `Path(...).resolve()` rather than raw `tempfile` strings when matching PowerShell-reported paths, and avoid exact full-path string equality inside PowerShell test stubs (Windows `TEMP` uses 8.3 short names such as `RUNNER~1` that PowerShell expands to the long path).
- **Strict parity extractors:** Cross-platform parity tests must assert the exact shared output contract rather than optional regex groups that tolerate formatting drift between `install.sh` and `install.ps1`.
