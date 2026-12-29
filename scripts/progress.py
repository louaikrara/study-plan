"""Revisioned progress sync, explicit undo, inline notes, and v1.1.0 migration (D15)."""
from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from scripts import markdown_lint, subject_state
except ImportError:
    import markdown_lint
    import subject_state

PROGRESS_FILENAME = "progress.json"
NOTES_ARCHIVE_FILENAME = "student-notes.md"
LEGACY_SCHEMA_VERSION = "1.1.0"
_ID = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_MOD_ID = r"[A-Za-z][A-Za-z0-9._-]*\d[A-Za-z0-9._-]*"
_BIDI_RE = re.compile(r"[\u200e\u200f\u2066-\u2069]")
_MD_TASK_RE = re.compile(r"^- \[([xX ])\] (" + _ID + r") \((\d+) min\) (.+)$")
_TXT_TASK_RE = re.compile(r"^\[([xX ])\] (" + _ID + r") \((\d+) min\) (.+)$")
_MODULE_MD_TASK_RE = re.compile(r"^- \[([xX ])\] (" + _MOD_ID + r") (.+)$")
_MODULE_TXT_TASK_RE = re.compile(r"^\[([xX ])\] (" + _MOD_ID + r") (.+)$")
_MILESTONE_MD_RE = re.compile(r"^- \[([xX ])\] (?!" + _MOD_ID + r"\s)(.+)$")
_MILESTONE_TXT_RE = re.compile(r"^\[([xX ])\] (?!" + _MOD_ID + r"\s)(.+)$")
_RAW_MD_CHECKBOX_RE = re.compile(r"^- \[[xX ]\] ")
_REV_LINE_RE = re.compile(r"^Revision: ([1-9]\d*)$")
_MD_LINK_RE = re.compile(r"^\[[^\]]*\]\([^)]*\)(\s.*)?$")
_REF_EXT_RE = re.compile(r"\.(?:md|txt|pdf|png|jpe?g|gif|bmp|webp|csv|json|tex|html?)$", re.I)
_DEFAULT_LABELS: dict[str, str] = {
    "done": "Done when",
    "help": "If stuck",
    "pacing": "Pacing",
    "answers": "Answers",
    "sources": "Sources",
    "marking_guides": "Post-attempt marking guides",
}
MISSING_FOUNDATION_PREFIXES: tuple[str, ...] = (
    "Missing foundation:",
    "Base manquante :",
    "أساس مفقود:",
)
MISSING_REFERENCE_PREFIXES: tuple[str, ...] = (
    "Missing reference:",
    "Référence manquante:",
    "مرجع مفقود:",
)
_PAGE_LOCATOR_RE = re.compile(r"^(?:pp?\.|ص\.)\s*\d+(?:\s*[–-]\s*\d+)?(?:\s*[,،].+)?$", re.I)
_EX_LOCATOR_RE = re.compile(
    r"^(?:exercises?|exercices?|exo\.?|ex\.?|warm-up|parts?|parties?|subparts?|questions?|problèmes?|problems?|q\.?|تمرين|تمارين|التمرين|مسألة|الجزء|فقرة)\s*[\d(][\dA-Za-z()–-]*(?:\s+(?:and|et|to|à|و)\s+[\dA-Za-z()–-]+)*(?:$|[:;,،—–\-\[(]|\s+[:;,،—–\-\[(])",
    re.I,
)
_HEADER_REF_RE = re.compile(
    r"(?:\.(?:md|txt|pdf|png|jpe?g|gif|bmp|webp|csv|json|tex|html?)(?=\s|$)|"
    + "|".join(re.escape(p) for p in MISSING_REFERENCE_PREFIXES)
    + r")",
    re.I,
)


def strip_missing_foundation_prefix(text: str) -> tuple[str | None, str]:
    """Return (matched_prefix, remainder) if text begins with a localized missing-foundation prefix."""
    cleaned = _BIDI_RE.sub("", text).strip()
    if cleaned.startswith("- "):
        cleaned = cleaned[2:].strip()
    cleaned = re.sub(r"^\*\*([^*]+)\*\*", r"\1", cleaned).strip()
    for prefix in MISSING_FOUNDATION_PREFIXES:
        if cleaned.startswith(prefix):
            return (prefix, cleaned[len(prefix):].strip())
    return (None, cleaned)


def is_missing_foundation_line(line: str) -> bool:
    """Return True if line is a generated localized missing-foundation callout."""
    prefix, _ = strip_missing_foundation_prefix(line)
    return prefix is not None


def _clean_text(text: str) -> str:
    return text.lstrip("\ufeff")


def _parse_revision(lines: list[str]) -> int | None:
    if len(lines) < 2:
        return None
    for line in lines[1:]:
        clean = _BIDI_RE.sub("", line).strip()
        if not clean:
            break
        match = _REV_LINE_RE.match(clean)
        if match:
            return int(match.group(1))
    return None


def _generated_prefixes(labels: dict[str, str]) -> tuple[str, ...]:
    eff = {**_DEFAULT_LABELS, **(labels or {})}
    return tuple(f"{eff[k]} — " for k in ("answers", "done", "help", "pacing"))


def _is_ref_line(body: str, *, allow_spaced_path: bool = False) -> bool:
    stripped = _BIDI_RE.sub("", body).strip()
    if not stripped:
        return True
    if stripped.startswith(MISSING_REFERENCE_PREFIXES):
        return True
    first = stripped.split(" ", 1)[0]
    if re.fullmatch(r"R\d+", first):
        return True
    if "/" in first:
        return True
    if _REF_EXT_RE.search(first):
        return True
    if re.fullmatch(r"STUDY_(?:MOCK|MARKING)_[A-Za-z0-9][A-Za-z0-9._-]*\.md", stripped):
        return True
    if allow_spaced_path and _REF_EXT_RE.search(stripped):
        return True
    return False


def _is_locator_line(body: str) -> bool:
    stripped = _BIDI_RE.sub("", body).strip()
    if not stripped:
        return True
    return bool(_PAGE_LOCATOR_RE.match(stripped) or _EX_LOCATOR_RE.match(stripped))


LIGHT_RULE_RE = re.compile(r"^-{3,}$")
MATH_UNICODE_RE = re.compile(
    r"[∑∏∫√∞≈≠≤≥±×÷·∈∉⊂⊆∪∩∀∃⇒⇔→←∂∇‖°⁄¼½¾⅓⅔α-ωΑ-Ω⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ₀-₉₊₋₌₍₎ℝℤℕℚℂ]"
)
_CODE_SPAN_HINT_RE = re.compile(
    r"(?:_|/|\\|\.(?:py|md|txt|pdf|json|sh|ps1|js|ts|ya?ml)\b|\(\)|--|==|:=|['\"]|https?:)",
    re.I,
)
_FORMULA_REL_OP_RE = re.compile(r"\s(?:=|<=|>=|!=|\+|-)\s")
_FORMULA_CONT_WORD_RE = re.compile(
    r"^(?:for|where|with|when|and|or|so|then|pour|où|avec|et|ou|حيث|مع)\s+",
)
_BARE_NOTE_PREFIXES: tuple[str, ...] = ("Note —", "Remarque —", "ملاحظة —")


def is_known_formula_span(expr: str) -> bool:
    """Return True only when a backticked span is clearly a generated Unicode or algebraic formula."""
    clean = expr.strip()
    if not clean or len(clean) < 3 or _CODE_SPAN_HINT_RE.search(clean):
        return False
    if MATH_UNICODE_RE.search(clean):
        return True
    return bool(_FORMULA_REL_OP_RE.search(clean) and any(ch.isdigit() or ch in "[]" for ch in clean))


def canonical_note_key(note: str) -> str:
    """Normalize away only known generated formula backticks and formula-adjacent periods for deduplication."""
    cleaned = " ".join(_BIDI_RE.sub("", str(note or "")).split()).strip()
    if not cleaned:
        return ""
    unwrapped_formula = False
    if "`" in cleaned and "``" not in cleaned and cleaned.count("`") % 2 == 0:
        tokens = re.split(r"`([^`]+)`", cleaned)
        parts: list[str] = []
        skip_leading_dot = False
        for idx, tok in enumerate(tokens):
            if idx % 2 == 1:
                if is_known_formula_span(tok):
                    parts.append(tok.strip())
                    unwrapped_formula = True
                    skip_leading_dot = True
                else:
                    parts.append(f"`{tok}`")
                    skip_leading_dot = False
            else:
                if skip_leading_dot and tok.lstrip().startswith("."):
                    stripped = tok.lstrip()[1:]
                    parts.append((" " + stripped.lstrip()) if stripped.strip() else "")
                else:
                    parts.append(tok)
                skip_leading_dot = False
        cleaned = " ".join("".join(parts).split()).strip()
    if unwrapped_formula or MATH_UNICODE_RE.search(cleaned) or _FORMULA_REL_OP_RE.search(cleaned):
        # Match desktop "Use `A = [[2, 1]]`. Étudier..." against mobile "Use A = [[2, 1]] Étudier...".
        cleaned = re.sub(r"\.\s+(?=\S)", " ", cleaned)
        if cleaned.endswith("."):
            cleaned = cleaned[:-1].strip()
    return cleaned


@dataclass
class _MobileTaskState:
    current: str | None = None
    mode: str = "none"  # none | head | ref | locator | note
    in_formula_block: bool = False
    seen_ref: bool = False
    seen_locator: bool = False
    seen_page_locator: bool = False

    def reset(self) -> None:
        self.current = None
        self.mode = "none"
        self.in_formula_block = False
        self.seen_ref = False
        self.seen_locator = False
        self.seen_page_locator = False

    def clear_mode(self) -> None:
        self.mode = "none"
        self.in_formula_block = False


def parse_essential_milestone_checked(text: str) -> bool | None:
    """Return True/False if a framed manual Essential milestone checkbox is present, else None."""
    lines = _clean_text(text).splitlines()
    non_empty = [_BIDI_RE.sub("", ln).strip() for ln in lines if ln.strip()]
    for pos, clean in enumerate(non_empty):
        m = _MILESTONE_MD_RE.match(clean) or _MILESTONE_TXT_RE.match(clean)
        if not m:
            continue
        if pos == 0 or not LIGHT_RULE_RE.match(non_empty[pos - 1]):
            continue
        parts = [m.group(2).strip()]
        end_pos = pos + 1
        while end_pos < len(non_empty) and not LIGHT_RULE_RE.match(non_empty[end_pos]):
            nxt = non_empty[end_pos]
            if (
                nxt.startswith("#")
                or _RAW_MD_CHECKBOX_RE.match(nxt)
                or _MILESTONE_TXT_RE.match(nxt)
                or _MODULE_TXT_TASK_RE.match(nxt)
                or _TXT_TASK_RE.match(nxt)
            ):
                break
            parts.append(nxt)
            end_pos += 1
        if end_pos >= len(non_empty) or not LIGHT_RULE_RE.match(non_empty[end_pos]):
            continue
        if "80/20" not in " ".join(parts):
            continue
        return m.group(1).strip() != ""
    return None


