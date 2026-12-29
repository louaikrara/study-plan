"""Publish and verify module outputs, synchronize progress and support legacy checklists."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import textwrap
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import unquote

try:
    from scripts import markdown_lint, native_pdf, progress, review_flow, subject_state, synthesis
except ImportError:
    import markdown_lint
    import native_pdf
    import progress
    import review_flow
    import subject_state
    import synthesis

BASE = Path(subject_state.STATE_DIR_NAME)
PLAN = Path("STUDY_PLAN.md")
MD = Path("STUDY_CHECKLIST.md")
TXT = Path("STUDY_CHECKLIST_MOBILE.txt")
SOURCE_LABELS_FILENAME = "source-labels.json"
PHONE_LAYOUTS: frozenset[str] = frozenset({"detailed", "compact"})
_LABEL_NUM_RE = re.compile(r"^R([1-9]\d*)$")
ID = r"[A-Za-z0-9][A-Za-z0-9._-]*"
ROW = re.compile(r"^(?:- )?\[([xX ])\] [\u200e\u200f\u2066-\u2069]*(" + ID + r")[\u200e\u200f\u2066-\u2069]* ", re.M)
_MD_TASK_RE = re.compile(r"^- \[([xX ])\] (" + ID + r") \((\d+) min\) (.+)$")
_TXT_TASK_RE = re.compile(r"^\[([xX ])\] (" + ID + r") \((\d+) min\) (.+)$")
_REV_LINE_RE = re.compile(r"^Revision: ([1-9]\d*)$")
_KEY_ENTRY_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*) = (.+)$")
_MD_SUB_LINK_RE = re.compile(r"^\[[^\[\]]*\]\(([^)]*)\)(?:\s+(.*))?$")


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _paths(root: Path | None = None) -> tuple[Path, Path, Path, Path]:
    if root is None:
        return BASE, PLAN, MD, TXT
    return root / subject_state.STATE_DIR_NAME, root / "STUDY_PLAN.md", root / "STUDY_CHECKLIST.md", root / "STUDY_CHECKLIST_MOBILE.txt"


def read(name: str, *, base: Path | None = None) -> Any:
    target_base = base if base is not None else BASE
    return json.loads((target_base / name).read_text(encoding="utf-8"))


def _read_optional(name: str, *, base: Path) -> dict[str, Any] | None:
    path = base / name
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def save(path: Path, data: str) -> None:
    subject_state.atomic_write_text(path, data)


def checked(*, root: Path | None = None) -> set[str]:
    base, _, md_path, txt_path = _paths(root)
    if root and (base / "planning" / "study-plan.json").is_file():
        profile = _read_optional("student-profile.json", base=base) or {}
        name = profile.get("module_name") or profile.get("subject")
        if name:
            return _collect_module_checked_ids(root, base, module_names=subject_state.module_output_names(name))
    return {
        i
        for p in [md_path, txt_path]
        if p.exists()
        for mark, i in ROW.findall(p.read_text(encoding="utf-8"))
        if mark.strip()
    }


def require(ok: Any, msg: str) -> None:
    if not ok:
        raise ValueError(msg)


def link(path: str) -> str:
    return markdown_lint.encode_md_link_target(path)


def check_md(body: str, *, root: Path | None = None) -> None:
    require(
        body.strip() and not re.search(r"[$\\]|\*\*\*|</?[A-Za-z][^>]*>", body),
        "empty document or unsupported math, escape, emphasis or HTML",
    )
    for line in body.splitlines():
        require(line.count(chr(96)) % 2 == 0, "use balanced inline code only")
        targets = re.findall(r"\]\(([^)]*)\)", line)
        require(line.count("](") == len(targets), "broken link syntax")
        for target in targets:
            path = unquote(target)
            require(target == link(path) and local(path, root=root), "invalid local link " + target)


def local(name: str, *, root: Path | None = None) -> bool:
    if not name or "\\" in name or name.startswith("/"):
        return False
    base_root = root.resolve() if root is not None else Path.cwd().resolve()
    p = base_root / name if root is not None and not Path(name).is_absolute() else Path(name)
    if Path(name).is_absolute() or Path(name).drive or not p.is_file():
        return False
    try:
        return p.resolve().is_relative_to(base_root)
    except OSError:
        return False


def plain(s: Any) -> str:
    require(
        isinstance(s, str) and s.strip() and not re.search(r"[\n\r\t]|\]\(", s),
        "use single-line text fields",
    )
    return s


def is_v12_mode(profile: dict[str, Any], tasks_doc: dict[str, Any] | None = None) -> bool:
    """Return True when profile/tasks opt into v1.2.0 scheduling rules.

    A migrated legacy subject records ``validation_mode: v1.1.0`` and stays on
    the legacy shapes until its tasks gain window coordinates (the first
    schedule rebuild), at which point the full v1.2.0 index is required.
    """
    tasks = tasks_doc.get("tasks") if isinstance(tasks_doc, dict) else None
    if isinstance(tasks, list) and any(
        isinstance(t, dict)
        and t.get("day") != "extra"
        and any(t.get(k) is not None for k in ("window", "start", "end"))
        for t in tasks
    ):
        return True
    mode = str(profile.get("validation_mode") or "").strip()
    if mode in {"v1.1.0", "legacy_v1.1.0", "1.1.0"}:
        return False
    return (
        profile.get("schema_version") == "1.2.0"
        or "windows" in profile
        or "availability" in profile
    )


def _is_marking_guide_path(path: str) -> bool:
    return bool(subject_state.MARKING_FILE_RE.match(Path(path).name))


def _label_num(label: Any) -> int:
    if not isinstance(label, str):
        return 0
    match = _LABEL_NUM_RE.match(label.strip())
    return int(match.group(1)) if match else 0


def load_source_labels(base: Path) -> dict[str, Any]:
    """Load persistent .exam-prep/source-labels.json or return an empty v1.2.0 map."""
    path = base / SOURCE_LABELS_FILENAME
    if not path.is_file():
        return {
            "schema_version": "1.2.0",
            "next_num": 1,
            "labels": {},
            "retired_labels": [],
        }
    data = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(data, dict) and isinstance(data.get("labels"), dict), "invalid source-labels.json")
    retired = list(data.get("retired_labels") or [])
    return {
        "schema_version": "1.2.0",
        "next_num": data.get("next_num", 1) if type(data.get("next_num")) is int and data["next_num"] >= 1 else 1,
        "labels": {str(k): dict(v) for k, v in data["labels"].items() if isinstance(v, dict)},
        "retired_labels": [str(x) for x in retired],
    }


def save_source_labels(base: Path, doc: dict[str, Any]) -> Path:
    """Atomically write persistent .exam-prep/source-labels.json."""
    return subject_state.atomic_write_json(base / SOURCE_LABELS_FILENAME, doc)


def sync_source_labels(
    existing_doc: dict[str, Any],
    *,
    inventory_files: dict[str, Any],
    artifacts_doc: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Update persistent non-recycled source/artifact labels without altering existing assignments."""
    labels: dict[str, dict[str, Any]] = {
        str(k): dict(v) for k, v in (existing_doc.get("labels") or {}).items() if isinstance(v, dict)
    }
    retired_labels: list[str] = list(existing_doc.get("retired_labels") or [])
    used_labels: set[str] = set(retired_labels)
    max_num = max((_label_num(x) for x in retired_labels), default=0)
    for entry in labels.values():
        lbl = entry.get("label")
        if isinstance(lbl, str) and lbl:
            used_labels.add(lbl)
            max_num = max(max_num, _label_num(lbl))
    existing_next = existing_doc.get("next_num", 1)
    next_num = max(max_num + 1, existing_next if type(existing_next) is int and existing_next >= 1 else 1)

    # Index existing entries by locator for fallback matching when an inventory entry lacks source_id.
    locator_to_key: dict[str, str] = {}
    for key, entry in labels.items():
        loc = entry.get("locator")
        if isinstance(loc, str) and loc:
            locator_to_key[loc] = key

    current_entities: dict[str, dict[str, Any]] = {}
    for rel_path, meta in sorted(inventory_files.items()):
        if not isinstance(meta, dict):
            continue
        sid = meta.get("source_id")
        if isinstance(sid, str) and sid.strip():
            entity_id = sid.strip()
        elif isinstance(meta.get("renamed_from"), str) and meta["renamed_from"] in locator_to_key:
            entity_id = locator_to_key[meta["renamed_from"]]
        elif rel_path in locator_to_key:
            entity_id = locator_to_key[rel_path]
        else:
            entity_id = f"src:{rel_path}"
        current_entities[entity_id] = {
            "id": entity_id,
            "kind": "source",
            "locator": rel_path,
            "status": "active",
        }

    raw_artifacts = (artifacts_doc or {}).get("artifacts") or {}
    for art_id, art in sorted(raw_artifacts.items()):
        if not isinstance(art, dict):
            continue
        if art.get("status") not in subject_state.ACTIVE_ARTIFACT_STATUSES:
            continue
        loc = art.get("locator")
        if not isinstance(loc, str) or not loc:
            continue
        current_entities[str(art_id)] = {
            "id": str(art_id),
            "kind": "artifact",
            "locator": loc,
            "artifact_kind": str(art.get("kind") or ""),
            "status": "active",
        }

    # Preserve existing labels across renames, reordering, and alphabetically earlier additions.
    for entity_id, rec in current_entities.items():
        if entity_id in labels:
            existing_label = str(labels[entity_id]["label"])
            updated = dict(labels[entity_id])
            updated.update(rec)
            updated["label"] = existing_label
            labels[entity_id] = updated

    # Retire absent entries without ever recycling their short labels.
    retired_set = set(retired_labels)
    for entity_id, entry in labels.items():
        if entity_id not in current_entities:
            entry["status"] = "retired"
            lbl = entry.get("label")
            if isinstance(lbl, str) and lbl and lbl not in retired_set:
                retired_labels.append(lbl)
                retired_set.add(lbl)
                used_labels.add(lbl)

    # Allocate next unused label only to newly introduced entities.
    new_ids = sorted(
        (eid for eid in current_entities if eid not in labels),
        key=lambda eid: (current_entities[eid]["kind"], eid),
    )
    for entity_id in new_ids:
        while f"R{next_num}" in used_labels:
            next_num += 1
        lbl = f"R{next_num}"
        next_num += 1
        used_labels.add(lbl)
        rec = dict(current_entities[entity_id])
        rec["label"] = lbl
        labels[entity_id] = rec

    locator_to_label: dict[str, str] = {}
    for entry in labels.values():
        if entry.get("status") == "active" and isinstance(entry.get("locator"), str) and isinstance(entry.get("label"), str):
            locator_to_label[entry["locator"]] = entry["label"]

    updated_doc = {
        "schema_version": "1.2.0",
        "next_num": next_num,
        "labels": labels,
        "retired_labels": retired_labels,
    }
    return updated_doc, locator_to_label


def _format_mobile_answer_lines(ans_label: str, items: list[tuple[str, str]], *, width: int = 54) -> list[str]:
    """Format Answers sub-lines for mobile within 54 columns without splitting filenames or identifiers."""
    parts = [f"{path} {desc}".rstrip() for path, desc in items]
    single = f"{ans_label} — " + "; ".join(parts)
    if len("  " + single) <= width:
        return ["  " + single]

    lines: list[str] = []
    for idx, (path, desc) in enumerate(items):
        suffix = ";" if idx < len(items) - 1 else ""
        prefix = f"  {ans_label} — " if idx == 0 else "    "
        full_item = f"{prefix}{path}" + (f" {desc}" if desc else "") + suffix
        if len(full_item) <= width or not desc:
            lines.append(full_item)
        else:
            # Keep prefix + path intact on its own line so filenames with spaces are never split.
            lines.append(f"{prefix}{path}")
            lines.append(
                textwrap.fill(
                    desc + suffix,
                    width=width,
                    initial_indent="    ",
                    subsequent_indent="    ",
                    break_long_words=False,
                    break_on_hyphens=False,
                )
            )
    return lines


def _norm_ws(text: str) -> str:
    return " ".join(text.split())


def _parse_md_sub_link(raw: str) -> tuple[str, str] | None:
    match = _MD_SUB_LINK_RE.match(raw.strip())
    if not match:
        return None
    return unquote(match.group(1)), _norm_ws(match.group(2) or "")


def _parse_desktop_checklist(
    md_text: str,
    *,
    labels: dict[str, str],
    violations: list[str],
) -> tuple[str | None, int | None, list[dict[str, Any]]]:
    lines = md_text.splitlines()
    title: str | None = None
    revision: int | None = None
    if not lines or not lines[0].startswith("# "):
        violations.append("desktop checklist missing '# <title>' on line 1")
    else:
        title = lines[0][2:].strip()
    if len(lines) < 2:
        violations.append("desktop checklist missing 'Revision: <n>' on line 2")
    else:
        rev_m = _REV_LINE_RE.match(lines[1])
        if rev_m:
            revision = int(rev_m.group(1))
        else:
            violations.append(f"desktop checklist line 2 must be 'Revision: <n>' (got {lines[1]!r})")

    ans_prefix = f"{labels['answers']} — "
    done_prefix = f"{labels['done']} — "
    help_prefix = f"{labels['help']} — "
    pacing_prefix = f"{labels['pacing']} — "

    tasks: list[dict[str, Any]] = []
    cur_heading = ""
    cur: dict[str, Any] | None = None
    for lineno, line in enumerate(lines[2:], start=3):
        if not line.strip():
            continue
        if line.startswith("## "):
            cur_heading = line[3:].strip()
            cur = None
            continue
        tm = _MD_TASK_RE.match(line)
        if tm:
            cur = {
                "checked": tm.group(1).strip() != "",
                "id": tm.group(2),
                "min": int(tm.group(3)),
                "heading": cur_heading,
                "action": _norm_ws(tm.group(4)),
                "refs": [],
                "answer_refs": [],
                "done": "",
                "help": "",
                "pacing": "",
                "notes": [],
            }
            tasks.append(cur)
            continue
        if cur is not None and line.startswith("  - "):
            body = line[4:]
            if body.startswith("Note — "):
                cur.setdefault("notes", []).append(_norm_ws(body[len("Note — ") :]))
            elif body.startswith(ans_prefix):
                rest = body[len(ans_prefix) :]
                for chunk in rest.split("; "):
                    parsed = _parse_md_sub_link(chunk)
                    if parsed is None:
                        violations.append(f"desktop line {lineno}: invalid answer_ref link {chunk!r}")
                    else:
                        cur["answer_refs"].append(parsed)
            elif body.startswith(done_prefix):
                cur["done"] = _norm_ws(body[len(done_prefix) :])
            elif body.startswith(help_prefix):
                cur["help"] = _norm_ws(body[len(help_prefix) :])
            elif body.startswith(pacing_prefix):
                cur["pacing"] = _norm_ws(body[len(pacing_prefix) :])
            else:
                parsed = _parse_md_sub_link(body)
                if parsed is None:
                    violations.append(f"desktop line {lineno}: invalid ref link {body!r}")
                else:
                    cur["refs"].append(parsed)
    return title, revision, tasks


