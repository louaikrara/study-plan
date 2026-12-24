# Troubleshooting

## Python 3.10+ Not Found or Wrong Version

The local helper scripts (`inventory.py`, `timer.py`, `checklist.py`) require Python 3.10 or newer and use only the Python standard library.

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
irm https://raw.githubusercontent.com/louaikrara/study-plan/v1.1.0/install.ps1 | iex
```

## Paths with Spaces or Non-ASCII Filenames

- Both `install.sh` and `install.ps1` support target paths containing spaces. Always quote custom paths (`--target "$HOME/My Skills/study-plan"` or `-Target "$env:USERPROFILE\My Skills\study-plan"`).
- Inside your subject folder, `inventory.py` stores POSIX-style relative paths with UTF-8 encoding, and `checklist.py` percent-encodes spaces, parentheses, and non-ASCII characters in Markdown links (`notes/ch 1 (intro).pdf` -> `notes/ch%201%20%28intro%29.pdf`).
- Filenames containing square brackets (`[` or `]`) break Markdown link parsing; create a local alias without brackets rather than renaming your original file.

## `checklist.py build` Says `import progress first`

This is a data-loss protection check: one or more checkboxes are marked `[x]` in `STUDY_CHECKLIST.md` or `STUDY_CHECKLIST_MOBILE.txt`, but those task IDs are missing from `tasks.json` (`"checked": true`) and `student-profile.json` (`"completed"`).

1. Run `python3 "$S/scripts/checklist.py" progress` (or `py -3` on Windows) to inspect checked IDs.
2. Merge them with `python3 "$S/scripts/checklist.py" import-progress` (add `--md <file>` / `--txt <file>` for copies from another device), then rerun `build`.
3. If a checkmark belongs to a task you explicitly undid (`undo --task <id>`), a stale older-revision copy is ignored automatically; an unversioned copy is held as a conflict in `.exam-prep/progress.json` until you confirm it with `import-progress --confirm-conflicts`.

## Locked / Password-Protected PDFs

`inventory.py` detects password-protected PDFs when `pdfinfo` reports a password error and marks them `"status": "locked"`. Never place PDF passwords inside `.exam-prep/`, briefs, logs, or shell command arguments—supply unlocked copies or use your host's secure secret input only.

## Host Without Timers or Subagent Delegation

- `scripts/timer.py` only computes and persists deadlines; it cannot wake an agent or cancel provider runs on its own.
- If your host runtime does not support subagents, timed callbacks, or task cancellation, either accept the reduced automation noted during intake or use the browser guides ([Gemini Web](gemini-web-guide.md), [Claude Web](claude-web-guide.md), [ChatGPT Web](chatgpt-web-guide.md), or [Basic Chat](basic-chat-guide.md)) with manual fresh-chat review.
