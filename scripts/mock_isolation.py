"""Mock isolation, answer_refs enforcement, solution depth/visibility, and academic audit validation (D10, D12, D14)."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote

try:
    from scripts import subject_state
except ImportError:
    import subject_state

_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_PAGE_SPAN_RE = re.compile(r"\bpp?\.\s*(\d+)(?:\s*[\u2013-]\s*(\d+))?", re.I)
_MARKING_NAME_RE = re.compile(r"(?:^|/)STUDY_MARKING_([A-Za-z0-9][A-Za-z0-9._-]*)\.md$")
_MOCK_NAME_RE = re.compile(r"(?:^|/)STUDY_MOCK_([A-Za-z0-9][A-Za-z0-9._-]*)\.md$")
_NON_CHECKLIST_PROTECTED_DOCS: frozenset[str] = frozenset(
    {
        "STUDY_PLAN.md",
        "EXAM_PATTERNS.md",
        "STUDY_SOLUTIONS.md",
        "STUDY_HANDOFF.md",
    }
)
_STRICT_PRE_MOCK_KINDS: frozenset[str] = frozenset(
    {"learn", "practice", "practical", "review", "diagnostic"}
)
_MOCK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
PAPER_TYPES: tuple[str, ...] = (
    "authentic_historical",
    "adapted_historical",
    "composite",
    "newly_generated",
    "difficult_synthetic",
)
SYNTHETIC_PAPER_TYPES: frozenset[str] = frozenset({"newly_generated", "difficult_synthetic"})
SOLUTION_DEPTHS: tuple[str, ...] = ("economy", "balanced", "maximum")
ANSWER_VISIBILITIES: tuple[str, ...] = ("none", "hints", "hints_answers", "full")
MODEL_SETUPS: tuple[str, ...] = ("economy", "balanced", "maximum_quality", "manual")
_SOLUTION_DEPTH_ALIASES: dict[str, str] = {"max": "maximum"}
_ANSWER_VISIBILITY_ALIASES: dict[str, str] = {"hints_and_answers": "hints_answers"}
_MODEL_SETUP_ALIASES: dict[str, str] = {"max_quality": "maximum_quality"}
_ISSUE_CATEGORY_ALIASES: dict[str, str] = {
    "math_error": "mathematical_error",
    "logic_error": "logical_error",
    "generated_unverified": "generated_awaiting_verification",
}


def normalize_issue_category(value: Any) -> str:
    raw = str(value or "").strip().casefold()
    return _ISSUE_CATEGORY_ALIASES.get(raw, raw)


def normalize_solution_depth(value: Any) -> str:
    raw = str(value or "").strip().casefold()
    return _SOLUTION_DEPTH_ALIASES.get(raw, raw)


def normalize_answer_visibility(value: Any) -> str:
    raw = str(value or "").strip().casefold()
    return _ANSWER_VISIBILITY_ALIASES.get(raw, raw)


def normalize_model_setup(value: Any) -> str:
    raw = str(value or "").strip().casefold()
    return _MODEL_SETUP_ALIASES.get(raw, raw)
AUDIT_PROVENANCES: frozenset[str] = frozenset(
    {"official", "instructor_correction", "textbook", "student_note", "generated", "unknown"}
)
VERIFICATION_STATUSES: frozenset[str] = frozenset(
    {"verified", "unverified", "disputed", "awaiting_verification", "self_checked_only", "blocked"}
)
ISSUE_CATEGORIES: tuple[str, ...] = (
    "verified_correct",
    "instructor_convention",
    "mathematical_error",
    "logical_error",
    "ambiguous_statement",
    "incomplete_correction",
    "unreadable",
    "no_official_solution",
    "generated_awaiting_verification",
)
REVIEWER_DISPOSITIONS: frozenset[str] = frozenset({"accepted", "modified", "rejected", "pending"})


class MockIsolationError(ValueError):
    """Raised when mock isolation, answer_refs, solution, or audit validation fails."""

    def __init__(self, violations: list[dict[str, Any]]) -> None:
        self.violations = list(violations)
        summary = "; ".join(v.get("message", v.get("code", "mock isolation error")) for v in self.violations)
        super().__init__(summary or "Mock isolation validation failed")


def _violation(code: str, message: str, **extra: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {"code": code, "message": message}
    rec.update(extra)
    return rec


def _norm_locator(path: str) -> str:
    cleaned = path.strip()
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _flatten_qid_aliases(raw_aliases: dict[str, str] | None) -> dict[str, str]:
    """Flatten question ID alias mapping and reject cycles."""
    mapping = {str(k).strip(): str(v).strip() for k, v in (raw_aliases or {}).items() if str(k).strip()}
    if not mapping:
        return {}
    flattened: dict[str, str] = {}
    for key in mapping:
        seen = {key}
        cur = mapping[key]
        while cur in mapping:
            if cur in seen:
                raise MockIsolationError(
                    [_violation("alias_cycle", f"Question alias cycle detected involving {key!r} and {cur!r}.")]
                )
            seen.add(cur)
            cur = mapping[cur]
        flattened[key] = cur
    return flattened


def _flatten_file_aliases(
    inventory_files: dict[str, Any] | None,
    file_aliases: dict[str, str] | None,
) -> dict[str, str]:
    """Build flattened alias -> canonical file path mapping, rejecting cycles."""
    raw: dict[str, str] = {}
    for path, meta in (inventory_files or {}).items():
        if not isinstance(meta, dict):
            continue
        dup = meta.get("duplicate_of")
        if isinstance(dup, str) and dup.strip():
            raw[_norm_locator(path)] = _norm_locator(dup)
    for alias, target in (file_aliases or {}).items():
        if isinstance(alias, str) and isinstance(target, str) and alias.strip() and target.strip():
            raw[_norm_locator(alias)] = _norm_locator(target)

    flattened: dict[str, str] = {}
    for alias in raw:
        seen = {alias}
        cur = raw[alias]
        while cur in raw:
            if cur in seen:
                raise MockIsolationError(
                    [_violation("file_alias_cycle", f"File alias cycle detected involving {alias!r} and {cur!r}.")]
                )
            seen.add(cur)
            cur = raw[cur]
        flattened[alias] = cur
    return flattened


def _is_paginated_pdf(path: str, inventory_files: dict[str, Any]) -> tuple[bool, int | None]:
    """Return (is_multipage_pdf, total_pages)."""
    meta = inventory_files.get(path)
    ext = Path(path).suffix.lower()
    file_type = meta.get("file_type") if isinstance(meta, dict) else None
    is_pdf = ext == ".pdf" or file_type == "pdf"
    if not is_pdf:
        pages = meta.get("pages") if isinstance(meta, dict) and type(meta.get("pages")) is int else 1
        return False, pages if pages >= 1 else 1
    pages = meta.get("pages") if isinstance(meta, dict) and type(meta.get("pages")) is int else None
    if pages is not None and pages >= 2:
        return True, pages
    return False, pages


def _parse_span(raw_pages: Any) -> tuple[int, int] | None:
    if isinstance(raw_pages, (list, tuple)) and len(raw_pages) == 2:
        lo, hi = raw_pages
        if type(lo) is int and type(hi) is int and 1 <= lo <= hi:
            return (lo, hi)
    return None


def _spans_overlap(a: tuple[int, int] | None, b: tuple[int, int] | None) -> bool:
    """Return True if two spans overlap. None represents whole-file exposure."""
    if a is None or b is None:
        return True
    return not (a[1] < b[0] or a[0] > b[1])


def _extract_hold_source_entry(raw: Any) -> tuple[str, tuple[int, int] | None, str, bool]:
    if isinstance(raw, str):
        return _norm_locator(raw), None, "statement", False
    if isinstance(raw, dict):
        file_path = _norm_locator(str(raw.get("file") or raw.get("locator") or ""))
        span = _parse_span(raw.get("pages"))
        role = str(raw.get("role") or "statement")
        whole_file = bool(raw.get("whole_file", False))
        return file_path, span, role, whole_file
    return "", None, "statement", False


def build_hold_index(
    *,
    holds: list[dict[str, Any]] | None = None,
    inventory_files: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    file_aliases: dict[str, str] | None = None,
    strict_whole_file: bool = False,
) -> dict[str, Any]:
    """Build a canonical index of held questions, aliases, protected spans, mock IDs, and snippets."""
    inv = dict(inventory_files or {})
    prof = dict(profile or {})
    qid_aliases = _flatten_qid_aliases(prof.get("aliases"))
    canon_files = _flatten_file_aliases(inv, file_aliases)

    held_qids: set[str] = {
        str(q).strip() for q in (prof.get("held") or ()) if isinstance(q, str) and str(q).strip()
    }
    exposed_qids: set[str] = set()
    for key in ("exposed", "exposed_qids", "seen_qids", "attempted_qids"):
        for q in prof.get(key) or ():
            if isinstance(q, str) and str(q).strip():
                raw_q = str(q).strip()
                exposed_qids.add(qid_aliases.get(raw_q, raw_q))

    # Map canonical file -> list of protected span entries
    file_spans: dict[str, list[dict[str, Any]]] = {}
    # Map qid -> mock_id
    qid_to_mock: dict[str, str] = {}
    mock_ids: set[str] = set()
    mock_to_qids: dict[str, set[str]] = {}
    marking_files: dict[str, str] = {}  # filename -> mock_id
    mock_files: dict[str, str] = {}  # filename -> mock_id
    snippets: list[dict[str, str]] = []

    def _canonical_file(path: str) -> str:
        norm = _norm_locator(path)
        return canon_files.get(norm, norm)

    def _register_file_span(
        path: str,
        span: tuple[int, int] | None,
        *,
        qid: str,
        role: str,
        mock_id: str | None,
        whole_file: bool,
    ) -> None:
        if not path:
            return
        canon = _canonical_file(path)
        paginated, total_pages = _is_paginated_pdf(canon, inv)
        if not paginated:
            eff_span: tuple[int, int] | None = None
        elif whole_file:
            eff_span = None
        elif span is not None:
            eff_span = span
        elif total_pages is not None and total_pages >= 1:
            eff_span = (1, total_pages)
        else:
            eff_span = None
        file_spans.setdefault(canon, []).append(
            {
                "file": canon,
                "original_file": _norm_locator(path),
                "span": eff_span,
                "qid": qid,
                "role": role,
                "mock_id": mock_id,
                "whole_file": whole_file or (not paginated),
            }
        )

    for hold in holds or ():
        if not isinstance(hold, dict):
            continue
        qid = str(hold.get("qid") or hold.get("canonical_id") or "").strip()
        if qid:
            held_qids.add(qid)
        for alias in hold.get("aliases") or ():
            if isinstance(alias, str) and alias.strip() and qid:
                qid_aliases[alias.strip()] = qid
        mock_id = str(hold.get("mock_id")).strip() if hold.get("mock_id") else None
        if mock_id:
            mock_ids.add(mock_id)
            if qid:
                qid_to_mock[qid] = mock_id
                mock_to_qids.setdefault(mock_id, set()).add(qid)
            mf = str(hold.get("mock_file") or f"STUDY_MOCK_{mock_id}.md")
            kf = str(hold.get("marking_file") or f"STUDY_MARKING_{mock_id}.md")
            mock_files[_norm_locator(mf)] = mock_id
            marking_files[_norm_locator(kf)] = mock_id
        for src in hold.get("sources") or hold.get("locators") or ():
            fp, sp, role, wf = _extract_hold_source_entry(src)
            if fp:
                _register_file_span(
                    fp,
                    sp,
                    qid=qid,
                    role=role,
                    mock_id=mock_id,
                    whole_file=wf or bool(hold.get("whole_file", False)),
                )
        for snip_key, snip_role in (
            ("statement_snippets", "statement"),
            ("answer_snippets", "answer"),
            ("snippets", "protected"),
        ):
            for text in hold.get(snip_key) or ():
                if isinstance(text, str) and text.strip():
                    snippets.append(
                        {"text": text.strip(), "qid": qid, "mock_id": mock_id or "", "role": snip_role}
                    )

    # Re-check qid alias map has no cycles after adding per-hold aliases and held IDs are canonical
    qid_aliases = _flatten_qid_aliases(qid_aliases)
    collisions = sorted(held_qids.intersection(qid_aliases))
    if collisions:
        raise MockIsolationError(
            [_violation("held_alias_collision", f"Held canonical ID(s) also listed as aliases: {', '.join(collisions)}.")]
        )

    return {
        "inventory_files": inv,
        "held_qids": held_qids,
        "exposed_qids": exposed_qids,
        "qid_aliases": qid_aliases,
        "file_aliases": canon_files,
        "file_spans": file_spans,
        "qid_to_mock": qid_to_mock,
        "mock_ids": mock_ids,
        "mock_to_qids": mock_to_qids,
        "mock_files": mock_files,
        "marking_files": marking_files,
        "snippets": snippets,
        "strict_whole_file": bool(strict_whole_file or prof.get("strict_whole_file", False)),
    }


def _canonical_file_in_index(path: str, hold_index: dict[str, Any]) -> str:
    norm = _norm_locator(path)
    return hold_index["file_aliases"].get(norm, norm)


def _canonical_qid(qid: str, hold_index: dict[str, Any]) -> str:
    return hold_index["qid_aliases"].get(qid.strip(), qid.strip())


def _matching_marking_mock_id(path: str, hold_index: dict[str, Any]) -> str | None:
    norm = _norm_locator(path)
    if norm in hold_index["marking_files"]:
        return hold_index["marking_files"][norm]
    m = _MARKING_NAME_RE.search(norm)
    return m.group(1) if m else None


def _matching_mock_file_id(path: str, hold_index: dict[str, Any]) -> str | None:
    norm = _norm_locator(path)
    if norm in hold_index["mock_files"]:
        return hold_index["mock_files"][norm]
    m = _MOCK_NAME_RE.search(norm)
    return m.group(1) if m else None


def check_ref_exposure(
    ref: dict[str, Any],
    *,
    hold_index: dict[str, Any],
    task_kind: str,
    task_id: str = "",
    released_qids: set[str] | None = None,
    released_mocks: set[str] | None = None,
    is_answer_ref: bool = False,
) -> dict[str, Any]:
    """Check one task reference (or answer_ref) against canonical held sources, aliases, and page spans."""
    violations: list[dict[str, Any]] = []
    released_q = set(released_qids or ())
    released_m = set(released_mocks or ())
    raw_file = str(ref.get("file") or ref.get("locator") or "").strip()
    norm_file = _norm_locator(raw_file)
    canon_file = _canonical_file_in_index(norm_file, hold_index) if norm_file else ""
    prefix = f"{task_id} " if task_id else ""

    # 1. Check STUDY_MARKING_<id>.md release rules
    marking_mock = _matching_marking_mock_id(norm_file, hold_index) if norm_file else None
    if marking_mock is not None:
        if task_kind == "mock":
            violations.append(
                _violation(
                    "marking_on_mock",
                    f"{prefix}mock task must not reference marking guide {norm_file}.",
                    task_id=task_id,
                    file=norm_file,
                    mock_id=marking_mock,
                )
            )
        elif task_kind not in {"correction", "retry"}:
            violations.append(
                _violation(
                    "marking_guide_unauthorized_kind",
                    f"{prefix}{task_kind} task cannot reference marking guide {norm_file}; only a later correction or retry may.",
                    task_id=task_id,
                    file=norm_file,
                    mock_id=marking_mock,
                )
            )
        else:
            mock_qids = hold_index["mock_to_qids"].get(marking_mock, set())
            is_released = marking_mock in released_m or (bool(mock_qids) and mock_qids <= released_q)
            if not is_released:
                violations.append(
                    _violation(
                        "marking_guide_before_mock",
                        f"{prefix}references marking guide {norm_file} before mock {marking_mock} has been attempted.",
                        task_id=task_id,
                        file=norm_file,
                        mock_id=marking_mock,
                    )
                )

    # 2. Check explicit qid exposure (resolving aliases)
    raw_qid = str(ref.get("qid") or "").strip()
    if raw_qid:
        canon_qid = _canonical_qid(raw_qid, hold_index)
        if canon_qid in hold_index["held_qids"]:
            if task_kind == "mock":
                if canon_qid in released_q:
                    violations.append(
                        _violation(
                            "reused_held_question",
                            f"{prefix}reused unseen question {canon_qid}.",
                            task_id=task_id,
                            qid=canon_qid,
                        )
                    )
            elif task_kind in {"correction", "retry"}:
                if canon_qid not in released_q:
                    violations.append(
                        _violation(
                            "held_before_mock",
                            f"{prefix}exposes held question {canon_qid} before its mock.",
                            task_id=task_id,
                            qid=canon_qid,
                        )
                    )
            else:
                violations.append(
                    _violation(
                        "held_question_exposure",
                        f"{prefix}exposes held question {canon_qid}.",
                        task_id=task_id,
                        qid=canon_qid,
                    )
                )

    # 3. Check canonical file + page span overlap (even without qid!)
    held_entries = hold_index["file_spans"].get(canon_file, [])
    if held_entries:
        inv = hold_index["inventory_files"]
        paginated, total_pages = _is_paginated_pdf(canon_file, inv)
        if not paginated:
            paginated, total_pages = _is_paginated_pdf(norm_file, inv)
        ref_span = _parse_span(ref.get("pages")) if "pages" in ref and ref.get("pages") is not None else None
        has_valid_paginated_ref = (
            paginated
            and ref_span is not None
            and (total_pages is None or ref_span[1] <= total_pages)
        )

        for entry in held_entries:
            hqid = entry["qid"]
            hmock = entry["mock_id"]
            if task_kind == "mock":
                # A mock task is allowed to reference its own held statement (not a key or another mock's hold)
                if entry["role"] in {"key", "key_alias"} or is_answer_ref:
                    violations.append(
                        _violation(
                            "mock_references_key",
                            f"{prefix}mock task references protected key {norm_file}.",
                            task_id=task_id,
                            file=norm_file,
                            qid=hqid,
                        )
                    )
                continue
            if task_kind in {"correction", "retry"}:
                allowed_after_mock = (
                    (hqid and hqid in released_q)
                    or (hmock and hmock in released_m)
                )
                if allowed_after_mock:
                    continue

            if not paginated:
                violations.append(
                    _violation(
                        "non_paginated_held_file",
                        f"{prefix}references non-paginated file {norm_file} containing held item {hqid or canon_file}.",
                        task_id=task_id,
                        file=norm_file,
                        canonical_file=canon_file,
                        qid=hqid,
                    )
                )
                continue

            if ref_span is None:
                violations.append(
                    _violation(
                        "unpaged_held_ref",
                        f"{prefix}unpaged reference to {norm_file} exposes entire file containing held item {hqid or canon_file}.",
                        task_id=task_id,
                        file=norm_file,
                        canonical_file=canon_file,
                        qid=hqid,
                    )
                )
                continue

            if hold_index["strict_whole_file"] or entry["whole_file"]:
                violations.append(
                    _violation(
                        "whole_file_held_isolation",
                        f"{prefix}whole-file isolation blocks reference to {norm_file} containing held item {hqid or canon_file}.",
                        task_id=task_id,
                        file=norm_file,
                        canonical_file=canon_file,
                        qid=hqid,
                    )
                )
                continue

            if has_valid_paginated_ref and _spans_overlap(ref_span, entry["span"]):
                violations.append(
                    _violation(
                        "held_span_overlap",
                        f"{prefix}page span {list(ref_span)} in {norm_file} overlaps held span {list(entry['span']) if entry['span'] else 'all'} for {hqid or canon_file}.",
                        task_id=task_id,
                        file=norm_file,
                        canonical_file=canon_file,
                        pages=list(ref_span),
                        held_pages=list(entry["span"]) if entry["span"] else None,
                        qid=hqid,
                    )
                )

    return {"ok": not violations, "violations": violations}


def _strip_query_fragment(target: str) -> str:
    return target.split("#", 1)[0].split("?", 1)[0]


def check_documents_exposure(
    documents: dict[str, str],
    *,
    hold_index: dict[str, Any],
    allow_marking_guides: bool = False,
    allow_mock_files: bool = False,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Scan student-facing documents for bare/unpaged held links, marking links, and protected snippet leaks."""
    violations: list[dict[str, Any]] = []
    for doc_name, body in documents.items():
        if not isinstance(body, str):
            continue
        is_non_checklist = doc_name in _NON_CHECKLIST_PROTECTED_DOCS
        lines = body.splitlines()
        in_fence = False
        fence_char = ""
        fence_len = 0

        for lineno, line in enumerate(lines, start=1):
            stripped = line.lstrip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                ch = stripped[0]
                run = len(stripped) - len(stripped.lstrip(ch))
                if not in_fence:
                    in_fence = True
                    fence_char = ch
                    fence_len = run
                elif ch == fence_char and run >= fence_len:
                    in_fence = False
                    fence_char = ""
                    fence_len = 0
                continue

            # Check protected text snippets even inside fenced code blocks!
            folded_line = line.casefold()
            for snip in hold_index["snippets"]:
                needle = snip["text"].casefold()
                if needle and needle in folded_line:
                    violations.append(
                        _violation(
                            "protected_snippet_leak",
                            f"{doc_name}:{lineno} leaks protected {snip['role']} text for {snip['qid'] or snip['mock_id']}.",
                            document=doc_name,
                            line=lineno,
                            qid=snip["qid"],
                            mock_id=snip["mock_id"],
                        )
                    )

            if in_fence:
                continue

            # Inspect Markdown links
            for match in _MD_LINK_RE.finditer(line):
                raw_target = match.group(1).strip()
                if raw_target.startswith(("http://", "https://", "mailto:")):
                    continue
                decoded = unquote(_strip_query_fragment(raw_target))
                norm_target = _norm_locator(decoded)
                canon_target = _canonical_file_in_index(norm_target, hold_index)

                # STUDY_MARKING_<id>.md forbidden in non-checklist docs
                marking_mock = _matching_marking_mock_id(norm_target, hold_index)
                if marking_mock is not None and (is_non_checklist or not allow_marking_guides):
                    violations.append(
                        _violation(
                            "marking_guide_forbidden_in_doc",
                            f"{doc_name}:{lineno} links to protected marking guide {norm_target}.",
                            document=doc_name,
                            line=lineno,
                            file=norm_target,
                            mock_id=marking_mock,
                        )
                    )
                    continue

                mock_file_id = _matching_mock_file_id(norm_target, hold_index)
                if mock_file_id is not None and is_non_checklist and not allow_mock_files:
                    violations.append(
                        _violation(
                            "mock_file_forbidden_in_doc",
                            f"{doc_name}:{lineno} links to held mock paper {norm_target}.",
                            document=doc_name,
                            line=lineno,
                            file=norm_target,
                            mock_id=mock_file_id,
                        )
                    )
                    continue

                held_entries = hold_index["file_spans"].get(canon_target, [])
                if not held_entries:
                    continue

                # In STUDY_PLAN.md / EXAM_PATTERNS.md / STUDY_SOLUTIONS.md / STUDY_HANDOFF.md,
                # ANY link to a held file (or non-paginated file) exposes the whole target.
                if is_non_checklist:
                    violations.append(
                        _violation(
                            "bare_held_link",
                            f"{doc_name}:{lineno} contains link to held source {norm_target} (canonical {canon_target}).",
                            document=doc_name,
                            line=lineno,
                            file=norm_target,
                            canonical_file=canon_target,
                        )
                    )
                    continue

                # For standalone checklist docs, inspect trailing p./pp. span on multi-page PDFs only
                paginated, _ = _is_paginated_pdf(canon_target, hold_index["inventory_files"])
                trailing = line[match.end() :]
                span_match = _PAGE_SPAN_RE.search(trailing)
                if not paginated or not span_match:
                    violations.append(
                        _violation(
                            "bare_held_link",
                            f"{doc_name}:{lineno} contains bare or non-paginated link to held source {norm_target}.",
                            document=doc_name,
                            line=lineno,
                            file=norm_target,
                            canonical_file=canon_target,
                        )
                    )
                else:
                    lo = int(span_match.group(1))
                    hi = int(span_match.group(2)) if span_match.group(2) else lo
                    for entry in held_entries:
                        if hold_index["strict_whole_file"] or entry["whole_file"] or _spans_overlap((lo, hi), entry["span"]):
                            violations.append(
                                _violation(
                                    "held_span_overlap",
                                    f"{doc_name}:{lineno} page span [{lo}, {hi}] overlaps held item in {canon_target}.",
                                    document=doc_name,
                                    line=lineno,
                                    file=norm_target,
                                    canonical_file=canon_target,
                                )
                            )
                            break

            # Also detect unlinked literal mentions of STUDY_MARKING_<id>.md in non-checklist docs
            if is_non_checklist and not allow_marking_guides:
                for m_name in re.finditer(r"STUDY_MARKING_([A-Za-z0-9][A-Za-z0-9._-]*)\.md", line):
                    # Avoid double-counting if already reported via Markdown link
                    if f"({m_name.group(0)})" in line or f"({m_name.group(0)}" in line:
                        continue
                    violations.append(
                        _violation(
                            "marking_guide_forbidden_in_doc",
                            f"{doc_name}:{lineno} references protected marking guide {m_name.group(0)}.",
                            document=doc_name,
                            line=lineno,
                            file=m_name.group(0),
                            mock_id=m_name.group(1),
                        )
                    )

    result = {"ok": not violations, "violations": violations}
    if raise_on_error and violations:
        raise MockIsolationError(violations)
    return result