def _parse_mobile_checklist(
    mobile_text: str,
    *,
    labels: dict[str, str],
    violations: list[str],
    known_ref_paths: set[str] | None = None,
) -> tuple[str | None, int | None, list[dict[str, Any]], dict[str, str], dict[str, str], bool]:
    if "](" in mobile_text:
        violations.append("plain-text mobile checklist must not contain Markdown links")
    lines = mobile_text.splitlines()
    title: str | None = lines[0].strip() if lines else None
    revision: int | None = None
    if not title:
        violations.append("mobile checklist missing title on line 1")
    if len(lines) < 2:
        violations.append("mobile checklist missing 'Revision: <n>' on line 2")
    else:
        rev_m = _REV_LINE_RE.match(lines[1])
        if rev_m:
            revision = int(rev_m.group(1))
        else:
            violations.append(f"mobile checklist line 2 must be 'Revision: <n>' (got {lines[1]!r})")

    sources_heading = labels["sources"]
    marking_heading = labels["marking_guides"]
    ans_prefix = f"{labels['answers']} — "
    done_prefix = f"{labels['done']} — "
    help_prefix = f"{labels['help']} — "
    pacing_prefix = f"{labels['pacing']} — "
    note_prefix = "Note — "
    sub_prefixes = (ans_prefix, done_prefix, help_prefix, pacing_prefix, note_prefix)

    # Pre-scan footer headings so task-block parsing knows the exact allocated compact label set.
    pre_labels: set[str] = set()
    scan_footer = False
    for ln in lines[2:]:
        if ln in {sources_heading, marking_heading}:
            scan_footer = True
            continue
        if scan_footer:
            if not ln.strip():
                continue
            km_pre = _KEY_ENTRY_RE.match(ln)
            if km_pre:
                pre_labels.add(km_pre.group(1))

    source_key: dict[str, str] = {}
    marking_key: dict[str, str] = {}
    has_footer = False
    footer_mode: str | None = None

    tasks: list[dict[str, Any]] = []
    cur_heading = ""
    cur: dict[str, Any] | None = None
    in_action = False
    active_field: str | None = None
    field_buf: list[str] = []
    pending_ref_head: str | None = None
    pending_ref_cont: list[str] = []

    def _flush_pending() -> None:
        nonlocal active_field, field_buf, pending_ref_head, pending_ref_cont
        if cur is None:
            active_field = None
            field_buf = []
            pending_ref_head = None
            pending_ref_cont = []
            return
        if active_field is not None:
            joined = _norm_ws(" ".join(field_buf))
            if active_field == "answers":
                cur["answer_raw"].extend(part.strip() for part in joined.split(";") if part.strip())
            elif active_field == "notes":
                if joined:
                    cur.setdefault("notes", []).append(joined)
            else:
                cur[active_field] = joined
            active_field = None
            field_buf = []
        if pending_ref_head is not None:
            cur["raw_refs"].append((pending_ref_head, _norm_ws(" ".join(pending_ref_cont))))
            pending_ref_head = None
            pending_ref_cont = []

    idx = 2
    while idx < len(lines):
        line = lines[idx]
        idx += 1
        if not line.strip():
            _flush_pending()
            cur = None
            in_action = False
            continue

        if line == sources_heading:
            _flush_pending()
            cur = None
            has_footer = True
            footer_mode = "sources"
            continue
        if line == marking_heading:
            _flush_pending()
            cur = None
            has_footer = True
            footer_mode = "marking"
            continue

        if footer_mode is not None:
            if _TXT_TASK_RE.match(line):
                violations.append("mobile source key must appear after the task list")
                footer_mode = None
            else:
                km = _KEY_ENTRY_RE.match(line)
                if not km:
                    violations.append(f"invalid source key entry: {line!r}")
                    continue
                lbl, path = km.group(1), km.group(2)
                if lbl in source_key or lbl in marking_key:
                    violations.append(f"duplicate source key label {lbl!r}")
                    continue
                if footer_mode == "sources":
                    if _is_marking_guide_path(path):
                        violations.append(f"marking guide {path!r} must be isolated in post-attempt footer")
                    source_key[lbl] = path
                else:
                    if not _is_marking_guide_path(path):
                        violations.append(f"non-marking file {path!r} disallowed in post-attempt footer")
                    marking_key[lbl] = path
                continue

        tm = _TXT_TASK_RE.match(line)
        if tm:
            _flush_pending()
            cur = {
                "checked": tm.group(1).strip() != "",
                "id": tm.group(2),
                "min": int(tm.group(3)),
                "heading": cur_heading,
                "action_parts": [tm.group(4).strip()],
                "raw_refs": [],
                "answer_raw": [],
                "done": "",
                "help": "",
                "pacing": "",
                "notes": [],
            }
            tasks.append(cur)
            in_action = True
            continue

        if cur is not None and line.startswith("    "):
            chunk = line.strip()
            if active_field is not None:
                field_buf.append(chunk)
            elif pending_ref_head is not None:
                pending_ref_cont.append(chunk)
            elif in_action:
                cur["action_parts"].append(chunk)
            continue

        if cur is not None and line.startswith("  "):
            body = line[2:]
            if any(body.startswith(p) for p in sub_prefixes):
                _flush_pending()
                in_action = False
                if body.startswith(note_prefix):
                    active_field = "notes"
                    field_buf = [body[len(note_prefix) :].strip()]
                elif body.startswith(ans_prefix):
                    active_field = "answers"
                    field_buf = [body[len(ans_prefix) :].strip()]
                elif body.startswith(done_prefix):
                    active_field = "done"
                    field_buf = [body[len(done_prefix) :].strip()]
                elif body.startswith(help_prefix):
                    active_field = "help"
                    field_buf = [body[len(help_prefix) :].strip()]
                else:
                    active_field = "pacing"
                    field_buf = [body[len(pacing_prefix) :].strip()]
                continue
            if in_action:
                # Could be a wrapped action line or the first ref line.
                first_tok = body.split(" ", 1)[0]
                is_known_label = first_tok in pre_labels or bool(_LABEL_NUM_RE.match(first_tok) and (body == first_tok or has_footer))
                is_known_path = (
                    "/" in body
                    or (known_ref_paths is not None and body in known_ref_paths)
                    or body in {"STUDY_SOLUTIONS.md", "EXAM_PATTERNS.md"}
                    or bool(subject_state.MOCK_FILE_RE.match(body))
                    or bool(subject_state.MARKING_FILE_RE.match(body))
                )
                if is_known_path or is_known_label:
                    _flush_pending()
                    in_action = False
                    pending_ref_head = body
                    pending_ref_cont = []
                else:
                    cur["action_parts"].append(body.strip())
                continue
            _flush_pending()
            pending_ref_head = body
            pending_ref_cont = []
            continue

        # Non-indented non-task line before any footer is a day/section heading.
        _flush_pending()
        cur = None
        in_action = False
        cur_heading = line.strip()

    _flush_pending()
    for t in tasks:
        t["action"] = _norm_ws(" ".join(t.pop("action_parts")))
    return title, revision, tasks, source_key, marking_key, has_footer


