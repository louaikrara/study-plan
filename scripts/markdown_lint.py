"""Code-safe Markdown linter and bracketed filename link helper (D14, B13, D22)."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

try:
    from scripts import native_pdf
except ImportError:
    import native_pdf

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
_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_REFERENCE_URI_RE = re.compile(r"^ {0,3}\[[^\[\]]+\]:\s*<?([A-Za-z][A-Za-z0-9+.-]*:[^\s>]+)")

RLM = "\u200f"
LRM = "\u200e"
LRI = "\u2066"
RLI = "\u2067"
FSI = "\u2068"
PDI = "\u2069"
_BIDI_CONTROL_RE = re.compile(r"[\u200e\u200f\u2066-\u2069]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_ARABIC_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF]")


def strip_bidi_controls(text: str) -> str:
    """Remove Unicode directional marks and isolate controls (LRM, RLM, LRI, RLI, FSI, PDI)."""
    return _BIDI_CONTROL_RE.sub("", text)


def find_bidi_control(text: str) -> tuple[int, str] | None:
    """Return (1-based line number, character) for the first Unicode bidi control, or None."""
    for lineno, line in enumerate(text.splitlines(), start=1):
        match = _BIDI_CONTROL_RE.search(line)
        if match:
            return (lineno, match.group(0))
    return None


def has_latin_text(text: str) -> bool:
    """Return True if text contains ASCII Latin letters."""
    return bool(_LATIN_RE.search(text))


def has_arabic_text(text: str) -> bool:
    """Return True if text contains Arabic script characters."""
    return bool(_ARABIC_RE.search(text))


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


_LEGACY_CUSTOM_LANG_VALUES: frozenset[str] = frozenset({"custom", "custom mix", "mix", "mixed"})
_SUPPORTED_LANG_PATTERNS: tuple[tuple[str, str], ...] = (
    ("arabic", r"(?:\barabic\b|\bar\b|\barab\b|العربية|عربي)"),
    ("english", r"(?:\benglish\b|\ben\b|\banglaise?\b|الإنجليزية|انجليزي)"),
    ("french", r"(?:\bfrench\b|\bfr\b|\bfrançais\b|\bfrancais\b|الفرنسية|فرنسي)"),
)
_UNSUPPORTED_LANG_PATTERN = (
    r"(?:\bgerman\b|\bdeutsch\b|\bspanish\b|\bespagnol\b|\bitalian\b|\bitalien\b|"
    r"\bportuguese\b|\brussian\b|\bchinese\b|\bjapanese\b|\bkorean\b|\bdutch\b|"
    r"\bturkish\b|\bpersian\b|\bfarsi\b|\burdu\b|\bhebrew\b)"
)
_PROSE_ROLE_WORDS = (
    r"(?:prose|explanations?|explain|text|body|summaries|summary|headings?|"
    r"narratives?|output|plan|main\s+language|base\s+language|default\s+language|base)"
)
_ANY_LANG_PATTERN = "|".join(pat for _, pat in _SUPPORTED_LANG_PATTERNS) + "|" + _UNSUPPORTED_LANG_PATTERN
_LANG_BEFORE_ROLE_RE = re.compile(rf"({_ANY_LANG_PATTERN})\s+{_PROSE_ROLE_WORDS}\b", re.I)
_ROLE_BEFORE_LANG_RE = re.compile(rf"\b{_PROSE_ROLE_WORDS}\s*(?:in|is|:|=)\s*(?:the\s+)?({_ANY_LANG_PATTERN})", re.I)
_ANY_LANG_RE = re.compile(_ANY_LANG_PATTERN, re.I)
_EQUAL_MIX_RE = re.compile(r"\b(?:equally|equal\s+mix|50\s*/\s*50|both)\b", re.I)
_SECONDARY_CTX_RE = re.compile(r"\b(?:keep|retain|leave|preserve|terms?|code|titles?|labels?|verbatim|technical)\b", re.I)


def _match_supported_lang_token(token: str) -> str | None:
    for code, pat in _SUPPORTED_LANG_PATTERNS:
        if re.fullmatch(pat, token.strip(), re.I):
            return code
    return None


def _infer_legacy_mix_base_language(mix_instructions: str | None) -> str | None:
    text = " ".join(str(mix_instructions or "").split()).strip()
    if not text:
        return None
    explicit_matches: set[str | None] = set()
    for regex in (_LANG_BEFORE_ROLE_RE, _ROLE_BEFORE_LANG_RE):
        for match in regex.finditer(text):
            explicit_matches.add(_match_supported_lang_token(match.group(1)))
    if explicit_matches:
        if len(explicit_matches) == 1:
            return next(iter(explicit_matches))
        return None

    hits: list[tuple[int, int, str | None]] = [
        (m.start(), m.end(), _match_supported_lang_token(m.group(0)))
        for m in _ANY_LANG_RE.finditer(text)
    ]
    supported_codes: list[str] = []
    for _, _, code in hits:
        if code is not None and code not in supported_codes:
            supported_codes.append(code)
    if not supported_codes:
        return None
    if _EQUAL_MIX_RE.search(text) and len(supported_codes) >= 2:
        return None
    if len(supported_codes) == 1:
        return supported_codes[0]
    first_start, first_end, first_code = hits[0]
    second_start = hits[1][0]
    if first_code is None:
        return None
    prefix = text[:first_start]
    between = text[first_end:second_start]
    if not _SECONDARY_CTX_RE.search(prefix) and re.search(r"(?:\bwith\b|\bkeep\b|[,;])", between, re.I):
        return first_code
    return None


def resolve_legacy_language(
    output_language: str | None = None,
    language_mix_instructions: str | None = None,
) -> dict[str, Any]:
    """Resolve a saved legacy language profile (including 'custom') before English fallback."""
    raw_lang = " ".join(str(output_language or "").split()).strip()
    low_lang = raw_lang.casefold()
    has_mix = bool(str(language_mix_instructions or "").strip())
    single = _normalize_single_lang(raw_lang)
    if single is not None:
        disclosure = (
            f"Dropped retired 'language_mix_instructions'; kept standalone '{single}'."
            if has_mix
            else None
        )
        return {
            "language": single,
            "resolved": True,
            "migrated_from_custom": False,
            "dropped_mix_instructions": has_mix,
            "disclosure": disclosure,
        }
    if low_lang in _LEGACY_CUSTOM_LANG_VALUES:
        inferred = _infer_legacy_mix_base_language(language_mix_instructions)
        if inferred is not None:
            return {
                "language": inferred,
                "resolved": True,
                "migrated_from_custom": True,
                "dropped_mix_instructions": True,
                "disclosure": (
                    f"Legacy 'custom' language profile resolved to standalone '{inferred}'; "
                    "retired 'language_mix_instructions' was dropped."
                ),
            }
        return {
            "language": None,
            "resolved": False,
            "migrated_from_custom": True,
            "dropped_mix_instructions": False,
            "disclosure": (
                "Legacy 'custom' language profile could not be resolved to Arabic, English, or French; "
                "please choose a standalone output language."
            ),
        }
    return {
        "language": None,
        "resolved": False,
        "migrated_from_custom": False,
        "dropped_mix_instructions": has_mix,
        "disclosure": None,
    }


def rendering_language(output_language: str | None, instructions: str | None = None) -> dict[str, Any]:
    """Resolve legacy prose before rendering. An ambiguous profile needs a student choice."""
    legacy = resolve_legacy_language(output_language, instructions)
    if legacy["migrated_from_custom"] and not legacy["resolved"]:
        raise ValueError(legacy["disclosure"])
    return {**legacy, **resolve_language_config(legacy["language"] or output_language)}


def resolve_language_config(
    output_language: str | None = None,
    language_mix_instructions: str | None = None,
) -> dict[str, Any]:
    """Resolve output language into one of the three standalone languages (arabic, english, french)."""
    del language_mix_instructions  # Retired custom mix instructions are ignored.
    single = _normalize_single_lang(output_language) or "english"
    return {
        "mode": single,
        "base": single,
        "headings": single,
        "summaries": single,
        "rtl": single == "arabic",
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
        num_span = f"{lo}" if lo == hi else f"{lo}–{hi}"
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
    parts: list[str] = []
    for raw in (exercise, subpart):
        if isinstance(raw, str) and raw.strip():
            parts.append(" ".join(raw.split()))
    sep = "، " if eff_lang == "arabic" else ", "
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


def _known_pdf_page_count(rel_posix: str, *, root: Path | None) -> int | None:
    """Return known positive PDF page count from <root>/.exam-prep/inventory.json if available."""
    if root is None:
        return None
    inv_path = root / ".exam-prep" / "inventory.json"
    if not inv_path.is_file() or inv_path.is_symlink():
        return None
    try:
        data = json.loads(inv_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    files = data.get("files") if isinstance(data, dict) else None
    entry = files.get(rel_posix) if isinstance(files, dict) else None
    pages = entry.get("pages") if isinstance(entry, dict) else None
    if type(pages) is int and pages >= 1:
        return pages
    return None


def format_native_pdf_suffix(
    locator: str | None,
    *,
    pages: Any = None,
    subject_id: str | None = None,
    root: Path | None = None,
    lang: str = "english",
) -> str:
    """Return ' · [Open p. N in Okular](study-plan-pdf://...)' for valid paged PDFs when opted in, else ''."""
    if not subject_id:
        return ""
    eff_lang = _normalize_single_lang(lang) or "english"
    first_page, _ = format_page_range(pages, lang=eff_lang)
    if first_page is None:
        return ""
    safe_loc = _is_safe_rel_locator(locator)
    if not safe_loc or not safe_loc.lower().endswith(".pdf"):
        return ""
    if root is not None and not _is_valid_local_file(safe_loc, root=root):
        return ""
    known_pages = _known_pdf_page_count(safe_loc, root=root)
    if known_pages is not None and first_page > known_pages:
        return ""
    try:
        action = native_pdf.format_native_pdf_action_md(subject_id, safe_loc, first_page, lang=eff_lang)
    except native_pdf.NativePdfError:
        return ""
    return f" · {action}"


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
    native_pdf_subject_id: str | None = None,
) -> str:
    """Format a validated local Markdown reference with PDF page jump, or flag missing evidence."""
    eff_lang = _normalize_single_lang(lang) or "english"
    first_page, desc = _format_ref_descriptor(pages, exercise, subpart, lang=eff_lang)
    safe_loc = _is_safe_rel_locator(locator)
    is_valid = bool(safe_loc and (root is None or _is_valid_local_file(safe_loc, root=root)))
    if not is_valid:
        missing_word, unavail_word = _missing_ref_labels(eff_lang)
        raw_lbl = label.strip() if isinstance(label, str) and label.strip() else ""
        details = [d for d in (raw_lbl, desc) if d]
        sep = "، " if eff_lang == "arabic" else ", "
        return f"{missing_word} ({sep.join(details)})" if details else f"{missing_word} ({unavail_word})"
    assert safe_loc is not None
    literal_name = Path(safe_loc).name
    display_label = label.strip() if isinstance(label, str) and label.strip() else literal_name
    rendered_label = format_md_display_label(display_label)
    page_target = first_page if safe_loc.lower().endswith(".pdf") else None
    link_md = format_md_link(safe_loc, label=display_label, page=page_target)
    head = f"**{link_md}**" if bold else link_md
    sep = "، " if eff_lang == "arabic" else ", "
    visible_parts: list[str] = []
    if literal_name and literal_name not in rendered_label:
        visible_parts.append(literal_name)
    if desc:
        visible_parts.append(desc)
    tail = sep.join(visible_parts)
    base_ref = f"{head} — {tail}" if tail else head
    suffix = format_native_pdf_suffix(
        safe_loc,
        pages=pages,
        subject_id=native_pdf_subject_id,
        root=root,
        lang=eff_lang,
    )
    return f"{base_ref}{suffix}"


def format_source_ref_plain_parts(
    locator: str | None,
    *,
    label: str | None = None,
    pages: Any = None,
    exercise: str | None = None,
    subpart: str | None = None,
    root: Path | None = None,
    lang: str = "english",
) -> tuple[str, str, bool]:
    """Return (path_or_missing_label, descriptor, is_valid_path) for wrapped plain-text mobile output."""
    eff_lang = _normalize_single_lang(lang) or "english"
    _, desc = _format_ref_descriptor(pages, exercise, subpart, lang=eff_lang)
    safe_loc = _is_safe_rel_locator(locator)
    is_valid = bool(safe_loc and (root is None or _is_valid_local_file(safe_loc, root=root)))
    if not is_valid:
        missing_word, unavail_word = _missing_ref_labels(eff_lang)
        raw_lbl = label.strip() if isinstance(label, str) and label.strip() else ""
        head = f"{missing_word}: {raw_lbl}" if raw_lbl else f"{missing_word}: {unavail_word}"
        return (head, desc, False)
    assert safe_loc is not None
    return (format_mobile_path(safe_loc), desc, True)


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
    _, desc = _format_ref_descriptor(pages, exercise, subpart, lang=eff_lang)
    safe_loc = _is_safe_rel_locator(locator)
    is_valid = bool(safe_loc and (root is None or _is_valid_local_file(safe_loc, root=root)))
    if not is_valid:
        missing_word, unavail_word = _missing_ref_labels(eff_lang)
        raw_lbl = label.strip() if isinstance(label, str) and label.strip() else ""
        details = [d for d in (raw_lbl, desc) if d]
        sep = "، " if eff_lang == "arabic" else ", "
        return f"{missing_word}: {sep.join(details)}" if details else f"{missing_word}: {unavail_word}"
    assert safe_loc is not None
    head = format_mobile_path(safe_loc)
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


_STUDENT_NOTE_LINE_RE = re.compile(r"^\s{2}-\s+(?:Note|Remarque|ملاحظة)\s+—\s+")


def render_student_note(note: str) -> str:
    """Protect literal mobile text that would violate Markdown prose rules."""
    masked, _ = _strip_inline_code(note, 1, [])
    if not ("$" in masked or "\\" in masked or "***" in masked or _HTML_TAG_RE.search(masked)):
        return note
    fence = "`" * (1 + max((len(run) for run in re.findall(r"`+", note)), default=0))
    return f"{fence} {note} {fence}"


def _strip_inline_code(line: str, lineno: int, violations: list[dict[str, Any]]) -> tuple[str, int]:
    """Parse balanced inline code spans (supporting multi-backtick runs) and mask their contents."""
    allow_literal_unpaired = bool(_STUDENT_NOTE_LINE_RE.match(line))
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
            if not allow_literal_unpaired:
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
    allow_native_pdf_links: bool = False,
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

    for lineno, line in enumerate(lines, start=1):
        bidi_match = _BIDI_CONTROL_RE.search(line)
        if bidi_match:
            violations.append(
                _violation(
                    "bidi_control_disallowed",
                    f"Unicode bidi control U+{ord(bidi_match.group(0)):04X} is disallowed in generated Markdown; rely on native reader text direction.",
                    line=lineno,
                )
            )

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
            # A reference destination can follow the label on the next line.
            definition_line = link_scan
            if lineno > 1 and re.fullmatch(r" {0,3}\[[^\[\]]+\]:\s*", lines[lineno - 2]):
                definition_line = lines[lineno - 2] + link_scan
            definition = _REFERENCE_URI_RE.match(definition_line)
            if definition:
                targets.append(definition.group(1))
            for target in targets:
                links.append(target)
                if _URI_SCHEME_RE.match(target):
                    if not allow_native_pdf_links:
                        violations.append(
                            _violation(
                                "custom_scheme_link_disallowed",
                                f"custom URI scheme link is disallowed in portable output: {target}",
                                line=lineno,
                                target=target,
                            )
                        )
                        continue
                    if not target.startswith(f"{native_pdf.SCHEME}://"):
                        violations.append(
                            _violation(
                                "custom_scheme_link_disallowed",
                                f"unsupported URI scheme in link: {target}",
                                line=lineno,
                                target=target,
                            )
                        )
                        continue
                    try:
                        parsed_native = native_pdf.parse_native_pdf_uri(target, strict_encoding=True)
                    except native_pdf.NativePdfError as exc:
                        violations.append(
                            _violation(
                                "invalid_native_pdf_link",
                                f"invalid native PDF link {target}: {exc.message}",
                                line=lineno,
                                target=target,
                            )
                        )
                        continue
                    if root is not None and not _is_valid_local_file(parsed_native.rel_file, root=root):
                        violations.append(
                            _violation(
                                "invalid_native_pdf_link",
                                f"native PDF target does not exist inside subject root: {target}",
                                line=lineno,
                                target=target,
                            )
                        )
                        continue
                    known_pages = _known_pdf_page_count(parsed_native.rel_file, root=root)
                    if known_pages is not None and parsed_native.page > known_pages:
                        violations.append(
                            _violation(
                                "invalid_native_pdf_link",
                                f"native PDF page {parsed_native.page} exceeds known page count {known_pages}: {target}",
                                line=lineno,
                                target=target,
                            )
                        )
                    continue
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
    allow_native_pdf_links: bool = False,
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
        allow_native_pdf_links=allow_native_pdf_links,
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
    parser.add_argument(
        "--allow-native-pdf-links",
        action="store_true",
        help="Validate opt-in study-plan-pdf:// links instead of rejecting custom schemes.",
    )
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
            allow_native_pdf_links=bool(args.allow_native_pdf_links),
        )
    except OSError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
