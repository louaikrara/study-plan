# Upgrading, Backups, and Safe Uninstall

## How Updates Work

Re-running `install.sh` or `install.ps1` against an existing `study-plan` installation performs a safe, atomic update:

1. Downloads (and SHA-256 verifies for release tags) the requested version into a temporary staging directory.
2. Verifies all required skill files exist before touching the destination directory.
3. Saves a full timestamped backup of the previous installation under `<parent>/.study-plan-backups/` (unless `--no-backup` / `-NoBackup` is passed).
4. Syntax-checks every Python helper listed in the installer payload (all 16 helpers from `distribution-manifest.json`) in staging before replacing the target directory, without leaving `__pycache__` clutter.

### Update to a Specific Tag or `main`

Linux and macOS:

```bash
# Specific release tag (recommended)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh | bash -s -- --ref v2.0.0

# Track latest main branch
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/main/install.sh | bash -s -- --ref main
```

Windows PowerShell:

```powershell
# Specific release tag (recommended)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1))) -Ref v2.0.0

# Track latest main branch
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/main/install.ps1))) -Ref main
```

## Overwrite Protection

If the target directory already exists and does **not** contain `.study-plan-install.json` or a `SKILL.md` declaring `name: study-plan`, the installer refuses to overwrite it. Pass `--force` (Linux/macOS) or `-Force` (Windows) only if you intentionally want to back up and replace that directory.

## Safe Uninstall

Uninstall only removes directories verified to be a `study-plan` installation, refuses unsafe paths (`/` or `$HOME`), and saves a backup before deleting unless `--no-backup` / `-NoBackup` is specified.

Linux and macOS:

```bash
# Default (~/.agents/skills/study-plan)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh | bash -s -- --uninstall

# Specific agent or custom target
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh | bash -s -- --uninstall --agent codex
./install.sh --uninstall --target "$HOME/My Skills/study-plan"
```

Windows PowerShell:

```powershell
# Default (%USERPROFILE%\.agents\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1))) -Uninstall

# Specific agent or custom target
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1))) -Uninstall -Agent codex
.\install.ps1 -Uninstall -Target "$env:USERPROFILE\My Skills\study-plan"
```

Uninstalling the skill never touches your subject folders, your `.exam-prep/` state directories, or your generated `STUDY_PLAN.md` and checklist files.


## Migrate a v1 subject to v2

1. Keep a copy of the complete subject directory including hidden state. Bring back any edited phone copy before updating. Run the pinned installer above to update the skill separately.
2. Open the original folder and request `$study-plan update`. For a v1.1.0 workspace the agent first runs `python3 "$S/scripts/progress.py" migrate --root "$ROOT"`, where S is the installed skill directory and ROOT is your subject directory. Internal 1.2.0 schema identifiers remain valid in v2.
3. Confirm the module name and any ambiguous matches. Progress imports before replacement. Matching tasks keep completed work and notes. An ambiguous legacy ID is kept separately so it cannot check off a different task. Use explicit undo for a task you want to repeat.
4. Check the new files against your old copies. `STUDY_PLAN.md` and `STUDY_CHECKLIST.md` become one `<Module> plan.md`. `STUDY_CHECKLIST_MOBILE.txt` becomes `<Module> plan mobile.txt`. With past papers, `<Module> exam patterns.md` replaces `EXAM_PATTERNS.md`.
5. Look in `.exam-prep/history/` for dated snapshots and `.exam-prep/archive/` for retired, owned outputs including solutions, mocks and marking guides. Resolve name collisions before proceeding. Keep unrelated files intact. To roll back, restore the entire saved folder with its matching skill version.
