"""Code-safe Markdown linter and bracketed filename link helper (D14, B13, D22)."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

_MOCK_NAME_RE = re.compile(r"^STUDY_MOCK_[A-Za-z0-9][A-Za-z0-9._-]*\.md$")
_MARKING_NAME_RE = re.compile(r"^STUDY_MARKING_[A-Za-z0-9][A-Za-z0-9._-]*\.md$")
_FENCED_ALL_DOCS: frozenset[str] = frozenset({"STUDY_SOLUTIONS.md", "EXAM_PATTERNS.md"})
_OPEN_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_PRACTICAL_HEADING_RE = re.compile(
    r"\b(?:practical|practicals|tp\d*|tps|lab\d*|labs|travaux\s+pratiques|hands[- ]on)\b",
    re.I,
)
_TABLE_DELIM_RE = re.compile(
    r"^ {0,3}(?:\|\s*:?-{3,}:?\s*\|\s*|\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*)$"
)
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")
_MD_LINK_TARGET_RE = re.compile(r"\]\(([^)]*)\)")
_VALID_MD_LINK_RE = re.compile(r"\[[^\[\]]*\]\([^)]*\)")
_CHECKBOX_PREFIX_RE = re.compile(r"^(\s*(?:[-*+] )?)\[[xX ]\] ")


class MarkdownLintError(ValueError):
    """Raised when Markdown validation fails with raise_on_error=True."""

    def __init__(self, violations: list[dict[str, Any]]) -> None:
        self.violations = list(violations)
        summary = "; ".join(
            f"line {v['line']}: {v['message']}" if v.get("line") else v.get("message", v.get("code", "lint error"))
            for v in self.violations
        )
        super().__init__(summary or "Markdown lint failed")


def _violation(code: str, message: str, *, line: int | None = None, **extra: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {"code": code, "message": message}
    if line is not None:
        rec["line"] = line
    rec.update(extra)
    return rec


def encode_md_link_target(path: str) -> str:
    """Percent-encode a relative POSIX path for Markdown links (encoding '[' as %5B and ']' as %5D)."""
    return quote(path, safe="/-._~")


def format_md_display_label(path: str) -> str:
    """Return a Markdown-safe display label with literal '[' and ']' replaced by '(' and ')'."""
    return path.replace("[", "(").replace("]", ")")


def format_md_link(path: str, label: str | None = None) -> str:
    """Build a safe Markdown relative link with non-backslash bracket display and percent-encoded target."""
    display = format_md_display_label(path if label is None else label)
    return f"[{display}]({encode_md_link_target(path)})"


def format_mobile_path(path: str) -> str:
    """Return a plain-text mobile path keeping literal brackets and Unicode characters intact."""
    return path


def _encode_target(path: str) -> str:
    return encode_md_link_target(path)


def _is_valid_local_file(name: str, *, root: Path | None = None) -> bool:
    if not name or "\\" in name or name.startswith("/"):
        return False
    p_obj = Path(name)
    if p_obj.is_absolute() or p_obj.drive:
        return False
    base_root = root.resolve() if root is not None else Path.cwd().resolve()
    candidate = base_root / name if root is not None else p_obj
    if not candidate.is_file():
        return False
    try:
        return candidate.resolve().is_relative_to(base_root)
    except OSError:
        return False


def _doc_policy(
    doc_name: str | None,
    *,
    allow_fenced_code: bool | None,
    allow_tables: bool | None,
) -> tuple[str, bool]:
    """Return (fenced_mode, tables_allowed) where fenced_mode is 'all', 'practical_only', or 'none'."""
    base = Path(doc_name).name if doc_name else ""
    if allow_fenced_code is True:
        fenced_mode = "all"
    elif allow_fenced_code is False:
        fenced_mode = "none"
    elif base in _FENCED_ALL_DOCS or _MOCK_NAME_RE.match(base) or _MARKING_NAME_RE.match(base):
        fenced_mode = "all"
    elif base == "STUDY_PLAN.md":
        fenced_mode = "practical_only"
    else:
        fenced_mode = "none"

    if allow_tables is not None:
        tables_allowed = allow_tables
    elif base == "STUDY_CHECKLIST.md":
        tables_allowed = False
    else:
        tables_allowed = True
    return fenced_mode, tables_allowed


def _strip_inline_code(line: str, lineno: int, violations: list[dict[str, Any]]) -> tuple[str, int]:
    """Parse balanced inline code spans (supporting multi-backtick runs) and mask their contents."""
    out: list[str] = []
    n = len(line)
    i = 0
    span_count = 0
    while i < n:
        if line[i] != "`":
            out.append(line[i])
            i += 1
            continue
        run_end = i
        while run_end < n and line[run_end] == "`":
            run_end += 1
        tick_len = run_end - i
        # Search for matching run of exact length tick_len.
        j = run_end
        found = -1
        while j < n:
            if line[j] != "`":
                j += 1
                continue
            close_end = j
            while close_end < n and line[close_end] == "`":
                close_end += 1
            if close_end - j == tick_len:
                found = j
                break
            j = close_end
        if found == -1:
            violations.append(
                _violation(
                    "unbalanced_inline_code",
                    "Unbalanced inline code backtick delimiter.",
                    line=lineno,
                )
            )
            out.append(line[i:run_end])
            i = run_end
        else:
            span_count += 1
            close_end = found + tick_len
            # Mask span contents with neutral characters so prose/table/link checks ignore code.
            out.append("x" * (close_end - i))
            i = close_end
    return "".join(out), span_count


def _count_table_columns(masked_line: str) -> int:
    s = masked_line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return len(s.split("|")) if s or masked_line.strip() else 0


def _is_table_header_candidate(masked_line: str) -> bool:
    stripped = masked_line.strip()
    if not stripped or "|" not in stripped:
        return False
    # Ignore list items such as schedule index lines ("- T01 | D1/W1 | 0–25 | 25 min").
    if stripped.startswith(("- ", "* ", "+ ")):
        return False
    return True


def lint_markdown(
    body: str,
    *,
    doc_name: str | None = None,
    root: Path | None = None,
    allow_fenced_code: bool | None = None,
    allow_tables: bool | None = None,
    max_table_cols: int = 4,
    max_table_line_len: int = 100,
    check_links: bool = True,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate Markdown in three phases: fenced code blocks, inline code spans, then prose/tables/links."""
    violations: list[dict[str, Any]] = []
    links: list[str] = []
    fenced_blocks = 0
    inline_code_spans = 0
    tables = 0

    if not isinstance(body, str) or not body.strip():
        violations.append(_violation("empty_document", "Document is empty."))
        result = {
            "ok": False,
            "doc_name": doc_name,
            "violations": violations,
            "fenced_blocks": 0,
            "inline_code_spans": 0,
            "tables": 0,
            "links": [],
        }
        if raise_on_error:
            raise MarkdownLintError(violations)
        return result

    fenced_mode, tables_allowed = _doc_policy(
        doc_name,
        allow_fenced_code=allow_fenced_code,
        allow_tables=allow_tables,
    )

    lines = body.splitlines()
    # Phase 1: Parse balanced fenced code blocks first.
    non_fenced: list[tuple[int, str]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_open_line = 0
    # Track practical/TP heading state for STUDY_PLAN.md (only from non-fenced headings).
    practical_level: int | None = None

    for lineno, line in enumerate(lines, start=1):
        if in_fence:
            close_pat = re.compile(rf"^ {{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$")
            if close_pat.match(line):
                in_fence = False
                fence_char = ""
                fence_len = 0
                fenced_blocks += 1
            continue

        open_match = _OPEN_FENCE_RE.match(line)
        if open_match:
            marker, info = open_match.group(1), open_match.group(2)
            # Per CommonMark, backtick fence info strings cannot contain backticks.
            if not (marker[0] == "`" and "`" in info):
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                fence_open_line = lineno
                allowed_here = (
                    fenced_mode == "all"
                    or (fenced_mode == "practical_only" and practical_level is not None)
                )
                if not allowed_here:
                    reason = (
                        f"Fenced code block is disallowed in {Path(doc_name).name}."
                        if doc_name and fenced_mode == "none"
                        else "Fenced code block in STUDY_PLAN.md is allowed only inside practical/TP sections."
                        if fenced_mode == "practical_only"
                        else "Fenced code block is disallowed in this document."
                    )
                    violations.append(_violation("fenced_code_disallowed", reason, line=lineno))
                continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            title = heading_match.group(2)
            # Only section headings (H2+) open a practical/TP section; the H1 document title (e.g., "Systems Lab Study Plan") must not.
            if level >= 2 and _PRACTICAL_HEADING_RE.search(title):
                if practical_level is None or level <= practical_level:
                    practical_level = level
            elif practical_level is not None and level <= practical_level:
                practical_level = None

        non_fenced.append((lineno, line))

    if in_fence:
        violations.append(
            _violation(
                "unbalanced_fence",
                f"Unclosed fenced code block opened on line {fence_open_line}.",
                line=fence_open_line,
            )
        )

    # Phase 2: Parse balanced inline code spans on non-fenced lines.
    processed: list[tuple[int, str, str]] = []  # (lineno, raw_line, masked_line)
    for lineno, raw_line in non_fenced:
        masked_line, count = _strip_inline_code(raw_line, lineno, violations)
        inline_code_spans += count
        processed.append((lineno, raw_line, masked_line))

    # Phase 3: Detect Markdown tables, lint prose, and validate links on masked non-fenced lines.
    idx = 0
    total = len(processed)
    table_lines: set[int] = set()
    while idx + 1 < total:
        lineno, raw_line, masked_line = processed[idx]
        next_lineno, next_raw, next_masked = processed[idx + 1]
        # Require contiguous line numbers (no fenced block between header and delimiter).
        if (
            next_lineno == lineno + 1
            and _is_table_header_candidate(masked_line)
            and _TABLE_DELIM_RE.match(next_masked)
        ):
            tables += 1
            rows: list[tuple[int, str, str]] = [
                (lineno, raw_line, masked_line),
                (next_lineno, next_raw, next_masked),
            ]
            j = idx + 2
            while j < total:
                r_no, r_raw, r_masked = processed[j]
                if r_no != rows[-1][0] + 1 or not r_masked.strip() or "|" not in r_masked:
                    break
                rows.append((r_no, r_raw, r_masked))
                j += 1
            for r_no, _, _ in rows:
                table_lines.add(r_no)
            if not tables_allowed:
                label = Path(doc_name).name if doc_name else "this document"
                violations.append(
                    _violation(
                        "table_disallowed",
                        f"Markdown tables are disallowed in {label}.",
                        line=lineno,
                    )
                )
            else:
                max_cols_seen = max(_count_table_columns(r_masked) for _, _, r_masked in rows)
                if max_cols_seen > max_table_cols:
                    violations.append(
                        _violation(
                            "table_too_wide_columns",
                            f"Markdown table has {max_cols_seen} columns (max {max_table_cols}).",
                            line=lineno,
                            columns=max_cols_seen,
                        )
                    )
                for r_no, r_raw, _ in rows:
                    if len(r_raw) > max_table_line_len:
                        violations.append(
                            _violation(
                                "table_too_wide_line",
                                f"Markdown table line is {len(r_raw)} chars (max {max_table_line_len}).",
                                line=r_no,
                                length=len(r_raw),
                            )
                        )
            idx = j
            continue
        idx += 1

    for lineno, _, masked_line in processed:
        if "$" in masked_line:
            violations.append(
                _violation("raw_dollar", "Raw '$' delimiter is disallowed outside code.", line=lineno)
            )
        if "\\" in masked_line:
            violations.append(
                _violation(
                    "raw_backslash",
                    "Raw backslash or LaTeX escape is disallowed outside code.",
                    line=lineno,
                )
            )
        if "***" in masked_line:
            violations.append(
                _violation("triple_emphasis", "Triple emphasis ('***') is disallowed outside code.", line=lineno)
            )
        if _HTML_TAG_RE.search(masked_line):
            violations.append(
                _violation("html_tag", "HTML or angle-bracket tag is disallowed outside code.", line=lineno)
            )

        if check_links:
            link_scan = _CHECKBOX_PREFIX_RE.sub(r"\1", masked_line, count=1)
            residual = _VALID_MD_LINK_RE.sub("", link_scan)
            if "](" in residual:
                # Distinguish nested/unencoded brackets in display label from other broken link syntax.
                code = "unsafe_link_label_brackets" if "[" in link_scan[: link_scan.find("](")] else "broken_link_syntax"
                msg = (
                    "Markdown link display label must not contain raw '[' or ']'; use '(' and ')'."
                    if code == "unsafe_link_label_brackets"
                    else "Broken Markdown link syntax."
                )
                violations.append(_violation(code, msg, line=lineno))
            targets = _MD_LINK_TARGET_RE.findall(link_scan)
            if link_scan.count("](") != len(targets):
                violations.append(_violation("broken_link_syntax", "Broken Markdown link syntax.", line=lineno))
            for target in targets:
                links.append(target)
                path = unquote(target)
                if target != _encode_target(path) or not _is_valid_local_file(path, root=root):
                    violations.append(
                        _violation("invalid_local_link", f"invalid local link {target}", line=lineno, target=target)
                    )

    result = {
        "ok": not violations,
        "doc_name": doc_name,
        "violations": violations,
        "fenced_blocks": fenced_blocks,
        "inline_code_spans": inline_code_spans,
        "tables": tables,
        "links": links,
    }
    if raise_on_error and violations:
        raise MarkdownLintError(violations)
    return result


def lint_file(
    path: str | Path,
    *,
    root: Path | None = None,
    doc_name: str | None = None,
    allow_fenced_code: bool | None = None,
    allow_tables: bool | None = None,
    check_links: bool = True,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Read a UTF-8 Markdown file and validate it with lint_markdown."""
    target = Path(path)
    text = target.read_text(encoding="utf-8")
    eff_name = doc_name if doc_name is not None else target.name
    eff_root = root if root is not None else target.resolve().parent
    return lint_markdown(
        text,
        doc_name=eff_name,
        root=eff_root,
        allow_fenced_code=allow_fenced_code,
        allow_tables=allow_tables,
        check_links=check_links,
        raise_on_error=raise_on_error,
    )


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="Markdown file to lint.")
    parser.add_argument("--root", default=None, help="Subject root directory for resolving relative links.")
    parser.add_argument("--doc-name", default=None, help="Override document name for policy classification.")
    parser.add_argument("--allow-fenced", action="store_true", help="Explicitly allow fenced code blocks.")
    parser.add_argument("--no-fenced", action="store_true", help="Explicitly disallow fenced code blocks.")
    parser.add_argument("--no-tables", action="store_true", help="Explicitly disallow Markdown tables.")
    parser.add_argument("--no-links", action="store_true", help="Skip local file link checks.")
    args = parser.parse_args(argv)

    allow_fenced: bool | None = None
    if args.allow_fenced and args.no_fenced:
        print(json.dumps({"ok": False, "error": "Cannot combine --allow-fenced and --no-fenced"}))
        return 1
    if args.allow_fenced:
        allow_fenced = True
    elif args.no_fenced:
        allow_fenced = False

    allow_tables: bool | None = False if args.no_tables else None
    root = Path(args.root).resolve() if args.root else None
    try:
        res = lint_file(
            args.path,
            root=root,
            doc_name=args.doc_name,
            allow_fenced_code=allow_fenced,
            allow_tables=allow_tables,
            check_links=not args.no_links,
        )
    except OSError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
