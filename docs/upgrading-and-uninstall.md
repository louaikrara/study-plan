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
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.sh | bash -s -- --ref v1.2.0

# Track latest main branch
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/main/install.sh | bash -s -- --ref main
```

Windows PowerShell:

```powershell
# Specific release tag (recommended)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1))) -Ref v1.2.0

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
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.sh | bash -s -- --uninstall

# Specific agent or custom target
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.sh | bash -s -- --uninstall --agent codex
./install.sh --uninstall --target "$HOME/My Skills/study-plan"
```

Windows PowerShell:

```powershell
# Default (%USERPROFILE%\.agents\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1))) -Uninstall

# Specific agent or custom target
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1))) -Uninstall -Agent codex
.\install.ps1 -Uninstall -Target "$env:USERPROFILE\My Skills\study-plan"
```

Uninstalling the skill never touches your subject folders, your `.exam-prep/` state directories, or your generated `STUDY_PLAN.md` and checklist files.

## Migrating Existing `v1.1.0` Subject Folders to `v1.2.0`

Upgrading the installed skill does not modify your existing subject folders. When you resume a `v1.1.0` subject folder:

1. Run `python3 "$S/scripts/progress.py" migrate --root <subject>` (or `py -3` on Windows).
2. A timestamped backup is created automatically under `.exam-prep/history/` before any write.
3. Old scratch orchestration scripts are **never executed**.
4. Checked task IDs, source hashes, mock exposure, aliases, user preferences, and valid reports are preserved; legacy generated deliverables are detached from source inventory into `.exam-prep/artifacts.json`.
5. Legacy sequential `needs` chains are flagged without inferring genuine prerequisites. Unchanged legacy plans remain valid under recorded `validation_mode: v1.1.0` (with unverified intervals disclosed).
6. On the first schedule rebuild, a complete v1.2.0 window index and availability schedule are required before switching active revisions.
