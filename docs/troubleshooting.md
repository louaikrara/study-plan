# Troubleshooting

## Python 3.10+ Not Found or Wrong Version

The 19 local helper scripts under `scripts/` require Python 3.10 or newer and use only the Python standard library.

- **Linux/macOS**: verify with `python3 --version`.
- **Windows**: verify with `py -3 --version` or `python --version`. If `python3` opens the Microsoft Store stub on Windows, use `py -3` or disable App Execution Aliases for `python3.exe` in Windows Settings.

## Installer Progress Bar, Overlays, and Diagnostics

Both `install.sh` and `install.ps1` show a monotonic **progress bar** (`0% → 100%`) and actionable diagnostics for Python 3.10+, `curl`/network failures, SHA-256 checksum mismatches, archive extraction errors, and unsafe or unrecognized target paths.

- **Piped, non-color, or dumb terminals**: The progress bar automatically falls back from UTF-8 to ASCII or plain lines when output is redirected/piped, `NO_COLOR` is set, or `TERM=dumb` (Bash). On Windows PowerShell, built-in download and `Expand-Archive` progress overlays are suppressed so only the single unified bar renders.
- **Checksum or network errors**: Pass `--skip-checksum` / `-SkipChecksum` only if you intentionally accept unverified downloads. Otherwise download the release ZIP manually and install offline with `--source ./study-plan-v2.0.0.zip` or `-Source .\study-plan-v2.0.0.zip`.

## Document Preparation Tools Missing (`doc_prep.py`)

`scripts/doc_prep.py` uses Python 3.10+ standard library only and caches per-page extracted text under `.exam-prep/prep/<sha256>/`. Optional Poppler tools (`pdfinfo`, `pdftotext`, `pdfimages`, `pdftoppm`) and already-installed Python PDF libraries are detected automatically.

