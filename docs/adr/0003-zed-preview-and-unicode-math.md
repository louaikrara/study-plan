# Zed Markdown preview as primary target with Unicode math

We made Zed's rendered Markdown preview the primary compatibility target for `<Module> plan.md` and `<Module> exam patterns.md`, keeping clean Unicode math (`²`, `×`, `−`, `≤`) and inline code spans while forbidding raw LaTeX `$`, `\`, and HTML (`<sup>`/`<sub>`) outside code. Zed's built-in Markdown preview does not render LaTeX math delimiters natively, so raw `$...$` displays literal dollar signs to students; keeping Unicode math preserves readability in both Zed and plain-text mobile checklists.

## Considered Options

- **Emit LaTeX `$...$` / `$$...$$` math**: Rejected because Zed's native preview prints raw `$` delimiters instead of rendering equations.
- **Rely solely on automated Markdown linting without preview verification**: Rejected because linter passes cannot catch real preview issues in wide/narrow panes, Arabic+Latin native bidi, PDF `#page=N` jumps, or checkbox toggling; live preview checks are therefore recorded separately in `.exam-prep/planning/zed-preview.json` (blocking clean completion on `fail`, disclosing explicitly when `unverified`).

## Consequences

- Live prototyping in **Zed 1.34.0** (Linux) verified that English progressive layouts, clickable local/PDF links, preview checkbox toggling, and Unicode math inside inline code render cleanly.
- The same prototype exposed two Zed 1.34.0 Arabic rendering bugs: lines starting with `N/M` before Arabic text drop the ratio and displace a bare trailing `×`, and wrapped multi-line Arabic paragraphs reverse visual line order. Generated Arabic recurrence lines therefore start with the Arabic label (`**التكرار: N/M امتحانات**`) with parenthesized counts (`(N×)`), Arabic task/gap lines stay concise (using compact bold `**Missing foundation:**` callouts rather than blockquotes), and Zed's RTL wrap limitation is recorded in `.exam-prep/planning/zed-preview.json`.
- Live mobile testing confirmed plain `.txt` viewers do not auto-wrap `<pre>` text, so `<Module> plan mobile.txt` wraps prose/headings to ~44 characters with indented source and page continuation lines to prevent horizontal scrolling.