def validate_checklist_parity(
    md_text: str,
    mobile_text: str,
    *,
    labels: dict[str, str] | None = None,
    phone_layout: str | None = None,
    expected_label_map: dict[str, Any] | None = None,
    task_kinds: dict[str, str] | None = None,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Validate desktop Markdown vs mobile plain-text parity, expanding compact labels before comparison."""
    eff_labels = {
        "extra": "If time remains",
        "done": "Done when",
        "help": "If stuck",
        "pacing": "Pacing",
        "answers": "Answers",
        "sources": "Sources",
        "marking_guides": "Post-attempt marking guides",
    }
    if labels:
        eff_labels.update(labels)

    violations: list[str] = []
    md_title, md_rev, md_tasks = _parse_desktop_checklist(md_text, labels=eff_labels, violations=violations)
    known_ref_paths = {p for t in md_tasks for p, _ in t["refs"]}
    mob_title, mob_rev, mob_tasks, source_key, marking_key, has_footer = _parse_mobile_checklist(
        mobile_text,
        labels=eff_labels,
        violations=violations,
        known_ref_paths=known_ref_paths,
    )

    if md_title != mob_title:
        violations.append(f"title mismatch: desktop={md_title!r} mobile={mob_title!r}")
    if md_rev != mob_rev:
        violations.append(f"revision mismatch: desktop={md_rev!r} mobile={mob_rev!r}")

    detected_layout = phone_layout or ("compact" if has_footer else "detailed")
    combined_key = dict(source_key)
    combined_key.update(marking_key)
    use_compact_expand = detected_layout == "compact" or has_footer

    if expected_label_map is not None and combined_key:
        active_map: dict[str, str] = {}
        for entry in (expected_label_map.get("labels") or {}).values():
            if isinstance(entry, dict) and entry.get("status") == "active" and isinstance(entry.get("label"), str):
                active_map[entry["label"]] = str(entry.get("locator") or "")
        for lbl, path in combined_key.items():
            if lbl not in active_map or active_map[lbl] != path:
                violations.append(f"source key entry {lbl} = {path!r} conflicts with source-labels.json")

    used_labels: set[str] = set()
    marking_used_by_kinds: dict[str, set[str]] = {}

    if len(md_tasks) != len(mob_tasks):
        violations.append(f"task count mismatch: desktop={len(md_tasks)} mobile={len(mob_tasks)}")
    else:
        for d_task, m_task in zip(md_tasks, mob_tasks):
            tid = d_task["id"]
            if d_task["id"] != m_task["id"]:
                violations.append(f"task order/ID mismatch: desktop={d_task['id']} mobile={m_task['id']}")
                continue
            for field in ("checked", "min", "heading", "action", "done", "help", "pacing"):
                if d_task[field] != m_task[field]:
                    violations.append(
                        f"{tid} {field} mismatch: desktop={d_task[field]!r} mobile={m_task[field]!r}"
                    )
            if d_task.get("notes", []) != m_task.get("notes", []):
                violations.append(
                    f"{tid} notes mismatch: desktop={d_task.get('notes', [])!r} mobile={m_task.get('notes', [])!r}"
                )

            # Compare refs after expanding compact labels.
            mob_refs: list[tuple[str, str]] = []
            for head, cont in m_task["raw_refs"]:
                if use_compact_expand:
                    full_ref = _norm_ws(f"{head} {cont}")
                    parts = full_ref.split(" ", 1)
                    lbl = parts[0]
                    desc = _norm_ws(parts[1]) if len(parts) > 1 else ""
                    if lbl not in combined_key:
                        violations.append(f"{tid} unknown compact label {lbl!r}")
                        mob_refs.append((lbl, desc))
                    else:
                        used_labels.add(lbl)
                        if lbl in marking_key:
                            marking_used_by_kinds.setdefault(lbl, set()).add(
                                (task_kinds or {}).get(tid, "")
                            )
                        mob_refs.append((combined_key[lbl], desc))
                else:
                    mob_refs.append((head, cont))
            if d_task["refs"] != mob_refs:
                violations.append(f"{tid} refs mismatch: desktop={d_task['refs']!r} mobile={mob_refs!r}")

            # Compare answer_refs after expanding compact labels.
            if use_compact_expand:
                mob_ans: list[tuple[str, str]] = []
                for raw_item in m_task["answer_raw"]:
                    parts = _norm_ws(raw_item).split(" ", 1)
                    lbl = parts[0]
                    desc = _norm_ws(parts[1]) if len(parts) > 1 else ""
                    if lbl not in combined_key:
                        violations.append(f"{tid} unknown compact answer label {lbl!r}")
                        mob_ans.append((lbl, desc))
                    else:
                        used_labels.add(lbl)
                        if lbl in marking_key:
                            marking_used_by_kinds.setdefault(lbl, set()).add(
                                (task_kinds or {}).get(tid, "")
                            )
                        mob_ans.append((combined_key[lbl], desc))
                if d_task["answer_refs"] != mob_ans:
                    violations.append(
                        f"{tid} answer_refs mismatch: desktop={d_task['answer_refs']!r} mobile={mob_ans!r}"
                    )
            else:
                expected_ans_strs = [_norm_ws(f"{p} {d}".rstrip()) for p, d in d_task["answer_refs"]]
                actual_ans_strs = [_norm_ws(s) for s in m_task["answer_raw"]]
                if expected_ans_strs != actual_ans_strs:
                    violations.append(
                        f"{tid} answer_refs mismatch: desktop={expected_ans_strs!r} mobile={actual_ans_strs!r}"
                    )

    if use_compact_expand:
        unused = sorted(set(combined_key) - used_labels)
        if unused:
            violations.append(f"unreferenced label(s) present in compact source key: {', '.join(unused)}")
        if task_kinds is not None:
            for lbl, path in marking_key.items():
                kinds = marking_used_by_kinds.get(lbl, set())
                if not kinds or not kinds <= {"correction", "retry"}:
                    violations.append(
                        f"marking guide {lbl} ({path}) may appear in footer only when referenced by correction/retry tasks"
                    )

    if raise_on_error and violations:
        raise ValueError("Checklist parity failed: " + "; ".join(violations))
    return {
        "ok": not violations,
        "count": len(md_tasks),
        "revision": md_rev,
        "phone_layout": detected_layout,
        "source_key": source_key,
        "marking_footer": marking_key,
        "violations": violations,
    }


def _render_and_check_refs(
    t: dict[str, Any],
    *,
    files: dict[str, Any],
    held: set[str],
    aliases: dict[str, str],
    released: set[str],
    signatures: set[tuple[str, str]],
    root: Path | None,
    md: list[str],
    phone: list[str],
    labels: dict[str, str],
    hold_index: dict[str, Any] | None = None,
    released_mocks: set[str] | None = None,
    artifacts_doc: dict[str, Any] | None = None,
    candidate_revision: int | None = None,
    answer_visibility: str | None = None,
    v12_isolation: bool = False,
    phone_layout: str = "detailed",
    locator_to_label: dict[str, str] | None = None,
    used_source_labels: list[tuple[str, str]] | None = None,
    used_marking_labels: list[tuple[str, str]] | None = None,
) -> None:
    if __package__:
        from . import mock_isolation
    else:
        import mock_isolation

    i, n, kind = t["id"], t["min"], t["kind"]
    act, gate = plain(t["action"]), plain(t["done"])
    sig = (act.casefold(), json.dumps(t["refs"], sort_keys=True))
    require(sig not in signatures, f"{i} repeated task, specify distinct retry")
    signatures.add(sig)
    mark = "x" if t.get("checked") is True else " "
    row = f"[{mark}] {i} ({n} min) {act}"
    md.append("- " + row)
    phone.append(
        textwrap.fill(
            row,
            width=54,
            subsequent_indent="  ",
            break_long_words=False,
            break_on_hyphens=False,
        )
    )
    require(t["refs"] or t.get("self_test") is True, f"{i} needs sources or self_test")
    all_artifacts = dict((artifacts_doc or {}).get("artifacts") or {}) if (v12_isolation or artifacts_doc) else {}
    pending_released_q: set[str] = set()
    for r in t["refs"]:
        path = r["file"]
        require(local(path, root=root), f"{i} missing file {path}")
        if v12_isolation:
            require("\n" not in path and "\r" not in path, f"{i} invalid path {path}")
        else:
            require(not re.search(r"[\[\]\n]", path), f"{i} use a safe local alias")
        in_inv = path in files
        entry: dict[str, Any] | None = files.get(path) if in_inv else None
        if v12_isolation:
            active_arts = [
                a for a in all_artifacts.values()
                if isinstance(a, dict)
                and a.get("locator") == path
                and a.get("status") in subject_state.ACTIVE_ARTIFACT_STATUSES
            ]
            require(not (in_inv and active_arts), f"{i} ambiguous reference {path}")
            require(len(active_arts) <= 1, f"{i} ambiguous artifact reference {path}")
            if active_arts:
                art = active_arts[0]
                if art.get("status") == "staged" and candidate_revision is not None:
                    require(
                        art.get("revision") == candidate_revision,
                        f"{i} stale staged artifact {art.get('id')} for {path}",
                    )
                source_is_artifact = True
            elif in_inv:
                source_is_artifact = False
                require(entry is not None and entry.get("status") == "indexed", f"{i} inaccessible source")
            else:
                require(False, f"{i} missing file {path}")
        else:
            active_arts = [
                a for a in (all_artifacts.values() if artifacts_doc else [])
                if isinstance(a, dict)
                and a.get("locator") == path
                and a.get("status") in subject_state.ACTIVE_ARTIFACT_STATUSES
            ]
            if active_arts:
                require(len(active_arts) <= 1, f"{i} ambiguous artifact reference {path}")
                source_is_artifact = True
            else:
                require(in_inv, f"{i} missing file {path}")
                require(entry is not None and entry.get("status") == "indexed", f"{i} inaccessible source")
                source_is_artifact = False
        desc = ""
        if (not source_is_artifact) and ("pages" in r or path.lower().endswith(".pdf")):
            lo, hi = r["pages"]
            require(
                type(lo) is int and type(hi) is int and 1 <= lo <= hi <= (entry or {}).get("pages", 0),
                f"{i} invalid pages {path}",
            )
            desc = f"p. {lo}" if lo == hi else f"pp. {lo}–{hi}"
        if r.get("part"):
            desc = (desc + " " + plain(r["part"])).strip()
        if v12_isolation and hold_index is not None:
            exp = mock_isolation.check_ref_exposure(
                r,
                hold_index=hold_index,
                task_kind=kind,
                task_id=i,
                released_qids=released,
                released_mocks=released_mocks,
                is_answer_ref=False,
            )
            if not exp["ok"]:
                raise mock_isolation.MockIsolationError(exp["violations"])
        if kind in {"mock", "correction"}:
            require(r.get("qid"), f"{i} missing canonical question ID")
        if r.get("qid"):
            q = aliases.get(r["qid"], r["qid"])
            require(r.get("part"), f"{i} missing exercise identifier")
            if q in held:
                if kind == "mock":
                    require(q not in released, f"{i} reused unseen question {q}")
                    pending_released_q.add(q)
                else:
                    require(kind in {"correction", "retry"} and q in released, f"{i} exposes held question {q}")
        if v12_isolation:
            md.append(f"  - {markdown_lint.format_md_link(path)} {desc}".rstrip())
            if phone_layout == "compact" and locator_to_label is not None:
                short_lbl = locator_to_label[path]
                if _is_marking_guide_path(path):
                    require(kind in {"correction", "retry"}, f"{i} marking guide allowed only on correction/retry")
                    if used_marking_labels is not None and (short_lbl, path) not in used_marking_labels:
                        used_marking_labels.append((short_lbl, path))
                else:
                    if used_source_labels is not None and (short_lbl, path) not in used_source_labels:
                        used_source_labels.append((short_lbl, path))
                ref_line = f"{short_lbl} {desc}".rstrip()
                phone.append(
                    textwrap.fill(
                        ref_line,
                        width=54,
                        initial_indent="  ",
                        subsequent_indent="    ",
                        break_long_words=False,
                        break_on_hyphens=False,
                    )
                )
            else:
                phone.extend(["  " + markdown_lint.format_mobile_path(path)] + (["    " + desc] if desc else []))
        else:
            md.append(f"  - [{path}]({link(path)}) {desc}".rstrip())
            phone.extend(["  " + path] + (["    " + desc] if desc else []))
    answer_refs = t.get("answer_refs")
    if v12_isolation:
        ans_res = mock_isolation.validate_answer_refs(
            answer_refs,
            task_kind=kind,
            task_id=i,
            root=root if root is not None else Path.cwd(),
            inventory_files=files,
            artifacts_doc=artifacts_doc,
            hold_index=hold_index,
            released_qids=released,
            released_mocks=released_mocks,
            candidate_revision=candidate_revision,
            answer_visibility=answer_visibility,
            raise_on_error=True,
        )
        if answer_refs:
            ans_md_parts: list[str] = []
            ans_txt_items: list[tuple[str, str]] = []
            for ar in answer_refs:
                apath = ar["file"]
                require("\n" not in apath and "\r" not in apath, f"{i} invalid path {apath}")
                adesc = ""
                if "pages" in ar:
                    alo, ahi = ar["pages"]
                    adesc = f"p. {alo}" if alo == ahi else f"pp. {alo}–{ahi}"
                if ar.get("part"):
                    adesc = (adesc + " " + plain(ar["part"])).strip()
                ans_md_parts.append(f"{markdown_lint.format_md_link(apath)} {adesc}".rstrip())
                if phone_layout == "compact" and locator_to_label is not None:
                    short_lbl = locator_to_label[apath]
                    if _is_marking_guide_path(apath):
                        require(kind in {"correction", "retry"}, f"{i} marking guide allowed only on correction/retry")
                        if used_marking_labels is not None and (short_lbl, apath) not in used_marking_labels:
                            used_marking_labels.append((short_lbl, apath))
                    else:
                        if used_source_labels is not None and (short_lbl, apath) not in used_source_labels:
                            used_source_labels.append((short_lbl, apath))
                    ans_txt_items.append((short_lbl, adesc))
                else:
                    ans_txt_items.append((markdown_lint.format_mobile_path(apath), adesc))
            ans_label = plain(labels.get("answers", "Answers"))
            md.append(f"  - {ans_label} — " + "; ".join(ans_md_parts))
            phone.extend(_format_mobile_answer_lines(ans_label, ans_txt_items, width=54))
            _ = ans_res
    if kind == "mock":
        released.update(pending_released_q)
        if released_mocks is not None and t.get("mock_id"):
            released_mocks.add(str(t["mock_id"]).strip())
    sub_fields: list[tuple[str, Any]] = [("done", gate)]
    if kind == "mock":
        pacing = t.get("pacing") if t.get("pacing") is not None else t.get("time_rule")
        if pacing:
            sub_fields.append(("pacing", pacing))
    else:
        sub_fields.append(("help", t.get("stuck")))
    for key, value in sub_fields:
        if value:
            line = plain(labels[key]) + " — " + plain(value)
            md.append("  - " + line)
            phone.append(
                textwrap.fill(
                    line,
                    width=54,
                    initial_indent="  ",
                    subsequent_indent="    ",
                    break_long_words=False,
                    break_on_hyphens=False,
                )
            )
    task_notes = t.get("notes")
    if task_notes:
        require(isinstance(task_notes, list), f"{i} notes must be a list")
        for note in task_notes:
            note_text = plain(note)
            md.append(f"  - Note — {note_text}")
            phone.append(
                textwrap.fill(
                    f"Note — {note_text}",
                    width=54,
                    initial_indent="  ",
                    subsequent_indent="    ",
                    break_long_words=False,
                    break_on_hyphens=False,
                )
            )
    md.append("")
    phone.append("")


def _make_v12(
    *,
    root: Path | None,
    base: Path,
    plan_path: Path,
    md_path: Path,
    txt_path: Path,
    profile: dict[str, Any],
    files: dict[str, Any],
    data: dict[str, Any],
    phone_layout: str | None = None,
    out_meta: dict[str, Any] | None = None,
) -> tuple[dict[Path, str], dict[str, Any]]:
    if __package__:
        from . import mock_isolation, schedule
    else:
        import mock_isolation, schedule

    held = set(profile.get("held", []))
    aliases = profile.get("aliases", {})
    require(not set(aliases).intersection(aliases.values()), "flatten question aliases first")
    require(not held.intersection(aliases), "reserve canonical IDs")

    avail = schedule.availability_from_profile(profile, raise_on_error=True)
    plan = plan_path.read_text(encoding="utf-8")
    markdown_lint.lint_markdown(plan, doc_name="STUDY_PLAN.md", root=root, raise_on_error=True)
    course_map = _read_optional("course-map.json", base=base)
    priorities = _read_optional("synthesis/topic-priorities.json", base=base)
    sched_report = schedule.validate_schedule(
        avail,
        data,
        plan_text=plan,
        profile=profile,
        course_map=course_map,
        topic_priorities=priorities,
        raise_on_error=True,
    )

    subject_root = root if root is not None else Path.cwd()
    sol_depth = profile.get("solution_depth")
    ans_vis = profile.get("answer_visibility")
    if sol_depth is not None or ans_vis is not None:
        mock_isolation.validate_solution_config(
            sol_depth or "balanced",
            ans_vis or "hints",
            model_setup=profile.get("model_setup") or profile.get("preset"),
            raise_on_error=True,
        )
    if ans_vis is not None and mock_isolation.normalize_answer_visibility(ans_vis) == "none":
        require(
            not (subject_root / "STUDY_SOLUTIONS.md").is_file(),
            "STUDY_SOLUTIONS.md must be omitted or retired when answer_visibility is 'none'",
        )

    mocks_doc = _read_optional("mocks.json", base=base)
    state_doc = _read_optional("state.json", base=base)
    artifacts_doc = subject_state.ArtifactRegistry(subject_root).load()
    if type(data.get("revision")) is int and data["revision"] >= 1:
        candidate_revision: int | None = data["revision"]
    elif isinstance(state_doc, dict) and type(state_doc.get("output_revision")) is int and state_doc["output_revision"] >= 1:
        candidate_revision = state_doc["output_revision"]
    else:
        candidate_revision = None
    display_revision = candidate_revision if candidate_revision is not None else 1

    holds, mocks_by_id = mock_isolation.collect_holds_from_state(
        profile=profile,
        tasks_doc=data,
        mocks_doc=mocks_doc,
        inventory_files=files,
    )
    hold_index = mock_isolation.build_hold_index(
        holds=holds,
        inventory_files=files,
        profile=profile,
    )

    protected_docs: dict[str, str] = {"STUDY_PLAN.md": plan}
    for doc_name in ("EXAM_PATTERNS.md", "STUDY_SOLUTIONS.md", "STUDY_HANDOFF.md"):
        doc_path = subject_root / doc_name
        if doc_path.is_file():
            doc_text = doc_path.read_text(encoding="utf-8")
            protected_docs[doc_name] = doc_text
            if doc_name in {"EXAM_PATTERNS.md", "STUDY_SOLUTIONS.md"}:
                markdown_lint.lint_markdown(doc_text, doc_name=doc_name, root=root, raise_on_error=True)
    mock_isolation.check_documents_exposure(
        protected_docs,
        hold_index=hold_index,
        raise_on_error=True,
    )

    for mid, meta in mocks_by_id.items():
        meta_qids = {
            hold_index["qid_aliases"].get(str(q).strip(), str(q).strip())
            for q in (meta.get("question_ids") or ())
            if isinstance(q, str) and str(q).strip()
        }
        task_claims_mock = any(
            t.get("kind") == "mock"
            and (
                t.get("mock_id") == mid
                or any(
                    hold_index["qid_aliases"].get(str(r.get("qid") or "").strip(), str(r.get("qid") or "").strip()) in meta_qids
                    for r in (t.get("refs") or ())
                    if isinstance(r, dict) and r.get("qid")
                )
            )
            for t in data.get("tasks", [])
        )
        mock_isolation.validate_mock_metadata(
            meta,
            exposed_qids=hold_index["exposed_qids"],
            aliases=hold_index["qid_aliases"],
            claimed_kind="mock" if task_claims_mock else None,
            raise_on_error=True,
        )
        mf_path = subject_root / str(meta.get("mock_file") or f"STUDY_MOCK_{mid}.md")
        kf_path = subject_root / str(meta.get("marking_file") or f"STUDY_MARKING_{mid}.md")
        if mf_path.is_file():
            mf_text = mf_path.read_text(encoding="utf-8")
            markdown_lint.lint_markdown(mf_text, doc_name=mf_path.name, root=root, raise_on_error=True)
        if kf_path.is_file():
            kf_text = kf_path.read_text(encoding="utf-8")
            markdown_lint.lint_markdown(kf_text, doc_name=kf_path.name, root=root, raise_on_error=True)
        if mf_path.is_file() and kf_path.is_file():
            mock_isolation.validate_mock_and_marking_docs(
                mock_id=mid,
                mock_text=mf_text,
                marking_text=kf_text,
                mock_file=mf_path.name,
                marking_file=kf_path.name,
                answer_snippets=meta.get("answer_snippets") or (),
                raise_on_error=True,
            )

    raw_layout = phone_layout or data.get("phone_layout") or profile.get("phone_layout") or "detailed"
    eff_layout = str(raw_layout).strip().casefold()
    require(eff_layout in PHONE_LAYOUTS, f"invalid phone_layout {raw_layout!r} (expected 'detailed' or 'compact')")

    existing_labels = load_source_labels(base)
    label_doc, locator_to_label = sync_source_labels(
        existing_labels,
        inventory_files=files,
        artifacts_doc=artifacts_doc,
    )
    if out_meta is not None:
        out_meta["label_doc"] = label_doc

    labels = {
        "extra": "If time remains",
        "done": "Done when",
        "help": "If stuck",
        "pacing": "Pacing",
        "answers": "Answers",
        "sources": "Sources",
        "marking_guides": "Post-attempt marking guides",
    }
    labels.update(data.get("labels", {}))
    title = plain(data["title"])
    md, phone = ["# " + title, f"Revision: {display_revision}", ""], [title, f"Revision: {display_revision}", ""]
    released: set[str] = set()
    released_mocks: set[str] = set()
    signatures: set[tuple[str, str]] = set()
    used_source_labels: list[tuple[str, str]] = []
    used_marking_labels: list[tuple[str, str]] = []
    rows = data.get("tasks", [])
    last_day: str | None = None

    if sched_report["reference_only"] and not rows:
        note = "No core tasks scheduled (0 feasible minutes; reference-only mode)."
        md.extend([note, ""])
        phone.extend([textwrap.fill(note, width=54, break_long_words=False, break_on_hyphens=False), ""])

    for t in rows:
        day = t["day"]
        if day != last_day:
            heading = labels["extra"] if day == "extra" else day
            md.extend(["## " + plain(heading), ""])
            phone.extend([heading, ""])
            last_day = day
        _render_and_check_refs(
            t,
            files=files,
            held=held,
            aliases=aliases,
            released=released,
            signatures=signatures,
            root=root,
            md=md,
            phone=phone,
            labels=labels,
            hold_index=hold_index,
            released_mocks=released_mocks,
            artifacts_doc=artifacts_doc,
            candidate_revision=candidate_revision,
            answer_visibility=ans_vis,
            v12_isolation=True,
            phone_layout=eff_layout,
            locator_to_label=locator_to_label,
            used_source_labels=used_source_labels,
            used_marking_labels=used_marking_labels,
        )

    if eff_layout == "compact":
        if used_source_labels:
            phone.append(plain(labels["sources"]))
            for short_lbl, path in used_source_labels:
                phone.append(f"{short_lbl} = {markdown_lint.format_mobile_path(path)}")
            phone.append("")
        if used_marking_labels:
            phone.append(plain(labels["marking_guides"]))
            for short_lbl, path in used_marking_labels:
                phone.append(f"{short_lbl} = {markdown_lint.format_mobile_path(path)}")
            phone.append("")

    if sched_report["reference_only"]:
        require(not released, "zero-minute reference mode must not release held questions")
    else:
        require(held == released, "unscheduled held questions " + str(held - released))

    body, mobile = "\n".join(md) + "\n", "\n".join(phone) + "\n"
    for snip in hold_index["snippets"]:
        if snip["role"] != "answer":
            continue
        needle = snip["text"].casefold()
        require(needle not in body.casefold() and needle not in mobile.casefold(), f"checklist leaks protected answer text for {snip['qid'] or snip['mock_id']}")
    markdown_lint.lint_markdown(body, doc_name="STUDY_CHECKLIST.md", root=root, raise_on_error=True)
    validate_checklist_parity(
        body,
        mobile,
        labels=labels,
        phone_layout=eff_layout,
        expected_label_map=label_doc,
        task_kinds={t["id"]: t["kind"] for t in rows},
        raise_on_error=True,
    )
    require(
        ROW.findall(body) == ROW.findall(mobile) and len(ROW.findall(body)) == len(rows),
        "checklist ID mismatch",
    )
    stats = {
        "mode": "1.2.0",
        "revision": display_revision,
        "phone_layout": eff_layout,
        "isolation_checked": True,
        "reference_only": sched_report["reference_only"],
        "count": sched_report["count"],
        "days": sched_report["days"],
        "minutes": sched_report["minutes"],
        "capacity": sched_report["capacity"],
        "optional": sched_report["optional"],
        "suspicious_chains": sched_report["suspicious_chains"],
        "justified_chains": sched_report["justified_chains"],
    }
    return {md_path: body, txt_path: mobile}, stats


def make(
    *,
    root: Path | None = None,
    phone_layout: str | None = None,
    out_meta: dict[str, Any] | None = None,
) -> tuple[dict[Path, str], dict[str, Any]]:
    if __package__:
        from . import schedule
    else:
        import schedule

    base, plan_path, md_path, txt_path = _paths(root)
    profile = read("student-profile.json", base=base)
    files = read("inventory.json", base=base)["files"]
    data = read("tasks.json", base=base)
    if is_v12_mode(profile, data):
        return _make_v12(
            root=root,
            base=base,
            plan_path=plan_path,
            md_path=md_path,
            txt_path=txt_path,
            profile=profile,
            files=files,
            data=data,
            phone_layout=phone_layout,
            out_meta=out_meta,
        )

    days = profile["days"]
    require(
        "extra" not in days
        and days
        and all(re.fullmatch(ID, k) and type(v) is int and v >= 0 for k, v in days.items()),
        "invalid daily capacity",
    )
    allowed = set(profile["topics"]) - set(profile["excluded"])
    held = set(profile["held"])
    aliases = profile.get("aliases", {})
    require(not set(aliases).intersection(aliases.values()), "flatten question aliases first")
    require(not held.intersection(aliases), "reserve canonical IDs")
    labels = {"extra": "If time remains", "done": "Done when", "help": "If stuck"}
    labels.update(data.get("labels", {}))
    title = plain(data["title"])
    md, phone = ["# " + title, ""], [title, ""]
    totals = dict.fromkeys(days, 0)
    optional = 0
    seen, released, signatures = set(profile.get("completed", [])), set(), set()
    last, last_day = -1, None
    rows = data["tasks"]
    require(rows, "no tasks")
    for t in rows:
        i, day, n, kind = t["id"], t["day"], t["min"], t["kind"]
        require(re.fullmatch(ID, i) and i not in seen, f"duplicate or invalid task {i}")
        require(
            kind in {"learn", "practice", "review", "mock", "correction", "diagnostic", "retry"},
            f"{i} invalid kind",
        )
        require(
            kind != "diagnostic" or schedule.is_diagnostic_authorized(profile.get("diagnostic")),
            f"{i} diagnostic not authorized",
        )
        require(type(n) is int and n > 0, f"{i} invalid duration")
        require(t["topics"] and set(t["topics"]) <= allowed, f"{i} topic outside scope")
        require(set(t["needs"]) <= seen, f"{i} missing or late prerequisite")
        rank = list(days).index(day) if day != "extra" else len(days)
        require(rank >= last, f"{i} days out of order")
        last = rank
        if day == "extra":
            optional += n
        else:
            totals[day] += n
            require(totals[day] <= days[day], f"{day} over budget at {i}")
        if day != last_day:
            heading = labels["extra"] if day == "extra" else day
            md.extend(["## " + plain(heading), ""])
            phone.extend([heading, ""])
            last_day = day
        _render_and_check_refs(
            t,
            files=files,
            held=held,
            aliases=aliases,
            released=released,
            signatures=signatures,
            root=root,
            md=md,
            phone=phone,
            labels=labels,
            artifacts_doc=subject_state.ArtifactRegistry(root if root is not None else Path.cwd()).load()
            if (root if root is not None else Path.cwd()).is_dir()
            else None,
        )
        seen.add(i)
    require(held == released, "unscheduled held questions " + str(held - released))
    plan = plan_path.read_text(encoding="utf-8")
    check_md(plan, root=root)
    for day, n in totals.items():
        expected = f"- {day} | {n}/{days[day]} min"
        require(expected in plan.splitlines(), "plan must contain " + expected)
    require(f"- +{optional} min" in plan.splitlines(), "optional total disagrees with plan")
    body, mobile = "\n".join(md) + "\n", "\n".join(phone) + "\n"
    check_md(body, root=root)
    require(
        ROW.findall(body) == ROW.findall(mobile) and len(ROW.findall(body)) == len(rows),
        "checklist ID mismatch",
    )
    legacy_mode = str(profile.get("validation_mode") or "v1.1.0").strip()
    return {md_path: body, txt_path: mobile}, dict(
        mode="1.1.0",
        validation_mode=legacy_mode,
        unverified_intervals=True,
        count=len(rows),
        days=totals,
        minutes=sum(totals.values()),
        capacity=sum(days.values()),
        optional=optional,
    )


def _tasks_labels(base: Path) -> dict[str, Any]:
    try:
        doc = read("tasks.json", base=base)
    except (OSError, KeyError, ValueError, TypeError):
        return {}
    labels = doc.get("labels") if isinstance(doc, dict) else None
    return labels if isinstance(labels, dict) else {}


def _on_disk_imports(root: Path, labels: dict[str, Any]) -> list[dict[str, Any]]:
    _base_dir, _plan, md_path, txt_path = _paths(root)
    imports: list[dict[str, Any]] = []
    for path in (md_path, txt_path):
        if path.is_file():
            parsed = progress.parse_checklist_progress(
                path.read_text(encoding="utf-8-sig"), labels=labels
            )
            parsed["source"] = path.name
            imports.append(parsed)
    return imports


def _verify_only(root: Path, outputs: dict[Path, str]) -> dict[str, Any]:
    """Validate structure/parity against tasks without rebuilding or stripping edits."""
    base, _plan, _md, _txt = _paths(root)
    labels = _tasks_labels(base)
    failures: list[str] = []
    unimported_checked: set[str] = set()
    unimported_notes: dict[str, list[str]] = {}
    for path, expected in outputs.items():
        if not path.is_file():
            failures.append(f"{path.name} missing")
            continue
        actual = path.read_text(encoding="utf-8-sig")
        parsed_actual = progress.parse_checklist_progress(actual, labels=labels)
        parsed_expected = progress.parse_checklist_progress(expected, labels=labels)
        unimported_checked.update(set(parsed_actual["checked"]) - set(parsed_expected["checked"]))
        for tid, notes in (parsed_actual.get("notes") or {}).items():
            known = set((parsed_expected.get("notes") or {}).get(tid, []))
            new_notes = [n for n in notes if n not in known]
            if new_notes:
                bucket = unimported_notes.setdefault(tid, [])
                for note in new_notes:
                    if note not in bucket:
                        bucket.append(note)
        norm_actual = progress.strip_student_edits(actual, labels=labels)
        norm_expected = progress.strip_student_edits(expected, labels=labels)
        if norm_actual != norm_expected:
            actual_lines = norm_actual.splitlines()
            expected_lines = norm_expected.splitlines()
            diff_line = next(
                (
                    idx + 1
                    for idx, pair in enumerate(zip(actual_lines, expected_lines))
                    if pair[0] != pair[1]
                ),
                min(len(actual_lines), len(expected_lines)) + 1,
            )
            failures.append(f"{path.name} differs from tasks.json at line {diff_line}")
        if path.suffix.lower() == ".md":
            lint_res = markdown_lint.lint_markdown(
                norm_actual, doc_name="STUDY_CHECKLIST.md", root=root
            )
            if not lint_res["ok"]:
                for violation in lint_res["violations"]:
                    failures.append(f"{path.name}: {violation.get('message') or violation.get('code')}")
    return {
        "ok": not failures,
        "verify_only": True,
        "unimported_checkmarks": sorted(unimported_checked),
        "unimported_notes": unimported_notes,
        "failures": failures,
    }


def _record_exported(root: Path, base: Path, stats: dict[str, Any]) -> None:
    try:
        tasks_doc = read("tasks.json", base=base)
        profile = read("student-profile.json", base=base)
    except (OSError, KeyError, ValueError, TypeError):
        return
    if not isinstance(tasks_doc, dict) or not isinstance(profile, dict):
        return
    doc = progress.load_progress(base)
    revision = stats.get("revision") if type(stats.get("revision")) is int else None
    if revision is None and type(tasks_doc.get("revision")) is int:
        revision = int(tasks_doc["revision"])
    completed: set[str] = set()
    task_order: list[str] = []
    notes_by_id: dict[str, list[str]] = {
        str(k): [str(x) for x in v if isinstance(x, str)]
        for k, v in (doc.get("notes") or {}).items()
        if isinstance(v, list)
    }
    for task in tasks_doc.get("tasks") or ():
        if isinstance(task, dict) and isinstance(task.get("id"), str):
            tid = task["id"].strip()
            task_order.append(tid)
            if task.get("checked") is True:
                completed.add(tid)
            task_notes = task.get("notes")
            if isinstance(task_notes, list) and task_notes:
                notes_by_id[tid] = [str(x) for x in task_notes if isinstance(x, str)]
    completed.update(x for x in profile.get("completed") or () if isinstance(x, str))
    for rec in profile.get("completed_records") or ():
        if isinstance(rec, dict) and isinstance(rec.get("id"), str):
            completed.add(rec["id"].strip())
    ordered = [tid for tid in task_order if tid in completed]
    ordered += [tid for tid in completed if tid not in set(ordered)]
    doc["exported_revision"] = revision
    doc["exported_checked"] = ordered
    doc["notes"] = notes_by_id
    progress.save_progress(base, doc)
    if notes_by_id:
        progress.write_notes_archive(base, notes_by_id, task_order)


def _sanitize_module_text(text: Any) -> str:
    cleaned = markdown_lint.strip_bidi_controls(str(text or "")).replace("\r\n", "\n").replace("\r", "\n")
    cleaned = cleaned.replace("$", "").replace("***", "**").replace("___", "__")
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = cleaned.replace("\\", "")
    return " ".join(cleaned.split()).strip()


_MODULE_TEXT: dict[str, dict[str, str]] = {
    "english": {
        "title": "{module} Study Plan",
        "no_exam_notice": "No past exams available; recurrence is unavailable and priorities follow curriculum emphasis.",
        "unusable_notice": "Past papers were found ({count} assessment(s)), but none are readable and comparable enough to establish a denominator; recurrence is unavailable.",
        "rec_no_exam": "Recurrence unavailable (no past exams)",
        "rec_unusable": "Recurrence unavailable (unreadable papers; no comparable denominator)",
        "rec_exams": "{present}/{readable} exams",
        "verb_read": "Read",
        "verb_solve": "Solve",
        "year_exam": "{year} exam",
        "h_essential": "Essential — 80/20",
        "h_excellence": "Beyond 80/20 — Road to Excellence",
        "milestone": "Essential — 80/20 complete (stop here or continue with Beyond 80/20 — Road to Excellence below)",
        "milestone_mobile_title": "Essential — 80/20 complete",
        "milestone_mobile_hint": "Stop here or continue below.",
        "no_extra_work": "All in-scope syllabus topics and variations are already covered in Essential (80/20); no extra in-scope work remains.",
        "h_excluded": "Excluded by exam guidance",
        "h_gaps": "Evidence gaps",
        "missing_foundation_prefix": "Missing foundation:",
        "note": "Note",
        "hist_suffix": " (historical: {present}/{readable} exams)",
    },
    "french": {
        "title": "Plan d'étude {module}",
        "no_exam_notice": "Aucun examen antérieur disponible ; la récurrence est indisponible et les priorités suivent l'accent du programme.",
        "unusable_notice": "Des sujets antérieurs ont été trouvés ({count} épreuve(s)), mais aucun n'est suffisamment lisible et comparable pour établir un dénominateur ; la récurrence est indisponible.",
        "rec_no_exam": "Récurrence indisponible (aucun examen antérieur)",
        "rec_unusable": "Récurrence indisponible (sujets illisibles ; aucun dénominateur comparable)",
        "rec_exams": "{present}/{readable} examens",
        "verb_read": "Lire",
        "verb_solve": "Résoudre",
        "year_exam": "examen {year}",
        "h_essential": "Essentiel — 80/20",
        "h_excellence": "Au-delà du 80/20 — Vers l'excellence",
        "milestone": "Essentiel — 80/20 terminé (arrêtez-vous ici ou continuez avec Au-delà du 80/20 — Vers l'excellence ci-dessous)",
        "milestone_mobile_title": "Essentiel — 80/20 terminé",
        "milestone_mobile_hint": "Arrêtez-vous ici ou continuez.",
        "no_extra_work": "Tous les sujets et variantes au programme sont déjà couverts dans Essentiel (80/20) ; aucun travail supplémentaire au programme ne reste.",
        "h_excluded": "Exclu selon les consignes d'examen",
        "h_gaps": "Lacunes de preuves",
        "missing_foundation_prefix": "Base manquante :",
        "note": "Remarque",
        "hist_suffix": " (historique : {present}/{readable} examens)",
    },
    "arabic": {
        "title": "خطة دراسة {module}",
        "no_exam_notice": "لا توجد امتحانات سابقة متاحة؛ التكرار غير متاح والأولويات تتبع تركيز المنهج.",
        "unusable_notice": "تم العثور على أوراق امتحانات سابقة ({count})، لكن لا توجد أوراق مقروءة وقابلة للمقارنة بما يكفي لتحديد مقام؛ التكرار غير متاح.",
        "rec_no_exam": "التكرار غير متاح (لا توجد امتحانات سابقة)",
        "rec_unusable": "التكرار غير متاح (أوراق غير مقروءة؛ لا يوجد مقام قابل للمقارنة)",
        "rec_exams": "التكرار: {present}/{readable} امتحانات",
        "verb_read": "اقرأ",
        "verb_solve": "حلّ",
        "year_exam": "امتحان {year}",
        "h_essential": "الأساسي — 80/20",
        "h_excellence": "ما بعد 80/20 — نحو التميز",
        "milestone": "اكتمل الأساسي — 80/20 (توقف هنا أو تابع مع ما بعد 80/20 — نحو التميز أدناه)",
        "milestone_mobile_title": "اكتمل الأساسي — 80/20",
        "milestone_mobile_hint": "توقف هنا أو تابع أدناه.",
        "no_extra_work": "جميع مواضيع المنهج وتنويعاته مغطاة بالفعل في الأساسي (80/20)؛ لا يوجد عمل إضافي متبقٍ ضمن المنهج.",
        "h_excluded": "مستبعد وفق توجيهات الامتحان",
        "h_gaps": "فجوات في الأدلة",
        "missing_foundation_prefix": "أساس مفقود:",
        "note": "ملاحظة",
        "hist_suffix": " (تاريخيًا: {present}/{readable} امتحانات)",
    },
}


def _has_bidi_control(text: str) -> str | None:
    hit = markdown_lint.find_bidi_control(text)
    if hit is None:
        return None
    lineno, ch = hit
    return f"line {lineno}: disallowed Unicode bidi control U+{ord(ch):04X}"


def _friendly_source_label(task: dict[str, Any], locator: str, *, lang: str = "english") -> str:
    tx = _MODULE_TEXT.get(lang, _MODULE_TEXT["english"])
    if task.get("kind") == "exam_practice" and task.get("year"):
        return tx["year_exam"].format(year=str(task["year"]))
    if locator:
        return Path(locator).name
    return _sanitize_module_text(task.get("title") or "source")


def _format_topic_recurrence_line(
    topic_block: dict[str, Any],
    *,
    is_no_exam: bool,
    is_unusable: bool,
    bold: bool = True,
    lang: str = "english",
) -> str:
    tx = _MODULE_TEXT.get(lang, _MODULE_TEXT["english"])
    if is_no_exam:
        return tx["rec_no_exam"]
    rec = topic_block.get("recurrence")
    if isinstance(rec, dict) and rec.get("cohorts"):
        lines = []
        for row in rec["cohorts"]:
            label = _sanitize_module_text(row["cohort"]) + ":"
            detail = _format_topic_recurrence_line(
                {"recurrence": row, "question_types": row["question_types"]},
                is_no_exam=False, is_unusable=is_unusable, bold=bold, lang=lang,
            )
            lines.append(f"{label} {detail}")
        return ("\n\n" if bold else "\n").join(lines)
    if is_unusable or not isinstance(rec, dict) or int(rec.get("readable_sittings", 0)) <= 0:
        return tx["rec_unusable"]
    present = int(rec.get("present_sittings", 0))
    readable = int(rec.get("readable_sittings", 0))
    core = tx["rec_exams"].format(present=present, readable=readable)
    head = f"**{core}**" if bold else core
    parts = [head]
    for qt in (topic_block.get("question_types") or ()):
        if isinstance(qt, dict):
            q_label = _sanitize_module_text(qt.get("label") or qt.get("family_id") or "")
            q_pres = int(qt.get("present_sittings", 0))
            if q_label:
                if lang == "arabic":
                    parts.append(f"{q_label} ({q_pres}×)")
                else:
                    parts.append(f"{q_label} {q_pres}×")
    return " · ".join(parts)


def _append_verbatim_ref_details(ref: str, details: list[str], *, lang: str = "english") -> str:
    """Append verbatim passage/exercise/topic labels after the page/exercise descriptor without duplication."""
    sep = "، " if lang == "arabic" else ", "
    if " — " in ref:
        head, tail = ref.split(" — ", 1)
        existing_low = tail.casefold()
        additions: list[str] = []
        for raw in details:
            cleaned = _sanitize_module_text(raw)
            if not cleaned or cleaned.casefold() in existing_low:
                continue
            additions.append(cleaned)
            existing_low = f"{existing_low} {cleaned.casefold()}"
        if not additions:
            return ref
        return f"{head} — {tail}{sep}{sep.join(additions)}"
    additions = []
    seen_low: set[str] = set()
    for raw in details:
        cleaned = _sanitize_module_text(raw)
        if not cleaned or cleaned.casefold() in seen_low:
            continue
        additions.append(cleaned)
        seen_low.add(cleaned.casefold())
    if not additions:
        return ref
    return f"{ref} — {sep.join(additions)}"


def _task_verbatim_details(task: dict[str, Any], *, enclosing_topic: str = "") -> list[str]:
    kind = str(task.get("kind") or "").strip().casefold()
    enc_norm = _sanitize_module_text(enclosing_topic).casefold() if enclosing_topic else ""

    def _keep_topic(topic_val: str, has_other: bool) -> bool:
        if not topic_val:
            return False
        if has_other and enc_norm and _sanitize_module_text(topic_val).casefold() == enc_norm:
            return False
        return True

    if kind == "read":
        for key in ("passage_label", "section_heading", "passage_title", "reading_label", "worked_example"):
            val = task.get(key)
            if isinstance(val, str) and val.strip():
                return [val.strip()]
            if isinstance(val, dict):
                nested = val.get("title") or val.get("label") or val.get("id")
                if isinstance(nested, str) and nested.strip():
                    return [nested.strip()]
        return []
    detail_key = {"td_tp": "exercise_label", "exam_practice": "family_label"}.get(kind)
    if detail_key is not None:
        primary_lbl = str(task.get(detail_key) or "").strip()
        topic_lbl = str(task.get("topic_label") or "").strip()
        has_other = bool(primary_lbl or str(task.get("exercise") or "").strip() or str(task.get("subpart") or "").strip())
        out = [primary_lbl] if primary_lbl else []
        if _keep_topic(topic_lbl, has_other):
            out.append(topic_lbl)
        return out
    return []


MOBILE_WRAP_WIDTH = 44
MOBILE_RULE_WIDTH = 28
MOBILE_SHORT_FORMULA_MAX = 16
MOBILE_RULE_HEAVY = "=" * min(MOBILE_RULE_WIDTH, MOBILE_WRAP_WIDTH)
MOBILE_RULE_LIGHT = "-" * min(MOBILE_RULE_WIDTH, MOBILE_WRAP_WIDTH)
_MOBILE_RULE_RE = re.compile(r"^(?:={3,}|-{3,})$")
_MOBILE_RECURRENCE_LINE_RE = re.compile(
    r"^(?:\d+/\d+\s+|التكرار:|Recurrence unavailable|Récurrence indisponible|التكرار غير متاح)"
)


def _split_formula_at_math_boundaries(expr: str, *, width: int, indent: str) -> list[str]:
    """Break an overlong formula at mathematical operator boundaries while keeping tokens intact."""
    full = f"{indent}{expr}"
    if len(full) <= width:
        return [full]

    def _split_chunk(chunk: str, seps: tuple[str, ...]) -> list[str]:
        if len(indent) + len(chunk) <= width or not seps:
            return [chunk]
        sep = seps[0]
        rest_seps = seps[1:]
        if sep not in chunk:
            return _split_chunk(chunk, rest_seps)
        pieces = chunk.split(sep)
        grouped: list[str] = []
        cur = pieces[0]
        for part in pieces[1:]:
            candidate = cur + sep + part
            if len(indent) + len(candidate) <= width:
                cur = candidate
            elif sep == ", ":
                # Keep comma trailing on the previous line so space-rejoining preserves "a, b".
                grouped.extend(_split_chunk(cur + ",", rest_seps))
                cur = part
            else:
                grouped.extend(_split_chunk(cur, rest_seps))
                cur = sep.lstrip() + part
        grouped.extend(_split_chunk(cur, rest_seps))
        return grouped

    seps = (" = ", " ≤ ", " ≥ ", " ≠ ", " ≈ ", " ⇒ ", " ⇔ ", " + ", " − ", " - ", ", ")
    return [f"{indent}{part}" for part in _split_chunk(expr, seps)]


def _format_mobile_note_lines(
    note: str,
    *,
    note_label: str,
    width: int = MOBILE_WRAP_WIDTH,
    allow_formula_unwrap: bool = False,
) -> list[str]:
    """Format a mobile task note, unwrapping only known generated math backticks onto clean lines."""
    first_prefix = f"  {note_label} — "
    prose_indent = "  "
    formula_indent = "    "
    if (
        not allow_formula_unwrap
        or "`" not in note
        or "``" in note
        or note.count("`") % 2 != 0
    ):
        return _wrap_mobile_lines(
            f"{note_label} — {note}",
            width=width,
            initial_indent=prose_indent,
            subsequent_indent=formula_indent,
        )

    raw_tokens = re.split(r"`([^`]+)`", note)
    has_known_formula = any(
        progress.is_known_formula_span(raw_tokens[idx])
        for idx in range(1, len(raw_tokens), 2)
    )
    if not has_known_formula:
        return _wrap_mobile_lines(
            f"{note_label} — {note}",
            width=width,
            initial_indent=prose_indent,
            subsequent_indent=formula_indent,
        )

    # Collapse any non-formula backticked spans back into prose with their literal backticks intact.
    tokens: list[str] = [raw_tokens[0]]
    idx = 1
    while idx < len(raw_tokens):
        span = raw_tokens[idx]
        after = raw_tokens[idx + 1] if idx + 1 < len(raw_tokens) else ""
        if progress.is_known_formula_span(span):
            tokens.append(span)
            tokens.append(after)
        else:
            tokens[-1] = f"{tokens[-1]}`{span}`{after}"
        idx += 2

    out: list[str] = []
    first_line = True

    def _emit_prose(text: str) -> None:
        nonlocal first_line
        clean = text.strip()
        if not clean:
            return
        prefix = first_prefix if first_line else prose_indent
        first_line = False
        out.extend(
            _wrap_mobile_lines(
                clean,
                width=width,
                initial_indent=prefix,
                subsequent_indent=formula_indent,
            )
        )

    def _emit_formula(expr: str) -> None:
        nonlocal first_line
        if first_line:
            out.append(first_prefix.rstrip())
            first_line = False
        out.extend(_split_formula_at_math_boundaries(expr, width=width, indent=formula_indent))

    i = 0
    while i < len(tokens):
        prose = tokens[i].strip()
        next_formula = tokens[i + 1].strip() if i + 1 < len(tokens) else None
        after_raw = tokens[i + 2] if i + 2 < len(tokens) else ""

        if prose.startswith("."):
            prose = prose[1:].strip()

        leading_punct_m = re.match(r"^\s*([.,;:])(.*)$", after_raw) if next_formula is not None else None
        trailing_punct = leading_punct_m.group(1) if leading_punct_m else ""
        active_indent = first_prefix if first_line else prose_indent
        if (
            prose
            and next_formula is not None
            and len(next_formula) <= MOBILE_SHORT_FORMULA_MAX
            and len(active_indent) + len(prose) + 1 + len(next_formula) + len(trailing_punct) <= width
        ):
            _emit_prose(f"{prose} {next_formula}{trailing_punct}")
            if leading_punct_m is not None:
                tokens[i + 2] = leading_punct_m.group(2)
            i += 2
            continue

        if prose:
            _emit_prose(prose)
        if next_formula is not None:
            _emit_formula(next_formula)
        i += 2

    return out


def _wrap_mobile_lines(
    text: str,
    *,
    width: int = MOBILE_WRAP_WIDTH,
    initial_indent: str = "",
    subsequent_indent: str = "",
) -> list[str]:
    """Wrap plain-text mobile output line by line without breaking words, hyphens, or adding bidi controls."""
    wrapped: list[str] = []
    for raw_line in text.splitlines():
        if not raw_line.strip():
            wrapped.append("")
            continue
        lines = textwrap.wrap(
            raw_line,
            width=width,
            initial_indent=initial_indent,
            subsequent_indent=subsequent_indent,
            break_long_words=False,
            break_on_hyphens=False,
        )
        wrapped.extend(lines or [initial_indent.rstrip()])
    return wrapped


def _format_module_task_row(
    task: dict[str, Any],
    *,
    checked: bool,
    root: Path | None,
    lang: str = "english",
    enclosing_topic: str = "",
    native_pdf_subject_id: str | None = None,
) -> tuple[str, str]:
    tid = str(task.get("id") or "").strip()
    require(re.fullmatch(ID, tid), f"invalid task ID {tid!r}")
    tx = _MODULE_TEXT.get(lang, _MODULE_TEXT["english"])
    mark = "x" if checked else " "
    verb = tx["verb_read"] if task.get("kind") == "read" else tx["verb_solve"]
    locator = str(task.get("source_locator") or "").strip()
    label = _friendly_source_label(task, locator, lang=lang)
    pages = task.get("pages")
    exercise = task.get("exercise")
    subpart = task.get("subpart")
    md_ref = markdown_lint.format_source_ref_md(
        locator,
        label=label,
        pages=pages,
        exercise=exercise,
        subpart=subpart,
        root=root,
        bold=True,
        lang=lang,
    )
    path_line, desc_line, is_valid_path = markdown_lint.format_source_ref_plain_parts(
        locator,
        label=label,
        pages=pages,
        exercise=exercise,
        subpart=subpart,
        root=root,
        lang=lang,
    )
    details = _task_verbatim_details(task, enclosing_topic=enclosing_topic)
    if details:
        md_ref = _append_verbatim_ref_details(md_ref, details, lang=lang)
    native_suffix = markdown_lint.format_native_pdf_suffix(
        locator,
        pages=pages,
        subject_id=native_pdf_subject_id,
        root=root,
        lang=lang,
    )
    if native_suffix:
        md_ref = f"{md_ref}{native_suffix}"
    _, page_text = markdown_lint.format_page_range(pages, lang=lang)
    ex_text = markdown_lint.format_exercise_ref(exercise, subpart, lang=lang)
    head_parts: list[str] = []
    seen_head: set[str] = set()
    fallback_head = ex_text or (Path(locator).stem if locator else label)
    for raw_detail in (details if details else [fallback_head]):
        cleaned = _sanitize_module_text(raw_detail)
        if cleaned and cleaned.casefold() not in seen_head:
            head_parts.append(cleaned)
            seen_head.add(cleaned.casefold())
    sep = "، " if lang == "arabic" else ", "
    head_title = sep.join(head_parts)
    head_raw = f"[{mark}] {tid} {verb} — {head_title}" if head_title else f"[{mark}] {tid} {verb}"
    txt_lines = _wrap_mobile_lines(head_raw, width=MOBILE_WRAP_WIDTH, initial_indent="", subsequent_indent="    ")
    if is_valid_path:
        combined = f"  {path_line} · {page_text}" if page_text else ""
        if combined and len(combined) <= MOBILE_WRAP_WIDTH:
            txt_lines.append(combined)
        else:
            line = "  "
            for part in re.findall(r"[^/]+/?", path_line):
                if line.strip() and len(line + part) > MOBILE_WRAP_WIDTH:
                    txt_lines.append(line)
                    line = "    "
                line += part
            txt_lines.append(line)
            if page_text:
                txt_lines.extend(
                    _wrap_mobile_lines(page_text, width=MOBILE_WRAP_WIDTH, initial_indent="  ", subsequent_indent="    ")
                )
        if ex_text:
            txt_lines.extend(
                _wrap_mobile_lines(ex_text, width=MOBILE_WRAP_WIDTH, initial_indent="  ", subsequent_indent="    ")
            )
    else:
        txt_lines.extend(_wrap_mobile_lines(path_line, width=MOBILE_WRAP_WIDTH, initial_indent="  ", subsequent_indent="    "))
        if desc_line:
            txt_lines.extend(_wrap_mobile_lines(desc_line, width=MOBILE_WRAP_WIDTH, initial_indent="  ", subsequent_indent="    "))
    return (f"- [{mark}] {tid} {verb} {md_ref}", "\n".join(txt_lines))


class ModuleStructure(NamedTuple):
    title: str
    revision: int | None
    sections: list[str]
    headings: list[str]
    milestones: list[tuple[bool, str, bool]]
    tasks: list[tuple[bool, str]]
    orphans: list[str]
    callouts: list[tuple[str, str]]


def _extract_module_structure(text: str, *, is_md: bool) -> ModuleStructure:
    lines = text.splitlines()
    title = ""
    revision: int | None = None
    body_start = 2
    if is_md:
        if lines:
            raw_title = lines[0][2:].strip() if lines[0].startswith("# ") else lines[0].strip()
            title = markdown_lint.strip_bidi_controls(raw_title)
        if len(lines) >= 2:
            rev_m = _REV_LINE_RE.match(markdown_lint.strip_bidi_controls(lines[1]).strip())
            if rev_m:
                revision = int(rev_m.group(1))
    else:
        title_parts: list[str] = []
        idx = 0
        while idx < len(lines):
            clean = markdown_lint.strip_bidi_controls(lines[idx]).strip()
            if not clean:
                break
            rev_m = _REV_LINE_RE.match(clean)
            if rev_m and title_parts:
                revision = int(rev_m.group(1))
                idx += 1
                break
            title_parts.append(clean)
            idx += 1
        title = " ".join(title_parts)
        body_start = idx
    sections: list[str] = []
    headings: list[str] = []
    milestones: list[tuple[bool, str, bool]] = []
    tasks: list[tuple[bool, str]] = []
    orphan_tasks: list[str] = []
    callouts: list[tuple[str, str]] = []
    task_pat = _MD_TASK_RE if is_md else _TXT_TASK_RE
    alt_pat = re.compile(r"^(?:- )?\[([xX ])\] (" + progress._MOD_ID + r") ")
    ms_pat = re.compile(r"^- \[([xX ])\] (.+)$") if is_md else re.compile(r"^\[([xX ])\] (.+)$")
    current_topic: str | None = None
    body_non_empty = [
        (i, markdown_lint.strip_bidi_controls(ln).strip())
        for i, ln in enumerate(lines[body_start:], start=body_start)
        if ln.strip()
    ]
    non_empty_pos = {line_idx: pos for pos, (line_idx, _) in enumerate(body_non_empty)}

    def _is_mobile_block_boundary(raw_ln: str) -> bool:
        cl = markdown_lint.strip_bidi_controls(raw_ln)
        st = cl.strip()
        if not st or _MOBILE_RULE_RE.match(st):
            return True
        if re.match(r"^\d+\.\s+", cl):
            return True
        mf_p, _ = progress.strip_missing_foundation_prefix(cl)
        if mf_p is not None:
            return True
        if raw_ln.startswith("[") and (task_pat.match(cl) or alt_pat.match(cl) or ms_pat.match(cl)):
            return True
        return False

    has_variant_b_rules = (not is_md) and any(
        re.fullmatch(r"={3,}", markdown_lint.strip_bidi_controls(ln).strip())
        for ln in lines
    )

    def _is_mobile_recurrence_line(raw_ln: str) -> bool:
        cl = markdown_lint.strip_bidi_controls(raw_ln)
        if raw_ln.startswith(" "):
            return False
        st = cl.strip()
        if _MOBILE_RECURRENCE_LINE_RE.match(st):
            return True
        if any(tok in st for tok in ("التكرار:", "Recurrence unavailable", "Récurrence indisponible", "التكرار غير متاح")):
            return True
        if " · " in st and "×" in st:
            return True
        if ":" in st and re.search(r":\s*\d+/\d+\b", st):
            return True
        return False

    line_idx = body_start
    while line_idx < len(lines):
        line = lines[line_idx]
        clean_line = markdown_lint.strip_bidi_controls(line)
        if is_md and line.startswith("## "):
            sections.append(clean_line[3:].strip())
            current_topic = None
            line_idx += 1
            continue
        if is_md and line.startswith("### "):
            heading = clean_line[4:].strip()
            headings.append(heading)
            current_topic = heading
            line_idx += 1
            continue
        if not is_md and re.match(r"^\d+\.\s+", clean_line):
            parts = [clean_line.strip()]
            j = line_idx + 1
            if has_variant_b_rules:
                # Variant B indents wrapped topic heading continuations; column-0 lines start recurrence.
                while j < len(lines) and lines[j].startswith(" ") and not _is_mobile_block_boundary(lines[j]):
                    parts.append(markdown_lint.strip_bidi_controls(lines[j]).strip())
                    j += 1
            else:
                while j < len(lines) and not _is_mobile_block_boundary(lines[j]) and not _is_mobile_recurrence_line(lines[j]):
                    parts.append(markdown_lint.strip_bidi_controls(lines[j]).strip())
                    j += 1
            heading = " ".join(parts)
            headings.append(heading)
            current_topic = heading
            line_idx = j
            continue
        mf_prefix, mf_rest = progress.strip_missing_foundation_prefix(clean_line)
        if mf_prefix is not None:
            if not is_md:
                parts = [mf_rest] if mf_rest else []
                j = line_idx + 1
                while j < len(lines) and not _is_mobile_block_boundary(lines[j]):
                    parts.append(markdown_lint.strip_bidi_controls(lines[j]).strip())
                    j += 1
                callouts.append((mf_prefix, " ".join(parts)))
                line_idx = j
            else:
                callouts.append((mf_prefix, mf_rest))
                line_idx += 1
            continue
        tm = task_pat.match(clean_line) or alt_pat.match(clean_line)
        if tm and (not is_md or line.startswith("- [")):
            if is_md or line.startswith("["):
                tid = tm.group(2)
                tasks.append((tm.group(1).strip() != "", tid))
                if is_md and current_topic is None:
                    orphan_tasks.append(tid)
                line_idx += 1
                continue
        mm = ms_pat.match(clean_line)
        if mm:
            start_pos = non_empty_pos.get(line_idx)
            end_idx = line_idx
            ms_parts = [mm.group(2).strip()]
            if not is_md:
                j = line_idx + 1
                while j < len(lines) and not _is_mobile_block_boundary(lines[j]):
                    ms_parts.append(markdown_lint.strip_bidi_controls(lines[j]).strip())
                    end_idx = j
                    j += 1
                line_idx = j
            else:
                line_idx += 1
            end_pos = non_empty_pos.get(end_idx)
            framed = (
                start_pos is not None
                and end_pos is not None
                and start_pos > 0
                and end_pos + 1 < len(body_non_empty)
                and bool(progress.LIGHT_RULE_RE.match(body_non_empty[start_pos - 1][1]))
                and bool(progress.LIGHT_RULE_RE.match(body_non_empty[end_pos + 1][1]))
            )
            milestones.append((mm.group(1).strip() != "", " ".join(ms_parts), framed))
            continue
        line_idx += 1
    return ModuleStructure(title, revision, sections, headings, milestones, tasks, orphan_tasks, callouts)


def _collect_private_justification_strings(study_plan: dict[str, Any]) -> list[str]:
    """Collect private reading rationale strings that must never appear in student-facing outputs."""
    collected: list[str] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        if not isinstance(val, str):
            return
        norm = " ".join(val.split()).strip()
        if len(norm) >= 8 and norm.casefold() not in seen:
            seen.add(norm.casefold())
            collected.append(norm)

    raw_map = study_plan.get("reading_justifications")
    if isinstance(raw_map, dict):
        for entry in raw_map.values():
            if isinstance(entry, dict):
                _add(entry.get("without_it"))
    for list_key in ("tasks", "optional_tasks"):
        for task in study_plan.get(list_key) or ():
            if isinstance(task, dict):
                _add(task.get("without_it"))
                just = task.get("justification")
                if isinstance(just, dict):
                    _add(just.get("without_it"))
    for blk_key in ("core_topics", "optional_topics"):
        for blk in study_plan.get(blk_key) or ():
            if isinstance(blk, dict):
                for task in blk.get("tasks") or ():
                    if isinstance(task, dict):
                        _add(task.get("without_it"))
                        just = task.get("justification")
                        if isinstance(just, dict):
                            _add(just.get("without_it"))
    return collected


def _assert_no_private_justifications_leaked(study_plan: dict[str, Any], outputs: dict[str, str]) -> None:
    rationales = _collect_private_justification_strings(study_plan)
    for fname, body in outputs.items():
        if "needed_by_task_ids" in body or "without_it" in body:
            raise ValueError(f"Private reading justification field leaked into {fname}")
        norm_body = " ".join(body.split()).casefold()
        for rationale in rationales:
            if rationale.casefold() in norm_body:
                raise ValueError(f"Private reading justification leaked into {fname}")


def _validate_task_verbatim_parity(plan_md: str, mobile_txt: str) -> list[str]:
    """Verify each mobile task block retains the desktop task's source path, locator, and verbatim labels."""
    task_id_re = re.compile(r"^(?:- )?\[([xX ])\] (" + progress._MOD_ID + r") (.+)$")
    md_link_re = re.compile(r"\]\(([^)]+)\)(?:\*\*)?")
    native_action_suffix_re = re.compile(r"\s+·\s+\[[^\[\]]+\]\(study-plan-pdf://[^)]+\)\s*$")
    note_prefix_re = re.compile(r"^(?:Note — |Remarque — |ملاحظة — |Notes?:)")
    desktop_expectations: list[tuple[str, str | None, list[str]]] = []
    for raw_ln in plan_md.splitlines():
        if not raw_ln.startswith("- ["):
            continue
        cl = markdown_lint.strip_bidi_controls(raw_ln)
        m = task_id_re.match(cl)
        if not m:
            continue
        tid = m.group(2)
        rest = native_action_suffix_re.sub("", m.group(3))
        expected_path: str | None = None
        after_ref = rest
        lm = md_link_re.search(rest)
        if lm:
            expected_path = unquote(lm.group(1).split("#", 1)[0])
            after_ref = rest[lm.end():]
        segments: list[str] = []
        if " — " in after_ref:
            tail = after_ref.split(" — ", 1)[1]
            for seg in re.split(r"(?:,\s+|،\s+)", tail):
                clean_seg = " ".join(seg.split()).strip()
                if clean_seg:
                    segments.append(clean_seg)
        desktop_expectations.append((tid, expected_path, segments))

    mob_lines = progress.join_mobile_paths(mobile_txt).splitlines()
    mobile_blocks: dict[str, str] = {}
    idx = 0
    while idx < len(mob_lines):
        raw_ln = mob_lines[idx]
        if raw_ln.startswith("["):
            cl = markdown_lint.strip_bidi_controls(raw_ln)
            m = task_id_re.match(cl)
            if m:
                tid = m.group(2)
                parts = [cl.strip()]
                j = idx + 1
                while j < len(mob_lines):
                    nxt = mob_lines[j]
                    if not nxt.strip() or not nxt.startswith("  "):
                        break
                    nxt_clean = markdown_lint.strip_bidi_controls(nxt).strip()
                    if note_prefix_re.match(nxt_clean):
                        break
                    parts.append(nxt_clean)
                    j += 1
                mobile_blocks[tid] = " ".join(" ".join(parts).split())
                idx = j
                continue
        idx += 1

    violations: list[str] = []
    for tid, expected_path, segments in desktop_expectations:
        mob_norm = mobile_blocks.get(tid)
        if mob_norm is None:
            continue
        if expected_path and expected_path not in mob_norm:
            violations.append(f"task {tid} missing source path on mobile: {expected_path!r}")
        for seg in segments:
            if seg not in mob_norm:
                violations.append(f"task {tid} missing verbatim label/locator on mobile: {seg!r}")
    return violations


def validate_module_parity(
    plan_md: str,
    mobile_txt: str,
    *,
    raise_on_error: bool = False,
) -> dict[str, Any]:
    """Verify title, revision, sections, topic order, milestone framing, task IDs, bidi balance, and plain-text mobile rules."""
    violations: list[str] = []
    if "](" in mobile_txt:
        violations.append("mobile checklist must not contain Markdown links")
    for name, body in (("plan", plan_md), ("mobile", mobile_txt)):
        if ".exam-prep/" in body:
            violations.append(f"{name} output must not expose internal .exam-prep/ paths")
        if "needed_by_task_ids" in body or "without_it" in body:
            violations.append(f"{name} output must not leak private reading justification fields")
        bidi_err = _has_bidi_control(body)
        if bidi_err:
            violations.append(f"{name} contains disallowed Unicode bidi control ({bidi_err})")

    md = _extract_module_structure(plan_md, is_md=True)
    txt = _extract_module_structure(mobile_txt, is_md=False)

    if md.title != txt.title:
        violations.append(f"title mismatch: plan={md.title!r} mobile={txt.title!r}")
    if md.revision != txt.revision:
        violations.append(f"revision mismatch: plan={md.revision!r} mobile={txt.revision!r}")
    if md.sections:
        mobile_blocks: list[str] = []
        buf: list[str] = []
        for raw_ln in mobile_txt.splitlines():
            clean_ln = markdown_lint.strip_bidi_controls(raw_ln).strip()
            if clean_ln and not _MOBILE_RULE_RE.match(clean_ln):
                buf.append(clean_ln)
            elif buf:
                mobile_blocks.append(" ".join(buf))
                buf = []
        if buf:
            mobile_blocks.append(" ".join(buf))
        cursor = 0
        for sec in md.sections:
            try:
                cursor = mobile_blocks.index(sec, cursor) + 1
            except ValueError:
                violations.append(f"section heading missing or out of order on mobile: {sec!r}")
                break
    if md.headings != txt.headings:
        violations.append(f"topic headings mismatch: plan={md.headings!r} mobile={txt.headings!r}")
    if md.orphans:
        violations.append(f"ungrouped orphan tasks in plan: {md.orphans!r}")
    for name, entries in (("plan", md.milestones), ("mobile", txt.milestones)):
        for _, _, framed in entries:
            if not framed:
                violations.append(f"{name} essential milestone must be framed between horizontal rules")
    allowed_milestone_pairs = {
        (tx["milestone"], f"{tx['milestone_mobile_title']} {tx['milestone_mobile_hint']}")
        for tx in _MODULE_TEXT.values()
    }
    if len(md.milestones) != len(txt.milestones) or any(
        m_chk != t_chk
        or m_fr != t_fr
        or (m_txt != t_txt and (m_txt, t_txt) not in allowed_milestone_pairs)
        for (m_chk, m_txt, m_fr), (t_chk, t_txt, t_fr) in zip(md.milestones, txt.milestones)
    ):
        violations.append(f"essential milestone mismatch: plan={md.milestones!r} mobile={txt.milestones!r}")
    if md.callouts != txt.callouts:
        violations.append(f"missing-foundation callout mismatch: plan={md.callouts!r} mobile={txt.callouts!r}")
    if md.tasks != txt.tasks:
        violations.append(f"task order/status mismatch: plan={md.tasks!r} mobile={txt.tasks!r}")
    else:
        violations.extend(_validate_task_verbatim_parity(plan_md, mobile_txt))

    if raise_on_error and violations:
        raise ValueError("Module checklist parity failed: " + "; ".join(violations))
    return {
        "ok": not violations,
        "count": len(md.tasks),
        "revision": md.revision,
        "violations": violations,
    }


def _collect_module_checked_ids(
    root: Path,
    base: Path,
    *,
    module_names: dict[str, str],
    explicit_completed: set[str] | None = None,
) -> set[str]:
    return set(
        progress.reconcile_module_progress(
            root,
            base,
            module_names=module_names,
            explicit_completed=explicit_completed,
        )["checked"]
    )


def _is_obsolete_simplified_locator(locator: str, *, suppress_report_name: str | None = None) -> bool:
    if locator in subject_state.OBSOLETE_SIMPLIFIED_FIXED_NAMES:
        return True
    if subject_state.MOCK_FILE_RE.match(locator) or subject_state.MARKING_FILE_RE.match(locator):
        return True
    if suppress_report_name and locator == suppress_report_name:
        return True
    return False


def _has_exam_report(study_plan: dict, products: dict) -> bool:
    assessments = (products.get("question_bank") or {}).get("assessments") or ()
    return any(isinstance(a, dict) for a in assessments) and not any(
        doc.get("is_no_exam") for doc in (
            study_plan, products.get("topic_priorities") or {}, products.get("frequency_matrix") or {}
        )
    )


def render_module_outputs(
    *,
    module_name: str,
    study_plan: dict[str, Any],
    synthesis_products: dict[str, dict[str, Any]],
    exam_guidance: dict[str, Any] | None = None,
    root: Path | None = None,
    checked_ids: set[str] | frozenset[str] | None = None,
    notes_by_id: dict[str, list[str]] | None = None,
    essential_milestone_checked: bool = False,
    revision: int = 1,
    output_language: str | None = None,
    language_mix_instructions: str | None = None,
    native_pdf_subject_id: str | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Render exact module-named plan, mobile checklist, and optional exam patterns report (#23, #24)."""
    tp = synthesis_products.get("topic_priorities") or {}
    freq = synthesis_products.get("frequency_matrix") or {}
    qb = synthesis_products.get("question_bank") or {}
    assessments = [a for a in (qb.get("assessments") or ()) if isinstance(a, dict)]
    is_no_exam = not _has_exam_report(study_plan, synthesis_products)
    by_family_freq = freq.get("by_family") or {}
    any_readable = any(int((e or {}).get("total_readable_sittings", 0)) > 0 for e in by_family_freq.values())
    is_unusable = (not is_no_exam) and (not any_readable)
    include_report = not is_no_exam

    eff_lang_raw = output_language if output_language is not None else study_plan.get("output_language")
    lang_cfg = markdown_lint.rendering_language(
        eff_lang_raw,
        language_mix_instructions or study_plan.get("language_mix_instructions"),
    )
    base_lang = lang_cfg["base"]
    tx = _MODULE_TEXT[base_lang]

    names = subject_state.module_output_names(module_name, include_report=include_report)
    clean_module = " ".join(module_name.split()).strip()
    done_set = set(checked_ids or ())
    notes_map: dict[str, list[str]] = {
        str(k).strip(): [str(x).strip() for x in v if str(x).strip()]
        for k, v in (notes_by_id or {}).items()
        if isinstance(v, list)
    }
    canonical_root = Path(root).resolve() if root is not None else None

    def _append_missing_foundations(entries: list[Any]) -> None:
        prefix = tx["missing_foundation_prefix"]
        for raw in entries:
            if isinstance(raw, str):
                detail_raw = raw
            elif isinstance(raw, dict):
                detail_raw = raw.get("detail") or raw.get("foundation") or ""
            else:
                continue
            _, stripped_detail = progress.strip_missing_foundation_prefix(str(detail_raw))
            clean_detail = _sanitize_module_text(stripped_detail or detail_raw)
            if not clean_detail:
                continue
            if plan_lines and plan_lines[-1].strip():
                plan_lines.append("")
            if mobile_lines and mobile_lines[-1].strip():
                mobile_lines.append("")
            plan_lines.append(f"**{prefix}** {clean_detail}")
            plan_lines.append("")
            mobile_lines.extend(_wrap_mobile_lines(f"{prefix} {clean_detail}", width=MOBILE_WRAP_WIDTH))
            mobile_lines.append("")

    mobile_locators: dict[str, list[str]] = {}

    def _append_task_with_notes(
        task: dict[str, Any],
        *,
        extra_foundations: list[Any] | None = None,
        enclosing_topic: str = "",
    ) -> None:
        mfs = list(extra_foundations or ()) + list(task.get("missing_foundations") or ())
        if mfs:
            _append_missing_foundations(mfs)
        tid = str(task.get("id") or "").strip()
        md_row, txt_row = _format_module_task_row(
            task,
            checked=(tid in done_set),
            root=canonical_root,
            lang=base_lang,
            enclosing_topic=enclosing_topic,
            native_pdf_subject_id=native_pdf_subject_id,
        )
        if mobile_lines and mobile_lines[-1].strip():
            mobile_lines.append("")
        plan_lines.append(md_row)
        mobile_lines.append(txt_row)
        # Skip the source itself and four-space continuations. Retain the
        # rendered locator starts, including free-form exercise labels.
        references = [
            line.strip() for line in txt_row.splitlines()
            if line.startswith("  ") and not line.startswith("    ")
        ]
        if len(references) > 1:
            mobile_locators[tid] = references[1:]
        task_notes: list[tuple[str, bool]] = []
        seen_note_keys: set[str] = set()
        for raw_note in (task.get("notes") or ()):
            clean_note = _sanitize_module_text(raw_note)
            key = progress.canonical_note_key(clean_note)
            if clean_note and key not in seen_note_keys:
                seen_note_keys.add(key)
                task_notes.append((clean_note, True))
        for raw_note in (notes_map.get(tid) or ()):
            # Student code spans may contain shell variables or generic types.
            # The Markdown linter validates prose outside those spans.
            clean_note = " ".join(markdown_lint.strip_bidi_controls(str(raw_note)).split())
            key = progress.canonical_note_key(clean_note)
            if clean_note and key not in seen_note_keys:
                seen_note_keys.add(key)
                task_notes.append((clean_note, False))
        for note, is_generated_note in task_notes:
            desktop_note = note if is_generated_note else markdown_lint.render_student_note(note)
            note_body = f"{tx['note']} — {desktop_note}"
            plan_lines.append(f"  - {note_body}")
            mobile_lines.extend(
                _format_mobile_note_lines(
                    note,
                    note_label=tx["note"],
                    width=MOBILE_WRAP_WIDTH,
                    allow_formula_unwrap=is_generated_note,
                )
            )

    title = tx["title"].format(module=clean_module)
    revision_line = f"Revision: {revision}"
    plan_lines: list[str] = [f"# {title}", revision_line, ""]
    mobile_lines: list[str] = [*_wrap_mobile_lines(title, width=MOBILE_WRAP_WIDTH), revision_line, ""]

    if is_no_exam:
        notice = tx["no_exam_notice"]
        plan_lines.extend([notice, ""])
        mobile_lines.extend([*_wrap_mobile_lines(notice, width=MOBILE_WRAP_WIDTH), ""])
    elif is_unusable:
        notice = tx["unusable_notice"].format(count=str(len(assessments)))
        plan_lines.extend([notice, ""])
        mobile_lines.extend([*_wrap_mobile_lines(notice, width=MOBILE_WRAP_WIDTH), ""])
    elif note := synthesis.comparability_note(freq, base_lang):
        plan_lines.extend([note, ""])
        mobile_lines.extend([*_wrap_mobile_lines(note, width=MOBILE_WRAP_WIDTH), ""])

    def _emit_topics(topics: list[dict[str, Any]], *, start_index: int = 1) -> None:
        for idx, block in enumerate(topics, start=start_index):
            t_title = _sanitize_module_text(block.get("title") or block.get("topic_id") or f"Topic {idx}")
            heading_text = f"{idx}. {t_title}"
            rec_md = _format_topic_recurrence_line(
                block, is_no_exam=is_no_exam, is_unusable=is_unusable, bold=True, lang=base_lang
            )
            rec_txt = _format_topic_recurrence_line(
                block, is_no_exam=is_no_exam, is_unusable=is_unusable, bold=False, lang=base_lang
            )
            plan_lines.extend([f"### {heading_text}", "", rec_md, ""])
            mobile_lines.extend([
                *_wrap_mobile_lines(heading_text, width=MOBILE_WRAP_WIDTH, initial_indent="", subsequent_indent="   "),
                *_wrap_mobile_lines(rec_txt, width=MOBILE_WRAP_WIDTH),
                "",
            ])
            for task_idx, task in enumerate(block.get("tasks") or ()):
                if not isinstance(task, dict):
                    continue
                extra_mfs = block.get("missing_foundations") if task_idx == 0 else None
                _append_task_with_notes(task, extra_foundations=extra_mfs, enclosing_topic=t_title)
            plan_lines.append("")
            mobile_lines.append("")

    core_topics = [t for t in (study_plan.get("core_topics") or ()) if isinstance(t, dict)]
    opt_topics = [t for t in (study_plan.get("optional_topics") or ()) if isinstance(t, dict)]

    h_essential = tx["h_essential"]
    plan_lines.extend([f"## {h_essential}", ""])
    mobile_lines.extend([
        MOBILE_RULE_HEAVY,
        *_wrap_mobile_lines(h_essential, width=MOBILE_WRAP_WIDTH),
        MOBILE_RULE_HEAVY,
        "",
    ])
    _emit_topics(core_topics, start_index=1)

    ms_mark = "x" if essential_milestone_checked else " "
    ms_body = tx["milestone"]
    plan_lines.extend(["---", "", f"- [{ms_mark}] {ms_body}", "", "---", ""])
    mobile_lines.extend([
        MOBILE_RULE_LIGHT,
        *_wrap_mobile_lines(
            tx["milestone_mobile_title"],
            width=MOBILE_WRAP_WIDTH,
            initial_indent=f"[{ms_mark}] ",
            subsequent_indent="    ",
        ),
        *_wrap_mobile_lines(
            tx["milestone_mobile_hint"],
            width=MOBILE_WRAP_WIDTH,
            initial_indent="    ",
            subsequent_indent="    ",
        ),
        MOBILE_RULE_LIGHT,
        "",
    ])

    opt_tasks_flat = [t for t in (study_plan.get("optional_tasks") or ()) if isinstance(t, dict)]
    assigned_opt_ids = {
        str(t.get("id") or "")
        for block in opt_topics
        for t in (block.get("tasks") or ())
        if isinstance(t, dict)
    }
    extra_opt_tasks = [t for t in opt_tasks_flat if str(t.get("id") or "") not in assigned_opt_ids]
    core_by_tid = {
        str(b.get("topic_id") or "").strip(): b
        for b in core_topics
        if str(b.get("topic_id") or "").strip()
    }
    opt_blocks_to_emit = [dict(b, tasks=list(b.get("tasks") or ())) for b in opt_topics]
    opt_by_tid = {
        str(b.get("topic_id") or "").strip(): b
        for b in opt_blocks_to_emit
        if str(b.get("topic_id") or "").strip()
    }
    for task in extra_opt_tasks:
        tid = str(task.get("topic_id") or "").strip()
        if tid and tid in opt_by_tid:
            opt_by_tid[tid]["tasks"].append(task)
        else:
            src_block = core_by_tid.get(tid) or {}
            new_block = {
                "topic_id": tid,
                "title": src_block.get("title") or tid or tx["h_excellence"],
                "section": "optional",
                "is_followup": True,
                "prerequisites": [],
                "recurrence": src_block.get("recurrence") if src_block else ("unavailable" if is_no_exam else {}),
                "question_types": list(src_block.get("question_types") or ()),
                "tasks": [task],
            }
            opt_blocks_to_emit.append(new_block)
            if tid:
                opt_by_tid[tid] = new_block

    h_excellence = tx["h_excellence"]
    plan_lines.extend([f"## {h_excellence}", ""])
    mobile_lines.extend([
        MOBILE_RULE_HEAVY,
        *_wrap_mobile_lines(h_excellence, width=MOBILE_WRAP_WIDTH),
        MOBILE_RULE_HEAVY,
        "",
    ])
    if opt_blocks_to_emit:
        _emit_topics(opt_blocks_to_emit, start_index=len(core_topics) + 1)
    else:
        empty_note = tx["no_extra_work"]
        plan_lines.extend([empty_note, ""])
        mobile_lines.extend([*_wrap_mobile_lines(empty_note, width=MOBILE_WRAP_WIDTH), ""])

    excluded = [e for e in (study_plan.get("excluded") or ()) if isinstance(e, dict)]
    if excluded:
        h_excl = tx["h_excluded"]
        plan_lines.extend([f"## {h_excl}", ""])
        mobile_lines.extend([
            *_wrap_mobile_lines(h_excl, width=MOBILE_WRAP_WIDTH),
            MOBILE_RULE_LIGHT,
        ])
        for ex in excluded:
            ex_title = _sanitize_module_text(ex.get("title") or ex.get("topic_id") or "")
            ex_reason = _sanitize_module_text(synthesis.exclusion_detail(str(ex.get("reason") or ""), base_lang))
            hist = ex.get("historical_recurrence")
            hist_txt = ""
            if isinstance(hist, dict):
                for row in hist.get("cohorts", [hist]):
                    if not row.get("readable_sittings"):
                        continue
                    if "cohort" in row:
                        hist_txt += " " + _sanitize_module_text(row["cohort"])
                    hist_txt += tx["hist_suffix"].format(present=row["present_sittings"], readable=row["readable_sittings"])
            body = f"{ex_title}: {ex_reason}{hist_txt}"
            plan_lines.append(f"- {body}")
            mobile_lines.extend(
                _wrap_mobile_lines(body, width=MOBILE_WRAP_WIDTH, initial_indent="- ", subsequent_indent="  ")
            )
        plan_lines.append("")
        mobile_lines.append("")

    rendered_gaps = synthesis.student_facing_gaps(study_plan, base_lang)
    if rendered_gaps:
        h_gaps = tx["h_gaps"]
        plan_lines.extend([f"## {h_gaps}", ""])
        mobile_lines.extend([
            *_wrap_mobile_lines(h_gaps, width=MOBILE_WRAP_WIDTH),
            MOBILE_RULE_LIGHT,
        ])
        for raw_detail in rendered_gaps:
            detail = _sanitize_module_text(raw_detail)
            plan_lines.append(f"- {detail}")
            mobile_lines.extend(
                _wrap_mobile_lines(detail, width=MOBILE_WRAP_WIDTH, initial_indent="- ", subsequent_indent="  ")
            )
        plan_lines.append("")
        mobile_lines.append("")

    plan_md = "\n".join(plan_lines).rstrip() + "\n"
    mobile_txt = "\n".join(mobile_lines).rstrip() + "\n"

    markdown_lint.lint_markdown(
        plan_md,
        doc_name=names["plan"],
        root=canonical_root,
        allow_native_pdf_links=bool(native_pdf_subject_id),
        raise_on_error=True,
    )
    parity = validate_module_parity(plan_md, mobile_txt, raise_on_error=True)

    outputs: dict[str, str] = {
        names["plan"]: plan_md,
        names["mobile"]: mobile_txt,
    }
    if include_report:
        report_md = synthesis.render_module_exam_patterns_md(
            synthesis_products,
            module_name=clean_module,
            exam_guidance=exam_guidance if exam_guidance is not None else study_plan.get("exam_guidance"),
            root=canonical_root,
            output_language=lang_cfg["mode"],
            write=False,
            native_pdf_subject_id=native_pdf_subject_id,
        )
        require(".exam-prep/" not in report_md, "exam patterns report must not expose internal .exam-prep/ paths")
        outputs[names["report"]] = report_md

    _assert_no_private_justifications_leaked(study_plan, outputs)

    meta = {
        "module_name": clean_module,
        "output_names": names,
        "output_language": lang_cfg["mode"],
        "include_report": include_report,
        "is_no_exam": is_no_exam,
        "is_unusable_papers": is_unusable,
        "revision": revision,
        "task_count": parity["count"],
        "mobile_locators": mobile_locators,
        "native_pdf_enabled": bool(native_pdf_subject_id),
        "native_pdf_subject_id": native_pdf_subject_id,
    }
    return outputs, meta


def publish_module_outputs(
    root: str | Path,
    *,
    module_name: str,
    study_plan: dict[str, Any],
    synthesis_products: dict[str, dict[str, Any]],
    exam_guidance: dict[str, Any] | None = None,
    completed_ids: set[str] | list[str] | tuple[str, ...] | None = None,
    revision: int | None = None,
    confirm_conflicts: bool = False,
    owner_role: str = "parent",
    output_language: str | None = None,
    language_mix_instructions: str | None = None,
    native_pdf_opt_in: bool = False,
    portable_only: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Atomically publish module outputs, preserve legacy progress, retire owned obsolete outputs, and protect unowned files."""
    if native_pdf_opt_in and portable_only:
        raise ValueError("Cannot combine --native-pdf and --portable-only")
    canonical_root = subject_state.resolve_subject_root(root)
    base = canonical_root / subject_state.STATE_DIR_NAME
    reg = subject_state.ArtifactRegistry(canonical_root, owner_role=owner_role)

    all_names = subject_state.module_output_names(module_name, include_report=True)
    inv_doc = _read_optional("inventory.json", base=base) or {}
    inv_files = inv_doc.get("files") if isinstance(inv_doc.get("files"), dict) else {}
    if owner_role != "parent":
        raise subject_state.WriterOwnershipError("Only the parent may publish module outputs")
    destinations = subject_state.module_output_names(module_name, include_report=_has_exam_report(study_plan, synthesis_products))
    owned = reg.owned_locators(include_retired=False)
    for fname in destinations.values():
        if fname in inv_files:
            raise subject_state.LocatorCollisionError(f"Module destination {fname!r} is in the source inventory")
        target = canonical_root / fname
        if target.is_symlink() or (target.exists() and (fname not in owned or not target.is_file())):
            raise subject_state.LocatorCollisionError(f"Cannot replace unowned destination {fname!r}")

    state_doc = _read_optional("state.json", base=base) or {}
    if state_doc.get("execution") == "interactive":
        review_flow.assert_gate_approved(canonical_root, stage="adjudicated_plan")
        review_flow.assert_gate_approved(canonical_root, stage="checklists")
    profile_doc = _read_optional("student-profile.json", base=base) or {}
    review_flow.require_verified_publication(base, state_doc, profile_doc, study_plan)
    prof_legacy_lang = markdown_lint.rendering_language(
        profile_doc.get("output_language"),
        profile_doc.get("language_mix_instructions"),
    )
    plan_legacy_lang = markdown_lint.rendering_language(
        study_plan.get("output_language"),
        study_plan.get("language_mix_instructions") or profile_doc.get("language_mix_instructions"),
    )
    if output_language is not None:
        arg_legacy_lang = markdown_lint.rendering_language(
            output_language,
            language_mix_instructions or profile_doc.get("language_mix_instructions"),
        )
        eff_lang = arg_legacy_lang["language"] if arg_legacy_lang["resolved"] else output_language
        lang_disclosure = arg_legacy_lang["disclosure"]
    elif plan_legacy_lang["migrated_from_custom"] and plan_legacy_lang["resolved"]:
        eff_lang = plan_legacy_lang["language"]
        lang_disclosure = plan_legacy_lang["disclosure"]
    elif prof_legacy_lang["migrated_from_custom"] and prof_legacy_lang["resolved"] and (
        not study_plan.get("output_language")
        or plan_legacy_lang["migrated_from_custom"]
        or (study_plan.get("output_language") == "english" and not study_plan.get("language_migration_disclosure"))
    ):
        eff_lang = prof_legacy_lang["language"]
        lang_disclosure = prof_legacy_lang["disclosure"]
    else:
        eff_lang = study_plan.get("output_language") or profile_doc.get("output_language")
        lang_disclosure = (
            prof_legacy_lang["disclosure"]
            or plan_legacy_lang["disclosure"]
            or study_plan.get("language_migration_disclosure")
        )
    eff_rev = revision
    if eff_rev is None:
        prog_existing = progress.load_progress(base)
        rev_candidates = [
            int(v)
            for v in (state_doc.get("output_revision"), prog_existing.get("exported_revision"))
            if isinstance(v, int) and not isinstance(v, bool) and v >= 1
        ]
        eff_rev = (max(rev_candidates) + 1) if rev_candidates else 1

    collected = progress.reconcile_module_progress(
        canonical_root,
        base,
        module_names=all_names,
        study_plan=study_plan,
        explicit_completed={str(x).strip() for x in (completed_ids or ()) if str(x).strip()},
        confirm_conflicts=confirm_conflicts,
    )
    preserved_checked = set(collected["checked"])
    preserved_notes = dict(collected["notes"])
    milestone_checked = bool(collected["essential_milestone_checked"])

    effective_native_subject_id: str | None = None
    persist_new_subject_id = False
    if not portable_only:
        if native_pdf_opt_in:
            cand_sid = state_doc.get("subject_id")
            if native_pdf.is_valid_subject_id(cand_sid):
                effective_native_subject_id = str(cand_sid)
            else:
                effective_native_subject_id = native_pdf.generate_subject_id()
                persist_new_subject_id = True
        elif state_doc.get("native_pdf_enabled") is True:
            cand_sid = state_doc.get("subject_id")
            if native_pdf.is_subject_registered(cand_sid, root=canonical_root, env=env):
                effective_native_subject_id = str(cand_sid)

    outputs, meta = render_module_outputs(
        module_name=module_name,
        study_plan=study_plan,
        synthesis_products=synthesis_products,
        exam_guidance=exam_guidance,
        root=canonical_root,
        checked_ids=preserved_checked,
        notes_by_id=preserved_notes,
        essential_milestone_checked=milestone_checked,
        revision=eff_rev,
        output_language=eff_lang,
        native_pdf_subject_id=effective_native_subject_id,
    )

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    subject_state.snapshot_subject(canonical_root)

    # Retire owned obsolete outputs (archiving privately under .exam-prep/archive/)
    suppress_report = None if meta["include_report"] else all_names["report"]
    owned_active = reg.list_artifacts(status="active") + reg.list_artifacts(status="staged")
    owned_locators_active = {str(a.get("locator") or "") for a in owned_active}
    retired_outputs: list[str] = []
    archive_dir = base / "archive" / f"obsolete-{stamp}"
    for art in owned_active:
        loc = str(art.get("locator") or "")
        aid = str(art.get("id") or "")
        if not _is_obsolete_simplified_locator(loc, suppress_report_name=suppress_report):
            continue
        obs_path = canonical_root / loc
        if obs_path.is_file():
            archive_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(obs_path, archive_dir / obs_path.name)
            obs_path.unlink()
        reg.retire(aid, reason="suppressed obsolete output in simplified module publication")
        retired_outputs.append(loc)

    # Detect unowned files matching obsolete deliverable names and leave them untouched
    protected_unowned: list[str] = []
    if canonical_root.is_dir():
        for child in sorted(canonical_root.iterdir(), key=lambda p: p.name):
            if not child.is_file():
                continue
            cname = child.name
            if cname in outputs or cname in owned_locators_active:
                continue
            if _is_obsolete_simplified_locator(cname, suppress_report_name=suppress_report):
                protected_unowned.append(cname)

    # Atomically write published outputs and register them in ArtifactRegistry
    for fname, content in outputs.items():
        target = canonical_root / fname
        subject_state.atomic_write_text(target, content)
        reg.register(
            artifact_id=f"MODULE:{meta['module_name']}:{fname}",
            kind=fname,
            revision=eff_rev,
            locator=fname,
            sha256=subject_state.sha256_file(target),
            exposure_rule="public",
            status="active",
        )

    # Persist progress metadata, notes archive, task_id_map, and output_revision under .exam-prep/
    prog_doc = progress.load_progress(base)
    governed = set(collected.get("on_disk_task_ids") or ())
    if governed and prog_doc.get("undo_revisions"):
        prog_doc["undo_revisions"] = {
            k: v for k, v in prog_doc["undo_revisions"].items() if k not in governed
        }
    prog_doc["exported_revision"] = eff_rev
    prog_doc["exported_sources"] = progress.source_locators(study_plan)
    prog_doc["mobile_locators"] = meta["mobile_locators"]
    prog_doc["exported_checked"] = sorted(preserved_checked)
    prog_doc["exported_notes"] = preserved_notes
    prog_doc["exported_native_pdf_subject_id"] = effective_native_subject_id
    prog_doc["essential_milestone_checked"] = milestone_checked
    prog_doc["notes"] = preserved_notes
    prog_doc["conflicts"] = list(collected["conflicts"])
    merged_id_map = dict(prog_doc.get("task_id_map") or {})
    if isinstance(study_plan.get("task_id_map"), dict):
        for k, v in study_plan["task_id_map"].items():
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                merged_id_map[k.strip()] = v.strip()
    prog_doc["task_id_map"] = merged_id_map
    progress.save_progress(base, prog_doc)
    task_order = [
        str(t.get("id") or "").strip()
        for list_key in ("tasks", "optional_tasks")
        for t in (study_plan.get(list_key) or ())
        if isinstance(t, dict) and str(t.get("id") or "").strip()
    ]
    if preserved_notes:
        progress.write_notes_archive(base, preserved_notes, task_order)

    if profile_doc and (
        (prof_legacy_lang["migrated_from_custom"] and prof_legacy_lang["resolved"])
        or prof_legacy_lang["dropped_mix_instructions"]
    ):
        updated_profile = dict(profile_doc)
        if prof_legacy_lang["migrated_from_custom"] and prof_legacy_lang["resolved"]:
            updated_profile["output_language"] = prof_legacy_lang["language"]
        updated_profile.pop("language_mix_instructions", None)
        subject_state.atomic_write_json(base / "student-profile.json", updated_profile)

    manifest = subject_state.StateManifest(canonical_root, owner_role=owner_role)
    if manifest.exists():
        st = manifest.load()
        st["output_revision"] = eff_rev
        if persist_new_subject_id and effective_native_subject_id:
            st["subject_id"] = effective_native_subject_id
        manifest.save(st)
    elif persist_new_subject_id and effective_native_subject_id:
        st = manifest.init(subject_name=meta["module_name"], subject_id=effective_native_subject_id)
        st["output_revision"] = eff_rev
        manifest.save(st)

    result = {
        "ok": True,
        "module_name": meta["module_name"],
        "output_language": meta["output_language"],
        "published_files": list(outputs.keys()),
        "include_report": meta["include_report"],
        "is_no_exam": meta["is_no_exam"],
        "is_unusable_papers": meta["is_unusable_papers"],
        "revision": eff_rev,
        "task_count": meta["task_count"],
        "native_pdf_enabled": bool(effective_native_subject_id),
        "native_pdf_subject_id": effective_native_subject_id,
        "preserved_checked": sorted(preserved_checked),
        "preserved_notes": preserved_notes,
        "conflicts": list(collected["conflicts"]),
        "ignored_stale_undo": list(collected["ignored_stale_undo"]),
        "retired_outputs": retired_outputs,
        "protected_unowned_files": protected_unowned,
    }
    if lang_disclosure:
        result["language_migration_disclosure"] = lang_disclosure
    subject_state.atomic_write_json(base / "validation.json", result)
    return result


def load_module_inputs(base: Path, module_name: str | None) -> dict[str, Any]:
    profile = _read_optional("student-profile.json", base=base) or {}
    state = _read_optional("state.json", base=base) or {}
    name = module_name or profile.get("module_name") or profile.get("subject") or state.get("subject_name")
    require(name, "module name is required (--module or student-profile.json module_name)")
    products = {}
    for key, fname in synthesis.SYNTHESIS_FILENAMES.items():
        obj = _read_optional(f"synthesis/{fname}", base=base)
        if obj is not None:
            products[key] = obj
    legacy_lang = markdown_lint.rendering_language(
        profile.get("output_language"),
        profile.get("language_mix_instructions"),
    )
    return {
        "module_name": name,
        "study_plan": read("planning/study-plan.json", base=base),
        "synthesis_products": products,
        "exam_guidance": profile.get("exam_guidance"),
        "output_language": legacy_lang["language"] if legacy_lang["resolved"] else profile.get("output_language"),
    }


def verify_module_outputs(root: Path, *, module_name: str | None = None) -> dict[str, Any]:
    """Re-render the exported revision in memory and flag drift without replacing student edits."""
    root = subject_state.resolve_subject_root(root)
    base = root / subject_state.STATE_DIR_NAME
    exported = progress.load_progress(base)
    expected, meta = render_module_outputs(
        root=root, **load_module_inputs(base, module_name), revision=exported["exported_revision"],
        checked_ids=set(exported["exported_checked"]), notes_by_id=exported.get("notes"),
        essential_milestone_checked=bool(exported.get("essential_milestone_checked", False)),
        native_pdf_subject_id=exported.get("exported_native_pdf_subject_id"),
    )
    for name, body in expected.items():
        actual = (root / name).read_text(encoding="utf-8-sig")
        require(actual == body, f"{name} differs from the exported plan. Reconcile edits before republishing.")
    return {"ok": True, "verify_only": True, **meta}


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "operation",
        choices=["progress", "build", "verify", "import-progress", "undo", "publish-module"],
    )
    p.add_argument("--root", default=None, help="Explicit subject root directory.")
    p.add_argument("--module", default=None, help="Confirmed module name for publish-module.")
    p.add_argument("--phone-layout", choices=["detailed", "compact"], default=None, help="Override v1.2.0 mobile checklist layout.")
    p.add_argument("--task", default=None, help="Task ID for the undo operation.")
    p.add_argument("--md", default=None, help="Desktop checklist file to import progress from.")
    p.add_argument("--txt", default=None, help="Mobile checklist file to import progress from.")
    p.add_argument("--confirm-conflicts", action="store_true", help="Accept unversioned checks on undone tasks.")
    p.add_argument(
        "--native-pdf",
        action="store_true",
        help="Opt in to appending study-plan-pdf:// Okular page links in plan and exam pattern report.",
    )
    p.add_argument(
        "--portable-only",
        action="store_true",
        help="Force portable #42 output without optional native PDF links.",
    )
    args = p.parse_args(argv)
    try:
        root = subject_state.resolve_subject_root(args.root)
    except subject_state.UnsafeRootError as exc:
        print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
        return 1

    base, _, md_path, _ = _paths(root)
    module_plan = base / "planning" / "study-plan.json"
    if args.operation == "publish-module" or (args.operation == "verify" and module_plan.is_file()):
        try:
            if args.operation == "verify":
                report = verify_module_outputs(root, module_name=args.module)
            else:
                report = publish_module_outputs(
                    root,
                    **load_module_inputs(base, args.module),
                    confirm_conflicts=args.confirm_conflicts,
                    native_pdf_opt_in=bool(args.native_pdf),
                    portable_only=bool(args.portable_only),
                )
        except (OSError, KeyError, ValueError, TypeError, AttributeError, review_flow.GateBlockedError, subject_state.LocatorCollisionError) as exc:
            print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report.get("ok") else 1
    if args.operation == "progress":
        print(json.dumps(sorted(checked(root=root)), ensure_ascii=False))
        return 0
    if args.operation == "import-progress":
        try:
            report = progress.apply_import(
                root,
                md_path=Path(args.md) if args.md else None,
                txt_path=Path(args.txt) if args.txt else None,
                confirm_conflicts=bool(args.confirm_conflicts),
            )
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
            print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report.get("ok") else 1
    if args.operation == "undo":
        if not args.task:
            print(json.dumps({"ok": False, "failure": "--task is required for undo"}, ensure_ascii=False))
            return 1
        try:
            report = progress.undo_task(root, args.task)
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
            print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report.get("ok") else 1

    base.mkdir(exist_ok=True)
    report: dict[str, Any] = {"ok": False}
    try:
        out_meta: dict[str, Any] = {}
        outputs, stats = make(root=root, phone_layout=args.phone_layout, out_meta=out_meta)
        report.update(stats)
        if args.operation == "verify":
            verify_res = _verify_only(root, outputs)
            report["verify_only"] = True
            report["unimported_checkmarks"] = verify_res["unimported_checkmarks"]
            report["unimported_notes"] = verify_res["unimported_notes"]
            require(
                verify_res["ok"],
                "; ".join(verify_res["failures"]) or "verify failed",
            )
        elif args.operation == "build":
            profile = read("student-profile.json", base=base)
            retained = {str(x) for x in (profile.get("completed") or ()) if isinstance(x, str)}
            for rec in profile.get("completed_records") or ():
                if isinstance(rec, dict) and isinstance(rec.get("id"), str):
                    retained.add(rec["id"].strip())
            retained.update(i for m, i in ROW.findall(outputs[md_path]) if m.strip())
            labels = _tasks_labels(base)
            disk_imports = _on_disk_imports(root, labels)
            merge_res = progress.merge_progress(
                disk_imports,
                base_checked=retained,
                undo_revisions=progress.load_progress(base)["undo_revisions"],
            )
            unimported = (set(merge_res["accepted"]) - retained) | {
                c["task_id"] for c in merge_res["conflicts"]
            }
            require(not unimported, "import progress first " + str(sorted(unimported)))

            tasks_doc = read("tasks.json", base=base)
            tasks_notes: dict[str, list[str]] = {}
            if isinstance(tasks_doc, dict):
                for task in tasks_doc.get("tasks") or ():
                    if isinstance(task, dict) and isinstance(task.get("id"), str):
                        raw_notes = task.get("notes")
                        if isinstance(raw_notes, list):
                            tasks_notes[task["id"].strip()] = [str(x) for x in raw_notes]
            disk_notes: dict[str, list[str]] = {}
            for parsed in disk_imports:
                for tid, notes in (parsed.get("notes") or {}).items():
                    bucket = disk_notes.setdefault(tid, [])
                    for note in notes:
                        if note not in bucket:
                            bucket.append(note)
            archived_candidate: dict[str, list[str]] = {}
            for tid, notes in disk_notes.items():
                new_notes = [n for n in notes if n not in set(tasks_notes.get(tid, []))]
                if new_notes:
                    archived_candidate[tid] = new_notes
            if archived_candidate:
                progress.archive_notes(root, archived_candidate)
                report["archived_notes"] = archived_candidate

            backup = base / "history" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            for file in outputs:
                if file.exists():
                    backup.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(file, backup / file.name)
            for file, content in outputs.items():
                save(file, content)
            if "label_doc" in out_meta:
                save_source_labels(base, out_meta["label_doc"])
            for file, content in outputs.items():
                require(file.read_text(encoding="utf-8") == content, f"{file} differs from tasks.json")
            _record_exported(root, base, stats)
        report["ok"] = True
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as e:
        report["failure"] = str(e)
    save(base / "validation.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False))
    return int(not report["ok"])


if __name__ == "__main__":
    sys.exit(main())