def join_mobile_paths(text: str) -> str:
    """Undo directory-boundary wraps without adding spaces to the locator."""
    lines: list[str] = []
    for line in text.splitlines():
        if (lines and line.startswith("    ") and lines[-1].endswith("/")
                and re.match(r"^  (?!Note — |Remarque — |ملاحظة — |Notes?:)\S", lines[-1])):
            lines[-1] += line[4:]
        else:
            lines.append(line)
    return "\n".join(lines)


def _split_combined_mobile_ref(body: str, expected: str | None = None) -> tuple[str, str] | None:
    """Split a Variant B combined 'filename · pages' line into (path, page_locator), or None."""
    stripped = _BIDI_RE.sub("", body).strip()
    if " · " not in stripped:
        return None
    left, right = stripped.rsplit(" · ", 1)
    left = left.strip()
    right = right.strip()
    if not _PAGE_LOCATOR_RE.match(right):
        return None
    if expected and left == expected:
        return (left, right)
    if _is_ref_line(left, allow_spaced_path=True):
        return (left, right)
    return None


def _mobile_reference(lines: list[str], start: int, expected: str | None) -> str | None:
    """Prefer the actual source (split or combined 'path · pages'), then a directory path over a filename-like note."""
    candidates = []
    for idx in range(start, len(lines)):
        line = lines[idx]
        if not line.startswith("  "):
            break
        if line.startswith("    "):
            continue
        body = line.strip()
        if body.startswith(("Note — ", "Remarque — ", "ملاحظة — ", "Note:", "Notes:")):
            continue
        if expected and body == expected:
            return body
        combined = _split_combined_mobile_ref(body, expected)
        if combined is not None:
            if expected and combined[0] == expected:
                return body
            candidates.append(body)
            continue
        if _is_ref_line(body, allow_spaced_path=True):
            candidates.append(body)
    return max(
        candidates,
        key=lambda body: (
            _split_combined_mobile_ref(body) is not None,
            "/" in body or body.startswith(MISSING_REFERENCE_PREFIXES),
        ),
        default=None,
    )


def source_locators(plan: dict[str, Any] | None) -> dict[str, str]:
    return {task["id"]: task["source_locator"] for task in _iter_study_plan_tasks(plan or {})
            if task.get("id") and task.get("source_locator")}


def _exported_formula_notes(exported_notes: dict[str, list[str]] | None) -> dict[str, dict[str, str]]:
    """Index mobile spellings only where rendering removed formula delimiters."""
    result: dict[str, dict[str, str]] = {}
    if isinstance(exported_notes, dict):
        for tid, originals in exported_notes.items():
            if not isinstance(originals, list):
                continue
            for original in originals:
                if isinstance(original, str) and "`" in original:
                    mobile = canonical_note_key(original)
                    if mobile.count("`") < original.count("`"):
                        result.setdefault(tid, {})[mobile] = original
    return result


def _continues_formula_note(
    previous: str, line: str, exported: dict[str, str], in_formula_block: bool
) -> bool:
    # Two-space prose can follow a short inline formula. Distinguish it
    # from a separate handwritten note using the last published text.
    if exported:
        joined = canonical_note_key(f"{previous} {line}")
        if any(mobile.startswith(joined) for mobile in exported):
            return True
    return bool(
        in_formula_block and "`" not in line
        and (line[:1].islower() or _FORMULA_CONT_WORD_RE.match(line) or MATH_UNICODE_RE.search(line))
    )