- **Optional install of Poppler**:
  - Ubuntu/Debian: `sudo apt-get install poppler-utils`
  - macOS (Homebrew): `brew install poppler`
  - Windows (Scoop): `scoop install poppler` (or add Poppler's `bin` directory to `PATH`)
- **PDFs show `needs page count` in `inventory.json`**: Without `pdfinfo`, `inventory.py` still succeeds and marks PDFs `"status": "needs page count"`. Your agent verifies page counts directly and updates `inventory.json` before publishing.
- **Without Poppler or Python PDF libraries**: `doc_prep.py` degrades cleanly with an explicit disclosure and uses host-native reading where possible, recording unreadable pages as evidence gaps rather than failing silently.

## Windows PowerShell Execution Policy

If running a downloaded local `.\install.ps1` fails with a script execution policy error:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Or run the direct release command without changing global system policies:

```powershell
irm "https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1" |
  iex
```

## Paths with Spaces, Non-ASCII, or Square Brackets

- Both `install.sh` and `install.ps1` support target paths containing spaces. Always quote custom paths (`--target "$HOME/My Skills/study-plan"` or `-Target "$env:USERPROFILE\My Skills\study-plan"`).
- Inside your subject folder, `inventory.py` stores POSIX-style relative paths with UTF-8 encoding, and `checklist.py` percent-encodes spaces, parentheses, brackets, and non-ASCII characters in Markdown links (`notes/ch 1 (intro).pdf` -> `notes/ch%201%20%28intro%29.pdf`).
- Filenames containing literal square brackets (`[` or `]`) are supported without renaming originals or creating alias files: `checklist.py` renders `(` and `)` in Markdown display labels with `%5B`/`%5D` percent-encoded targets (zero backslashes) while keeping the literal filename visible, and keeps intact literal brackets in plain-text `<Module> plan mobile.txt`.

## Opt-in Linux + Zed + Okular PDF Navigation (`native_pdf.py`)

Default deliverables use portable relative `#page=N` links. In Linux Zed 1.34.0, clicking a relative PDF link opens an unsupported binary tab; Linux users can opt in to one-click jumps with `scripts/native_pdf.py` (Windows and macOS are out of scope for v1).

- **Missing `okular` or `pdfinfo`**: `native_pdf.py setup` and `open` fail closed without falling back to `xdg-open`. Install both tools or publish with `publish-module --portable-only`.
- **Moved subject folder**: Portable relative links keep working immediately. Native `study-plan-pdf://` links fail safely on the stale path until you run:

```bash
python3 "$S/scripts/native_pdf.py" relink --root "<new-path>"
```

- **Refused setup / foreign handler**: `setup` refuses to overwrite unmanaged files or foreign `x-scheme-handler/study-plan-pdf` bindings and never modifies `application/pdf`. Inspect state with `python3 "$S/scripts/native_pdf.py" status`.
- **Arabic rendering quirks in Zed 1.34.0**: Two separate bugs affect live Arabic preview:
  1. Lines starting with `N/M` before Arabic text drop the ratio and displace a bare trailing `×`. Generated Arabic recurrence lines therefore start with the Arabic label (`**التكرار: N/M امتحانات**`) and parenthesized counts (`(N×)`).
  2. Wrapped multi-line Arabic paragraphs reverse visual line order. Generated Arabic lines stay concise with compact bold callouts instead of blockquotes, and the limitation is recorded in `.exam-prep/planning/zed-preview.json`.

## Progress Conflicts

Day-to-day checking and unchecking (including the plain manual **Essential milestone** checkbox) is 100% manual in `<Module> plan.md` and `<Module> plan mobile.txt`. Before updates or rebuilds, bring both copies back:

- **`publish-module`** reads on-disk `[ ]` / `[x]` states and inline notes directly (taking the union across desktop and mobile when both exist) and clears stale `undo_revisions` for governed tasks so boxes unchecked on disk stay unchecked.
- **`import-progress`** merges checked IDs as a positive union where a blank box does not cancel a prior completion; resolve any reported unversioned edit conflicts explicitly before publishing.

See [progress and updates](../references/outputs.md) and [migration](upgrading-and-uninstall.md).

## Locked / Password-Protected PDFs

`inventory.py` detects password-protected PDFs when `pdfinfo` reports a password error and marks them `"status": "locked"`. Never place PDF passwords inside `.exam-prep/`, briefs, logs, or shell command arguments—supply unlocked copies or use your host's secure secret input only.

## Host Without Timers, Cancellation, or Subagent Delegation

- `scripts/timer.py` only computes and persists deadlines; it cannot wake an agent or cancel provider runs on its own. Without host callbacks or cancellation, runs disclose the limitation, recommend smaller batches, and never claim an active watchdog.
- If an uncancellable attempt expires, it is marked `timed_out_unconfirmed` and keeps its slot reservation. On a 2-slot host, abandoning records gaps and planning can continue on the free slot; on a 1-slot host (`0` free slots), partial evidence is saved and you are offered waiting for termination or exporting the guided manual handoff.
- On `group_only` hosts, refill occurs per completed group rather than per child worker. On zero-slot hosts—or in browser chatbots—use the browser guides ([Gemini Web](gemini-web-guide.md), [Claude Web](claude-web-guide.md), [ChatGPT Web](chatgpt-web-guide.md), or [Basic Chat](basic-chat-guide.md)) with manual fresh-chat review.

## Review Gate Invalidated or `unverified_final_check`

- **Digest drift**: Canonical SHA-256 semantic digest checks automatically invalidate prior approvals whenever the plan, `prerequisite-graph.json`, `selection-rationale.json`, synthesis JSON, or planning profile changes—even without a manual `material: true` flag. Re-run independent review of the five mandatory audits before publishing.
- **`unverified_final_check`**: When the `automatic` final-check policy triggers (for disputed/difficult math, major revisions, or uncertain coverage) or `always` is selected and the fresh final checker cannot complete, `study-plan` records `unverified_final_check` rather than reporting overall success or silently downgrading to `scripts_only`. Retry the approved final checker once the host/provider issue resolves.
