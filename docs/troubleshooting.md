# Troubleshooting

## Python 3.10+ Not Found or Wrong Version

The 16 local helper scripts under `scripts/` require Python 3.10 or newer and use only the Python standard library.

- **Linux/macOS**: verify with `python3 --version`.
- **Windows**: verify with `py -3 --version` or `python --version`. If `python3` opens the Microsoft Store stub on Windows, use `py -3` or disable App Execution Aliases for `python3.exe` in Windows Settings.

## PDFs Show `needs page count` in `inventory.json`

`scripts/inventory.py` uses Poppler's `pdfinfo` command when available. If `pdfinfo` is not installed, `inventory.py` still succeeds and marks PDFs with `"status": "needs page count"`.

- **Optional install of `pdfinfo`**:
  - Ubuntu/Debian: `sudo apt-get install poppler-utils`
  - macOS (Homebrew): `brew install poppler`
  - Windows (winget/Scoop): `scoop install poppler` or add Poppler's `bin` directory to `PATH`
- **Without `pdfinfo`**: your agent verifies PDF page counts directly and updates `inventory.json` before running `checklist.py`.

## Windows PowerShell Execution Policy

If running a downloaded local `.\install.ps1` fails with a script execution policy error:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Or run the direct release command in a PowerShell window without changing global system policies:

```powershell
irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.2.0/install.ps1 | iex
```

## Paths with Spaces or Non-ASCII Filenames

- Both `install.sh` and `install.ps1` support target paths containing spaces. Always quote custom paths (`--target "$HOME/My Skills/study-plan"` or `-Target "$env:USERPROFILE\My Skills\study-plan"`).
- Inside your subject folder, `inventory.py` stores POSIX-style relative paths with UTF-8 encoding, and `checklist.py` percent-encodes spaces, parentheses, and non-ASCII characters in Markdown links (`notes/ch 1 (intro).pdf` -> `notes/ch%201%20%28intro%29.pdf`).
- Filenames containing literal square brackets (`[` or `]`) are supported without renaming originals or creating alias files: `checklist.py` renders `(` and `)` in Markdown display labels with `%5B`/`%5D` percent-encoded targets (zero backslashes), and keeps intact literal brackets in plain-text `STUDY_CHECKLIST_MOBILE.txt`.

## `checklist.py build` Says `import progress first`

This is a data-loss protection check: one or more checkboxes are marked `[x]` in `STUDY_CHECKLIST.md` or `STUDY_CHECKLIST_MOBILE.txt`, but those task IDs are missing from `tasks.json` (`"checked": true`) and `student-profile.json` (`"completed"`).

1. Run `python3 "$S/scripts/checklist.py" progress` (or `py -3` on Windows) to inspect checked IDs.
2. Merge them with `python3 "$S/scripts/checklist.py" import-progress` (add `--md <file>` / `--txt <file>` for copies from another device), then rerun `build`.
3. If a checkmark belongs to a task you explicitly undid (`undo --task <id>`), a stale older-revision copy is ignored automatically; an unversioned copy is held as a conflict in `.exam-prep/progress.json` until you confirm it with `import-progress --confirm-conflicts`.

## Locked / Password-Protected PDFs

`inventory.py` detects password-protected PDFs when `pdfinfo` reports a password error and marks them `"status": "locked"`. Never place PDF passwords inside `.exam-prep/`, briefs, logs, or shell command arguments—supply unlocked copies or use your host's secure secret input only.

## Host Without Timers, Cancellation, or Subagent Delegation

- `scripts/timer.py` only computes and persists deadlines; it cannot wake an agent or cancel provider runs on its own. Without host callbacks or cancellation, runs disclose the limitation, recommend smaller batches, and never claim an active watchdog.
- If an uncancellable attempt expires, it is marked `timed_out_unconfirmed` and keeps its slot reservation. On a 2-slot host, abandoning records gaps and planning can continue on the free slot; on a 1-slot host (`0` free slots), partial evidence is saved and you are offered waiting for termination or exporting the guided manual handoff.
- On `group_only` hosts, refill occurs per completed group rather than per child worker. On zero-slot hosts—or in browser chatbots—use the browser guides ([Gemini Web](gemini-web-guide.md), [Claude Web](claude-web-guide.md), [ChatGPT Web](chatgpt-web-guide.md), or [Basic Chat](basic-chat-guide.md)) with manual fresh-chat review.

## `unverified_final_check` Status

When the `automatic` final-check policy triggers (for disputed/difficult math, major revisions, uncertain coverage, or complex mocks) or `always` is selected and the fresh final checker cannot complete, `study-plan` records `unverified_final_check` rather than reporting overall success or silently downgrading to `scripts_only`. Retry the approved final checker once the host/provider issue resolves.

## Migrating a `v1.1.0` Subject Folder

Run `python3 "$S/scripts/progress.py" migrate --root .` (or `py -3` on Windows). It backs up existing state first, never executes old scratch scripts, detaches legacy generated deliverables from source inventory, preserves checkmarks/exposure/aliases/notes, and keeps `validation_mode: v1.1.0` until the first schedule rebuild supplies a complete v1.2.0 window index.
