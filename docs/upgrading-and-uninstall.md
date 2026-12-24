# Upgrading, Backups, and Safe Uninstall

## How Updates Work

Re-running `install.sh` or `install.ps1` against an existing `study-plan` installation performs a safe, atomic update:

1. Downloads (and SHA-256 verifies for release tags) the requested version into a temporary staging directory.
2. Verifies all required skill files exist before touching the destination directory.
3. Saves a full timestamped backup of the previous installation under `<parent>/.study-plan-backups/` (unless `--no-backup` / `-NoBackup` is passed).
4. Replaces the target directory and verifies Python 3.10+ script syntax if Python is on `PATH`.

### Update to a Specific Tag or `main`

Linux and macOS:

```bash
# Specific release tag (recommended)
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.sh | bash -s -- --ref v1.1.0

# Track latest main branch
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/main/install.sh | bash -s -- --ref main
```

Windows PowerShell:

```powershell
# Specific release tag (recommended)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1))) -Ref v1.1.0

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
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.sh | bash -s -- --uninstall

# Specific agent or custom target
curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.sh | bash -s -- --uninstall --agent codex
./install.sh --uninstall --target "$HOME/My Skills/study-plan"
```

Windows PowerShell:

```powershell
# Default (%USERPROFILE%\.agents\skills\study-plan)
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1))) -Uninstall

# Specific agent or custom target
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1))) -Uninstall -Agent codex
.\install.ps1 -Uninstall -Target "$env:USERPROFILE\My Skills\study-plan"
```

Uninstalling the skill never touches your subject folders, your `.exam-prep/` state directories, or your generated `STUDY_PLAN.md` and checklist files.
