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
_PDF_PAGE_FRAGMENT_RE = re.compile(r"^page=([1-9]\d*)$")

RLM = "\u200f"
LRM = "\u200e"
LRI = "\u2066"
RLI = "\u2067"
FSI = "\u2068"
PDI = "\u2069"
_BIDI_CONTROL_RE = re.compile(r"[\u200e\u200f\u2066-\u2069]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_ARABIC_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]")
_NON_PROSE_LANG_TOKENS = re.compile(
    r"(?:technical\s+terms?|vocabulary|vocab|terms?|code|filenames?|file\s+names?|"
    r"identifiers?|ids?|source\s+names?|sources?|links?|paths?|termes?\s+techniques?|"
    r"vocabulaire|identifiants?|noms?\s+de\s+fichiers?|مصطلحات(?:\s+تقنية|\s+فرنسية|\s+إنجليزية)?)",
    re.I,
)
_LANG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("arabic", re.compile(r"\b(?:arabic|ar)\b|العربية|بالعربية|عربي(?:ة)?", re.I)),
    ("french", re.compile(r"\b(?:french|français|francais|fr)\b|الفرنسية|بالفرنسية|فرنسي(?:ة)?", re.I)),
    ("english", re.compile(r"\b(?:english|en)\b|الإنجليزية|بالإنجليزية|إنجليزي(?:ة)?", re.I)),
)


def strip_bidi_controls(text: str) -> str:
    """Remove Unicode directional marks and isolate controls (LRM, RLM, LRI, RLI, FSI, PDI)."""
    return _BIDI_CONTROL_RE.sub("", text)


def has_latin_text(text: str) -> bool:
    """Return True if text contains ASCII Latin letters."""
    return bool(_LATIN_RE.search(text))


def has_arabic_text(text: str) -> bool:
    """Return True if text contains Arabic script characters."""
    return bool(_ARABIC_RE.search(text))


def bidi_isolate_ltr(text: str) -> str:
    """Wrap text in a balanced Unicode LTR isolate (LRI ... PDI) when non-empty."""
    if not text:
        return text
    if text.startswith(LRI) and text.endswith(PDI) and text.count(LRI) == 1 and text.count(PDI) == 1:
        return text
    return f"{LRI}{text}{PDI}"


# Keep paired delimiters with their contents, and separators only between
# LTR operands so punctuation belonging to Arabic prose stays outside.
_LTR_WORD = r"[A-Za-z0-9À-ÖØ-öø-ÿ]+"
_LTR_SEP = r"[ ._+/#–'’:,×÷^=−*-]+"
_LTR_GROUP = rf"\({_LTR_WORD}(?:{_LTR_SEP}{_LTR_WORD})*(?:, ?(?:\.\.\.|…))?\)"
_LTR_ATOM = rf"(?:{_LTR_WORD}|{_LTR_GROUP})"
_LTR_EXPRESSION = re.compile(rf"{_LTR_ATOM}(?:{_LTR_SEP}{_LTR_ATOM})*[+#]*")


def bidi_format_mixed(text: str, *, rtl: bool) -> str:
    """Isolate Latin/numeric tokens cleanly inside RTL prose without altering pure Arabic prose."""
    if not rtl or not text:
        return text
    stripped = strip_bidi_controls(text)
    if has_arabic_text(stripped):
        # Leave the surrounding Arabic and punctuation in the paragraph direction.
        return _LTR_EXPRESSION.sub(lambda match: bidi_isolate_ltr(match.group()), stripped)
    if has_latin_text(stripped) or re.search(r"\d", stripped):
        return bidi_isolate_ltr(stripped)
    return text


def bidi_numbered_heading(number: str | int, label: str, *, rtl: bool) -> str:
    if rtl and has_arabic_text(label):
        return f"{bidi_isolate_ltr(f'{number}.')} {bidi_format_mixed(label, rtl=True)}"
    return bidi_format_mixed(f"{number}. {label}", rtl=rtl)


def bidi_rtl_line(text: str) -> str:
    """Ensure a line starts with RLM so UAX #9 resolves its base direction as RTL."""
    if not text:
        return text
    return text if text.startswith(RLM) else f"{RLM}{text}"