def _is_number(value: Any) -> bool:
    return type(value) in (int, float)


def _norm_str_list(value: Any) -> list[str]:
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if isinstance(item, str) and str(item).strip()]
    return []


def validate_mock_metadata(
    meta: dict[str, Any],
    *,
    exposed_qids: set[str] | frozenset[str] | list[str] | None = None,
    aliases: dict[str, str] | None = None,
    claimed_kind: str | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate mock paper metadata, disclosures, rubric totals, and exposed/non-separable relabeling."""
    violations: list[dict[str, Any]] = []
    relabel_reasons: list[str] = []

    if not isinstance(meta, dict):
        violations.append(_violation("invalid_mock_metadata", "Mock metadata must be a JSON object."))
        if raise_on_error:
            raise MockIsolationError(violations)
        return {"ok": False, "effective_kind": "timed_practice", "unseen": False, "relabel_reasons": [], "violations": violations}

    mock_id = str(meta.get("mock_id") or "").strip()
    if not mock_id or not _MOCK_ID_RE.match(mock_id):
        violations.append(_violation("invalid_mock_id", f"Invalid mock_id: {meta.get('mock_id')!r}."))

    paper_type = str(meta.get("paper_type") or "").strip()
    if paper_type not in PAPER_TYPES:
        violations.append(
            _violation(
                "invalid_paper_type",
                f"{mock_id or 'mock'} paper_type {paper_type!r} must be one of {', '.join(PAPER_TYPES)}.",
                mock_id=mock_id,
            )
        )

    raw_unseen = meta.get("unseen")
    if type(raw_unseen) is not bool:
        violations.append(
            _violation("invalid_unseen_flag", f"{mock_id or 'mock'} unseen must be a separate boolean.", mock_id=mock_id)
        )
        unseen = False
    else:
        unseen = raw_unseen

    provenance = _norm_str_list(meta.get("source_provenance"))
    if not provenance:
        violations.append(
            _violation("missing_source_provenance", f"{mock_id or 'mock'} requires non-empty source_provenance.", mock_id=mock_id)
        )

    if paper_type in SYNTHETIC_PAPER_TYPES and meta.get("counts_toward_historical_frequency") is True:
        violations.append(
            _violation(
                "synthetic_historical_frequency",
                f"{mock_id or 'mock'} ({paper_type}) cannot substantiate historical frequency.",
                mock_id=mock_id,
            )
        )

    target_dur = meta.get("target_duration_min")
    actual_dur = meta.get("actual_duration_min")
    if type(target_dur) is not int or target_dur <= 0:
        violations.append(
            _violation("invalid_target_duration", f"{mock_id or 'mock'} target_duration_min must be a positive integer.", mock_id=mock_id)
        )
    if type(actual_dur) is not int or actual_dur <= 0:
        violations.append(
            _violation("invalid_actual_duration", f"{mock_id or 'mock'} actual_duration_min must be a positive integer.", mock_id=mock_id)
        )

    difficulty = str(meta.get("difficulty") or "").strip()
    target_difficulty = str(meta.get("target_difficulty") or "").strip()
    if not difficulty:
        violations.append(
            _violation("missing_difficulty", f"{mock_id or 'mock'} requires difficulty.", mock_id=mock_id)
        )

    syllabus_fit = meta.get("syllabus_fit")
    has_syllabus_fit = (isinstance(syllabus_fit, str) and bool(syllabus_fit.strip())) or (
        isinstance(syllabus_fit, dict) and bool(syllabus_fit)
    )
    if not has_syllabus_fit:
        violations.append(
            _violation("missing_syllabus_fit", f"{mock_id or 'mock'} requires syllabus_fit.", mock_id=mock_id)
        )

    modifications = _norm_str_list(meta.get("modifications"))
    representativeness = str(meta.get("representativeness") or "").strip()
    disclosures = _norm_str_list(meta.get("disclosures"))
    joined_disclosures = " ".join([*disclosures, representativeness, *modifications]).casefold()

    duration_adjusted = (
        type(target_dur) is int and type(actual_dur) is int and target_dur != actual_dur
    )
    difficulty_adjusted = bool(target_difficulty and difficulty and target_difficulty.casefold() != difficulty.casefold())

    if (paper_type in {"adapted_historical", "composite"} or duration_adjusted or difficulty_adjusted) and not modifications:
        violations.append(
            _violation(
                "missing_modifications",
                f"{mock_id or 'mock'} must record modifications for adapted, composite, or adjusted papers.",
                mock_id=mock_id,
            )
        )

    if (paper_type != "authentic_historical" or duration_adjusted or difficulty_adjusted) and not representativeness:
        violations.append(
            _violation(
                "missing_representativeness",
                f"{mock_id or 'mock'} must disclose representativeness limits.",
                mock_id=mock_id,
            )
        )

    if duration_adjusted:
        has_dur_disclosure = any(
            tok in joined_disclosures for tok in ("duration", "minute", "min", "extra time", "shorter", "longer", str(actual_dur))
        ) and (str(target_dur) in joined_disclosures or "duration" in joined_disclosures or "time" in joined_disclosures)
        if not has_dur_disclosure:
            violations.append(
                _violation(
                    "missing_duration_disclosure",
                    f"{mock_id or 'mock'} duration ({actual_dur} min) differs from target ({target_dur} min) without explicit disclosure.",
                    mock_id=mock_id,
                    target_duration_min=target_dur,
                    actual_duration_min=actual_dur,
                )
            )

    if difficulty_adjusted:
        has_diff_disclosure = "difficulty" in joined_disclosures and difficulty.casefold() in joined_disclosures
        if not has_diff_disclosure:
            violations.append(
                _violation(
                    "missing_difficulty_disclosure",
                    f"{mock_id or 'mock'} difficulty ({difficulty}) differs from target ({target_difficulty}) without explicit disclosure.",
                    mock_id=mock_id,
                    target_difficulty=target_difficulty,
                    difficulty=difficulty,
                )
            )

    # Check syllabus adjustment disclosure if explicitly flagged
    syllabus_adjusted = False
    if isinstance(syllabus_fit, dict) and syllabus_fit.get("adjusted") is True:
        syllabus_adjusted = True
    elif isinstance(syllabus_fit, str) and any(
        w in syllabus_fit.casefold() for w in ("replaced", "omitted", "excluded", "adjusted")
    ):
        syllabus_adjusted = True
    if syllabus_adjusted and not any(
        w in joined_disclosures for w in ("syllabus", "excluded", "replaced", "omitted", "scope", "ch ")
    ):
        violations.append(
            _violation(
                "missing_syllabus_disclosure",
                f"{mock_id or 'mock'} adjusts syllabus fit without disclosure.",
                mock_id=mock_id,
            )
        )

    # Check rubric totals and synthetic/official rules
    rubric_total_checked = False
    rubric = meta.get("rubric")
    rubric_label = ""
    if rubric is not None:
        if not isinstance(rubric, dict):
            violations.append(_violation("invalid_rubric", f"{mock_id or 'mock'} rubric must be an object.", mock_id=mock_id))
        else:
            is_official = rubric.get("official") is True
            is_constructed = rubric.get("constructed") is True or not is_official
            if paper_type in SYNTHETIC_PAPER_TYPES and is_official:
                violations.append(
                    _violation(
                        "synthetic_official_marks",
                        f"{mock_id or 'mock'} ({paper_type}) cannot claim official marks.",
                        mock_id=mock_id,
                    )
                )
            if is_constructed:
                rubric_label = str(rubric.get("label") or "constructed rubric")
            else:
                rubric_label = "official rubric"
            total_marks = rubric.get("total_marks")
            items = rubric.get("items")
            if not _is_number(total_marks) or total_marks < 0:
                violations.append(
                    _violation("invalid_rubric_total", f"{mock_id or 'mock'} rubric total_marks must be a non-negative number.", mock_id=mock_id)
                )
            elif isinstance(items, list) and items:
                item_sum = 0.0
                valid_items = True
                for item in items:
                    if not isinstance(item, dict) or not _is_number(item.get("marks")) or item["marks"] < 0:
                        violations.append(
                            _violation("invalid_rubric_item", f"{mock_id or 'mock'} rubric items require non-negative marks.", mock_id=mock_id)
                        )
                        valid_items = False
                        continue
                    item_sum += float(item["marks"])
                if valid_items:
                    if abs(item_sum - float(total_marks)) > 1e-9:
                        violations.append(
                            _violation(
                                "rubric_total_mismatch",
                                f"{mock_id or 'mock'} rubric items sum to {item_sum:g}, expected {float(total_marks):g}.",
                                mock_id=mock_id,
                                computed_total=item_sum,
                                declared_total=total_marks,
                            )
                        )
                    else:
                        rubric_total_checked = True

    # Ensure mock and marking files are distinct
    mock_file = _norm_locator(str(meta.get("mock_file") or f"STUDY_MOCK_{mock_id or 'M01'}.md"))
    marking_file = _norm_locator(str(meta.get("marking_file") or f"STUDY_MARKING_{mock_id or 'M01'}.md"))
    if mock_file == marking_file:
        violations.append(
            _violation(
                "mock_marking_same_file",
                f"{mock_id or 'mock'} statement and marking guide must be separate files.",
                mock_id=mock_id,
            )
        )

    # Check exposure and separability -> relabel to timed_practice
    flat_aliases = _flatten_qid_aliases(aliases)
    exposed_canon = {
        flat_aliases.get(str(q).strip(), str(q).strip())
        for q in (exposed_qids or ())
        if isinstance(q, str) and str(q).strip()
    }
    qids = _norm_str_list(meta.get("question_ids"))
    hit_exposed = [
        q for q in qids if flat_aliases.get(q, q) in exposed_canon
    ]
    if meta.get("exposed") is True or hit_exposed:
        relabel_reasons.append("exposed_question")
    if meta.get("separable", True) is False:
        relabel_reasons.append("non_separable")
    if unseen is False and "exposed_question" not in relabel_reasons:
        relabel_reasons.append("previously_seen")

    effective_unseen = unseen and not relabel_reasons
    effective_kind = "timed_practice" if relabel_reasons else "mock"

    if relabel_reasons and (claimed_kind == "mock" or raw_unseen is True):
        if "exposed_question" in relabel_reasons or "non_separable" in relabel_reasons:
            violations.append(
                _violation(
                    "relabel_required_timed_practice",
                    f"{mock_id or 'mock'} must be relabeled as timed_practice ({', '.join(relabel_reasons)}).",
                    mock_id=mock_id,
                    relabel_reasons=relabel_reasons,
                    exposed_questions=hit_exposed,
                )
            )

    result: dict[str, Any] = {
        "ok": not violations,
        "mock_id": mock_id,
        "paper_type": paper_type,
        "unseen": effective_unseen,
        "effective_kind": effective_kind,
        "relabel_reasons": relabel_reasons,
        "mock_file": mock_file,
        "marking_file": marking_file,
        "rubric_label": rubric_label,
        "rubric_total_checked": rubric_total_checked,
        "disclosures": disclosures,
        "violations": violations,
    }
    if raise_on_error and violations:
        raise MockIsolationError(violations)
    return result


def validate_mock_and_marking_docs(
    *,
    mock_id: str,
    mock_text: str,
    marking_text: str,
    mock_file: str | None = None,
    marking_file: str | None = None,
    answer_snippets: list[str] | tuple[str, ...] = (),
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate that STUDY_MOCK_<id>.md and STUDY_MARKING_<id>.md remain cleanly separated."""
    violations: list[dict[str, Any]] = []
    mf = _norm_locator(mock_file or f"STUDY_MOCK_{mock_id}.md")
    kf = _norm_locator(marking_file or f"STUDY_MARKING_{mock_id}.md")
    if mf == kf:
        violations.append(_violation("mock_marking_same_file", f"{mock_id} mock and marking guide share path {mf}.", mock_id=mock_id))
    if not mock_text.strip():
        violations.append(_violation("empty_mock_doc", f"{mf} is empty.", mock_id=mock_id, file=mf))
    if not marking_text.strip():
        violations.append(_violation("empty_marking_doc", f"{kf} is empty.", mock_id=mock_id, file=kf))

    for lineno, line in enumerate(mock_text.splitlines(), start=1):
        for match in _MD_LINK_RE.finditer(line):
            target = unquote(_strip_query_fragment(match.group(1).strip()))
            if _norm_locator(target) == kf or _MARKING_NAME_RE.search(target):
                violations.append(
                    _violation(
                        "mock_links_marking_guide",
                        f"{mf}:{lineno} links to marking guide {target}.",
                        mock_id=mock_id,
                        file=mf,
                        line=lineno,
                    )
                )
        if kf in line:
            violations.append(
                _violation(
                    "mock_links_marking_guide",
                    f"{mf}:{lineno} references marking guide {kf}.",
                    mock_id=mock_id,
                    file=mf,
                    line=lineno,
                )
            )
        folded = line.casefold()
        for snip in answer_snippets:
            if isinstance(snip, str) and snip.strip() and snip.strip().casefold() in folded:
                violations.append(
                    _violation(
                        "mock_contains_answer",
                        f"{mf}:{lineno} contains protected answer text for {mock_id}.",
                        mock_id=mock_id,
                        file=mf,
                        line=lineno,
                    )
                )

    result = {"ok": not violations, "mock_id": mock_id, "mock_file": mf, "marking_file": kf, "violations": violations}
    if raise_on_error and violations:
        raise MockIsolationError(violations)
    return result


def validate_solution_config(
    solution_depth: str,
    answer_visibility: str,
    *,
    model_setup: str | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate independent solution depth x answer visibility independent of model setup."""
    violations: list[dict[str, Any]] = []
    depth = normalize_solution_depth(solution_depth)
    vis = normalize_answer_visibility(answer_visibility)
    setup = normalize_model_setup(model_setup) if model_setup is not None else None

    if depth not in SOLUTION_DEPTHS:
        violations.append(
            _violation(
                "invalid_solution_depth",
                f"solution_depth {solution_depth!r} must be one of {', '.join(SOLUTION_DEPTHS)}.",
            )
        )
    if vis not in ANSWER_VISIBILITIES:
        violations.append(
            _violation(
                "invalid_answer_visibility",
                f"answer_visibility {answer_visibility!r} must be one of {', '.join(ANSWER_VISIBILITIES)}.",
            )
        )
    if setup is not None and setup not in MODEL_SETUPS:
        violations.append(
            _violation(
                "invalid_model_setup",
                f"model_setup {model_setup!r} must be one of {', '.join(MODEL_SETUPS)}.",
            )
        )

    depth_policies = {
        "economy": "Extract prompts, methods, rubric, and existing answers; flag unverified items; escalate consequential errors.",
        "balanced": "Audit available in-scope corrections; solve core, gate, and scheduled-simulation unsolved items.",
        "maximum": "Audit all in-scope corrections and generate solutions for every in-scope unanswered item/subpart including TDs/TPs; report exceptions.",
    }
    visibility_policies = {
        "none": "Omit ordinary solutions from student-facing deliverables.",
        "hints": "Show progressive hints only; stop before final results and worked derivations.",
        "hints_answers": "Show progressive hints, final answers, and checks without full derivations.",
        "full": "Show progressive hints, reasoning, worked steps, final answer, common errors, and supported self-grading rubric.",
    }

    result = {
        "ok": not violations,
        "model_setup": setup,
        "solution_depth": depth,
        "answer_visibility": vis,
        "emit_solutions_file": vis != "none" and not violations,
        "depth_policy": depth_policies.get(depth, ""),
        "visibility_policy": visibility_policies.get(vis, ""),
        "violations": violations,
    }
    if raise_on_error and violations:
        raise MockIsolationError(violations)
    return result


def validate_solutions_coverage(
    items: list[dict[str, Any]],
    *,
    solution_depth: str,
    exceptions: list[dict[str, Any]] | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Check whether correction audits and unsolved items satisfy the selected solution depth."""
    violations: list[dict[str, Any]] = []
    depth = normalize_solution_depth(solution_depth)
    if depth not in SOLUTION_DEPTHS:
        violations.append(
            _violation("invalid_solution_depth", f"solution_depth {solution_depth!r} must be one of {', '.join(SOLUTION_DEPTHS)}.")
        )
        if raise_on_error:
            raise MockIsolationError(violations)
        return {"ok": False, "solution_depth": depth, "violations": violations}

    exc_qids = {
        str(e.get("qid") or "").strip()
        for e in (exceptions or ())
        if isinstance(e, dict) and str(e.get("qid") or "").strip() and str(e.get("reason") or "").strip()
    }

    for item in items:
        if not isinstance(item, dict):
            continue
        qid = str(item.get("qid") or "").strip()
        if qid and qid in exc_qids:
            continue
        if item.get("in_scope", True) is False:
            continue
        kind = str(item.get("kind") or "").strip().casefold()
        is_core_or_gate = bool(item.get("core") or item.get("gate") or item.get("in_simulation"))
        if depth == "economy":
            continue
        if depth == "balanced":
            if kind == "correction" and is_core_or_gate and item.get("audited") is not True:
                violations.append(
                    _violation("balanced_unaudited_correction", f"Balanced depth requires auditing core/gate correction {qid}.", qid=qid)
                )
            elif kind == "unsolved" and is_core_or_gate and item.get("solved") is not True:
                violations.append(
                    _violation("balanced_unsolved_core", f"Balanced depth requires solving core/gate item {qid}.", qid=qid)
                )
        elif depth == "maximum":
            if kind == "correction" and item.get("audited") is not True:
                violations.append(
                    _violation("maximum_unaudited_correction", f"Maximum depth requires auditing in-scope correction {qid}.", qid=qid)
                )
            elif kind == "unsolved" and item.get("solved") is not True:
                violations.append(
                    _violation("maximum_unsolved_item", f"Maximum depth requires solving in-scope item {qid}.", qid=qid)
                )

    result = {"ok": not violations, "solution_depth": depth, "exceptions_used": sorted(exc_qids), "violations": violations}
    if raise_on_error and violations:
        raise MockIsolationError(violations)
    return result


def _entry_all_text(entry: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("title", "reasoning", "final_answer", "check_summary", "disagreement", "rubric_note"):
        val = entry.get(key)
        if isinstance(val, str):
            parts.append(val)
    for key in ("hints", "worked_steps", "common_errors", "rubric"):
        val = entry.get(key)
        if isinstance(val, list):
            parts.extend(str(x) for x in val)
        elif isinstance(val, str):
            parts.append(val)
    return "\n".join(parts)


def _format_solution_badges(entry: dict[str, Any]) -> list[str]:
    badges: list[str] = []
    prov = str(entry.get("provenance") or "unknown").strip().casefold()
    ver = str(entry.get("verification_status") or "unverified").strip().casefold()
    cat = normalize_issue_category(entry.get("issue_category"))
    ver_src = str(entry.get("verification_source") or "").strip().casefold()
    independent = entry.get("independent")

    if prov == "generated":
        badges.append("Generated (not official)")
    elif prov == "official":
        badges.append("Source: official")
    elif prov == "instructor_correction":
        badges.append("Source: instructor correction")
    else:
        badges.append(f"Source: {prov}")

    if ver_src == "same_chat" or independent is False:
        badges.append("Self-check (not independently audited)")

    if ver == "disputed":
        badges.append("Disputed — do not treat as authoritative grading rule")
    elif ver != "verified" or cat == "generated_awaiting_verification":
        badges.append("Unverified — awaiting verification")
    else:
        badges.append("Verified")

    return badges


def render_study_solutions_md(
    entries: list[dict[str, Any]],
    *,
    solution_depth: str,
    answer_visibility: str,
    held_ids: set[str] | frozenset[str] | list[str] | None = None,
    aliases: dict[str, str] | None = None,
    protected_snippets: set[str] | frozenset[str] | list[str] | None = None,
    protected_locators: set[str] | frozenset[str] | list[str] | None = None,
    title: str = "Study Solutions",
    subject: str | None = None,
    exceptions: list[dict[str, Any]] | None = None,
) -> str | None:
    """Render STUDY_SOLUTIONS.md respecting independent depth/visibility and strict mock isolation."""
    cfg = validate_solution_config(solution_depth, answer_visibility, raise_on_error=True)
    if cfg["answer_visibility"] == "none":
        return None

    flat_aliases = _flatten_qid_aliases(aliases)
    held_canon = {
        flat_aliases.get(str(q).strip(), str(q).strip())
        for q in (held_ids or ())
        if isinstance(q, str) and str(q).strip()
    }
    prot_locs = {_norm_locator(str(loc)) for loc in (protected_locators or ()) if isinstance(loc, str) and loc.strip()}
    prot_snips = [str(s).strip() for s in (protected_snippets or ()) if isinstance(s, str) and str(s).strip()]

    violations: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_qid = str(entry.get("qid") or "").strip()
        canon_qid = flat_aliases.get(raw_qid, raw_qid) if raw_qid else ""
        if entry.get("is_mock") is True or entry.get("mock_id") or (canon_qid and canon_qid in held_canon):
            violations.append(
                _violation(
                    "protected_mock_in_solutions",
                    f"Protected mock item {raw_qid or entry.get('mock_id') or entry.get('task_id')} cannot appear in STUDY_SOLUTIONS.md even at Maximum depth.",
                    qid=canon_qid,
                    task_id=str(entry.get("task_id") or ""),
                )
            )
            continue
        prov = str(entry.get("provenance") or "unknown").strip().casefold()
        if prov == "generated" and entry.get("official") is True:
            violations.append(
                _violation(
                    "generated_labeled_official",
                    f"Generated solution {entry.get('task_id') or raw_qid} must never be labeled official.",
                    qid=canon_qid,
                    task_id=str(entry.get("task_id") or ""),
                )
            )
        src_loc = _norm_locator(str(entry.get("source_locator") or entry.get("locator") or ""))
        if src_loc and (src_loc in prot_locs or _MARKING_NAME_RE.search(src_loc)):
            violations.append(
                _violation(
                    "protected_locator_in_solutions",
                    f"Solution entry {entry.get('task_id') or raw_qid} references protected locator {src_loc}.",
                    file=src_loc,
                )
            )
        text_blob = _entry_all_text(entry)
        folded_blob = text_blob.casefold()
        for snip in prot_snips:
            if snip.casefold() in folded_blob:
                violations.append(
                    _violation(
                        "protected_snippet_leak",
                        f"Solution entry {entry.get('task_id') or raw_qid} leaks protected mock answer text.",
                        task_id=str(entry.get("task_id") or ""),
                    )
                )
        for m_name in _MARKING_NAME_RE.finditer(text_blob):
            violations.append(
                _violation(
                    "marking_guide_forbidden_in_doc",
                    f"Solution entry {entry.get('task_id') or raw_qid} references {m_name.group(0)}.",
                    task_id=str(entry.get("task_id") or ""),
                )
            )

    if violations:
        raise MockIsolationError(violations)

    vis = cfg["answer_visibility"]
    lines: list[str] = [
        f"# {title}",
        "",
    ]
    if subject:
        lines.append(f"Subject: {subject}")
    lines.append(f"Solution depth: {cfg['solution_depth']} | Answer visibility: {vis}")
    lines.append("Protected mock answers are excluded from this file regardless of depth or visibility.")
    lines.append("")

    for entry in entries:
        tid = str(entry.get("task_id") or entry.get("qid") or "item").strip()
        heading = str(entry.get("title") or tid).strip()
        lines.append(f"## {tid} — {heading}" if heading != tid else f"## {tid}")
        lines.append("")
        badges = _format_solution_badges(entry)
        lines.append("- " + " | ".join(badges))
        if entry.get("verification_status") == "disputed" and entry.get("disagreement"):
            lines.append(f"- Disagreement: {entry['disagreement']}")

        hints = entry.get("hints") or []
        if isinstance(hints, str):
            hints = [hints]
        if hints:
            lines.append("- Hints:")
            for h_idx, hint in enumerate(hints, start=1):
                lines.append(f"  {h_idx}. {hint}")

        if vis in {"hints_answers", "full"}:
            if entry.get("final_answer"):
                lines.append(f"- Final answer: {entry['final_answer']}")
            if entry.get("check_summary"):
                lines.append(f"- Check: {entry['check_summary']}")

        if vis == "full":
            if entry.get("reasoning"):
                lines.append(f"- Reasoning: {entry['reasoning']}")
            steps = entry.get("worked_steps") or []
            if isinstance(steps, str):
                steps = [steps]
            if steps:
                lines.append("- Worked steps:")
                for s_idx, step in enumerate(steps, start=1):
                    lines.append(f"  {s_idx}. {step}")
            errors = entry.get("common_errors") or []
            if isinstance(errors, str):
                errors = [errors]
            if errors:
                lines.append("- Common errors:")
                for err in errors:
                    lines.append(f"  - {err}")
            rubric = entry.get("rubric") or []
            if isinstance(rubric, str):
                rubric = [rubric]
            if rubric:
                lines.append("- Self-grading rubric:")
                for item in rubric:
                    lines.append(f"  - {item}")

        lines.append("")

    if exceptions:
        lines.append("## Exceptions")
        lines.append("")
        for exc_item in exceptions:
            if isinstance(exc_item, dict):
                lines.append(f"- {exc_item.get('qid', 'unknown')}: {exc_item.get('reason', 'unspecified')}")
        lines.append("")

    return "\n".join(lines)


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_audit_finding(
    finding: dict[str, Any],
    *,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate one academic audit finding with separate provenance, verification_status, and issue_category."""
    violations: list[dict[str, Any]] = []
    if not isinstance(finding, dict):
        violations.append(_violation("invalid_audit_finding", "Audit finding must be a JSON object."))
        if raise_on_error:
            raise MockIsolationError(violations)
        return {"ok": False, "violations": violations}

    prov = str(finding.get("provenance") or "").strip().casefold()
    ver = str(finding.get("verification_status") or "").strip().casefold()
    cat = normalize_issue_category(finding.get("issue_category"))

    if not prov:
        violations.append(_violation("missing_provenance", "Audit finding requires a separate provenance field."))
    elif prov not in AUDIT_PROVENANCES:
        violations.append(
            _violation(
                "invalid_provenance",
                f"provenance {prov!r} must be one of {', '.join(sorted(AUDIT_PROVENANCES))}.",
            )
        )

    if not ver:
        violations.append(
            _violation("missing_verification_status", "Audit finding requires a separate verification_status field.")
        )
    elif ver not in VERIFICATION_STATUSES:
        violations.append(
            _violation(
                "invalid_verification_status",
                f"verification_status {ver!r} must be one of {', '.join(sorted(VERIFICATION_STATUSES))}.",
            )
        )

    if not cat:
        violations.append(_violation("missing_issue_category", "Audit finding requires a separate issue_category field."))
    elif cat not in ISSUE_CATEGORIES:
        violations.append(
            _violation(
                "invalid_issue_category",
                f"issue_category {cat!r} must be one of {', '.join(ISSUE_CATEGORIES)}.",
            )
        )

    if prov == "generated" and finding.get("official") is True:
        violations.append(
            _violation("generated_labeled_official", "Generated finding must never claim official provenance.")
        )

    if cat == "generated_awaiting_verification" and ver == "verified":
        violations.append(
            _violation(
                "awaiting_cannot_be_verified",
                "Finding categorized as generated_awaiting_verification cannot carry verification_status='verified'.",
            )
        )

    if cat == "instructor_convention":
        if finding.get("is_error") is True or finding.get("replaces_convention") is True:
            violations.append(
                _violation(
                    "convention_treated_as_error",
                    "Instructor conventions must never be treated as errors.",
                )
            )
        if finding.get("preserve_convention") is False:
            violations.append(
                _violation(
                    "convention_not_preserved",
                    "Instructor conventions must be preserved even when another textbook differs.",
                )
            )

    if cat in {"mathematical_error", "logical_error"}:
        if not _has_text(finding.get("locator")):
            violations.append(
                _violation("missing_error_locator", f"{cat} requires an exact source locator.")
            )
        if not _has_text(finding.get("original_claim")):
            violations.append(
                _violation("missing_original_claim", f"{cat} requires original_claim.")
            )
        has_evidence = any(
            _has_text(finding.get(k))
            for k in ("derivation_or_counterexample", "minimal_derivation", "counterexample")
        )
        if not has_evidence:
            violations.append(
                _violation(
                    "missing_error_evidence",
                    f"{cat} requires a minimal derivation or counterexample.",
                )
            )
        if not _has_text(finding.get("corrected_response")):
            violations.append(
                _violation("missing_corrected_response", f"{cat} requires corrected_response.")
            )
        if not _has_text(finding.get("confidence")):
            violations.append(
                _violation("missing_error_confidence", f"{cat} requires confidence.")
            )
        disp = str(finding.get("reviewer_disposition") or "").strip().casefold()
        if disp not in REVIEWER_DISPOSITIONS:
            violations.append(
                _violation(
                    "missing_reviewer_disposition",
                    f"{cat} requires reviewer_disposition in {', '.join(sorted(REVIEWER_DISPOSITIONS))}.",
                )
            )

    # Consequential disputed answers require independent verification before authoritative publication
    is_disputed = ver == "disputed" or finding.get("disputed") is True
    is_consequential = finding.get("consequential") is True
    publish_authoritative = finding.get("publish", False) is True and finding.get("authoritative", True) is True
    if is_disputed and is_consequential and publish_authoritative:
        iv = finding.get("independent_verification")
        author_ctx = str(finding.get("author_context") or finding.get("worker_id") or "").strip()
        iv_ok = (
            isinstance(iv, dict)
            and iv.get("verified") is True
            and iv.get("independent") is True
            and _has_text(iv.get("verifier_context"))
            and str(iv["verifier_context"]).strip() != "same_chat"
            and (not author_ctx or str(iv["verifier_context"]).strip() != author_ctx)
        )
        if not iv_ok:
            violations.append(
                _violation(
                    "disputed_unverified_independent",
                    "Consequential disputed answer requires independent verification in a distinct context before authoritative publication.",
                )
            )

    result = {
        "ok": not violations,
        "provenance": prov,
        "verification_status": ver,
        "issue_category": cat,
        "violations": violations,
    }
    if raise_on_error and violations:
        raise MockIsolationError(violations)
    return result


def validate_correction_audit(
    correction: dict[str, Any],
    *,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate a correction audit record containing one or more separate findings."""
    violations: list[dict[str, Any]] = []
    if not isinstance(correction, dict):
        violations.append(_violation("invalid_correction_audit", "Correction audit must be a JSON object."))
        if raise_on_error:
            raise MockIsolationError(violations)
        return {"ok": False, "finding_count": 0, "violations": violations}

    findings = correction.get("findings")
    if findings is None:
        findings = [correction]
    if not isinstance(findings, list) or not findings:
        violations.append(_violation("missing_findings", "Correction audit requires at least one finding."))
        if raise_on_error:
            raise MockIsolationError(violations)
        return {"ok": False, "finding_count": 0, "violations": violations}

    qid = str(correction.get("qid") or "").strip()
    categories: list[str] = []
    for idx, finding in enumerate(findings):
        res = validate_audit_finding(finding, raise_on_error=False)
        if res.get("issue_category"):
            categories.append(res["issue_category"])
        for v in res["violations"]:
            entry = dict(v)
            entry["finding_index"] = idx
            if qid:
                entry["qid"] = qid
            violations.append(entry)

    result = {
        "ok": not violations,
        "qid": qid,
        "finding_count": len(findings),
        "categories": categories,
        "violations": violations,
    }
    if raise_on_error and violations:
        raise MockIsolationError(violations)
    return result


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _safe_within_root(root: Path, rel_posix: str) -> bool:
    try:
        base = root.resolve()
        candidate = (base / rel_posix).resolve()
        return candidate.is_relative_to(base) and candidate.is_file()
    except OSError:
        return False


def validate_answer_refs(
    answer_refs: list[dict[str, Any]] | None,
    *,
    task_kind: str,
    task_id: str = "",
    root: Path | None = None,
    inventory_files: dict[str, Any] | None = None,
    artifact_registry: subject_state.ArtifactRegistry | None = None,
    artifacts_doc: dict[str, Any] | None = None,
    hold_index: dict[str, Any] | None = None,
    released_qids: set[str] | None = None,
    released_mocks: set[str] | None = None,
    candidate_revision: int | None = None,
    answer_visibility: str | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate dedicated answer_refs against inventory, ArtifactRegistry (incl. staged candidate rev), and exposure rules."""
    violations: list[dict[str, Any]] = []
    if not answer_refs:
        return {"ok": True, "resolved": [], "violations": []}

    prefix = f"{task_id} " if task_id else ""
    if task_kind == "mock":
        violations.append(
            _violation(
                "answer_refs_forbidden_on_mock",
                f"{prefix}mock task must never carry answer_refs.",
                task_id=task_id,
            )
        )
        if raise_on_error:
            raise MockIsolationError(violations)
        return {"ok": False, "resolved": [], "violations": violations}

    inv = dict(inventory_files or {})
    if artifacts_doc is not None:
        all_artifacts = dict(artifacts_doc.get("artifacts") or {})
    elif artifact_registry is not None:
        all_artifacts = dict(artifact_registry.load().get("artifacts") or {})
    else:
        all_artifacts = {}

    eff_index = hold_index if hold_index is not None else build_hold_index(inventory_files=inv)
    vis = normalize_answer_visibility(answer_visibility) if answer_visibility is not None else None
    resolved: list[dict[str, Any]] = []

    for ref in answer_refs:
        if not isinstance(ref, dict):
            violations.append(_violation("invalid_answer_ref", f"{prefix}answer_refs entry must be an object.", task_id=task_id))
            continue
        raw_file = ref.get("file") if "file" in ref else ref.get("locator")
        if not isinstance(raw_file, str) or not raw_file.strip():
            violations.append(_violation("invalid_answer_ref_path", f"{prefix}answer_refs entry missing file locator.", task_id=task_id))
            continue
        try:
            norm_file = subject_state.normalize_rel_posix(raw_file.strip())
        except ValueError as exc:
            violations.append(_violation("invalid_answer_ref_path", f"{prefix}invalid answer_ref path {raw_file!r}: {exc}", task_id=task_id, file=raw_file))
            continue

        if vis == "none" and norm_file == "STUDY_SOLUTIONS.md":
            violations.append(
                _violation(
                    "solutions_disabled_ref",
                    f"{prefix}references STUDY_SOLUTIONS.md while answer_visibility is 'none'.",
                    task_id=task_id,
                    file=norm_file,
                )
            )
            continue

        art_id = str(ref.get("artifact_id")).strip() if ref.get("artifact_id") else None
        in_inv = norm_file in inv
        active_matches: list[dict[str, Any]] = []
        inactive_matches: list[dict[str, Any]] = []
        if art_id is not None:
            art_entry = all_artifacts.get(art_id)
            if not isinstance(art_entry, dict):
                violations.append(
                    _violation("missing_artifact_ref", f"{prefix}unknown artifact_id {art_id!r} in answer_refs.", task_id=task_id, artifact_id=art_id)
                )
                continue
            if art_entry.get("locator") != norm_file:
                violations.append(
                    _violation(
                        "artifact_locator_mismatch",
                        f"{prefix}artifact_id {art_id!r} locator {art_entry.get('locator')!r} differs from {norm_file!r}.",
                        task_id=task_id,
                        artifact_id=art_id,
                        file=norm_file,
                    )
                )
                continue
            if art_entry.get("status") in subject_state.ACTIVE_ARTIFACT_STATUSES:
                active_matches.append(art_entry)
            else:
                inactive_matches.append(art_entry)
        else:
            for entry in all_artifacts.values():
                if not isinstance(entry, dict) or entry.get("locator") != norm_file:
                    continue
                if entry.get("status") in subject_state.ACTIVE_ARTIFACT_STATUSES:
                    active_matches.append(entry)
                else:
                    inactive_matches.append(entry)

        if in_inv and active_matches:
            violations.append(
                _violation(
                    "ambiguous_answer_ref",
                    f"{prefix}answer_ref {norm_file} matches both source inventory and ArtifactRegistry.",
                    task_id=task_id,
                    file=norm_file,
                )
            )
            continue
        if len(active_matches) > 1:
            violations.append(
                _violation(
                    "ambiguous_answer_ref",
                    f"{prefix}answer_ref {norm_file} matches multiple active/staged artifacts.",
                    task_id=task_id,
                    file=norm_file,
                )
            )
            continue

        resolved_kind = ""
        resolved_entry: dict[str, Any] | None = None
        if active_matches:
            art = active_matches[0]
            if art.get("status") == "staged" and candidate_revision is not None and art.get("revision") != candidate_revision:
                violations.append(
                    _violation(
                        "stale_staged_artifact",
                        f"{prefix}staged artifact {art.get('id')} is revision {art.get('revision')}, expected candidate revision {candidate_revision}.",
                        task_id=task_id,
                        file=norm_file,
                        artifact_id=art.get("id"),
                    )
                )
                continue
            if "revision" in ref and ref["revision"] is not None and art.get("revision") != ref["revision"]:
                violations.append(
                    _violation(
                        "stale_artifact_revision",
                        f"{prefix}artifact {art.get('id')} revision {art.get('revision')} differs from requested {ref['revision']}.",
                        task_id=task_id,
                        file=norm_file,
                        artifact_id=art.get("id"),
                    )
                )
                continue
            resolved_kind = "artifact"
            resolved_entry = art
        elif in_inv:
            inv_entry = inv[norm_file]
            if not isinstance(inv_entry, dict) or inv_entry.get("status") != "indexed":
                violations.append(
                    _violation(
                        "inaccessible_answer_ref",
                        f"{prefix}source answer_ref {norm_file} is not indexed/accessible.",
                        task_id=task_id,
                        file=norm_file,
                    )
                )
                continue
            resolved_kind = "source"
            resolved_entry = inv_entry
        elif inactive_matches:
            violations.append(
                _violation(
                    "retired_artifact_ref",
                    f"{prefix}answer_ref {norm_file} refers to a retired/superseded artifact.",
                    task_id=task_id,
                    file=norm_file,
                )
            )
            continue
        else:
            violations.append(
                _violation(
                    "missing_answer_ref",
                    f"{prefix}answer_ref {norm_file} is not registered in source inventory or ArtifactRegistry.",
                    task_id=task_id,
                    file=norm_file,
                )
            )
            continue

        if root is not None and not _safe_within_root(root, norm_file):
            violations.append(
                _violation(
                    "missing_answer_file",
                    f"{prefix}answer_ref file {norm_file} does not exist inside subject root.",
                    task_id=task_id,
                    file=norm_file,
                )
            )
            continue

        # Validate PDF page bounds for source PDFs
        if resolved_kind == "source" and ("pages" in ref or norm_file.lower().endswith(".pdf")):
            pages_val = ref.get("pages")
            span = _parse_span(pages_val)
            total_pages = resolved_entry.get("pages", 0) if resolved_entry else 0
            if span is None or type(total_pages) is not int or span[1] > total_pages:
                violations.append(
                    _violation(
                        "invalid_answer_ref_pages",
                        f"{prefix}invalid page range {pages_val!r} for {norm_file}.",
                        task_id=task_id,
                        file=norm_file,
                    )
                )
                continue

        # Check exposure & marking-guide release order
        exp = check_ref_exposure(
            dict(ref, file=norm_file),
            hold_index=eff_index,
            task_kind=task_kind,
            task_id=task_id,
            released_qids=released_qids,
            released_mocks=released_mocks,
            is_answer_ref=True,
        )
        violations.extend(exp["violations"])
        if exp["ok"]:
            resolved.append(
                {
                    "file": norm_file,
                    "source_kind": resolved_kind,
                    "artifact_id": resolved_entry.get("id") if resolved_kind == "artifact" and resolved_entry else None,
                    "status": resolved_entry.get("status") if resolved_entry else None,
                    "revision": resolved_entry.get("revision") if resolved_kind == "artifact" and resolved_entry else None,
                }
            )

    result = {"ok": not violations, "resolved": resolved, "violations": violations}
    if raise_on_error and violations:
        raise MockIsolationError(violations)
    return result


def _load_optional_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def collect_holds_from_state(
    *,
    profile: dict[str, Any],
    tasks_doc: dict[str, Any] | None = None,
    mocks_doc: dict[str, Any] | None = None,
    inventory_files: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Assemble hold records and mock metadata map from profile, tasks, and optional mocks.json."""
    holds: list[dict[str, Any]] = []
    mocks_by_id: dict[str, dict[str, Any]] = {}

    for raw_hold in profile.get("holds") or ():
        if isinstance(raw_hold, dict):
            holds.append(dict(raw_hold))

    raw_mocks: list[Any] = []
    if isinstance(profile.get("mocks"), list):
        raw_mocks.extend(profile["mocks"])
    elif isinstance(profile.get("mocks"), dict):
        raw_mocks.extend(profile["mocks"].values())
    if isinstance(mocks_doc, dict):
        if isinstance(mocks_doc.get("mocks"), list):
            raw_mocks.extend(mocks_doc["mocks"])
        elif isinstance(mocks_doc.get("mocks"), dict):
            raw_mocks.extend(mocks_doc["mocks"].values())
    elif isinstance(mocks_doc, list):
        raw_mocks.extend(mocks_doc)

    for mock in raw_mocks:
        if not isinstance(mock, dict):
            continue
        mid = str(mock.get("mock_id") or "").strip()
        if mid:
            mocks_by_id[mid] = dict(mock)
        mf = str(mock.get("mock_file") or (f"STUDY_MOCK_{mid}.md" if mid else "")).strip()
        kf = str(mock.get("marking_file") or (f"STUDY_MARKING_{mid}.md" if mid else "")).strip()
        srcs: list[Any] = list(mock.get("sources") or ())
        if mf:
            srcs.append({"file": mf, "role": "statement"})
        if kf:
            srcs.append({"file": kf, "role": "key"})
        qids = _norm_str_list(mock.get("question_ids"))
        if qids:
            for q in qids:
                holds.append(
                    {
                        "qid": q,
                        "mock_id": mid or None,
                        "mock_file": mf or None,
                        "marking_file": kf or None,
                        "sources": srcs,
                        "statement_snippets": _norm_str_list(mock.get("statement_snippets")),
                        "answer_snippets": _norm_str_list(mock.get("answer_snippets")),
                        "whole_file": bool(mock.get("whole_file", False)),
                    }
                )
        elif srcs:
            holds.append(
                {
                    "qid": "",
                    "mock_id": mid or None,
                    "mock_file": mf or None,
                    "marking_file": kf or None,
                    "sources": srcs,
                    "statement_snippets": _norm_str_list(mock.get("statement_snippets")),
                    "answer_snippets": _norm_str_list(mock.get("answer_snippets")),
                    "whole_file": bool(mock.get("whole_file", False)),
                }
            )

    # Also infer held source spans from mock tasks if not already declared in holds/mocks
    inv = dict(inventory_files or {})
    if isinstance(tasks_doc, dict):
        for task in tasks_doc.get("tasks") or ():
            if not isinstance(task, dict) or task.get("kind") != "mock":
                continue
            mid = str(task.get("mock_id") or "").strip() or None
            for ref in task.get("refs") or ():
                if not isinstance(ref, dict):
                    continue
                fp = _norm_locator(str(ref.get("file") or ""))
                qid = str(ref.get("qid") or "").strip()
                if not fp:
                    continue
                src_entry: dict[str, Any] = {"file": fp, "role": "statement"}
                if "pages" in ref and ref["pages"] is not None:
                    src_entry["pages"] = ref["pages"]
                elif fp in inv and _is_paginated_pdf(fp, inv)[0]:
                    src_entry["whole_file"] = True
                holds.append({"qid": qid, "mock_id": mid, "sources": [src_entry]})

    return holds, mocks_by_id


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_exp = sub.add_parser("check-exposure", help="Validate exposure across student-facing outputs and task refs.")
    p_exp.add_argument("--root", default=None)
    p_exp.add_argument("--strict-whole-file", action="store_true")
    p_exp.add_argument("--candidate-revision", type=int, default=None)

    p_mock = sub.add_parser("validate-mock", help="Validate mock paper metadata and relabeling.")
    p_mock.add_argument("--root", default=None)
    p_mock.add_argument("--mock", required=True, help="Path to mock metadata JSON.")
    p_mock.add_argument("--exposed", default=None, help="Optional JSON file listing exposed question IDs.")
    p_mock.add_argument("--claimed-kind", default=None)

    p_sol = sub.add_parser("validate-solutions", help="Validate depth/visibility config and optionally render STUDY_SOLUTIONS.md.")
    p_sol.add_argument("--root", default=None)
    p_sol.add_argument("--depth", required=True)
    p_sol.add_argument("--visibility", required=True)
    p_sol.add_argument("--model-setup", default=None)
    p_sol.add_argument("--entries", default=None, help="Optional JSON file of solution entries.")
    p_sol.add_argument("--output", default=None, help="Optional output path for rendered STUDY_SOLUTIONS.md.")

    p_aud = sub.add_parser("validate-audit", help="Validate academic correction audit JSON.")
    p_aud.add_argument("--root", default=None)
    p_aud.add_argument("--audit", required=True, help="Path to correction audit JSON.")

    args = parser.parse_args(argv)
    try:
        root = subject_state.resolve_subject_root(args.root)
        ep = root / subject_state.STATE_DIR_NAME
        if args.command == "check-exposure":
            profile = _load_optional_json(ep / "student-profile.json") or {}
            inv_doc = _load_optional_json(ep / "inventory.json") or {}
            inv_files = dict(inv_doc.get("files") or {})
            tasks_doc = _load_optional_json(ep / "tasks.json") or {"tasks": []}
            mocks_doc = _load_optional_json(ep / "mocks.json")
            holds, _ = collect_holds_from_state(
                profile=profile,
                tasks_doc=tasks_doc,
                mocks_doc=mocks_doc,
                inventory_files=inv_files,
            )
            idx = build_hold_index(
                holds=holds,
                inventory_files=inv_files,
                profile=profile,
                strict_whole_file=args.strict_whole_file,
            )
            docs: dict[str, str] = {}
            for name in ("STUDY_PLAN.md", "EXAM_PATTERNS.md", "STUDY_SOLUTIONS.md", "STUDY_HANDOFF.md"):
                p = root / name
                if p.is_file():
                    docs[name] = p.read_text(encoding="utf-8")
            doc_res = check_documents_exposure(docs, hold_index=idx)
            violations = list(doc_res["violations"])
            for chk_name in ("STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"):
                chk_path = root / chk_name
                if not chk_path.is_file():
                    continue
                chk_folded = chk_path.read_text(encoding="utf-8").casefold()
                for snip in idx["snippets"]:
                    if snip["role"] == "answer" and snip["text"].casefold() in chk_folded:
                        violations.append(
                            _violation(
                                "protected_snippet_leak",
                                f"{chk_name} leaks protected answer text for {snip['qid'] or snip['mock_id']}.",
                                document=chk_name,
                                qid=snip["qid"],
                                mock_id=snip["mock_id"],
                            )
                        )
            reg = subject_state.ArtifactRegistry(root)
            released_q: set[str] = set()
            released_m: set[str] = set()
            for task in tasks_doc.get("tasks") or ():
                if not isinstance(task, dict):
                    continue
                tkind = str(task.get("kind") or "")
                tid = str(task.get("id") or "")
                for ref in task.get("refs") or ():
                    if isinstance(ref, dict):
                        r = check_ref_exposure(
                            ref,
                            hold_index=idx,
                            task_kind=tkind,
                            task_id=tid,
                            released_qids=released_q,
                            released_mocks=released_m,
                        )
                        violations.extend(r["violations"])
                        if tkind == "mock" and ref.get("qid"):
                            cq = _canonical_qid(str(ref["qid"]), idx)
                            if cq in idx["held_qids"]:
                                released_q.add(cq)
                ar = validate_answer_refs(
                    task.get("answer_refs"),
                    task_kind=tkind,
                    task_id=tid,
                    root=root,
                    inventory_files=inv_files,
                    artifact_registry=reg,
                    hold_index=idx,
                    released_qids=released_q,
                    released_mocks=released_m,
                    candidate_revision=args.candidate_revision,
                    answer_visibility=profile.get("answer_visibility"),
                )
                violations.extend(ar["violations"])
                if tkind == "mock" and task.get("mock_id"):
                    released_m.add(str(task["mock_id"]))
            out = {"ok": not violations, "violations": violations}
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0 if out["ok"] else 1

        if args.command == "validate-mock":
            mock_meta = json.loads(Path(args.mock).read_text(encoding="utf-8"))
            profile = _load_optional_json(ep / "student-profile.json") or {}
            exposed: list[str] = []
            if args.exposed:
                loaded = json.loads(Path(args.exposed).read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    exposed = [str(x) for x in loaded]
            else:
                for k in ("exposed", "exposed_qids", "seen_qids", "attempted_qids"):
                    exposed.extend(str(x) for x in (profile.get(k) or ()))
            out = validate_mock_metadata(
                mock_meta,
                exposed_qids=exposed,
                aliases=profile.get("aliases"),
                claimed_kind=args.claimed_kind,
            )
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0 if out["ok"] else 1

        if args.command == "validate-solutions":
            cfg = validate_solution_config(
                args.depth,
                args.visibility,
                model_setup=args.model_setup,
            )
            if not cfg["ok"]:
                print(json.dumps(cfg, ensure_ascii=False, indent=2))
                return 1
            if args.entries:
                profile = _load_optional_json(ep / "student-profile.json") or {}
                entries = json.loads(Path(args.entries).read_text(encoding="utf-8"))
                rendered = render_study_solutions_md(
                    entries,
                    solution_depth=args.depth,
                    answer_visibility=args.visibility,
                    held_ids=profile.get("held"),
                    aliases=profile.get("aliases"),
                    subject=profile.get("subject"),
                )
                if args.output and rendered is not None:
                    subject_state.atomic_write_text(Path(args.output), rendered)
                cfg["rendered"] = rendered is not None
            print(json.dumps(cfg, ensure_ascii=False, indent=2))
            return 0

        if args.command == "validate-audit":
            audit_doc = json.loads(Path(args.audit).read_text(encoding="utf-8"))
            out = validate_correction_audit(audit_doc)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0 if out["ok"] else 1

        return 1
    except (OSError, ValueError, json.JSONDecodeError, MockIsolationError, subject_state.UnsafeRootError) as exc:
        print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