def parse_checklist_progress(
    text: str,
    *,
    labels: dict[str, str] | None = None,
    fmt: str = "auto",
    expected_sources: dict[str, str] | None = None,
    exported_notes: dict[str, list[str]] | None = None,
    mobile_locators: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Parse revision, checked IDs in order, and inline student notes from a desktop or mobile checklist."""
    eff_labels = {**_DEFAULT_LABELS, **(labels or {})}
    gen_prefixes = _generated_prefixes(eff_labels)
    cleaned = _clean_text(text)
    if fmt != "md" and any(_MODULE_TXT_TASK_RE.match(line) for line in cleaned.splitlines()):
        cleaned = join_mobile_paths(cleaned)
    lines = cleaned.splitlines()
    revision = _parse_revision(lines)

    clean_lines = [_BIDI_RE.sub("", line) for line in lines]
    detected = fmt
    use_module_re = False
    if detected == "auto":
        if any(_MD_TASK_RE.match(line) for line in clean_lines):
            detected = "md"
        elif any(_TXT_TASK_RE.match(line) for line in clean_lines):
            detected = "txt"
        elif any(_MODULE_MD_TASK_RE.match(line) for line in clean_lines):
            detected = "md"
            use_module_re = True
        elif any(_MODULE_TXT_TASK_RE.match(line) for line in clean_lines):
            detected = "txt"
            use_module_re = True
        else:
            detected = "md"
    elif detected == "md" and not any(_MD_TASK_RE.match(line) for line in clean_lines):
        use_module_re = any(_MODULE_MD_TASK_RE.match(line) for line in clean_lines)
    elif detected == "txt" and not any(_TXT_TASK_RE.match(line) for line in clean_lines):
        use_module_re = any(_MODULE_TXT_TASK_RE.match(line) for line in clean_lines)

    md_task_pat = _MODULE_MD_TASK_RE if use_module_re else _MD_TASK_RE
    txt_task_pat = _MODULE_TXT_TASK_RE if use_module_re else _TXT_TASK_RE

    task_ids: list[str] = []
    titles: dict[str, str] = {}
    checked: list[str] = []
    notes: dict[str, list[str]] = {}
    current: str | None = None

    def _add_note(task_id: str, note: str) -> None:
        note = " ".join(_BIDI_RE.sub("", note).split()).strip()
        if note:
            notes.setdefault(task_id, []).append(note)

    if detected == "md":
        in_fence = False
        fence_char = ""
        fence_len = 0
        for line in lines:
            stripped = line.lstrip()
            if stripped.startswith(("```", "~~~")):
                ch = stripped[0]
                run = len(stripped) - len(stripped.lstrip(ch))
                if not in_fence:
                    in_fence, fence_char, fence_len = True, ch, run
                elif ch == fence_char and run >= fence_len:
                    in_fence, fence_char, fence_len = False, "", 0
                continue
            if in_fence:
                continue
            tm = md_task_pat.match(_BIDI_RE.sub("", line))
            if tm:
                current = tm.group(2)
                task_ids.append(current)
                titles[current] = tm.group(3 if use_module_re else 4)
                if tm.group(1).strip():
                    checked.append(current)
                continue
            if line.startswith("#"):
                current = None
                continue
            if line.strip() == "---":
                current = None
                continue
            if _RAW_MD_CHECKBOX_RE.match(_BIDI_RE.sub("", line)):
                current = None
                continue
            if is_missing_foundation_line(line):
                current = None
                continue
            if current is None or not line.strip():
                continue
            if line.startswith("  - "):
                body = line[4:]
                note = _BIDI_RE.sub("", body)
                if is_missing_foundation_line(note):
                    continue
                if note.startswith(("Note — ", "Remarque — ", "ملاحظة — ")):
                    text = note.partition(" — ")[2]
                    # Undo only a wrapper we generated on the previous export.
                    if text.startswith("`") and isinstance(exported_notes, dict):
                        for original in exported_notes.get(current, ()):
                            if isinstance(original, str) and markdown_lint.render_student_note(original) == text:
                                text = original
                                break
                    _add_note(current, text)
                elif body.startswith(gen_prefixes):
                    continue
                elif _MD_LINK_RE.match(body.strip()):
                    continue
                else:
                    _add_note(current, body)
                continue
            note = line.strip()
            if note.startswith("- "):
                note = note[2:]
            _add_note(current, note)
    else:
        footer_headings = {eff_labels["sources"], eff_labels["marking_guides"]}
        formulas = _exported_formula_notes(exported_notes)
        st = _MobileTaskState()
        for idx, line in enumerate(lines):
            if _BIDI_RE.sub("", line).strip() in footer_headings:
                st.reset()
                continue
            tm = txt_task_pat.match(_BIDI_RE.sub("", line))
            if tm:
                st.reset()
                st.current = tm.group(2)
                reference = _mobile_reference(clean_lines, idx + 1, (expected_sources or {}).get(st.current)) if use_module_re else None
                titles[st.current] = tm.group(3 if use_module_re else 4)
                task_ids.append(st.current)
                if tm.group(1).strip():
                    checked.append(st.current)
                st.mode = "head"
                st.seen_ref = bool(use_module_re and _HEADER_REF_RE.search(titles[st.current]))
                continue
            if st.current is None or not line.strip():
                if not line.strip():
                    st.clear_mode()
                continue
            if line.startswith("    "):
                cont = _BIDI_RE.sub("", line).strip()
                if st.mode == "note" and cont:
                    bucket = notes.setdefault(st.current, [])
                    if bucket:
                        bucket[-1] = f"{bucket[-1]} {cont}".strip()
                    else:
                        bucket.append(cont)
                    st.in_formula_block = True
                elif st.mode == "head" and st.current in titles:
                    titles[st.current] = f"{titles[st.current]} {cont}".strip()
                continue
            if line.startswith("  "):
                body = line[2:]
                note = _BIDI_RE.sub("", body)
                note_stripped = note.strip()
                if is_missing_foundation_line(note):
                    st.clear_mode()
                    continue
                if note.startswith(("Note — ", "Remarque — ", "ملاحظة — ")):
                    _add_note(st.current, note.partition(" — ")[2])
                    st.mode = "note"
                    st.in_formula_block = False
                elif note_stripped in _BARE_NOTE_PREFIXES:
                    notes.setdefault(st.current, []).append("")
                    st.mode = "note"
                    st.in_formula_block = False
                elif note.startswith(("Note:", "Notes:")):
                    _add_note(st.current, note.split(":", 1)[1])
                    st.mode = "note"
                    st.in_formula_block = False
                elif note.startswith(gen_prefixes):
                    st.clear_mode()
                elif (
                    st.mode == "note"
                    and notes.get(st.current)
                    and _continues_formula_note(
                        notes[st.current][-1], note_stripped, formulas.get(st.current, {}), st.in_formula_block
                    )
                ):
                    notes[st.current][-1] = f"{notes[st.current][-1]} {note_stripped}".strip()
                    st.in_formula_block = False
                elif use_module_re:
                    if not st.seen_ref and note_stripped == reference:
                        st.seen_ref = True
                        st.mode = "ref"
                        st.in_formula_block = False
                        if _split_combined_mobile_ref(note) is not None:
                            st.seen_page_locator = True
                    elif not st.seen_locator and (
                        _is_locator_line(body)
                        or note_stripped in (mobile_locators or {}).get(st.current, ())
                    ):
                        if _PAGE_LOCATOR_RE.match(note_stripped) and not st.seen_page_locator:
                            st.seen_page_locator = True
                        else:
                            st.seen_locator = True
                        st.mode = "locator"
                        st.in_formula_block = False
                    else:
                        _add_note(st.current, body)
                        st.mode = "note"
                        st.in_formula_block = False
                elif _is_ref_line(body):
                    st.mode = "ref"
                    st.in_formula_block = False
                else:
                    _add_note(st.current, body)
                    st.mode = "note"
                    st.in_formula_block = False
                continue
            # Any other non-indented line is a section/day heading ending the block.
            st.reset()
        notes = {
            tid: [formulas.get(tid, {}).get(canonical_note_key(n), n) for n in nlist if n]
            for tid, nlist in notes.items() if any(nlist)
        }

    return {
        "format": detected,
        "revision": revision,
        "task_ids": task_ids,
        "titles": titles,
        "unchecked": [t for t in task_ids if t not in set(checked)],
        "checked": checked,
        "notes": notes,
    }


def merge_progress(
    imports: list[dict[str, Any]],
    *,
    base_checked: set[str] | list[str] | tuple[str, ...] = (),
    undo_revisions: dict[str, int] | None = None,
    confirm_conflicts: bool = False,
) -> dict[str, Any]:
    """Merge checked IDs as a positive union, applying revisioned undo rules (E14).

    A blank box is the absence of a positive check and never cancels a completion.
    ``[x]`` from ``file_rev < undo_revision`` is ignored; ``file_rev >= undo_revision``
    is a fresh completion; an unversioned ``[x]`` on an undone ID is a conflict
    unless ``confirm_conflicts`` is set.
    """
    undos = {str(k): int(v) for k, v in (undo_revisions or {}).items() if type(v) is int}
    base = {str(x) for x in base_checked if isinstance(x, str) and x.strip()}
    accepted: set[str] = set()
    stale: set[str] = set()
    conflicts_by_id: dict[str, dict[str, Any]] = {}

    for imp in imports:
        rev = imp.get("revision") if type(imp.get("revision")) is int else None
        source = str(imp.get("source") or "")
        for raw_tid in imp.get("checked") or ():
            tid = str(raw_tid).strip()
            if not tid:
                continue
            undo_rev = undos.get(tid)
            if undo_rev is None:
                accepted.add(tid)
            elif rev is None:
                if confirm_conflicts:
                    accepted.add(tid)
                else:
                    conflicts_by_id.setdefault(
                        tid,
                        {
                            "task_id": tid,
                            "reason": "unversioned_checked_undone",
                            "file_revision": None,
                            "undo_revision": undo_rev,
                            "source": source,
                            "requires_confirmation": True,
                        },
                    )
            elif rev < undo_rev:
                stale.add(tid)
            else:
                accepted.add(tid)

    stale_final = sorted(stale - accepted)
    conflicts = [
        conflicts_by_id[tid]
        for tid in sorted(conflicts_by_id)
        if tid not in accepted
    ]
    undone_not_accepted = {tid for tid in undos if tid not in accepted}
    merged = (base | accepted) - undone_not_accepted
    return {
        "merged_checked": sorted(merged),
        "accepted": sorted(accepted),
        "ignored_stale_undo": stale_final,
        "conflicts": conflicts,
    }


def _base(root: Path) -> tuple[Path, Path]:
    resolved = subject_state.resolve_subject_root(root)
    return resolved, resolved / subject_state.STATE_DIR_NAME


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _save_json(path: Path, data: Any) -> Path:
    return subject_state.atomic_write_json(path, data)


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(x).strip() for x in value if isinstance(x, str) and str(x).strip()]


def _load_optional_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = _load_json(path)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def legacy_task_labels(base: Path) -> dict[str, set[str]]:
    """Reserve old IDs even when the only surviving record is a note or checkmark."""
    labels: dict[str, set[str]] = {}
    profile = _load_optional_json(base / "student-profile.json") or {}
    tasks = _load_optional_json(base / "tasks.json") or {}
    saved = load_progress(base)
    for tid in (*_str_list(profile.get("completed")), *saved["exported_checked"],
                *saved["notes"], *saved["undo_revisions"]):
        labels.setdefault(tid, set())
    for task in (tasks.get("tasks") or []) + (profile.get("completed_records") or []):
        if isinstance(task, dict) and task.get("id"):
            bucket = labels.setdefault(str(task["id"]), set())
            if task.get("task_key"):
                bucket.add(str(task["task_key"]))
            elif task.get("title"):
                bucket.add(str(task["title"]).strip().casefold())
    for name in ("STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"):
        path = base.parent / name
        if path.is_file():
            parsed = parse_checklist_progress(path.read_text(encoding="utf-8-sig"))
            for tid, title in parsed["titles"].items():
                labels.setdefault(tid, set()).add(title.strip().casefold())
    return labels


def match_legacy_tasks(labels: dict[str, set[str]], tasks: list[dict]) -> dict[str, str]:
    """Only unambiguous, reciprocal matches can carry a legacy ID into a new plan."""
    read_counts: dict[str, int] = {}
    for task in tasks:
        if str(task.get("kind") or "").strip().casefold() == "read" and task.get("topic_id"):
            r_tid = str(task["topic_id"]).strip().casefold()
            read_counts[r_tid] = read_counts.get(r_tid, 0) + 1
    by_title: dict[str, list[str]] = {}
    for task in tasks:
        key = task.get("task_key")
        if not key:
            continue
        titles = {key, str(task.get("title") or "").strip().casefold()}
        if str(task.get("kind") or "").strip().casefold() == "read" and task.get("topic_id"):
            r_tid = str(task["topic_id"]).strip().casefold()
            if read_counts.get(r_tid) == 1:
                titles.add(f"read:{r_tid}")
        if task.get("kind") == "td_tp" and task.get("source_locator"):
            titles.add("solve " + Path(task["source_locator"]).stem.casefold())
        for title in titles:
            by_title.setdefault(title, []).append(key)
    matches: dict[str, list[str]] = {}
    for tid, titles in labels.items():
        candidates = [by_title.get(title, []) for title in titles]
        if candidates and all(len(keys) == 1 and keys == candidates[0] for keys in candidates):
            matches.setdefault(candidates[0][0], []).append(tid)
    return {key: ids[0] for key, ids in matches.items() if len(ids) == 1}


def _iter_study_plan_tasks(plan_doc: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(plan_doc, dict):
        return []
    seen_objs: set[int] = set()
    out: list[dict[str, Any]] = []
    for key in ("tasks", "optional_tasks"):
        for task in plan_doc.get(key) or ():
            if isinstance(task, dict) and id(task) not in seen_objs:
                seen_objs.add(id(task))
                out.append(task)
    for key in ("core_topics", "optional_topics"):
        for block in plan_doc.get(key) or ():
            if isinstance(block, dict):
                for task in block.get("tasks") or ():
                    if isinstance(task, dict) and id(task) not in seen_objs:
                        seen_objs.add(id(task))
                        out.append(task)
    return out


def _discover_checklist_paths(
    resolved: Path,
    base: Path,
    profile: dict[str, Any],
    *,
    md_path: Path | None = None,
    txt_path: Path | None = None,
) -> list[Path]:
    paths: list[Path] = []
    seen: set[Path] = set()

    def _add(candidate: Path) -> None:
        key = candidate.resolve(strict=False)
        if key not in seen:
            seen.add(key)
            paths.append(candidate)

    if md_path is not None:
        _add(Path(md_path))
    if txt_path is not None:
        _add(Path(txt_path))
    if md_path is not None or txt_path is not None:
        return paths

    for legacy_name in ("STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"):
        cand = resolved / legacy_name
        if cand.is_file():
            _add(cand)

    state_doc = _load_optional_json(base / "state.json") or {}
    mod_names: list[str] = []
    for raw in (profile.get("module_name"), profile.get("subject"), state_doc.get("subject_name")):
        if isinstance(raw, str) and raw.strip() and raw.strip() not in mod_names:
            mod_names.append(raw.strip())
    for mod in mod_names:
        try:
            names = subject_state.module_output_names(mod, include_report=False)
        except ValueError:
            continue
        for fname in (names["plan"], names["mobile"]):
            cand = resolved / fname
            if cand.is_file():
                _add(cand)

    try:
        reg = subject_state.ArtifactRegistry(resolved)
        for art in reg.list_artifacts(status="active"):
            loc = str(art.get("locator") or "").strip()
            if loc.endswith(subject_state.MODULE_OUTPUT_SUFFIXES["plan"]) or loc.endswith(
                subject_state.MODULE_OUTPUT_SUFFIXES["mobile"]
            ):
                cand = resolved / loc
                if cand.is_file():
                    _add(cand)
    except (OSError, ValueError):
        pass

    return paths


def saved_completed_ids(profile: dict[str, Any], plan: dict[str, Any] | None) -> set[str]:
    """Collect saved completions when no current checklist is available."""
    return _canonical_completed(profile, {"tasks": _iter_study_plan_tasks(plan)})


def reconcile_module_progress(
    root: Path,
    base: Path,
    *,
    module_names: dict[str, str] | None = None,
    profile_override: dict[str, Any] | None = None,
    study_plan: dict[str, Any] | None = None,
    explicit_completed: set[str] | None = None,
    confirm_conflicts: bool = False,
) -> dict[str, Any]:
    completed: set[str] = set(explicit_completed or ())
    notes_by_id: dict[str, list[str]] = {}
    note_keys_by_id: dict[str, dict[str, int]] = {}

    def _merge_notes(tid: str, items: Any) -> None:
        if not tid or not isinstance(items, list):
            return
        bucket = notes_by_id.setdefault(tid, [])
        key_index = note_keys_by_id.setdefault(tid, {})
        for raw in items:
            cleaned = " ".join(_BIDI_RE.sub("", str(raw)).split()).strip()
            if not cleaned:
                continue
            ckey = canonical_note_key(cleaned)
            if ckey in key_index:
                # Prefer the backtick-delimited desktop/plan form over a mobile unwrapped copy of the same note.
                existing_idx = key_index[ckey]
                if "`" in cleaned and "`" not in bucket[existing_idx]:
                    bucket[existing_idx] = cleaned
            else:
                key_index[ckey] = len(bucket)
                bucket.append(cleaned)

    prog_doc = load_progress(base)
    previous = prog_doc.get("task_id_map") or {}
    active_by_id = {task["id"]: task for task in _iter_study_plan_tasks(study_plan) if task.get("id")}
    active = list(active_by_id.values())
    labels = legacy_task_labels(base)
    matches = match_legacy_tasks(labels, active)
    ambiguous = {
        task["id"] for task in active if task["id"] in labels
        and matches.get(task.get("task_key")) != task["id"]
        and (labels[task["id"]] or previous.get(task.get("task_key")) != task["id"])
    }

    def legacy_id(tid: str) -> str:
        return f"legacy-{tid}" if tid in ambiguous else tid

    read_counts_by_tid: dict[str, int] = {}
    for task in active:
        if str(task.get("kind") or "").strip().casefold() == "read" and task.get("topic_id"):
            r_tid = str(task["topic_id"]).strip().casefold()
            read_counts_by_tid[r_tid] = read_counts_by_tid.get(r_tid, 0) + 1

    matched_ids = {
        task["id"]
        for task in active
        if previous.get(task.get("task_key")) == task["id"]
        or (
            str(task.get("kind") or "").strip().casefold() == "read"
            and read_counts_by_tid.get(str(task.get("topic_id") or "").strip().casefold()) == 1
            and previous.get(f"read:{str(task.get('topic_id') or '').strip().casefold()}") == task["id"]
        )
    }

    def saved_id(tid: str) -> str:
        return tid if tid in matched_ids else legacy_id(tid)

    profile = _load_optional_json(base / "student-profile.json") or {}
    profile.update(profile_override or {})
    tasks_doc = _load_optional_json(base / "tasks.json") or {}
    completed.update(map(legacy_id, _canonical_completed(profile, tasks_doc)))
    completed.update(saved_completed_ids({}, study_plan))
    completed.update(saved_id(tid) for tid in prog_doc["exported_checked"])
    undo_revs = {saved_id(tid): rev for tid, rev in prog_doc["undo_revisions"].items()}

    has_exported_notes = isinstance(prog_doc.get("exported_notes"), dict)
    exported_notes_by_tid: dict[str, list[str]] = {}
    if has_exported_notes:
        for tid, nlist in (prog_doc.get("exported_notes") or {}).items():
            mtid = saved_id(tid)
            if isinstance(nlist, list):
                exported_notes_by_tid.setdefault(mtid, []).extend(
                    " ".join(_BIDI_RE.sub("", str(x)).split()).strip()
                    for x in nlist
                    if str(x).strip()
                )
    saved_notes_by_tid: dict[str, list[str]] = {}
    for tid, nlist in (prog_doc.get("notes") or {}).items():
        mtid = saved_id(tid)
        if isinstance(nlist, list):
            saved_notes_by_tid.setdefault(mtid, []).extend(
                " ".join(_BIDI_RE.sub("", str(x)).split()).strip()
                for x in nlist
                if str(x).strip()
            )

    candidate_files = _discover_checklist_paths(root, base, profile) if not module_names else [
        root / "STUDY_CHECKLIST.md",
        root / "STUDY_CHECKLIST_MOBILE.txt",
        root / module_names["plan"],
        root / module_names["mobile"],
    ]
    sources = source_locators(study_plan)
    sources.update(prog_doc.get("exported_sources") or {})
    milestone_states: list[bool] = []
    on_disk_task_ids: set[str] = set()
    on_disk_checked: set[str] = set()
    per_file_notes: list[tuple[set[str], dict[str, list[str]]]] = []
    for path in candidate_files:
        if path.is_file():
            try:
                raw = path.read_text(encoding="utf-8-sig")
            except OSError:
                continue
            ms_checked = parse_essential_milestone_checked(raw)
            if ms_checked is not None:
                milestone_states.append(ms_checked)
            parsed = parse_checklist_progress(
                raw, expected_sources=sources, exported_notes=prog_doc.get("exported_notes"),
                mobile_locators=prog_doc.get("mobile_locators"),
            )
            translate = legacy_id if path.name in {"STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"} else saved_id
            file_tids = set(map(translate, parsed["task_ids"]))
            on_disk_task_ids.update(file_tids)
            on_disk_checked.update(map(translate, parsed["checked"]))
            file_note_map: dict[str, list[str]] = {}
            for tid, nlist in (parsed.get("notes") or {}).items():
                file_note_map.setdefault(translate(tid), []).extend(nlist)
            per_file_notes.append((file_tids, file_note_map))

    # Merge notes: when a prior publish recorded exported_notes, treat on-disk notes for published tasks as
    # authoritative (so in-place edits/deletions never resurrect stale pre-edit notes from progress.json).
    # During legacy upgrades (no exported_notes snapshot), preserve saved notes from tasks.json and progress.json.
    for task in active:
        _merge_notes(task["id"], task.get("notes"))
    if not has_exported_notes:
        for task in tasks_doc.get("tasks") or ():
            if isinstance(task, dict) and isinstance(task.get("id"), str):
                _merge_notes(legacy_id(task["id"].strip()), task.get("notes"))
        for mtid, nlist in saved_notes_by_tid.items():
            _merge_notes(mtid, nlist)
    for tid in sorted(on_disk_task_ids):
        present_lists = [fmap.get(tid, []) for ftids, fmap in per_file_notes if tid in ftids]
        if has_exported_notes:
            exp_keys = {canonical_note_key(n) for n in exported_notes_by_tid.get(tid, ()) if canonical_note_key(n)}
            changed_lists = [
                nlist
                for nlist in present_lists
                if {canonical_note_key(n) for n in nlist if canonical_note_key(n)} != exp_keys
            ]
            chosen_lists = changed_lists if (changed_lists and len(changed_lists) < len(present_lists)) else present_lists
        else:
            chosen_lists = present_lists
        for nlist in chosen_lists:
            _merge_notes(tid, nlist)

    if has_exported_notes:
        for mtid, nlist in saved_notes_by_tid.items():
            if mtid not in on_disk_task_ids:
                _merge_notes(mtid, nlist)
    del confirm_conflicts  # On-disk checklists are the direct source of truth on publish/upgrade.
    conflicts: list[dict[str, Any]] = []
    ignored_stale_undo: list[str] = []
    if on_disk_task_ids:
        completed = (completed - on_disk_task_ids) | on_disk_checked
    elif undo_revs:
        completed -= set(undo_revs.keys())
    return {
        "checked": completed,
        "notes": {k: v for k, v in notes_by_id.items() if v},
        "conflicts": conflicts,
        "ignored_stale_undo": ignored_stale_undo,
        "essential_milestone_checked": any(milestone_states),
        "on_disk_task_ids": sorted(on_disk_task_ids),
    }


def _task_topics(task: dict[str, Any]) -> list[str]:
    raw = task.get("topics") or task.get("topic_ids") or []
    if isinstance(raw, list) and raw:
        return _str_list(raw)
    single = task.get("topic_id")
    if isinstance(single, str) and single.strip():
        return [single.strip()]
    return []


def _normalize_undo_map(raw: Any) -> dict[str, int]:
    result: dict[str, int] = {}
    if isinstance(raw, dict):
        for tid, val in raw.items():
            if type(val) is int:
                result[str(tid)] = val
            elif isinstance(val, dict) and type(val.get("undo_revision")) is int:
                result[str(tid)] = int(val["undo_revision"])
    return result


def load_progress(base: Path) -> dict[str, Any]:
    """Load .exam-prep/progress.json, returning a normalized empty document when absent."""
    path = Path(base) / PROGRESS_FILENAME
    doc: dict[str, Any] = {
        "schema_version": subject_state.SCHEMA_VERSION,
        "exported_revision": None,
        "exported_checked": [],
        "undo_revisions": {},
        "undo_history": [],
        "notes": {},
        "conflicts": [],
        "attempt_history": [],
    }
    if not path.is_file():
        return doc
    data = _load_json(path)
    if not isinstance(data, dict):
        return doc
    doc.update(data)
    doc["schema_version"] = subject_state.SCHEMA_VERSION
    exp_rev = data.get("exported_revision")
    doc["exported_revision"] = exp_rev if type(exp_rev) is int else None
    doc["exported_checked"] = _str_list(data.get("exported_checked"))
    doc["undo_revisions"] = _normalize_undo_map(data.get("undo_revisions"))
    if not isinstance(doc.get("undo_history"), list):
        doc["undo_history"] = []
    if not isinstance(doc.get("notes"), dict):
        doc["notes"] = {}
    else:
        doc["notes"] = {
            str(k): _str_list(v) for k, v in doc["notes"].items() if isinstance(v, list)
        }
    if not isinstance(doc.get("conflicts"), list):
        doc["conflicts"] = []
    if not isinstance(doc.get("attempt_history"), list):
        doc["attempt_history"] = []
    if not isinstance(doc.get("task_id_map"), dict):
        doc["task_id_map"] = {}
    else:
        doc["task_id_map"] = {
            str(k).strip(): str(v).strip()
            for k, v in doc["task_id_map"].items()
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
        }
    return doc


def save_progress(base: Path, doc: dict[str, Any]) -> Path:
    """Atomically write progress.json with normalized undo revisions."""
    normalized = dict(doc)
    normalized["schema_version"] = subject_state.SCHEMA_VERSION
    normalized["undo_revisions"] = _normalize_undo_map(doc.get("undo_revisions"))
    return _save_json(Path(base) / PROGRESS_FILENAME, normalized)


def _records(profile: dict[str, Any]) -> list[dict[str, Any]]:
    raw = profile.get("completed_records")
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for rec in raw:
        if isinstance(rec, dict) and isinstance(rec.get("id"), str) and rec["id"].strip():
            out.append(
                {
                    "id": rec["id"].strip(),
                    "topics": _str_list(rec.get("topics") or rec.get("topic_ids")),
                    "kind": str(rec.get("kind") or ""),
                }
            )
    return out


def _canonical_completed(profile: dict[str, Any], tasks_doc: dict[str, Any]) -> set[str]:
    completed: set[str] = set(_str_list(profile.get("completed")))
    completed.update(rec["id"] for rec in _records(profile))
    for task in tasks_doc.get("tasks") or ():
        if isinstance(task, dict) and task.get("checked") is True and isinstance(task.get("id"), str):
            completed.add(task["id"].strip())
    return completed


def _topic_provided_elsewhere(
    profile: dict[str, Any],
    tasks_doc: dict[str, Any],
    completed: set[str],
    topic: str,
    *,
    exclude_tid: str,
) -> bool:
    if topic in set(_str_list(profile.get("mastered_topics"))):
        return True
    for rec in _records(profile):
        if rec["id"] != exclude_tid and rec["id"] in completed and rec.get("kind") == "learn" and topic in rec["topics"]:
            return True
    for task in tasks_doc.get("tasks") or ():
        if (
            isinstance(task, dict)
            and str(task.get("id") or "") != exclude_tid
            and task.get("checked") is True
            and str(task.get("kind") or "") == "learn"
            and topic in _task_topics(task)
        ):
            return True
    return False


def _sync_profile_archive(
    profile: dict[str, Any],
    tasks_doc: dict[str, Any],
    completed: set[str],
) -> None:
    """Keep profile.completed/records for archived (absent) tasks only; accumulate learn topics."""
    present_ids = {
        str(t["id"]).strip()
        for t in tasks_doc.get("tasks") or ()
        if isinstance(t, dict) and isinstance(t.get("id"), str)
    }
    archived_ids = completed - present_ids

    ordered_archived: list[str] = []
    for tid in _str_list(profile.get("completed")):
        if tid in archived_ids and tid not in ordered_archived:
            ordered_archived.append(tid)
    kept_records: list[dict[str, Any]] = []
    for rec in _records(profile):
        if rec["id"] in archived_ids:
            kept_records.append(rec)
            if rec["id"] not in ordered_archived:
                ordered_archived.append(rec["id"])
    for tid in sorted(archived_ids - set(ordered_archived)):
        ordered_archived.append(tid)

    # Records for present tasks are intentionally not stored here: a present task's
    # topics are learned through the task itself, and schedule duplicate-ID checks
    # reject a present ID repeated in completed state. Archiving creates the record.
    profile["completed"] = ordered_archived
    profile["completed_records"] = kept_records

    topics = _str_list(profile.get("completed_topics"))
    seen_topics = list(topics)
    additions: set[str] = set()
    for rec in kept_records:
        if rec.get("kind") == "learn":
            additions.update(rec["topics"])
    for task in tasks_doc.get("tasks") or ():
        if (
            isinstance(task, dict)
            and str(task.get("id") or "") in completed
            and str(task.get("kind") or "") == "learn"
        ):
            additions.update(_task_topics(task))
    for topic in sorted(additions):
        if topic not in seen_topics:
            seen_topics.append(topic)
    if seen_topics or "completed_topics" in profile:
        profile["completed_topics"] = seen_topics


def _ordered_completed(
    profile: dict[str, Any],
    tasks_doc: dict[str, Any],
    completed: set[str],
) -> list[str]:
    ordered: list[str] = []
    for task in tasks_doc.get("tasks") or ():
        if isinstance(task, dict):
            tid = str(task.get("id") or "").strip()
            if tid in completed and tid not in ordered:
                ordered.append(tid)
    for tid in _str_list(profile.get("completed")):
        if tid in completed and tid not in ordered:
            ordered.append(tid)
    for tid in sorted(completed - set(ordered)):
        ordered.append(tid)
    return ordered


def _write_notes_archive(base: Path, notes_by_id: dict[str, list[str]], order: list[str]) -> Path | None:
    cleaned = {tid: _str_list(v) for tid, v in notes_by_id.items() if _str_list(v)}
    if not cleaned:
        return None
    ordered_ids = [tid for tid in order if tid in cleaned]
    ordered_ids += sorted(set(cleaned) - set(ordered_ids))
    lines = ["# Student notes", ""]
    for tid in ordered_ids:
        lines.append(f"## {tid}")
        lines.append("")
        for note in cleaned[tid]:
            lines.append(f"- {note}")
        lines.append("")
    path = Path(base) / NOTES_ARCHIVE_FILENAME
    subject_state.atomic_write_text(path, "\n".join(lines))
    return path


def _merge_note_lists(existing: list[str], incoming: list[str]) -> tuple[list[str], list[str]]:
    merged = list(existing)
    added: list[str] = []
    for note in incoming:
        text = " ".join(str(note).split()).strip()
        if text and text not in merged:
            merged.append(text)
            added.append(text)
    return merged, added


def apply_import(
    root: Path,
    *,
    md_path: Path | None = None,
    txt_path: Path | None = None,
    confirm_conflicts: bool = False,
) -> dict[str, Any]:
    """Import checklists as a positive union against the last exported revision.

    Updates tasks.json checked flags and inline notes, profile archive state,
    progress.json, and a visible student-notes archive. Blocked (conflicting)
    unversioned checks on undone IDs stay undone until confirmed.
    """
    resolved, base = _base(Path(root))
    profile_path = base / "student-profile.json"
    tasks_path = base / "tasks.json"
    plan_path = base / "planning" / "study-plan.json"
    profile = _load_optional_json(profile_path)
    if profile is None:
        if profile_path.is_file():
            raise ValueError("student-profile.json must be a JSON object")
        profile = {}
    has_tasks_file = tasks_path.is_file()
    tasks_doc = _load_json(tasks_path) if has_tasks_file else None
    plan_doc = _load_optional_json(plan_path)
    if has_tasks_file and not isinstance(tasks_doc, dict):
        raise ValueError("student-profile.json and tasks.json must be JSON objects")
    if tasks_doc is None and plan_doc is None:
        raise FileNotFoundError(f"Neither tasks.json nor planning/study-plan.json found under {base}")
    if tasks_doc is None:
        tasks_doc = {"tasks": _iter_study_plan_tasks(plan_doc)}
    progress_doc = load_progress(base)
    labels = tasks_doc.get("labels") if isinstance(tasks_doc.get("labels"), dict) else {}

    import_paths = _discover_checklist_paths(
        resolved, base, profile, md_path=md_path, txt_path=txt_path
    )

    sources = source_locators(plan_doc)
    sources.update(progress_doc.get("exported_sources") or {})
    parsed_imports: list[dict[str, Any]] = []
    imported_notes: dict[str, list[str]] = {}
    for path in import_paths:
        if not path.is_file():
            raise FileNotFoundError(f"Checklist to import not found: {path}")
        parsed = parse_checklist_progress(
            path.read_text(encoding="utf-8-sig"), labels=labels, expected_sources=sources,
            exported_notes=progress_doc.get("exported_notes"),
            mobile_locators=progress_doc.get("mobile_locators"),
        )
        parsed["source"] = path.name
        parsed_imports.append(parsed)
        for tid, notes in (parsed.get("notes") or {}).items():
            bucket = imported_notes.setdefault(tid, [])
            for note in notes:
                if note not in bucket:
                    bucket.append(note)

    base_completed = _canonical_completed(profile, tasks_doc)
    if not has_tasks_file:
        base_completed.update(_str_list(progress_doc.get("exported_checked")))
    pre_records = {rec["id"]: rec for rec in _records(profile)}
    pre_tasks = {
        str(t["id"]).strip(): t
        for t in tasks_doc.get("tasks") or ()
        if isinstance(t, dict) and isinstance(t.get("id"), str)
    }
    merge_res = merge_progress(
        parsed_imports,
        base_checked=base_completed,
        undo_revisions=progress_doc["undo_revisions"],
        confirm_conflicts=confirm_conflicts,
    )
    merged_set = set(merge_res["merged_checked"])

    # Topics contributed by undone tasks are withdrawn when no other
    # completed learn task or mastered topic still provides them.
    undone_topics: dict[str, list[str]] = {}
    for tid in progress_doc["undo_revisions"]:
        if tid in merged_set:
            continue
        task = pre_tasks.get(tid)
        if task is not None and str(task.get("kind") or "") == "learn":
            undone_topics[tid] = _task_topics(task)
        elif tid in pre_records and pre_records[tid].get("kind") == "learn":
            undone_topics[tid] = list(pre_records[tid]["topics"])

    new_notes_by_task: dict[str, list[str]] = {}
    for task in tasks_doc.get("tasks") or ():
        if not isinstance(task, dict) or not isinstance(task.get("id"), str):
            continue
        tid = task["id"].strip()
        task["checked"] = tid in merged_set
        existing_notes = _str_list(task.get("notes")) if isinstance(task.get("notes"), list) else []
        merged_notes, added = _merge_note_lists(existing_notes, imported_notes.get(tid, []))
        if added:
            new_notes_by_task[tid] = added
        if merged_notes:
            task["notes"] = merged_notes
        elif "notes" in task:
            task.pop("notes", None)

    _sync_profile_archive(profile, tasks_doc, merged_set)
    if undone_topics and isinstance(profile.get("completed_topics"), list):
        remaining_topics = list(profile["completed_topics"])
        for tid, topics in undone_topics.items():
            for topic in topics:
                if topic in remaining_topics and not _topic_provided_elsewhere(
                    profile, tasks_doc, merged_set, topic, exclude_tid=tid
                ):
                    remaining_topics.remove(topic)
        profile["completed_topics"] = remaining_topics

    task_order = [
        str(t["id"]).strip()
        for t in tasks_doc.get("tasks") or ()
        if isinstance(t, dict) and isinstance(t.get("id"), str)
    ]
    canonical_ordered = _ordered_completed(profile, tasks_doc, merged_set)
    accepted_new = [
        tid for tid in task_order if tid in set(merge_res["accepted"]) and tid not in base_completed
    ]
    accepted_new += [tid for tid in canonical_ordered if tid in set(merge_res["accepted"]) and tid not in base_completed and tid not in accepted_new]

    # Notes for archived/absent task IDs are retained by stable ID in progress state.
    all_notes: dict[str, list[str]] = {
        str(k): _str_list(v) for k, v in (progress_doc.get("notes") or {}).items() if isinstance(v, list)
    }
    for tid, notes in imported_notes.items():
        merged_notes, _added = _merge_note_lists(all_notes.get(tid, []), notes)
        if merged_notes:
            all_notes[tid] = merged_notes
    for task in tasks_doc.get("tasks") or ():
        if isinstance(task, dict) and isinstance(task.get("id"), str):
            task_notes = _str_list(task.get("notes")) if isinstance(task.get("notes"), list) else []
            if task_notes:
                all_notes[task["id"].strip()] = task_notes
    progress_doc["notes"] = all_notes

    pending_conflicts = [
        c
        for c in progress_doc.get("conflicts") or []
        if isinstance(c, dict) and c.get("task_id") not in set(merge_res["accepted"])
    ]
    seen_conflicts = {(c.get("task_id"), c.get("source")) for c in pending_conflicts}
    for conflict in merge_res["conflicts"]:
        key = (conflict.get("task_id"), conflict.get("source"))
        if key not in seen_conflicts:
            pending_conflicts.append(conflict)
            seen_conflicts.add(key)
    progress_doc["conflicts"] = pending_conflicts

    display_revision = tasks_doc.get("revision") if type(tasks_doc.get("revision")) is int else None
    if display_revision is None:
        state_doc = _load_optional_json(base / "state.json") or {}
        if type(state_doc.get("output_revision")) is int and int(state_doc["output_revision"]) >= 1:
            display_revision = int(state_doc["output_revision"])
        elif type(progress_doc.get("exported_revision")) is int:
            display_revision = int(progress_doc["exported_revision"])
    progress_doc["exported_revision"] = display_revision
    progress_doc["exported_checked"] = canonical_ordered
    history = list(progress_doc.get("attempt_history") or [])
    for tid in accepted_new:
        history.append(
            {"task_id": tid, "action": "completed", "revision": display_revision, "source": "import"}
        )
    progress_doc["attempt_history"] = history

    if has_tasks_file:
        _save_json(tasks_path, tasks_doc)
    if plan_doc is not None:
        for ptask in _iter_study_plan_tasks(plan_doc):
            ptid = str(ptask.get("id") or "").strip()
            if not ptid:
                continue
            ptask["checked"] = ptid in merged_set
            if ptid in all_notes:
                ptask["notes"] = list(all_notes[ptid])
        _save_json(plan_path, plan_doc)
    if profile_path.is_file() or profile:
        _save_json(profile_path, profile)
    save_progress(base, progress_doc)
    _write_notes_archive(base, all_notes, task_order)

    return {
        "ok": True,
        "merged_checked": canonical_ordered,
        "accepted_new": accepted_new,
        "ignored_stale_undo": merge_res["ignored_stale_undo"],
        "conflicts": merge_res["conflicts"],
        "notes": new_notes_by_task,
        "exported_revision": display_revision,
        "undo_revisions": dict(progress_doc["undo_revisions"]),
    }


def undo_task(root: Path, task_id: str) -> dict[str, Any]:
    """Mark a task incomplete at a new revision without erasing exposure or attempt history."""
    tid = str(task_id).strip()
    if not tid:
        raise ValueError("task_id must be non-empty")
    _resolved, base = _base(Path(root))
    profile_path = base / "student-profile.json"
    tasks_path = base / "tasks.json"
    plan_path = base / "planning" / "study-plan.json"
    profile = _load_optional_json(profile_path) or {}
    has_tasks_file = tasks_path.is_file()
    tasks_doc = _load_json(tasks_path) if has_tasks_file else None
    plan_doc = _load_optional_json(plan_path)
    if tasks_doc is None and plan_doc is None:
        raise FileNotFoundError(f"Neither tasks.json nor planning/study-plan.json found under {base}")
    if tasks_doc is None:
        tasks_doc = {"tasks": _iter_study_plan_tasks(plan_doc)}
    progress_doc = load_progress(base)

    task_by_id = {
        str(t["id"]).strip(): t
        for t in tasks_doc.get("tasks") or ()
        if isinstance(t, dict) and isinstance(t.get("id"), str)
    }
    records = {rec["id"]: rec for rec in _records(profile)}
    task = task_by_id.get(tid)
    record = records.get(tid)
    if (
        task is None
        and record is None
        and tid not in set(_str_list(profile.get("completed")))
        and tid not in set(_str_list(progress_doc.get("exported_checked")))
    ):
        raise ValueError(f"Unknown task ID: {tid}")

    rev_candidates: list[int] = []
    if type(tasks_doc.get("revision")) is int and int(tasks_doc["revision"]) >= 1:
        rev_candidates.append(int(tasks_doc["revision"]))
    state_path = base / "state.json"
    state_doc = _load_optional_json(state_path)
    if isinstance(state_doc, dict) and type(state_doc.get("output_revision")) is int and int(state_doc["output_revision"]) >= 1:
        rev_candidates.append(int(state_doc["output_revision"]))
    if type(progress_doc.get("exported_revision")) is int and int(progress_doc["exported_revision"]) >= 1:
        rev_candidates.append(int(progress_doc["exported_revision"]))
    current_revision = max(rev_candidates) if rev_candidates else 1
    new_revision = current_revision + 1
    prev_undo = progress_doc["undo_revisions"].get(tid)
    if prev_undo is not None:
        new_revision = max(new_revision, prev_undo + 1)

    task_topics: list[str] = []
    task_kind = ""
    ref_qids: list[str] = []
    if task is not None:
        task_topics = _task_topics(task)
        task_kind = str(task.get("kind") or "")
        for ref in task.get("refs") or ():
            if isinstance(ref, dict) and isinstance(ref.get("qid"), str) and ref["qid"].strip():
                ref_qids.append(ref["qid"].strip())
        task["checked"] = False
    elif record is not None:
        task_topics = list(record["topics"])
        task_kind = str(record.get("kind") or "")
    tasks_doc["revision"] = new_revision

    # Withdraw completion from structured archive state.
    completed_before = _canonical_completed(profile, tasks_doc)
    if not has_tasks_file:
        completed_before.update(_str_list(progress_doc.get("exported_checked")))
    profile["completed"] = [x for x in _str_list(profile.get("completed")) if x != tid]
    profile["completed_records"] = [r for r in _records(profile) if r["id"] != tid]
    completed_after = (completed_before - {tid})
    tasks_doc["tasks"] = tasks_doc.get("tasks") or []
    if task_kind == "learn" and isinstance(profile.get("completed_topics"), list):
        remaining = list(profile["completed_topics"])
        for topic in task_topics:
            if topic in remaining and not _topic_provided_elsewhere(
                profile, tasks_doc, completed_after, topic, exclude_tid=tid
            ):
                remaining.remove(topic)
        profile["completed_topics"] = remaining

    # Exposure and attempt history are permanent: union exposed QIDs, never remove.
    exposed: list[str] = []
    for field in ("exposed_qids", "exposed", "seen_qids", "attempted_qids"):
        for qid in _str_list(profile.get(field)):
            if qid not in exposed:
                exposed.append(qid)
    for qid in ref_qids:
        if qid not in exposed:
            exposed.append(qid)
    profile["exposed_qids"] = exposed

    progress_doc["undo_revisions"][tid] = new_revision
    undo_history = list(progress_doc.get("undo_history") or [])
    undo_history.append(
        {"task_id": tid, "undo_revision": new_revision, "previous_revision": current_revision}
    )
    progress_doc["undo_history"] = undo_history
    history = list(progress_doc.get("attempt_history") or [])
    history.append(
        {"task_id": tid, "action": "undone", "undo_revision": new_revision, "revision": new_revision}
    )
    progress_doc["attempt_history"] = history
    progress_doc["exported_revision"] = new_revision
    progress_doc["exported_checked"] = _ordered_completed(profile, tasks_doc, completed_after)
    progress_doc["conflicts"] = [
        c for c in progress_doc.get("conflicts") or [] if not (isinstance(c, dict) and c.get("task_id") == tid)
    ]

    if has_tasks_file:
        _save_json(tasks_path, tasks_doc)
    if plan_doc is not None:
        for ptask in _iter_study_plan_tasks(plan_doc):
            if str(ptask.get("id") or "").strip() == tid:
                ptask["checked"] = False
        _save_json(plan_path, plan_doc)
    if isinstance(state_doc, dict):
        state_doc["output_revision"] = new_revision
        _save_json(state_path, state_doc)
    if profile_path.is_file() or profile:
        _save_json(profile_path, profile)
    save_progress(base, progress_doc)

    return {
        "ok": True,
        "task_id": tid,
        "undo_revision": new_revision,
        "revision": new_revision,
        "previous_revision": current_revision,
        "checked": False,
        "exposed_qids": exposed,
    }


def archive_completed_tasks(
    root: Path,
    task_ids: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Archive completed present tasks into profile completed state and remove them from tasks.json."""
    _resolved, base = _base(Path(root))
    profile_path = base / "student-profile.json"
    tasks_path = base / "tasks.json"
    profile = _load_json(profile_path)
    tasks_doc = _load_json(tasks_path)
    progress_doc = load_progress(base)

    requested = {str(x).strip() for x in task_ids or () if str(x).strip()} or None
    to_archive: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []
    for task in tasks_doc.get("tasks") or ():
        if not isinstance(task, dict):
            continue
        tid = str(task.get("id") or "").strip()
        is_completed = task.get("checked") is True or tid in set(_str_list(profile.get("completed")))
        if is_completed and (requested is None or tid in requested) and tid:
            to_archive.append(task)
        else:
            remaining.append(task)

    records = {rec["id"]: rec for rec in _records(profile)}
    for task in to_archive:
        tid = str(task["id"]).strip()
        records[tid] = {
            "id": tid,
            "topics": _task_topics(task),
            "kind": str(task.get("kind") or ""),
        }
    profile["completed_records"] = list(records.values())
    tasks_doc["tasks"] = remaining

    completed = _canonical_completed(profile, tasks_doc) | {str(t["id"]).strip() for t in to_archive}
    _sync_profile_archive(profile, tasks_doc, completed)
    # _sync drops records for IDs still present; archived IDs are now absent, so
    # restore the records created above in archive order.
    archived_order = [str(t["id"]).strip() for t in to_archive]
    restored = [records[tid] for tid in archived_order if tid in records]
    by_id = {r["id"]: r for r in _records(profile)}
    for rec in restored:
        by_id[rec["id"]] = rec
    profile["completed_records"] = list(by_id.values())
    ordered_completed = list(profile.get("completed") or [])
    for tid in archived_order:
        if tid not in ordered_completed:
            ordered_completed.append(tid)
    profile["completed"] = ordered_completed
    if any(str(t.get("kind") or "") == "learn" for t in to_archive):
        topics = _str_list(profile.get("completed_topics"))
        for task in to_archive:
            if str(task.get("kind") or "") == "learn":
                for topic in _task_topics(task):
                    if topic not in topics:
                        topics.append(topic)
        profile["completed_topics"] = topics

    progress_doc["exported_checked"] = _ordered_completed(profile, tasks_doc, completed)
    display_revision = tasks_doc.get("revision") if type(tasks_doc.get("revision")) is int else None
    if display_revision is not None:
        progress_doc["exported_revision"] = display_revision

    _save_json(tasks_path, tasks_doc)
    _save_json(profile_path, profile)
    save_progress(base, progress_doc)

    return {
        "ok": True,
        "archived": archived_order,
        "completed": list(profile.get("completed") or []),
        "completed_topics": _str_list(profile.get("completed_topics")),
        "completed_records": _records(profile),
    }


def strip_student_edits(
    text: str,
    *,
    labels: dict[str, str] | None = None,
) -> str:
    """Normalize a checklist for structural comparison: blank every checkbox and drop note lines.

    Fenced-code and other generated lines are retained so structural tampering
    (for example a fence added to STUDY_CHECKLIST.md) still fails comparison.
    """
    eff_labels = {**_DEFAULT_LABELS, **(labels or {})}
    gen_prefixes = _generated_prefixes(eff_labels)
    cleaned = _clean_text(text)
    lines = cleaned.splitlines()
    is_md = any(_MD_TASK_RE.match(line) for line in lines)
    out: list[str] = []
    current: str | None = None
    if is_md:
        in_fence = False
        fence_char = ""
        fence_len = 0
        for line in lines:
            stripped = line.lstrip()
            if stripped.startswith(("```", "~~~")):
                ch = stripped[0]
                run = len(stripped) - len(stripped.lstrip(ch))
                if not in_fence:
                    in_fence, fence_char, fence_len = True, ch, run
                elif ch == fence_char and run >= fence_len:
                    in_fence, fence_char, fence_len = False, "", 0
                out.append(line)
                continue
            if in_fence:
                out.append(line)
                continue
            tm = _MD_TASK_RE.match(line)
            if tm:
                current = tm.group(2)
                out.append(re.sub(r"^- \[[xX ]\]", "- [ ]", line, count=1))
                continue
            if line.startswith("#"):
                current = None
                out.append(line)
                continue
            if current is not None and line.strip() and line.strip() != "---":
                if line.startswith("  - "):
                    body = line[4:]
                    if body.startswith("Note — "):
                        continue
                    if body.startswith(gen_prefixes) or _MD_LINK_RE.match(body.strip()):
                        out.append(line)
                    continue
                continue
            out.append(line)
    else:
        footer_headings = {eff_labels["sources"], eff_labels["marking_guides"]}
        in_note = False
        for line in lines:
            if line in footer_headings:
                current = None
                in_note = False
                out.append(line)
                continue
            tm = _TXT_TASK_RE.match(line)
            if tm:
                current = tm.group(2)
                in_note = False
                out.append(re.sub(r"^\[[xX ]\]", "[ ]", line, count=1))
                continue
            if current is not None and line.strip():
                if line.startswith("    "):
                    if not in_note:
                        out.append(line)
                    continue
                if line.startswith("  "):
                    body = line[2:]
                    if body.startswith("Note — ") or body.startswith(("Note:", "Notes:")):
                        in_note = True
                        continue
                    if body.startswith(gen_prefixes) or _is_ref_line(body):
                        in_note = False
                        out.append(line)
                    else:
                        in_note = True
                    continue
                current = None
                in_note = False
                out.append(line)
                continue
            in_note = False
            out.append(line)
    return "\n".join(out) + ("\n" if out else "")


def write_notes_archive(
    base: Path,
    notes_by_id: dict[str, list[str]],
    order: list[str] | None = None,
) -> Path | None:
    """Write the visible .exam-prep/student-notes.md archive (public wrapper)."""
    return _write_notes_archive(Path(base), notes_by_id, list(order or []))


def archive_notes(root: Path, notes_by_id: dict[str, list[str]]) -> dict[str, Any]:
    """Merge notes into progress state and the visible archive without touching tasks.json."""
    _resolved, base = _base(Path(root))
    progress_doc = load_progress(base)
    merged_notes: dict[str, list[str]] = {
        str(k): _str_list(v) for k, v in (progress_doc.get("notes") or {}).items() if isinstance(v, list)
    }
    added: dict[str, list[str]] = {}
    for tid, notes in notes_by_id.items():
        merged, new = _merge_note_lists(merged_notes.get(tid, []), list(notes or []))
        if merged:
            merged_notes[str(tid)] = merged
        if new:
            added[str(tid)] = new
    progress_doc["notes"] = merged_notes
    save_progress(base, progress_doc)
    task_order: list[str] = []
    tasks_path = base / "tasks.json"
    if tasks_path.is_file():
        try:
            tasks_doc = _load_json(tasks_path)
        except (OSError, json.JSONDecodeError):
            tasks_doc = {}
        if isinstance(tasks_doc, dict):
            task_order = [
                str(t["id"]).strip()
                for t in tasks_doc.get("tasks") or ()
                if isinstance(t, dict) and isinstance(t.get("id"), str)
            ]
    archive_path = _write_notes_archive(base, merged_notes, task_order)
    return {
        "ok": True,
        "notes": merged_notes,
        "added": added,
        "archive": archive_path.as_posix() if archive_path else None,
    }


def _collect_state_strings(value: Any, out: list[str]) -> None:
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, list):
        for item in value:
            _collect_state_strings(item, out)
    elif isinstance(value, dict):
        for item in value.values():
            _collect_state_strings(item, out)