def _normalize_single_lang(raw: str | None) -> str | None:
    low = " ".join(str(raw or "").split()).strip().casefold()
    if not low:
        return None
    if low in {"a", "arabic", "ar", "العربية", "عربي"}:
        return "arabic"
    if low in {"b", "english", "en", "الإنجليزية"}:
        return "english"
    if low in {"c", "french", "fr", "français", "francais", "الفرنسية"}:
        return "french"
    return None


def _find_lang_in_text(text: str) -> str | None:
    hits: list[tuple[int, str]] = []
    for code, pat in _LANG_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append((m.start(), code))
    if not hits:
        return None
    hits.sort(key=lambda pair: pair[0])
    return hits[0][1]


def _extract_role_lang(text: str, role_pattern: str) -> str | None:
    lang_alt = r"(?P<lang>arabic|french|français|francais|english|ar|fr|en|العربية|بالعربية|الفرنسية|بالفرنسية|الإنجليزية|بالإنجليزية)"
    for pat in (
        re.compile(rf"{lang_alt}\s+(?:{role_pattern})\b", re.I),
        re.compile(rf"\b(?:{role_pattern})\s+(?:in|en|using)?\s*{lang_alt}", re.I),
    ):
        m = pat.search(text)
        if m:
            token = m.group("lang")
            for code, lpat in _LANG_PATTERNS:
                if lpat.fullmatch(token) or lpat.search(token):
                    return code
    return None


def resolve_language_config(
    output_language: str | None = None,
    language_mix_instructions: str | None = None,
) -> dict[str, Any]:
    """Resolve output language and optional custom mixing instructions into rendering roles."""
    raw_mode = " ".join(str(output_language or "").split()).strip()
    mix_instr = " ".join(str(language_mix_instructions or "").split()).strip()

    single = _normalize_single_lang(raw_mode)
    if single is not None and raw_mode.casefold() not in {"custom", "mix", "mixed"}:
        return {
            "mode": single,
            "base": single,
            "headings": single,
            "summaries": single,
            "rtl": single == "arabic",
            "mix_instructions": "",
        }

    if raw_mode.casefold() in {"d", "custom", "mix", "mixed"} or mix_instr:
        source_text = mix_instr or raw_mode
        base = _extract_role_lang(
            source_text,
            r"prose|body|explanations?|tasks?|checklist|text|instructions?|notes?|narrative|ui|labels?|explications?|texte|ملاحظات|شرح|نص",
        )
        headings = _extract_role_lang(
            source_text,
            r"headings?|titles?|sections?|titres?|en-têtes?|عناوين",
        )
        summaries = _extract_role_lang(
            source_text,
            r"summar(?:y|ies)|recurrence|stats?|résumés?|récurrence|ملخصات|تكرار",
        )
        if base is None:
            # Strip trailing "with <lang> technical terms/code/filenames..." phrases before picking fallback prose language.
            clauses = re.split(r"[,;+]|\bwith\b|\bavec\b|\bمع\b|\band\b|\bet\b", source_text, flags=re.I)
            for clause in clauses:
                c = clause.strip()
                if not c or _NON_PROSE_LANG_TOKENS.search(c):
                    continue
                found = _find_lang_in_text(c)
                if found is not None:
                    base = found
                    break
        if base is None:
            if has_arabic_text(source_text):
                base = "arabic"
            else:
                base = "english"
        eff_headings = headings or base
        eff_summaries = summaries or base
        return {
            "mode": "custom",
            "base": base,
            "headings": eff_headings,
            "summaries": eff_summaries,
            "rtl": base == "arabic",
            "mix_instructions": mix_instr,
        }

    # Unknown or empty language defaults safely to English.
    return {
        "mode": "english",
        "base": "english",
        "headings": "english",
        "summaries": "english",
        "rtl": False,
        "mix_instructions": "",
    }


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


def encode_md_link_target(path: str, *, page: int | None = None) -> str:
    """Percent-encode a relative POSIX path for Markdown links, with optional PDF #page=N target."""
    encoded = quote(path, safe="/-._~")
    if page is None:
        return encoded
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ValueError(f"PDF page target must be a positive integer (got {page!r})")
    if not path.lower().endswith(".pdf"):
        raise ValueError(f"PDF page target is only supported for .pdf files (got {path!r})")
    return f"{encoded}#page={page}"


def format_md_display_label(path: str) -> str:
    """Return a Markdown-safe display label with literal '[' and ']' replaced by '(' and ')'."""
    return path.replace("[", "(").replace("]", ")")


