# Upgrading, Backups, and Safe Uninstall

`study-plan` is open source under the [MIT License](../LICENSE).

## How Updates Work

Re-running `install.sh` or `install.ps1` against an existing `study-plan` installation performs a safe, atomic update with a unified monotonic **progress bar** (`0% → 100%`, falling back from UTF-8 to ASCII or plain lines when piped, `NO_COLOR` is set, or `TERM=dumb` in Bash, with PowerShell download/extraction overlays suppressed) and actionable diagnostics for Python 3.10+, network, checksum, extraction, and target errors:

1. Downloads (and SHA-256 verifies for release tags) the requested version into a temporary staging directory.
2. Verifies all required skill files exist before touching the destination directory.
3. Saves a full timestamped backup of the previous installation under `<parent>/.study-plan-backups/` (unless `--no-backup` / `-NoBackup` is passed).
4. When Python 3.10+ is available, syntax-checks every Python helper listed in the installer payload (all 19 helpers from [`distribution-manifest.json`](../distribution-manifest.json)) in staging before replacing the target directory, without leaving `__pycache__` clutter; otherwise it prints a warning and continues.

### Update to a Specific Tag or `main`

Linux and macOS:

```bash
# Specific release tag (recommended)
curl -fsSL \
  https://raw.githubusercontent.com/louaikrara/study-plan/v3.0.0/install.sh \
  | bash -s -- --ref v3.0.0

# Track latest main branch
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/main/install.sh \
  | bash -s -- --ref main
```

Windows PowerShell:

```powershell
# Specific release tag (recommended)
& ([scriptblock]::Create((
  irm "https://raw.githubusercontent.com/louaikrara/study-plan/v3.0.0/install.ps1"
))) -Ref v3.0.0

# Track latest main branch
$u = "https://raw.githubusercontent.com/louaikrara/study-plan/main/install.ps1"
& ([scriptblock]::Create((irm $u))) -Ref main
```

## Overwrite Protection

If the target directory already exists and does **not** contain `.study-plan-install.json` or a `SKILL.md` declaring `name: study-plan`, the installer refuses to overwrite it. Pass `--force` (Linux/macOS) or `-Force` (Windows) only if you intentionally want to back up and replace that directory.

## Safe Uninstall

Uninstall only removes directories verified to be a `study-plan` installation, refuses unsafe paths (`/` or `$HOME`), and saves a backup before deleting unless `--no-backup` / `-NoBackup` is specified.

Linux and macOS:

```bash
# Default (~/.agents/skills/study-plan)
curl -fsSL \
  https://raw.githubusercontent.com/louaikrara/study-plan/v3.0.0/install.sh \
  | bash -s -- --uninstall

# Specific agent or custom target
curl -fsSL \
  https://raw.githubusercontent.com/louaikrara/study-plan/v3.0.0/install.sh \
  | bash -s -- --uninstall --agent codex
./install.sh --uninstall --target "$HOME/My Skills/study-plan"
```

Windows PowerShell:

```powershell
# Default (%USERPROFILE%\.agents\skills\study-plan)
& ([scriptblock]::Create((
  irm "https://raw.githubusercontent.com/louaikrara/study-plan/v3.0.0/install.ps1"
))) -Uninstall

# Specific agent or custom target
& ([scriptblock]::Create((
  irm "https://raw.githubusercontent.com/louaikrara/study-plan/v3.0.0/install.ps1"
))) -Uninstall -Agent codex
.\install.ps1 -Uninstall -Target "$env:USERPROFILE\My Skills\study-plan"
```

Uninstalling the skill never touches your subject folders, your `.exam-prep/` state directories, or your generated `<Module> plan.md`, `<Module> plan mobile.txt`, and `<Module> exam patterns.md` files (or legacy `STUDY_PLAN.md` and checklist files).

### Optional Linux + Zed + Okular Native PDF Handler

If you opted in to Linux + Zed + Okular PDF navigation (`scripts/native_pdf.py`), manage or remove it separately—your default `application/pdf` handler and pre-existing schemes remain untouched:

```bash
# Re-bind after moving a subject folder (no Markdown edits required)
python3 "$S/scripts/native_pdf.py" relink --root "<new-path>"

# Remove one subject registration
python3 "$S/scripts/native_pdf.py" unregister --root "$ROOT"

# Remove all managed launcher/desktop/scheme entries and registry
python3 "$S/scripts/native_pdf.py" uninstall
```

## Migrate a v1.x or v2.0.0 Subject to v3

1. Keep a copy of the complete subject directory including hidden `.exam-prep/` state. Bring back any edited phone copy before updating. Run the pinned installer above to update the skill separately.
2. Open the original folder and request `$study-plan update`. For a `v1.1.0` workspace, the agent first runs `python3 "$S/scripts/progress.py" migrate --root "$ROOT"` (where `$S` is the installed skill directory and `$ROOT` is your subject directory). Internal `1.2.0` schema identifiers remain valid.
3. Confirm the module name and any ambiguous matches. Progress imports directly from on-disk `[x]` / `[ ]` states and inline notes before replacement. Matching tasks keep completed work and notes, and ambiguous legacy IDs are kept separately so they cannot check off a different task. Day-to-day checking and unchecking (including the manual Essential milestone) is 100% manual in your files; updates never re-check boxes you unchecked on disk.
4. Legacy settings migrate automatically without prompting on retired options:
   - Saved `strategy` values are ignored in favor of the progressive **Essential (80/20) → Road to Excellence** plan.
   - Saved `"custom"` language profiles resolve silently to their base standalone language (`arabic`, `english`, or `french`) with disclosure, dropping legacy mixing fields (prompting only if unresolvable).
   - Legacy Unicode bidi control characters are stripped on read inside `scripts/progress.py`.
   - Historical `v2.0.0` review records and `links_and_pdf_jumps` preview verdicts remain readable, while all fresh runs enforce the **five mandatory audits**, canonical SHA-256 semantic digest invalidation, and split preview checks (`ordinary_links`, `portable_pdf_references`, and optional `native_pdf_navigation`).
5. Check the new files against your old copies. `STUDY_PLAN.md` and `STUDY_CHECKLIST.md` become one `<Module> plan.md`. `STUDY_CHECKLIST_MOBILE.txt` becomes `<Module> plan mobile.txt`. With past papers, `<Module> exam patterns.md` replaces `EXAM_PATTERNS.md`.
6. Look in `.exam-prep/history/` for dated snapshots and `.exam-prep/archive/` for retired, owned outputs (including solutions, mocks, and marking guides). Resolve name collisions before proceeding; unrelated files stay intact. To roll back, restore the entire saved folder with its matching skill version.