def migrate_v11_subject(root: Path) -> dict[str, Any]:
    """Migrate a v1.1.0 subject in place to v1.2.0 state under legacy validation mode.

    Validates everything before writing, backs up prior state and deliverables,
    never executes subject scratch scripts, preserves checked IDs, source
    hashes, mock exposure, aliases and user choices, detaches legacy generated
    deliverables from the source inventory (registering them as artifacts),
    and never invents windows or prerequisites from legacy sequential chains.
    On unsafe input nothing is written and the prior revision is retained.
    """
    resolved, base = _base(Path(root))

    def _fail(message: str) -> dict[str, Any]:
        return {"ok": False, "failure": message, "retained_prior_revision": True}

    profile_path = base / "student-profile.json"
    tasks_path = base / "tasks.json"
    inventory_path = base / "inventory.json"
    state_path = base / "state.json"
    try:
        profile = _load_json(profile_path)
        tasks_doc = _load_json(tasks_path)
    except (OSError, ValueError) as exc:
        return _fail(f"Cannot read legacy state: {exc}")
    if not isinstance(profile, dict) or not isinstance(tasks_doc, dict):
        return _fail("student-profile.json and tasks.json must be JSON objects")

    inventory_doc: dict[str, Any] = {"files": {}}
    if inventory_path.is_file():
        try:
            loaded_inv = _load_json(inventory_path)
        except (OSError, ValueError) as exc:
            return _fail(f"Cannot read inventory.json: {exc}")
        if not isinstance(loaded_inv, dict):
            return _fail("inventory.json must be a JSON object")
        inventory_doc = loaded_inv
    if not isinstance(inventory_doc.get("files"), dict):
        inventory_doc["files"] = {}

    state_doc: dict[str, Any] = {}
    if state_path.is_file():
        try:
            loaded_state = _load_json(state_path)
        except (OSError, ValueError) as exc:
            return _fail(f"Cannot read state.json: {exc}")
        if isinstance(loaded_state, dict):
            state_doc = loaded_state

    try:
        artifacts_doc = subject_state.ArtifactRegistry(resolved).load()
    except (OSError, ValueError) as exc:
        return _fail(f"Cannot read artifacts.json: {exc}")

    mocks_doc: dict[str, Any] = {}
    mocks_path = base / "mocks.json"
    if mocks_path.is_file():
        try:
            loaded_mocks = _load_json(mocks_path)
        except (OSError, ValueError):
            loaded_mocks = None
        if isinstance(loaded_mocks, dict):
            mocks_doc = loaded_mocks

    source_schema = str(profile.get("schema_version") or LEGACY_SCHEMA_VERSION)
    validation_mode_raw = str(profile.get("validation_mode") or "").strip()
    is_legacy_mode = validation_mode_raw in {"v1.1.0", "legacy_v1.1.0", "1.1.0"}
    has_v12_coords = any(
        isinstance(t, dict)
        and t.get("day") != "extra"
        and any(t.get(k) is not None for k in ("window", "start", "end"))
        for t in tasks_doc.get("tasks") or ()
    )
    if not is_legacy_mode and source_schema == "1.2.0" and has_v12_coords:
        return {
            "ok": True,
            "migrated": False,
            "already_migrated": True,
            "validation_mode": "1.2.0",
            "unverified_intervals": False,
            "schedule_rebuild_required": False,
            "checked_preserved": sorted(_canonical_completed(profile, tasks_doc)),
            "detached_generated": [],
            "registered_artifacts": [],
            "legacy_sequential_needs": [],
        }

    # Already migrated under legacy validation mode: stay idempotent, write nothing.
    progress_path = base / PROGRESS_FILENAME
    if is_legacy_mode and progress_path.is_file() and str(state_doc.get("validation_mode") or "") == "v1.1.0":
        return {
            "ok": True,
            "migrated": False,
            "already_migrated": True,
            "validation_mode": "v1.1.0",
            "unverified_intervals": True,
            "schedule_rebuild_required": True,
            "checked_preserved": _ordered_completed(
                profile, tasks_doc, _canonical_completed(profile, tasks_doc)
            ),
            "detached_generated": [],
            "registered_artifacts": [],
            "legacy_sequential_needs": [],
            "source_schema_version": source_schema,
        }

    # --- Normalize unambiguous legacy task field variants (in memory only). ---
    tasks_new = copy.deepcopy(tasks_doc)
    normalized_fields: list[str] = []
    raw_tasks = tasks_new.get("tasks")
    if not isinstance(raw_tasks, list):
        return _fail("tasks.json tasks must be a list")
    for task in raw_tasks:
        if not isinstance(task, dict):
            return _fail("tasks.json contains a non-object task")
        tid = str(task.get("id") or "")
        if type(task.get("min")) is not int:
            for alt in ("duration_min", "duration", "minutes"):
                if type(task.get(alt)) is int:
                    task["min"] = task.pop(alt)
                    normalized_fields.append(f"{tid}.min")
                    break
        if "topics" not in task and isinstance(task.get("topic"), str) and task["topic"].strip():
            task["topics"] = [task.pop("topic").strip()]
            normalized_fields.append(f"{tid}.topics")
        if not tid or type(task.get("min")) is not int or task["min"] <= 0:
            return _fail(f"Task {tid or '?'} has no usable positive duration")

    present_ids = [str(t["id"]).strip() for t in raw_tasks if isinstance(t.get("id"), str)]
    present_set = set(present_ids)

    # --- Checked IDs and inline notes from tasks, profile, and on-disk lists. ---
    checked_set: set[str] = set(_str_list(profile.get("completed")))
    checked_set.update(
        str(t["id"]).strip()
        for t in raw_tasks
        if t.get("checked") is True and isinstance(t.get("id"), str)
    )
    labels = tasks_new.get("labels") if isinstance(tasks_new.get("labels"), dict) else {}
    parsed_notes: dict[str, list[str]] = {}
    on_disk_task_ids: set[str] = set()
    on_disk_checked: set[str] = set()
    saw_on_disk = False
    for name in ("STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"):
        path = resolved / name
        if path.is_file():
            try:
                parsed = parse_checklist_progress(path.read_text(encoding="utf-8-sig"), labels=labels)
            except (OSError, UnicodeDecodeError):
                continue
            saw_on_disk = True
            on_disk_task_ids.update(parsed["task_ids"])
            on_disk_checked.update(parsed["checked"])
            for tid, notes in (parsed.get("notes") or {}).items():
                bucket = parsed_notes.setdefault(tid, [])
                for note in notes:
                    if note not in bucket:
                        bucket.append(note)
    if saw_on_disk:
        checked_set = (checked_set - on_disk_task_ids) | on_disk_checked

    # --- Flag legacy sequential needs without inferring prerequisites. ---
    sequential: list[dict[str, Any]] = []
    for idx, task in enumerate(raw_tasks):
        if idx == 0:
            continue
        needs = task.get("needs")
        prev_id = str(raw_tasks[idx - 1].get("id") or "")
        if isinstance(needs, list) and needs == [prev_id] and prev_id:
            sequential.append(
                {
                    "task_id": str(task.get("id") or ""),
                    "needs": [prev_id],
                    "dependency_provenance": "legacy_sequential_unverified",
                }
            )
            task["dependency_provenance"] = "legacy_sequential_unverified"

    # --- Legacy generated deliverables to detach from source inventory. ---
    candidates: set[str] = set()
    inv_files: dict[str, Any] = inventory_doc.get("files") or {}
    for rel in inv_files:
        if isinstance(rel, str) and subject_state.is_known_deliverable_path(rel):
            candidates.add(rel)
    for name in list(subject_state.FIXED_DELIVERABLE_KINDS) + list(subject_state.LEGACY_GENERATED_NAMES):
        if (resolved / name).is_file() or name in inv_files:
            candidates.add(name)
    for field in ("generated", "outputs", "deliverables", "artifacts"):
        found: list[str] = []
        _collect_state_strings(state_doc.get(field), found)
        for item in found:
            norm = item.strip()
            if norm and subject_state.is_known_deliverable_path(norm):
                candidates.add(norm)
    for mock in (mocks_doc.get("mocks") or {}).values() if isinstance(mocks_doc.get("mocks"), dict) else ():
        if isinstance(mock, dict):
            for key in ("mock_file", "marking_file"):
                val = mock.get(key)
                if isinstance(val, str) and val.strip():
                    candidates.add(val.strip())
    for task in raw_tasks:
        for ref_key in ("refs", "answer_refs"):
            for ref in task.get(ref_key) or ():
                if isinstance(ref, dict) and isinstance(ref.get("file"), str):
                    rel = ref["file"].strip()
                    if subject_state.is_known_deliverable_path(rel):
                        candidates.add(rel)
    detached = sorted(c for c in candidates if c in inv_files)

    registerable: list[str] = []
    for rel in detached:
        kind = Path(rel).name
        if subject_state.is_valid_deliverable_kind(kind):
            registerable.append(rel)

    existing_artifact_locs = {
        str(a.get("locator"))
        for a in (artifacts_doc.get("artifacts") or {}).values()
        if isinstance(a, dict) and a.get("status") in subject_state.ACTIVE_ARTIFACT_STATUSES
    }
    inventory_after = set(inv_files) - set(detached)
    ref_errors: list[str] = []
    for task in raw_tasks:
        tid = str(task.get("id") or "?")
        for ref_key in ("refs", "answer_refs"):
            for ref in task.get(ref_key) or ():
                if not isinstance(ref, dict) or not isinstance(ref.get("file"), str):
                    continue
                rel = ref["file"].strip()
                if not rel:
                    continue
                if rel in inventory_after or rel in existing_artifact_locs or rel in registerable:
                    if not (resolved / rel).is_file():
                        ref_errors.append(f"{tid} references missing file {rel}")
                else:
                    ref_errors.append(f"{tid} references unresolved file {rel}")
    if ref_errors:
        return _fail("Unresolved task references: " + "; ".join(sorted(set(ref_errors))))

    # --- Back up prior state and deliverables before any write. ---
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup_dir = base / "history" / f"migration-{stamp}"
    backup_state = backup_dir / "state"
    backup_root = backup_dir / "root"
    backup_state.mkdir(parents=True, exist_ok=True)
    backup_root.mkdir(parents=True, exist_ok=True)
    for name in (
        "student-profile.json",
        "tasks.json",
        "inventory.json",
        "state.json",
        "artifacts.json",
        "mocks.json",
        PROGRESS_FILENAME,
        NOTES_ARCHIVE_FILENAME,
    ):
        src = base / name
        if src.is_file():
            shutil.copy2(src, backup_state / name)
    for child in sorted(resolved.iterdir(), key=lambda p: p.name):
        if not child.is_file():
            continue
        name = child.name
        if (
            name in subject_state.FIXED_DELIVERABLE_KINDS
            or name in subject_state.LEGACY_GENERATED_NAMES
            or subject_state.MOCK_FILE_RE.match(name)
            or subject_state.MARKING_FILE_RE.match(name)
        ):
            shutil.copy2(child, backup_root / name)
    backup_rel = backup_dir.relative_to(resolved).as_posix()

    # --- Build migrated documents. ---
    profile_new = copy.deepcopy(profile)
    profile_new["schema_version"] = subject_state.SCHEMA_VERSION
    profile_new["validation_mode"] = "v1.1.0"
    profile_new["legacy_validation"] = {
        "mode": "v1.1.0",
        "source_schema_version": source_schema,
        "unverified_intervals": True,
        "schedule_rebuild_required": True,
        "migrated_at": datetime.now(timezone.utc).isoformat(),
    }
    ordered_checked = [tid for tid in present_ids if tid in checked_set]
    ordered_checked += sorted(checked_set - present_set)
    profile_new["completed"] = [tid for tid in ordered_checked if tid not in present_set]

    exposed: list[str] = []
    for field in ("exposed_qids", "exposed", "seen_qids", "attempted_qids"):
        for qid in _str_list(profile.get(field)):
            if qid not in exposed:
                exposed.append(qid)
    for task in raw_tasks:
        if task.get("checked") is True or str(task.get("id") or "") in checked_set:
            if str(task.get("kind") or "") in {"mock", "correction", "retry"}:
                for ref in task.get("refs") or ():
                    if isinstance(ref, dict) and isinstance(ref.get("qid"), str) and ref["qid"].strip():
                        qid = ref["qid"].strip()
                        if qid not in exposed:
                            exposed.append(qid)
    profile_new["exposed_qids"] = exposed

    for task in raw_tasks:
        tid = str(task.get("id") or "").strip()
        task["checked"] = tid in checked_set
        existing_notes = _str_list(task.get("notes")) if isinstance(task.get("notes"), list) else []
        merged_notes, _added = _merge_note_lists(existing_notes, parsed_notes.get(tid, []))
        if merged_notes:
            task["notes"] = merged_notes
        elif "notes" in task:
            task.pop("notes", None)
    tasks_new["legacy_validation_mode"] = "v1.1.0"

    inventory_new = copy.deepcopy(inventory_doc)
    inventory_new["schema_version"] = subject_state.SCHEMA_VERSION
    inventory_new["files"] = {
        rel: meta for rel, meta in inv_files.items() if rel not in set(detached)
    }
    inventory_new["detached_generated"] = detached

    # --- Write migrated state (inventory first so artifact registration is collision-free). ---
    _save_json(profile_path, profile_new)
    _save_json(tasks_path, tasks_new)
    if inventory_path.is_file() or detached:
        _save_json(inventory_path, inventory_new)

    registered: list[str] = []
    registry = subject_state.ArtifactRegistry(resolved)
    base_revision = tasks_new.get("revision") if type(tasks_new.get("revision")) is int else 1
    inv_entry_by_rel = {str(k): v for k, v in inv_files.items()}
    for rel in registerable:
        kind = Path(rel).name
        sha = None
        entry = inv_entry_by_rel.get(rel)
        if isinstance(entry, dict) and isinstance(entry.get("sha256"), str):
            sha = entry["sha256"]
        elif (resolved / rel).is_file():
            sha = subject_state.sha256_file(resolved / rel)
        if sha is None:
            continue
        mock_match = subject_state.MOCK_FILE_RE.match(kind) or subject_state.MARKING_FILE_RE.match(kind)
        if subject_state.MARKING_FILE_RE.match(kind):
            exposure_rule = "post_attempt_only"
        elif subject_state.MOCK_FILE_RE.match(kind):
            exposure_rule = "mock_release"
        elif kind == "STUDY_SOLUTIONS.md":
            exposure_rule = "post_attempt"
        else:
            exposure_rule = "public"
        artifact_id = f"migrated-{Path(rel).stem}"
        registry.register(
            artifact_id=artifact_id,
            kind=kind,
            revision=max(1, int(base_revision)),
            locator=rel,
            sha256=sha,
            dependencies=[],
            linked_mock_id=mock_match.group(1) if mock_match else None,
            exposure_rule=exposure_rule,
            status="active",
        )
        registered.append(rel)

    manifest = subject_state.StateManifest(resolved)
    if state_path.is_file() and state_doc:
        state_new = copy.deepcopy(state_doc)
        state_new["validation_mode"] = "v1.1.0"
        manifest.save(state_new)
    else:
        created = manifest.init(
            subject_name=str(profile_new.get("subject") or profile_new.get("subject_name") or "") or None,
            phase="migrated_v1.1.0",
        )
        created["validation_mode"] = "v1.1.0"
        manifest.save(created)

    progress_doc = load_progress(base)
    all_notes: dict[str, list[str]] = {
        str(k): _str_list(v) for k, v in (progress_doc.get("notes") or {}).items() if isinstance(v, list)
    }
    for tid, notes in parsed_notes.items():
        merged_notes, _added = _merge_note_lists(all_notes.get(tid, []), notes)
        if merged_notes:
            all_notes[tid] = merged_notes
    for task in raw_tasks:
        tid = str(task.get("id") or "").strip()
        task_notes = _str_list(task.get("notes")) if isinstance(task.get("notes"), list) else []
        if task_notes:
            all_notes[tid] = task_notes
    progress_doc["notes"] = all_notes
    progress_doc["exported_checked"] = ordered_checked
    progress_doc["exported_revision"] = (
        int(tasks_new["revision"]) if type(tasks_new.get("revision")) is int else None
    )
    history = list(progress_doc.get("attempt_history") or [])
    history.append(
        {
            "action": "migration",
            "source_schema_version": source_schema,
            "validation_mode": "v1.1.0",
        }
    )
    progress_doc["attempt_history"] = history
    save_progress(base, progress_doc)
    if all_notes:
        _write_notes_archive(base, all_notes, present_ids)

    return {
        "ok": True,
        "migrated": True,
        "backup": backup_rel,
        "source_schema_version": source_schema,
        "validation_mode": "v1.1.0",
        "unverified_intervals": True,
        "schedule_rebuild_required": True,
        "checked_preserved": ordered_checked,
        "detached_generated": detached,
        "registered_artifacts": registered,
        "legacy_sequential_needs": sequential,
        "normalized_fields": normalized_fields,
        "exposed_qids_preserved": exposed,
    }


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_import = sub.add_parser("import-progress", help="Merge checked IDs and inline notes from checklists.")
    p_import.add_argument("--root", default=None)
    p_import.add_argument("--md", default=None)
    p_import.add_argument("--txt", default=None)
    p_import.add_argument("--confirm-conflicts", action="store_true")

    p_undo = sub.add_parser("undo", help="Mark a completed task incomplete at a new revision.")
    p_undo.add_argument("--root", default=None)
    p_undo.add_argument("--task", required=True)

    p_archive = sub.add_parser("archive-completed", help="Archive completed tasks into profile state.")
    p_archive.add_argument("--root", default=None)
    p_archive.add_argument("--task", action="append", dest="tasks")

    p_migrate = sub.add_parser("migrate", help="Migrate a v1.1.0 subject to v1.2.0 legacy validation mode.")
    p_migrate.add_argument("--root", default=None)

    args = parser.parse_args(argv)
    try:
        root = subject_state.resolve_subject_root(args.root)
        if args.command == "import-progress":
            report = apply_import(
                root,
                md_path=Path(args.md) if args.md else None,
                txt_path=Path(args.txt) if args.txt else None,
                confirm_conflicts=bool(args.confirm_conflicts),
            )
        elif args.command == "undo":
            report = undo_task(root, args.task)
        elif args.command == "archive-completed":
            report = archive_completed_tasks(root, args.tasks)
        elif args.command == "migrate":
            report = migrate_v11_subject(root)
        else:  # pragma: no cover - argparse enforces choices
            report = {"ok": False, "failure": "unknown command"}
    except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError, subject_state.UnsafeRootError) as exc:
        print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