def format_md_link(path: str, label: str | None = None, *, page: int | None = None) -> str:
    """Build a safe Markdown relative link with non-backslash bracket display and percent-encoded target."""
    display = format_md_display_label(path if label is None else label)
    return f"[{display}]({encode_md_link_target(path, page=page)})"


def format_mobile_path(path: str) -> str:
    """Return a plain-text mobile path keeping literal brackets and Unicode characters intact."""
    return path


def _is_safe_rel_locator(locator: str | None) -> str | None:
    if not isinstance(locator, str):
        return None
    norm = locator.strip()
    if not norm or "\\" in norm or norm.startswith("/"):
        return None
    if Path(norm).is_absolute() or Path(norm).drive:
        return None
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts or ".." in parts or ".exam-prep" in parts:
        return None
    return "/".join(parts)


def format_page_range(pages: Any, *, lang: str = "english") -> tuple[int | None, str]:
    """Return (first_page, readable_range) for page ints, [lo, hi] lists, or {start, end} dicts."""
    lo: int | None = None
    hi: int | None = None
    if isinstance(pages, int) and not isinstance(pages, bool) and pages >= 1:
        lo = hi = pages
    elif isinstance(pages, (list, tuple)) and len(pages) == 2:
        a, b = pages
        if type(a) is int and type(b) is int and 1 <= a <= b:
            lo, hi = a, b
    elif isinstance(pages, dict):
        a = pages.get("start")
        b = pages.get("end")
        if type(a) is int and type(b) is int and 1 <= a <= b:
            lo, hi = a, b
    if lo is None or hi is None:
        return (None, "")
    eff_lang = _normalize_single_lang(lang) or "english"
    if eff_lang == "arabic":
        num_span = bidi_isolate_ltr(f"{lo}" if lo == hi else f"{lo}–{hi}")
        return (lo, f"ص. {num_span}")
    return (lo, f"p. {lo}" if lo == hi else f"pp. {lo}–{hi}")


def format_exercise_ref(
    exercise: str | None = None,
    subpart: str | None = None,
    *,
    lang: str = "english",
) -> str:
    """Format exercise and subpart identifiers into concise readable text."""
    eff_lang = _normalize_single_lang(lang) or "english"
    rtl = eff_lang == "arabic"
    parts: list[str] = []
    for raw in (exercise, subpart):
        if isinstance(raw, str) and raw.strip():
            cleaned = " ".join(raw.split())
            parts.append(bidi_format_mixed(cleaned, rtl=rtl) if rtl else cleaned)
    sep = "، " if rtl else ", "
    return sep.join(parts)


def _format_ref_descriptor(
    pages: Any = None,
    exercise: str | None = None,
    subpart: str | None = None,
    *,
    lang: str = "english",
) -> tuple[int | None, str]:
    eff_lang = _normalize_single_lang(lang) or "english"
    first_page, page_text = format_page_range(pages, lang=eff_lang)
    ex_text = format_exercise_ref(exercise, subpart, lang=eff_lang)
    pieces = [p for p in (page_text, ex_text) if p]
    sep = "، " if eff_lang == "arabic" else ", "
    return (first_page, sep.join(pieces))


def _missing_ref_labels(lang: str) -> tuple[str, str]:
    eff_lang = _normalize_single_lang(lang) or "english"
    if eff_lang == "arabic":
        return ("مرجع مفقود", "الموقع غير متاح")
    if eff_lang == "french":
        return ("Référence manquante", "emplacement indisponible")
    return ("Missing reference", "locator unavailable")


