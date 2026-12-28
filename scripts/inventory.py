"""Inventory source files without modifying them. Reuse PDF metadata by content."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    from scripts import subject_state
except ImportError:
    import subject_state

OUT = Path(subject_state.STATE_DIR_NAME)
GENERATED = set(subject_state.FIXED_DELIVERABLE_KINDS) | set(subject_state.LEGACY_GENERATED_NAMES)

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".heic"}
_MARKDOWN_EXTS = {".md", ".markdown"}
_TEXT_EXTS = {".txt", ".rst", ".tex"}
_CODE_EXTS = {
    ".py", ".c", ".h", ".cpp", ".hpp", ".java", ".js", ".ts", ".jsx", ".tsx",
    ".sh", ".ps1", ".sql", ".r", ".go", ".rs", ".matlab", ".m",
}
_SLIDES_EXTS = {".pptx", ".ppt", ".odp", ".key"}
_DOC_EXTS = {".docx", ".doc", ".odt", ".rtf"}
_DATA_EXTS = {".csv", ".tsv", ".json", ".yaml", ".yml", ".xlsx", ".xls", ".ods"}

_ROLE_TOKENS: dict[str, frozenset[str]] = {
    "course": frozenset({
        "course", "cours", "lecture", "lec", "cm", "chapter", "chapitre",
        "ch", "notes", "syllabus", "slides", "poly",
    }),
    "td": frozenset({
        "td", "tutorial", "exercise", "exercises", "exercice", "exercices",
        "sheet", "fiche", "worksheet",
    }),
    "tp": frozenset({
        "tp", "lab", "practical", "pratique", "manip", "workshop",
    }),
    "exam": frozenset({
        "exam", "examen", "final", "midterm", "partiel", "quiz", "interro",
        "rattrapage", "resit", "annale", "annales", "past", "paper", "sujet",
        "control", "controle", "contrôle", "ds",
    }),
    "correction": frozenset({
        "correction", "corrige", "corrigé", "solution", "solutions", "sol",
        "answer", "answers", "key", "rubric", "bareme", "barème", "marking",
    }),
}

_SOURCE_ID_RE = re.compile(r"^S(\d+)$")
_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_PDF_ENCRYPT_RE = re.compile(rb"/Encrypt(?:\s+\d+\s+\d+\s+R|\s*<<)")


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def classify_file_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return "pdf"
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _MARKDOWN_EXTS:
        return "markdown"
    if ext in _TEXT_EXTS:
        return "text"
    if ext in _CODE_EXTS:
        return "code"
    if ext in _SLIDES_EXTS:
        return "slides"
    if ext in _DOC_EXTS:
        return "document"
    if ext in _DATA_EXTS:
        return "data"
    return "unknown"


def classify_role(path: Path) -> tuple[str, bool, str]:
    """Classify source role from filename stem only (never from folder name alone)."""
    raw_tokens = re.findall(r"[^\W_]+", path.stem.casefold(), flags=re.UNICODE)
    tokens = {re.sub(r"\d+$", "", tok) for tok in raw_tokens if tok}
    tokens |= set(raw_tokens)

    matched = sorted(
        role for role, vocab in _ROLE_TOKENS.items() if tokens.intersection(vocab)
    )
    if not matched:
        return ("ambiguous", True, "no role indicator in filename")
    if "correction" in matched:
        non_corr = [r for r in matched if r != "correction"]
        if len(non_corr) <= 1:
            return ("correction", False, "")
        return ("ambiguous", True, f"conflicting role indicators in filename: {', '.join(matched)}")
    if len(matched) == 1:
        return (matched[0], False, "")
    return ("ambiguous", True, f"conflicting role indicators in filename: {', '.join(matched)}")


def extract_text_spans(path: Path, file_type: str) -> list[dict[str, Any]]:
    """Extract line/section spans from UTF-8 text files without inventing page numbers."""
    if file_type not in {"markdown", "text", "code"}:
        return []
    try:
        content = path.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeDecodeError):
        return []
    lines = content.splitlines()
    if not lines:
        return []
    spans: list[dict[str, Any]] = [{"kind": "line", "start": 1, "end": len(lines)}]
    if file_type == "markdown":
        headings: list[tuple[int, str]] = []
        in_fence = False
        fence_marker = ""
        for idx, line in enumerate(lines, start=1):
            fence_match = _FENCE_RE.match(line)
            if fence_match:
                marker = fence_match.group(1)
                if not in_fence:
                    in_fence = True
                    fence_marker = marker[0] * len(marker)
                elif marker[0] == fence_marker[0] and len(marker) >= len(fence_marker):
                    in_fence = False
                    fence_marker = ""
                continue
            if in_fence:
                continue
            heading_match = _ATX_HEADING_RE.match(line)
            if heading_match:
                headings.append((idx, heading_match.group(2).strip()))
        for pos, (start_line, label) in enumerate(headings):
            end_line = headings[pos + 1][0] - 1 if pos + 1 < len(headings) else len(lines)
            spans.append({"kind": "section", "start": start_line, "end": end_line, "label": label})
    return spans


def detect_pdf_encrypt_marker(p: Path) -> bool:
    """Scan PDF bytes for an /Encrypt dictionary reference using stdlib only."""
    overlap = b""
    try:
        with p.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1048576), b""):
                buf = overlap + chunk
                if _PDF_ENCRYPT_RE.search(buf):
                    return True
                overlap = buf[-64:]
    except OSError:
        return False
    return False


def read_jpeg_exif_orientation(p: Path) -> int | None:
    """Read JPEG EXIF orientation tag (0x0112) without modifying the file."""
    try:
        with p.open("rb") as handle:
            if handle.read(2) != b"\xff\xd8":
                return None
            while True:
                b = handle.read(1)
                while b == b"\xff":
                    b = handle.read(1)
                if not b:
                    return None
                marker = b[0]
                if marker in {0xDA, 0xD9}:  # SOS or EOI
                    return None
                if marker in {0xD8, 0x01} or 0xD0 <= marker <= 0xD7:
                    continue
                length_bytes = handle.read(2)
                if len(length_bytes) != 2:
                    return None
                seg_len = struct.unpack(">H", length_bytes)[0]
                if seg_len < 2:
                    return None
                data_len = seg_len - 2
                if marker == 0xE1:  # APP1
                    payload = handle.read(data_len)
                    if len(payload) != data_len or not payload.startswith(b"Exif\x00\x00"):
                        continue
                    tiff = payload[6:]
                    if len(tiff) < 8:
                        return None
                    byte_order = tiff[:2]
                    if byte_order == b"II":
                        order = "<"
                    elif byte_order == b"MM":
                        order = ">"
                    else:
                        return None
                    magic, ifd_offset = struct.unpack(f"{order}HI", tiff[2:8])
                    if magic != 42 or ifd_offset + 2 > len(tiff):
                        return None
                    count = struct.unpack(f"{order}H", tiff[ifd_offset:ifd_offset + 2])[0]
                    pos = ifd_offset + 2
                    for _ in range(count):
                        if pos + 12 > len(tiff):
                            return None
                        tag, field_type, field_count = struct.unpack(f"{order}HHI", tiff[pos:pos + 8])
                        if tag == 0x0112 and field_type == 3 and field_count == 1:
                            orientation = struct.unpack(f"{order}H", tiff[pos + 8:pos + 10])[0]
                            return orientation if 1 <= orientation <= 8 else None
                        pos += 12
                    return None
                handle.seek(data_len, os.SEEK_CUR)
    except OSError:
        return None


def inspect_pdf(p: Path) -> dict[str, Any]:
    if not shutil.which("pdfinfo"):
        if detect_pdf_encrypt_marker(p):
            return {"status": "locked", "spans": []}
        return {"status": "needs page count", "spans": []}
    try:
        result = subprocess.run(
            ["pdfinfo", str(p.resolve())],
            capture_output=True,
            env={**os.environ, "LC_ALL": "C"},
            timeout=15,
        )
        match = re.search(rb"^Pages:\s+(\d+)", result.stdout, re.M)
        if match:
            pages = int(match[1])
            spans = [{"kind": "page", "start": 1, "end": pages}] if pages >= 1 else []
            return {"pages": pages, "spans": spans, "status": "indexed"}
        if b"password" in result.stderr.lower():
            return {"status": "locked", "spans": []}
    except (OSError, subprocess.TimeoutExpired):
        pass
    if detect_pdf_encrypt_marker(p):
        return {"status": "locked", "spans": []}
    return {"status": "needs inspection", "spans": []}


def _parse_source_num(source_id: Any) -> int:
    if not isinstance(source_id, str):
        return 0
    match = _SOURCE_ID_RE.match(source_id)
    return int(match.group(1)) if match else 0


def _is_excluded_locator(rel: str, owned_locators: set[str]) -> bool:
    return subject_state.is_known_deliverable_path(rel) or rel in owned_locators


def scan_inventory(root_dir: Path, *, write: bool = True) -> dict[str, Any]:
    """Scan source files under root_dir and return the inventory document."""
    root = subject_state.resolve_subject_root(root_dir)
    if not root.is_dir():
        raise subject_state.UnsafeRootError(f"Subject root does not exist or is not a directory: {root.as_posix()}")

    out_dir = root / OUT
    path = out_dir / "inventory.json"
    registry = subject_state.ArtifactRegistry(root, owner_role="parent")
    owned_locators = registry.owned_locators(include_retired=True)

    prev_doc: dict[str, Any] = {}
    if path.is_file():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            prev_doc = loaded

    raw_old = prev_doc.get("files") if isinstance(prev_doc.get("files"), dict) else {}
    old: dict[str, dict[str, Any]] = {
        rel: entry
        for rel, entry in raw_old.items()
        if isinstance(rel, str) and isinstance(entry, dict) and not _is_excluded_locator(rel, owned_locators)
    }

    max_existing_num = max((_parse_source_num(v.get("source_id")) for v in old.values()), default=0)
    prev_next_num = prev_doc.get("next_source_num")
    next_num = max(
        prev_next_num if isinstance(prev_next_num, int) and not isinstance(prev_next_num, bool) else 1,
        max_existing_num + 1,
        1,
    )

    cache = {v["sha256"]: v for v in old.values() if v.get("pages") and v.get("sha256")}
    files: dict[str, dict[str, Any]] = {}
    seen: dict[str, str] = {}
    duplicates: dict[str, list[str]] = {}

    for walk_root, dirs, names in os.walk(root):
        walk_path = Path(walk_root)
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith(".")
            and d not in {"node_modules", "__pycache__"}
            and not (walk_path / d).is_symlink()
        )
        for name in sorted(names):
            p = walk_path / name
            rel = p.relative_to(root).as_posix()
            if (
                name.startswith(".")
                or _is_excluded_locator(rel, owned_locators)
                or p.is_symlink()
                or not p.is_file()
            ):
                continue
            file_type = classify_file_type(p)
            role, role_ambiguous, role_reason = classify_role(p)
            row: dict[str, Any] = {
                "locator": rel,
                "file_type": file_type,
                "role": role,
                "role_ambiguous": role_ambiguous,
            }
            if role_reason:
                row["role_reason"] = role_reason
            try:
                key = subject_state.sha256_file(p)
                size = p.stat().st_size
                row["sha256"] = key
                row["bytes"] = size
                row["status"] = "indexed"
                row["spans"] = []
                if file_type == "pdf":
                    if key in cache and isinstance(cache[key].get("pages"), int):
                        pages = cache[key]["pages"]
                        row["pages"] = pages
                        row["spans"] = [{"kind": "page", "start": 1, "end": pages}] if pages >= 1 else []
                    else:
                        pdf_info = inspect_pdf(p)
                        row.update(pdf_info)
                        if row.get("pages"):
                            cache[key] = row
                elif file_type == "image":
                    row["pages"] = 1
                    row["spans"] = [{"kind": "page", "start": 1, "end": 1}]
                    if p.suffix.lower() in {".jpg", ".jpeg"}:
                        orientation = read_jpeg_exif_orientation(p)
                        if orientation is not None:
                            row["orientation"] = orientation
                else:
                    row["spans"] = extract_text_spans(p, file_type)
                if key in seen:
                    canonical = seen[key]
                    row["duplicate_of"] = canonical
                    duplicates.setdefault(canonical, []).append(rel)
                else:
                    seen[key] = rel
            except OSError:
                row["status"] = "unreadable"
                row["spans"] = []
            files[rel] = row

    # Assign stable source IDs and detect content-identical renames
    removed_candidates = sorted(old.keys() - files.keys())
    claimed_removed: set[str] = set()
    renamed: list[dict[str, str]] = []

    for rel in sorted(files.keys() & old.keys()):
        old_entry = old[rel]
        old_sid = old_entry.get("source_id")
        if isinstance(old_sid, str) and old_sid:
            files[rel]["source_id"] = old_sid
            if (
                old_entry.get("renamed_from")
                and files[rel].get("sha256") is not None
                and files[rel].get("sha256") == old_entry.get("sha256")
            ):
                files[rel]["renamed_from"] = old_entry["renamed_from"]
        else:
            files[rel]["source_id"] = f"S{next_num:03d}"
            next_num += 1

    for rel in sorted(files.keys() - old.keys()):
        new_sha = files[rel].get("sha256")
        matched_old: str | None = None
        if new_sha:
            for old_rel in removed_candidates:
                if old_rel in claimed_removed:
                    continue
                if old[old_rel].get("sha256") == new_sha and isinstance(old[old_rel].get("source_id"), str):
                    matched_old = old_rel
                    break
        if matched_old is not None:
            claimed_removed.add(matched_old)
            sid = old[matched_old]["source_id"]
            files[rel]["source_id"] = sid
            files[rel]["renamed_from"] = matched_old
            renamed.append({"from": matched_old, "to": rel, "source_id": sid})
        else:
            files[rel]["source_id"] = f"S{next_num:03d}"
            next_num += 1

    renamed_targets = {item["to"] for item in renamed}
    delta = {
        "added": sorted((files.keys() - old.keys()) - renamed_targets),
        "removed": sorted((old.keys() - files.keys()) - claimed_removed),
        "changed": sorted(
            k for k in files.keys() & old.keys() if files[k].get("sha256") != old[k].get("sha256")
        ),
        "renamed": sorted(renamed, key=lambda item: item["to"]),
    }

    doc = {
        "schema_version": subject_state.SCHEMA_VERSION,
        "next_source_num": next_num,
        "files": files,
        "duplicates": {k: sorted(v) for k, v in sorted(duplicates.items())},
        "delta": delta,
    }
    unchanged = bool(old) and files == old and not any(delta.values())

    result = {
        **doc,
        "root": root.as_posix(),
        "unique_readable": len(seen),
        "unchanged": unchanged,
    }
    if write:
        save_inventory(root, result)
    return result


def save_inventory(root: Path, result: dict[str, Any]) -> None:
    """Commit a scan only after any required relink has succeeded."""
    out_dir = subject_state.ensure_state_dir(root)
    if result["unchanged"]:
        return
    path = out_dir / "inventory.json"
    if path.exists():
        subject_state.snapshot_subject(root)
        shutil.copy2(path, out_dir / "inventory.previous.json")
    doc = {key: value for key, value in result.items() if key not in {"root", "unique_readable", "unchanged"}}
    subject_state.atomic_write_json(path, doc)
    if any(doc["delta"].values()):
        manifest = subject_state.StateManifest(root, owner_role="parent")
        if manifest.exists():
            manifest.bump_input_revision()


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(description="Inventory source files without modifying them.")
    parser.add_argument("--root", default=None, help="Explicit subject root directory.")
    parser.add_argument(
        "--check-conflicts",
        action="store_true",
        help="Check for destination conflicts before writing and exit non-zero if any exist.",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    args = parser.parse_args(argv)

    try:
        root_dir = subject_state.resolve_subject_root(args.root)
    except subject_state.UnsafeRootError as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 2

    if args.check_conflicts:
        conflicts = subject_state.detect_destination_conflict(root_dir)
        if conflicts:
            if args.as_json:
                print(
                    json.dumps(
                        {"ok": False, "root": root_dir.as_posix(), "conflicts": conflicts},
                        ensure_ascii=False,
                    )
                )
            else:
                for c in conflicts:
                    print(f"conflict: {c['kind']} ({c['path']}): {c['detail']}", file=sys.stderr)
            return 2

    try:
        result = scan_inventory(root_dir, write=True)
    except subject_state.UnsafeRootError as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps({"ok": True, **result}, ensure_ascii=False))
        return 0

    if result["unchanged"]:
        print("No changes since last scan")
    delta_counts = {k: len(v) for k, v in result["delta"].items()}
    print(
        len(result["files"]),
        "files,",
        result["unique_readable"],
        "unique readable byte streams.",
        delta_counts,
    )
    for k, v in result["files"].items():
        if v["status"] != "indexed":
            print(v["status"], k)
    return 0


if __name__ == "__main__":
    sys.exit(main())