def format_source_ref_md(
    locator: str | None,
    *,
    label: str | None = None,
    pages: Any = None,
    exercise: str | None = None,
    subpart: str | None = None,
    root: Path | None = None,
    bold: bool = False,
    lang: str = "english",
) -> str:
    """Format a validated local Markdown reference with PDF page jump, or flag missing evidence."""
    eff_lang = _normalize_single_lang(lang) or "english"
    rtl = eff_lang == "arabic"
    first_page, desc = _format_ref_descriptor(pages, exercise, subpart, lang=eff_lang)
    safe_loc = _is_safe_rel_locator(locator)
    is_valid = bool(safe_loc and (root is None or _is_valid_local_file(safe_loc, root=root)))
    if not is_valid:
        missing_word, unavail_word = _missing_ref_labels(eff_lang)
        raw_lbl = format_md_display_label(label.strip()) if isinstance(label, str) and label.strip() else ""
        lbl_fmt = bidi_format_mixed(raw_lbl, rtl=rtl) if raw_lbl else ""
        details = [d for d in (lbl_fmt, desc) if d]
        sep = "، " if rtl else ", "
        return f"{missing_word} ({sep.join(details)})" if details else f"{missing_word} ({unavail_word})"
    assert safe_loc is not None
    display_label = label.strip() if isinstance(label, str) and label.strip() else Path(safe_loc).name
    page_target = first_page if safe_loc.lower().endswith(".pdf") else None
    link_md = format_md_link(safe_loc, label=display_label, page=page_target)
    if rtl and has_latin_text(strip_bidi_controls(display_label)):
        # Isolate Latin link spans as LTR while leaving pure Arabic link labels in RTL reading order.
        # Link targets remain completely untouched (zero bidi controls inside URL syntax).
        link_md = bidi_isolate_ltr(link_md)
    head = f"**{link_md}**" if bold else link_md
    return f"{head} — {desc}" if desc else head


def format_source_ref_plain(
    locator: str | None,
    *,
    label: str | None = None,
    pages: Any = None,
    exercise: str | None = None,
    subpart: str | None = None,
    root: Path | None = None,
    lang: str = "english",
) -> str:
    """Format an identifiable plain-text mobile reference (no Markdown links, intact brackets/Unicode)."""
    eff_lang = _normalize_single_lang(lang) or "english"
    rtl = eff_lang == "arabic"
    _, desc = _format_ref_descriptor(pages, exercise, subpart, lang=eff_lang)
    safe_loc = _is_safe_rel_locator(locator)
    is_valid = bool(safe_loc and (root is None or _is_valid_local_file(safe_loc, root=root)))
    if not is_valid:
        missing_word, unavail_word = _missing_ref_labels(eff_lang)
        raw_lbl = label.strip() if isinstance(label, str) and label.strip() else ""
        lbl_fmt = bidi_format_mixed(raw_lbl, rtl=rtl) if raw_lbl else ""
        details = [d for d in (lbl_fmt, desc) if d]
        sep = "، " if rtl else ", "
        return f"{missing_word}: {sep.join(details)}" if details else f"{missing_word}: {unavail_word}"
    assert safe_loc is not None
    head = format_mobile_path(safe_loc)
    if rtl:
        head = bidi_isolate_ltr(head)
    return f"{head} — {desc}" if desc else head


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
    elif base in _FENCED_ALL_DOCS or _MOCK_NAME_RE.match(base) or _MARKING_NAME_RE.match(base) or base.endswith(" exam patterns.md"):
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
        if "***" in _VALID_MD_LINK_RE.sub("LINK", masked_line):
            violations.append(
                _violation("triple_emphasis", "Triple emphasis ('***') is disallowed outside code.", line=lineno)
            )
        if _HTML_TAG_RE.search(masked_line):
            violations.append(
                _violation("html_tag", "HTML or angle-bracket tag is disallowed outside code.", line=lineno)
            )
        bidi_depth = 0
        for ch in masked_line:
            if ch in (LRI, RLI, FSI):
                bidi_depth += 1
            elif ch == PDI:
                bidi_depth -= 1
                if bidi_depth < 0:
                    break
        if bidi_depth != 0:
            violations.append(
                _violation(
                    "unbalanced_bidi_isolate",
                    "Unbalanced Unicode bidi isolate control (LRI/RLI/FSI must match PDI on the same line).",
                    line=lineno,
                )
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
                if target.count("#") > 1:
                    violations.append(
                        _violation("invalid_link_fragment", f"invalid link fragment {target}", line=lineno, target=target)
                    )
                    continue
                if "#" in target:
                    raw_path, fragment = target.split("#", 1)
                else:
                    raw_path, fragment = target, None
                path = unquote(raw_path)
                if fragment is not None:
                    frag_match = _PDF_PAGE_FRAGMENT_RE.match(fragment)
                    if not frag_match or not path.lower().endswith(".pdf"):
                        violations.append(
                            _violation("invalid_link_fragment", f"invalid link fragment {target}", line=lineno, target=target)
                        )
                        continue
                if raw_path != encode_md_link_target(path) or not _is_valid_local_file(path, root=root):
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
