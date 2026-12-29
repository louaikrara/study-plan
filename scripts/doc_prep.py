"""Zero-dependency stdlib PDF document preparation, classification, and SHA-256 text cache (ADR-0004)."""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from scripts import inventory, queue_manager, subject_state, updates
except ImportError:
    import inventory
    import queue_manager
    import subject_state
    import updates

DOC_PREP_SCHEMA_VERSION = "1.2.0"
PREP_DIR_REL = ".exam-prep/prep"
PREP_MANIFEST_REL = ".exam-prep/prep/manifest.json"
PREP_OVERRIDES_REL = ".exam-prep/prep/overrides.json"

POPPLER_TOOLS: tuple[str, ...] = ("pdfinfo", "pdftotext", "pdfimages", "pdftoppm")
OPTIONAL_PYTHON_PDF_LIBS: tuple[str, ...] = ("fitz", "pypdf", "PyPDF2", "pdfplumber", "pdfminer")
EXTRACTABLE_PYTHON_PDF_LIBS: tuple[str, ...] = ("fitz", "pypdf", "PyPDF2", "pdfplumber")

CLASSIFICATIONS: tuple[str, ...] = (
    "searchable",
    "scanned",
    "diagram_heavy",
    "mixed",
    "locked",
    "unknown",
)
OVERRIDE_CLASSIFICATIONS: tuple[str, ...] = ("searchable", "scanned", "diagram_heavy")
DEFAULT_MIN_TEXT_CHARS = 40
DEFAULT_MIN_IMAGE_DIM = 100
DEFAULT_SPLIT_THRESHOLD = 20
DEFAULT_MAX_SLICE_PAGES = 12
DEFAULT_MAX_SLICE_UNITS = float(queue_manager.MAX_BATCH_UNITS)
DEFAULT_RENDER_DPI = 150
RENDER_RETENTIONS: tuple[str, ...] = ("remove", "keep")
RENDER_STATUSES: tuple[str, ...] = (
    "not_needed",
    "skipped",
    "skipped_no_write",
    "unavailable_no_renderer",
    "rendered",
    "render_failed",
)
PAGE_BOUNDARY_TEMPLATE = "=== PAGE {page} / {total} ==="

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PAGE_RANGE_RE = re.compile(r"^(\d+)\s*-\s*(\d+)$")

_CLASSIFICATION_ALIASES: dict[str, str] = {
    "searchable": "searchable",
    "text": "searchable",
    "text_only": "searchable",
    "scanned": "scanned",
    "handwritten": "scanned",
    "scanned/handwritten": "scanned",
    "scanned_handwritten": "scanned",
    "scanned_or_handwritten": "scanned",
    "diagram_heavy": "diagram_heavy",
    "diagram": "diagram_heavy",
    "diagrams": "diagram_heavy",
}


def normalize_classification(value: Any) -> str:
    """Normalize a user or manifest classification override to a canonical value."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Classification override must be a non-empty string (got {value!r})")
    key = value.strip().casefold().replace("-", "_").replace(" ", "_")
    normalized = _CLASSIFICATION_ALIASES.get(key)
    if normalized is None:
        allowed = ", ".join(OVERRIDE_CLASSIFICATIONS)
        raise ValueError(f"Unsupported classification override {value!r}; expected one of: {allowed}")
    return normalized


def _parse_override_spec(raw: Any, *, label: str) -> tuple[str | None, dict[int, str]]:
    """Parse a classification override entry into (file_override, {page_num: override})."""
    if raw is None:
        return (None, {})
    if isinstance(raw, str):
        return (normalize_classification(raw), {})
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid override entry for {label!r}: expected string or object")
    file_override: str | None = None
    if raw.get("classification") is not None:
        file_override = normalize_classification(raw["classification"])
    page_overrides: dict[int, str] = {}
    raw_pages = raw.get("pages")
    if raw_pages is not None:
        if not isinstance(raw_pages, dict):
            raise ValueError(f"Invalid 'pages' override map for {label!r}: expected object")
        for key, val in raw_pages.items():
            cls = normalize_classification(val)
            key_str = str(key).strip()
            if key_str.isdigit():
                pnum = int(key_str)
                if pnum < 1:
                    raise ValueError(f"Invalid page number {key!r} in override for {label!r}")
                page_overrides[pnum] = cls
                continue
            match = _PAGE_RANGE_RE.match(key_str)
            if not match:
                raise ValueError(f"Invalid page selector {key!r} in override for {label!r}")
            start, end = int(match.group(1)), int(match.group(2))
            if start < 1 or end < start:
                raise ValueError(f"Invalid page range {key!r} in override for {label!r}")
            for pnum in range(start, end + 1):
                page_overrides[pnum] = cls
    return (file_override, page_overrides)


def load_overrides(root: str | Path, path: str | Path | None = None) -> dict[str, Any]:
    """Load classification overrides from an explicit path or default .exam-prep/prep/overrides.json."""
    canonical = subject_state.resolve_subject_root(root)
    target = Path(path) if path is not None else (canonical / PREP_OVERRIDES_REL)
    if path is not None and not target.is_file():
        raise FileNotFoundError(f"Overrides file not found: {target.as_posix()}")
    if not target.is_file():
        return {}
    loaded = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"Overrides file must contain a JSON object: {target.as_posix()}")
    return loaded


def _normalize_overrides_map(raw_overrides: dict[str, Any] | None) -> dict[str, tuple[str | None, dict[int, str]]]:
    if not raw_overrides:
        return {}
    if not isinstance(raw_overrides, dict):
        raise ValueError("overrides must be a mapping of locator or sha256 to override spec")
    parsed: dict[str, tuple[str | None, dict[int, str]]] = {}
    for raw_key, raw_val in raw_overrides.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ValueError(f"Invalid override key: {raw_key!r}")
        key = raw_key.strip()
        if not _SHA256_RE.match(key):
            key = subject_state.normalize_rel_posix(key)
        parsed[key] = _parse_override_spec(raw_val, label=raw_key)
    return parsed


def _apply_overrides_to_metadata(
    meta: dict[str, Any],
    *,
    locator: str,
    sha256: str,
    manifest_override: Any = None,
    overrides_map: dict[str, tuple[str | None, dict[int, str]]] | None = None,
) -> dict[str, Any]:
    """Apply manifest/sha256/locator overrides without mutating cached auto-classification."""
    omap = overrides_map or {}
    man_file, man_pages = _parse_override_spec(manifest_override, label=f"{locator} (inventory)")
    sha_file, sha_pages = omap.get(sha256, (None, {}))
    loc_file, loc_pages = omap.get(locator, (None, {}))

    if man_file is None and not man_pages and sha_file is None and not sha_pages and loc_file is None and not loc_pages:
        return dict(meta)

    updated = dict(meta)
    disclosures = list(meta.get("disclosures") or [])
    new_pages: list[dict[str, Any]] = []
    for raw_page in meta.get("pages") or []:
        page = dict(raw_page)
        pnum = int(page["page"])
        override_cls: str | None = (
            loc_pages.get(pnum)
            or loc_file
            or sha_pages.get(pnum)
            or sha_file
            or man_pages.get(pnum)
            or man_file
        )
        if override_cls is not None:
            page.update(_classification_fields(override_cls, "override"))
        new_pages.append(page)
    updated["pages"] = new_pages

    eff_file_override = loc_file or sha_file or man_file
    has_any_page_override = bool(loc_pages or sha_pages or man_pages)
    if new_pages:
        if eff_file_override is not None and not has_any_page_override:
            updated.update(_classification_fields(eff_file_override, "override"))
        else:
            doc_cls = classify_document(new_pages)
            if any(p.get("classification_source") == "override" for p in new_pages):
                doc_cls["classification_source"] = "override"
            updated.update(doc_cls)
    else:
        if has_any_page_override:
            disclosures.append(
                "Page-level classification overrides could not be applied because no pages were extracted."
            )
        if eff_file_override is not None:
            fields = _classification_fields(eff_file_override, "override")
            if updated.get("text_cache_rel") is None:
                fields["reading_mode"] = "unavailable"
                disclosures.append(
                    f"Classification override {eff_file_override!r} applied without cached text; reading remains unavailable until extraction succeeds."
                )
            updated.update(fields)
    updated["disclosures"] = disclosures
    return updated


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_find_spec(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError, ModuleNotFoundError):
        return False


def detect_pdf_tools() -> dict[str, Any]:
    """Auto-detect optional Poppler CLIs and already-installed Python PDF libraries."""
    cli = {name: shutil.which(name) for name in POPPLER_TOOLS}
    python_libs = {name: _safe_find_spec(name) for name in OPTIONAL_PYTHON_PDF_LIBS}

    preferred_text_extractor: str | None = None
    if cli["pdftotext"]:
        preferred_text_extractor = "pdftotext"
    else:
        for lib in EXTRACTABLE_PYTHON_PDF_LIBS:
            if python_libs.get(lib):
                preferred_text_extractor = lib
                break

    has_text_extractor = preferred_text_extractor is not None
    has_page_counter = bool(cli["pdfinfo"]) or has_text_extractor
    has_image_detector = bool(cli["pdfimages"])
    has_renderer = bool(cli["pdftoppm"])

    disclosures: list[str] = []
    if not has_text_extractor:
        if python_libs.get("pdfminer"):
            disclosures.append(
                "No local PDF text extractor supported for automatic preparation "
                "(pdfminer was detected, but pdftotext/pypdf/PyPDF2/pymupdf/pdfplumber are absent)."
            )
        else:
            disclosures.append(
                "No local PDF text extractor installed (missing pdftotext and optional Python PDF libraries); "
                "automatic text extraction and classification are unavailable."
            )
    if not cli["pdfinfo"] and has_text_extractor:
        disclosures.append(
            "Poppler pdfinfo is not installed; page counts will be derived from extracted text or marked unavailable."
        )
    if not has_image_detector:
        disclosures.append(
            "Poppler pdfimages is not installed; automatic embedded-image diagram detection is unavailable."
        )
    if not has_renderer:
        disclosures.append(
            "Poppler pdftoppm is not installed; local page PNG rendering for scanned or diagram-heavy pages is unavailable."
        )

    return {
        "cli": cli,
        "python_libs": python_libs,
        "has_text_extractor": has_text_extractor,
        "has_page_counter": has_page_counter,
        "has_image_detector": has_image_detector,
        "has_renderer": has_renderer,
        "preferred_text_extractor": preferred_text_extractor,
        "disclosures": disclosures,
    }


def _reading_mode_for(classification: str) -> tuple[bool, str]:
    if classification == "searchable":
        return (False, "text")
    if classification == "scanned":
        return (True, "visual")
    if classification in {"diagram_heavy", "mixed"}:
        return (True, "text_and_image")
    return (False, "unavailable")


def _classification_fields(classification: str, source: str) -> dict[str, Any]:
    needs_vision, reading_mode = _reading_mode_for(classification)
    return {
        "classification": classification,
        "classification_source": source,
        "needs_vision": needs_vision,
        "reading_mode": reading_mode,
    }


def classify_page(
    text: str,
    *,
    image_count: int = 0,
    substantial_image_count: int = 0,
    min_text_chars: int = DEFAULT_MIN_TEXT_CHARS,
) -> dict[str, Any]:
    """Classify a single PDF page from extracted text density and embedded image count."""
    char_count = len(re.sub(r"\s+", "", text))
    if char_count < min_text_chars:
        cls = "scanned"
    elif substantial_image_count > 0:
        cls = "diagram_heavy"
    else:
        cls = "searchable"
    return {
        "char_count": char_count,
        "image_count": image_count,
        "substantial_image_count": substantial_image_count,
        **_classification_fields(cls, "auto"),
    }


def classify_document(pages: list[dict[str, Any]]) -> dict[str, Any]:
    """Roll up per-page classifications to a document-level classification."""
    if not pages:
        return _classification_fields("unknown", "unavailable")
    classes = {str(p["classification"]) for p in pages}
    if len(classes) == 1:
        cls = next(iter(classes))
    elif "diagram_heavy" in classes:
        cls = "diagram_heavy"
    else:
        cls = "mixed"
    return _classification_fields(cls, "auto")


def _require_int(value: Any, name: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum} (got {value!r})")
    return value


def _require_positive_finite_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number > 0 (got {value!r})")
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{name} must be a finite number > 0 (got {value!r})")
    return result


def _page_unit_weight(page: dict[str, Any]) -> float:
    cls = str(page.get("classification") or "searchable")
    if cls == "scanned":
        return float(queue_manager.SCAN_UNIT_RATE)
    if cls in {"diagram_heavy", "mixed"}:
        return float(queue_manager.DENSE_UNIT_RATE)
    return float(queue_manager.TEXT_UNIT_RATE)


def _greedy_partition(
    page_units: list[float],
    *,
    max_pages: int,
    max_units: float,
) -> list[tuple[int, int, float]]:
    ranges: list[tuple[int, int, float]] = []
    start = 0
    total_pages = len(page_units)
    while start < total_pages:
        end = start
        chunk_units = 0.0
        while end < total_pages and (end - start) < max_pages:
            next_units = round(chunk_units + page_units[end], 6)
            if end > start and next_units > max_units:
                break
            chunk_units = next_units
            end += 1
        ranges.append((start + 1, end, chunk_units))
        start = end
    return ranges


def _partition_ranges(
    page_units: list[float],
    *,
    max_pages: int,
    max_units: float,
) -> list[tuple[int, int, float]]:
    """Partition page_units into minimum balanced contiguous slices within page and unit caps."""
    total_pages = len(page_units)
    total_units = sum(page_units)
    min_slices = max(2, math.ceil(total_pages / max_pages), math.ceil(total_units / max_units))
    greedy_ranges = _greedy_partition(page_units, max_pages=max_pages, max_units=max_units)

    for slice_count in range(min_slices, total_pages + 1):
        base_size, remainder = divmod(total_pages, slice_count)
        sizes = [base_size + (1 if idx < remainder else 0) for idx in range(slice_count)]
        balanced: list[tuple[int, int, float]] = []
        offset = 0
        fits = True
        for size in sizes:
            chunk_units = round(sum(page_units[offset : offset + size]), 6)
            if size > max_pages or (size > 1 and chunk_units > max_units):
                fits = False
                break
            balanced.append((offset + 1, offset + size, chunk_units))
            offset += size
        if fits:
            return balanced
        if len(greedy_ranges) == slice_count:
            return greedy_ranges

    return [(idx + 1, idx + 1, round(units, 6)) for idx, units in enumerate(page_units)]


def plan_page_slices(
    page_count: int,
    *,
    pages: list[dict[str, Any]] | None = None,
    split_threshold: int = DEFAULT_SPLIT_THRESHOLD,
    max_slice_pages: int | None = None,
    max_slice_units: float = DEFAULT_MAX_SLICE_UNITS,
) -> dict[str, Any]:
    """Partition PDFs exceeding split_threshold into deterministic, non-overlapping page-range slices."""
    _require_int(page_count, "page_count", minimum=0)
    _require_int(split_threshold, "split_threshold", minimum=1)
    if max_slice_pages is not None:
        _require_int(max_slice_pages, "max_slice_pages", minimum=1)
    eff_max_units = _require_positive_finite_float(max_slice_units, "max_slice_units")

    eff_max_pages = max_slice_pages if max_slice_pages is not None else min(DEFAULT_MAX_SLICE_PAGES, split_threshold)
    if pages is not None:
        if len(pages) != page_count:
            raise ValueError(f"len(pages) ({len(pages)}) must equal page_count ({page_count})")
        page_units = [_page_unit_weight(p) for p in pages]
    else:
        page_units = [float(queue_manager.TEXT_UNIT_RATE)] * page_count

    if page_count == 0:
        return {
            "is_split": False,
            "split_threshold": split_threshold,
            "max_slice_pages": eff_max_pages,
            "max_slice_units": eff_max_units,
            "slices": [],
        }

    is_split = page_count > split_threshold
    if not is_split:
        raw_ranges = [(1, page_count, round(sum(page_units), 6))]
    else:
        raw_ranges = _partition_ranges(page_units, max_pages=eff_max_pages, max_units=eff_max_units)

    total_slices = len(raw_ranges)
    width = max(3, len(str(total_slices)))
    slices = [
        {
            "slice_id": f"slice-{idx:0{width}d}",
            "slice_index": idx,
            "slice_total": total_slices,
            "start_page": start_p,
            "end_page": end_p,
            "page_count": end_p - start_p + 1,
            "estimated_units": est_u,
        }
        for idx, (start_p, end_p, est_u) in enumerate(raw_ranges, start=1)
    ]
    return {
        "is_split": is_split,
        "split_threshold": split_threshold,
        "max_slice_pages": eff_max_pages,
        "max_slice_units": eff_max_units,
        "slices": slices,
    }


def format_paged_text(pages: list[str], *, start_page: int = 1, total_pages: int | None = None) -> str:
    """Format per-page text with explicit, deterministic page boundary headers."""
    total = total_pages if total_pages is not None else (start_page + len(pages) - 1)
    blocks: list[str] = []
    for offset, body in enumerate(pages):
        page_num = start_page + offset
        header = PAGE_BOUNDARY_TEMPLATE.format(page=page_num, total=total)
        clean_body = body.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        if clean_body:
            blocks.append(f"{header}\n{clean_body}")
        else:
            blocks.append(header)
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _page_filename(page_num: int, total_pages: int) -> str:
    width = max(4, len(str(max(total_pages, 1))))
    return f"page-{page_num:0{width}d}.txt"


def _run_poppler(cmd: list[str], *, timeout: int = 60) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        cmd,
        capture_output=True,
        env={**os.environ, "LC_ALL": "C"},
        timeout=timeout,
    )


def _inspect_pdfinfo(pdf_path: Path, pdfinfo_bin: str | None) -> dict[str, Any]:
    """Run pdfinfo once to collect page count and encryption status."""
    pages: int | None = None
    locked = False
    if pdfinfo_bin:
        try:
            res = _run_poppler([pdfinfo_bin, str(pdf_path.resolve())], timeout=30)
            match = re.search(rb"^Pages:\s+(\d+)", res.stdout, re.M)
            if match:
                pages = int(match.group(1))
            if re.search(rb"^Encrypted:\s+yes", res.stdout, re.M) or b"password" in res.stderr.lower():
                locked = True
        except (OSError, subprocess.TimeoutExpired):
            pass
    if not locked:
        locked = inventory.detect_pdf_encrypt_marker(pdf_path)
    return {"pages": pages, "locked": locked}


def _extract_pages_pdftotext(pdf_path: Path, pdftotext_bin: str, *, expected_pages: int | None) -> list[str]:
    res = _run_poppler([pdftotext_bin, "-enc", "UTF-8", str(pdf_path.resolve()), "-"], timeout=120)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode("utf-8", errors="replace").strip() or "pdftotext failed")
    raw = res.stdout.decode("utf-8", errors="replace")
    parts = raw.split("\x0c")
    if parts and parts[-1] == "":
        parts.pop()
    if expected_pages is not None and expected_pages >= 0:
        if len(parts) < expected_pages:
            parts.extend([""] * (expected_pages - len(parts)))
        elif len(parts) > expected_pages:
            parts = parts[:expected_pages]
    return parts


def _detect_images_pdfimages(
    pdf_path: Path,
    pdfimages_bin: str,
    *,
    min_image_dim: int = DEFAULT_MIN_IMAGE_DIM,
) -> tuple[dict[int, tuple[int, int]], bool, str | None]:
    """Return ({page_num: (total_images, substantial_images)}, succeeded, warning)."""
    try:
        res = _run_poppler([pdfimages_bin, "-list", str(pdf_path.resolve())], timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return ({}, False, f"Poppler pdfimages failed ({exc}); embedded-image diagram detection was skipped.")
    if res.returncode != 0:
        detail = res.stderr.decode("utf-8", errors="replace").strip() or f"exit code {res.returncode}"
        return ({}, False, f"Poppler pdfimages failed ({detail}); embedded-image diagram detection was skipped.")
    counts: dict[int, tuple[int, int]] = {}
    lines = res.stdout.decode("utf-8", errors="replace").splitlines()
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("page ") or stripped.startswith("-"):
            continue
        cols = stripped.split()
        if len(cols) < 5 or not cols[0].isdigit() or not cols[3].isdigit() or not cols[4].isdigit():
            continue
        page_num = int(cols[0])
        img_type = cols[2].lower()
        if img_type != "image":
            continue
        width = int(cols[3])
        height = int(cols[4])
        total, substantial = counts.get(page_num, (0, 0))
        total += 1
        if width >= min_image_dim and height >= min_image_dim:
            substantial += 1
        counts[page_num] = (total, substantial)
    return (counts, True, None)


def _build_prepared_metadata(
    sha256: str,
    page_meta: list[dict[str, Any]],
    doc_cls: dict[str, Any],
    *,
    extractor: str | None,
    image_detector: str | None,
    min_text_chars: int,
    min_image_dim: int,
    disclosures: list[str],
) -> dict[str, Any]:
    cache_dir_rel = f"{PREP_DIR_REL}/{sha256}"
    pages_dir_rel = f"{cache_dir_rel}/pages"
    total = len(page_meta)
    stored_pages = [
        {"page": idx, **meta, "text_file": f"{pages_dir_rel}/{_page_filename(idx, total)}"}
        for idx, meta in enumerate(page_meta, start=1)
    ]
    return {
        "schema_version": DOC_PREP_SCHEMA_VERSION,
        "sha256": sha256,
        "status": "prepared",
        "page_count": total,
        **doc_cls,
        "extractor": extractor,
        "image_detector": image_detector,
        "min_text_chars": min_text_chars,
        "min_image_dim": min_image_dim,
        "cache_dir_rel": cache_dir_rel,
        "text_cache_rel": f"{cache_dir_rel}/text.txt",
        "pages_dir_rel": pages_dir_rel,
        "pages": stored_pages,
        "disclosures": list(disclosures),
        "prepared_at": _utc_now(),
    }


def _write_cache_entry(
    root: Path,
    sha256: str,
    page_texts: list[str],
    page_meta: list[dict[str, Any]],
    doc_cls: dict[str, Any],
    *,
    extractor: str | None,
    image_detector: str | None,
    min_text_chars: int,
    min_image_dim: int,
    disclosures: list[str],
) -> dict[str, Any]:
    metadata = _build_prepared_metadata(
        sha256,
        page_meta,
        doc_cls,
        extractor=extractor,
        image_detector=image_detector,
        min_text_chars=min_text_chars,
        min_image_dim=min_image_dim,
        disclosures=disclosures,
    )
    pages_dir = root / metadata["pages_dir_rel"]
    pages_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    for body, page_entry in zip(page_texts, metadata["pages"]):
        clean = body.replace("\r\n", "\n").replace("\r", "\n")
        subject_state.atomic_write_text(root / page_entry["text_file"], clean, mode=0o600)
    subject_state.atomic_write_text(root / metadata["text_cache_rel"], format_paged_text(page_texts), mode=0o600)
    subject_state.atomic_write_json(root / metadata["cache_dir_rel"] / "metadata.json", metadata, mode=0o600)
    return metadata


def _extract_pages_python_lib(pdf_path: Path, lib_name: str) -> list[str]:
    """Extract per-page text via an already-installed optional Python PDF library."""
    mod = importlib.import_module(lib_name)
    if lib_name == "fitz":
        doc = mod.open(str(pdf_path))
        try:
            if getattr(doc, "needs_pass", False):
                raise PermissionError("PDF is password-protected")
            return [str(page.get_text("text") or "") for page in doc]
        finally:
            doc.close()
    if lib_name in {"pypdf", "PyPDF2"}:
        reader = mod.PdfReader(str(pdf_path))
        if getattr(reader, "is_encrypted", False):
            raise PermissionError("PDF is password-protected")
        return [str(page.extract_text() or "") for page in reader.pages]
    if lib_name == "pdfplumber":
        try:
            with mod.open(str(pdf_path)) as pdf:
                return [str(page.extract_text() or "") for page in pdf.pages]
        except Exception as exc:
            err_name = exc.__class__.__name__.lower()
            if "password" in err_name or "encrypt" in err_name:
                raise PermissionError("PDF is password-protected") from exc
            raise
    raise RuntimeError(f"Unsupported Python PDF extractor: {lib_name}")


def _find_symlink_component(root: Path, rel_posix: str) -> str | None:
    cur = root
    seen: list[str] = []
    for part in rel_posix.split("/"):
        cur = cur / part
        seen.append(part)
        if cur.is_symlink():
            return "/".join(seen)
    return None


def _resolve_safe_cache_file(root: Path, sha256: str, rel: Any) -> Path | None:
    """Validate that rel stays inside .exam-prep/prep/<sha256>/ without symlink components."""
    if not isinstance(rel, str) or not rel or rel.strip() != rel or "\x00" in rel:
        return None
    if "\\" in rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        return None
    parts = rel.split("/")
    prefix = f"{PREP_DIR_REL}/{sha256}".split("/")
    if len(parts) <= len(prefix) or parts[: len(prefix)] != prefix:
        return None
    if any(p in {"", ".", ".."} for p in parts):
        return None
    if _find_symlink_component(root, rel) is not None:
        return None
    return root.joinpath(*parts)


def _status_entry(
    *,
    sha256: str | None,
    status: str,
    classification: str,
    disclosures: list[str],
    extractor: str | None = None,
    page_count: int | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": DOC_PREP_SCHEMA_VERSION,
        "sha256": sha256,
        "status": status,
        "page_count": page_count,
        **_classification_fields(classification, "unavailable"),
        "extractor": extractor,
        "image_detector": None,
        "cache_dir_rel": None,
        "text_cache_rel": None,
        "pages_dir_rel": None,
        "pages": [],
        "disclosures": list(disclosures),
        "prepared_at": _utc_now(),
    }


def _file_entry(
    locator: str,
    inv_entry: dict[str, Any],
    meta: dict[str, Any],
    *,
    cache_hit: bool = False,
    duplicate_of: str | None = None,
) -> dict[str, Any]:
    return {
        "locator": locator,
        "source_id": inv_entry.get("source_id"),
        "role": inv_entry.get("role"),
        "cache_hit": cache_hit,
        "duplicate_of": duplicate_of,
        **meta,
    }


def _extract_and_cache_pdf(
    root: Path,
    pdf_path: Path,
    digest: str,
    *,
    tools: dict[str, Any],
    min_text_chars: int,
    min_image_dim: int,
    write: bool,
) -> dict[str, Any]:
    pdfinfo = _inspect_pdfinfo(pdf_path, tools["cli"]["pdfinfo"])
    if pdfinfo["locked"]:
        return _status_entry(
            sha256=digest,
            status="locked",
            classification="locked",
            disclosures=["PDF is encrypted/locked; student must provide an unlocked copy before text extraction."],
        )

    extractor = tools.get("preferred_text_extractor")
    if not extractor:
        return _status_entry(
            sha256=digest,
            status="fallback_no_tools",
            classification="unknown",
            disclosures=list(tools["disclosures"]),
            page_count=pdfinfo["pages"],
        )

    expected_pages = pdfinfo["pages"]
    try:
        if extractor == "pdftotext":
            page_texts = _extract_pages_pdftotext(pdf_path, tools["cli"]["pdftotext"], expected_pages=expected_pages)
        else:
            page_texts = _extract_pages_python_lib(pdf_path, extractor)
    except PermissionError:
        return _status_entry(
            sha256=digest,
            status="locked",
            classification="locked",
            disclosures=["PDF is encrypted/locked; student must provide an unlocked copy before text extraction."],
        )
    except Exception as exc:  # noqa: BLE001 — degrade per-file instead of aborting batch
        return _status_entry(
            sha256=digest,
            status="extraction_failed",
            classification="unknown",
            extractor=extractor,
            disclosures=[f"Text extraction failed with {extractor}: {exc}"],
        )

    file_disclosures = list(tools["disclosures"])
    if expected_pages is None and not page_texts:
        file_disclosures.append(
            "Poppler pdfinfo is absent and pdftotext produced empty output with no page breaks; "
            "page count could not be verified and the PDF may be scanned or blank."
        )

    img_counts: dict[int, tuple[int, int]] = {}
    image_detector: str | None = None
    if tools["cli"]["pdfimages"]:
        img_counts, img_ok, img_warning = _detect_images_pdfimages(
            pdf_path, tools["cli"]["pdfimages"], min_image_dim=min_image_dim
        )
        if img_ok:
            image_detector = "pdfimages"
        elif img_warning:
            file_disclosures.append(img_warning)

    page_meta = [
        classify_page(
            body,
            image_count=img_counts.get(idx, (0, 0))[0],
            substantial_image_count=img_counts.get(idx, (0, 0))[1],
            min_text_chars=min_text_chars,
        )
        for idx, body in enumerate(page_texts, start=1)
    ]
    doc_cls = classify_document(page_meta)

    if write:
        return _write_cache_entry(
            root,
            digest,
            page_texts,
            page_meta,
            doc_cls,
            extractor=extractor,
            image_detector=image_detector,
            min_text_chars=min_text_chars,
            min_image_dim=min_image_dim,
            disclosures=file_disclosures,
        )

    return _build_prepared_metadata(
        digest,
        page_meta,
        doc_cls,
        extractor=extractor,
        image_detector=image_detector,
        min_text_chars=min_text_chars,
        min_image_dim=min_image_dim,
        disclosures=file_disclosures,
    )


def _load_valid_cache_entry(
    root: Path,
    sha256: str,
    *,
    tools: dict[str, Any],
    min_text_chars: int,
    min_image_dim: int,
) -> dict[str, Any] | None:
    """Return cached metadata if intact, safe, and matching current tools and thresholds."""
    meta_path = _resolve_safe_cache_file(root, sha256, f"{PREP_DIR_REL}/{sha256}/metadata.json")
    if meta_path is None or not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(meta, dict) or meta.get("sha256") != sha256:
        return None
    if meta.get("status") != "prepared":
        return None
    if meta.get("min_text_chars") != min_text_chars or meta.get("min_image_dim") != min_image_dim:
        return None
    if meta.get("image_detector") is None and tools.get("has_image_detector"):
        return None
    text_path = _resolve_safe_cache_file(root, sha256, meta.get("text_cache_rel"))
    if text_path is None or not text_path.is_file():
        return None
    pages = meta.get("pages")
    if not isinstance(pages, list):
        return None
    for page in pages:
        if not isinstance(page, dict):
            return None
        p_path = _resolve_safe_cache_file(root, sha256, page.get("text_file"))
        if p_path is None or not p_path.is_file():
            return None
    return meta


def _load_inventory(root: Path, inventory_doc: dict[str, Any] | None) -> dict[str, Any]:
    if inventory_doc is not None:
        return inventory_doc
    inv_path = root / subject_state.STATE_DIR_NAME / "inventory.json"
    if inv_path.is_file():
        loaded = json.loads(inv_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            return loaded
    return inventory.scan_inventory(root, write=False)


def _normalize_render_retention(retention: str) -> str:
    norm = str(retention).strip().casefold()
    if norm not in RENDER_RETENTIONS:
        allowed = ", ".join(RENDER_RETENTIONS)
        raise ValueError(f"render_retention must be one of {allowed} (got {retention!r})")
    return norm


def _render_id_for(sha256: str, page_num: int) -> str:
    return f"docprep-{sha256[:16]}-p{page_num:04d}"


def _render_filename_for(page_num: int, dpi: int) -> str:
    return f"page-{page_num:04d}-{dpi}dpi.png"


def _render_page_pdftoppm(
    pdf_path: Path,
    pdftoppm_bin: str,
    page_num: int,
    *,
    dpi: int,
) -> tuple[bytes | None, str | None]:
    """Render a single PDF page to PNG bytes via pdftoppm in a temp directory."""
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            prefix = Path(tmp_dir) / "page"
            res = _run_poppler(
                [
                    pdftoppm_bin,
                    "-png",
                    "-r",
                    str(dpi),
                    "-f",
                    str(page_num),
                    "-l",
                    str(page_num),
                    "-singlefile",
                    str(pdf_path.resolve()),
                    str(prefix),
                ],
                timeout=60,
            )
            if res.returncode != 0:
                detail = res.stderr.decode("utf-8", errors="replace").strip() or f"exit code {res.returncode}"
                return (None, f"Poppler pdftoppm failed for page {page_num}: {detail}")
            out_png = prefix.with_suffix(".png")
            if not out_png.is_file():
                return (None, f"Poppler pdftoppm produced no PNG output for page {page_num}.")
            return (out_png.read_bytes(), None)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return (None, f"Poppler pdftoppm failed for page {page_num}: {exc}")


def _set_render_state(
    page: dict[str, Any],
    *,
    status: str,
    render_id: str | None = None,
    locator: str | None = None,
    retention: str | None = None,
    disclosure: str | None = None,
) -> None:
    page["render_status"] = status
    page["render_id"] = render_id
    page["render_locator"] = locator
    if retention is not None:
        page["render_retention"] = retention
    if disclosure is not None:
        page["render_disclosure"] = disclosure


def _attach_page_renders(
    root: Path,
    pdf_path: Path,
    pages: list[dict[str, Any]],
    *,
    sha256: str,
    pdftoppm_bin: str | None,
    active_renders: dict[str, dict[str, Any]],
    render_cache: dict[tuple[str, int, int], dict[str, Any]],
    render_pages: bool,
    render_dpi: int,
    render_retention: str,
    force: bool,
    write: bool,
) -> tuple[list[dict[str, Any]], int, int, list[str], list[str]]:
    """Render scanned/diagram-heavy pages under the disposable-render lifecycle."""
    rendered_new = 0
    rendered_reused = 0
    registered_ids: list[str] = []
    new_disclosures: list[str] = []
    missing_no_renderer: list[int] = []
    updated_pages: list[dict[str, Any]] = []

    for raw_page in pages:
        page = dict(raw_page)
        pnum = int(page["page"])
        cls = str(page.get("classification") or "")
        if not page.get("needs_vision"):
            page["visual_reader"] = None
            _set_render_state(page, status="not_needed")
            updated_pages.append(page)
            continue

        page["visual_reader"] = "difficult_scan" if cls == "scanned" else None
        if not render_pages:
            _set_render_state(page, status="skipped")
            updated_pages.append(page)
            continue
        if not write:
            _set_render_state(page, status="skipped_no_write")
            updated_pages.append(page)
            continue
        if not pdftoppm_bin:
            _set_render_state(
                page,
                status="unavailable_no_renderer",
                disclosure=(
                    f"Poppler pdftoppm is not installed; page {pnum} requires visual reading "
                    "but PNG rendering is unavailable."
                ),
            )
            missing_no_renderer.append(pnum)
            updated_pages.append(page)
            continue

        cache_key = (sha256, pnum, render_dpi)
        if cache_key in render_cache:
            cached = render_cache[cache_key]
            _set_render_state(
                page,
                status="rendered",
                render_id=cached["render_id"],
                locator=cached["locator"],
                retention=render_retention,
            )
            rendered_reused += 1
            registered_ids.append(cached["render_id"])
            updated_pages.append(page)
            continue

        render_id = _render_id_for(sha256, pnum)
        filename = _render_filename_for(pnum, render_dpi)
        expected_locator = updates.render_locator_for(render_id, filename)
        existing = active_renders.get(render_id)
        if not force and existing is not None and existing.get("locator") == expected_locator:
            render_cache[cache_key] = {"render_id": render_id, "locator": expected_locator}
            _set_render_state(
                page,
                status="rendered",
                render_id=render_id,
                locator=expected_locator,
                retention=render_retention,
            )
            rendered_reused += 1
            registered_ids.append(render_id)
            updated_pages.append(page)
            continue

        png_bytes, render_err = _render_page_pdftoppm(pdf_path, pdftoppm_bin, pnum, dpi=render_dpi)
        if png_bytes is None:
            detail = render_err or f"Failed to render page {pnum}."
            _set_render_state(page, status="render_failed", disclosure=detail)
            new_disclosures.append(detail)
            updated_pages.append(page)
            continue

        reg = updates.register_disposable_render(
            root,
            render_id=render_id,
            filename=filename,
            content=png_bytes,
        )
        if not reg.get("ok"):
            detail = str(reg.get("failure") or f"Could not register disposable render for page {pnum}.")
            _set_render_state(page, status="render_failed", disclosure=detail)
            new_disclosures.append(detail)
            updated_pages.append(page)
            continue

        locator = str(reg["locator"])
        active_renders[render_id] = {"locator": locator, "sha256": reg["sha256"], "status": "disposable"}
        render_cache[cache_key] = {"render_id": render_id, "locator": locator}
        _set_render_state(
            page,
            status="rendered",
            render_id=render_id,
            locator=locator,
            retention=render_retention,
        )
        rendered_new += 1
        registered_ids.append(render_id)
        updated_pages.append(page)

    if missing_no_renderer:
        new_disclosures.append(
            f"{len(missing_no_renderer)} page(s) require visual reading but could not be rendered "
            f"because Poppler pdftoppm is absent (pages: {', '.join(str(n) for n in missing_no_renderer)})."
        )
    return (updated_pages, rendered_new, rendered_reused, registered_ids, new_disclosures)


def _enrich_slices(
    slice_plan: dict[str, Any],
    pages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    pages_by_num = {int(p["page"]): p for p in pages if isinstance(p.get("page"), int)}
    enriched: list[dict[str, Any]] = []
    for sl in slice_plan["slices"]:
        slice_pages = [
            pages_by_num[n]
            for n in range(int(sl["start_page"]), int(sl["end_page"]) + 1)
            if n in pages_by_num
        ]
        slice_cls = classify_document(slice_pages)
        enriched.append(
            {
                **sl,
                **slice_cls,
                "page_text_files": [p["text_file"] for p in slice_pages if p.get("text_file")],
                "rendered_pages": [
                    {
                        "page": p["page"],
                        "classification": p["classification"],
                        "render_id": p["render_id"],
                        "locator": p["render_locator"],
                        **({"visual_reader": p["visual_reader"]} if p.get("visual_reader") else {}),
                    }
                    for p in slice_pages
                    if p.get("render_locator")
                ],
                "missing_renders": [
                    p["page"]
                    for p in slice_pages
                    if p.get("needs_vision") and not p.get("render_locator")
                ],
            }
        )
    return enriched


def _attach_page_slices(
    meta: dict[str, Any],
    pages: list[dict[str, Any]],
    *,
    split_threshold: int,
    max_slice_pages: int | None,
    max_slice_units: float,
) -> dict[str, Any]:
    """Attach deterministic page-range slices using extracted pages or pdfinfo page_count."""
    updated = dict(meta)
    if pages:
        slice_plan = plan_page_slices(
            len(pages),
            pages=pages,
            split_threshold=split_threshold,
            max_slice_pages=max_slice_pages,
            max_slice_units=max_slice_units,
        )
    else:
        raw_count = meta.get("page_count")
        known_count = raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count > 0 else 0
        slice_plan = plan_page_slices(
            known_count,
            split_threshold=split_threshold,
            max_slice_pages=max_slice_pages,
            max_slice_units=max_slice_units,
        )
    updated["pages"] = pages
    updated["is_split"] = slice_plan["is_split"]
    updated["split_threshold"] = slice_plan["split_threshold"]
    updated["slices"] = _enrich_slices(slice_plan, pages)
    return updated


def _empty_slice_fields(split_threshold: int) -> dict[str, Any]:
    return {"is_split": False, "split_threshold": split_threshold, "slices": []}


def prepare_documents(
    root: str | Path,
    *,
    inventory_doc: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    overrides_path: str | Path | None = None,
    min_text_chars: int = DEFAULT_MIN_TEXT_CHARS,
    min_image_dim: int = DEFAULT_MIN_IMAGE_DIM,
    split_threshold: int = DEFAULT_SPLIT_THRESHOLD,
    max_slice_pages: int | None = None,
    max_slice_units: float = DEFAULT_MAX_SLICE_UNITS,
    render_pages: bool = True,
    render_dpi: int = DEFAULT_RENDER_DPI,
    render_retention: str = "remove",
    force: bool = False,
    write: bool = True,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Prepare all PDFs under root using stdlib tools, classifying pages, splitting large PDFs, rendering visual pages, and caching text by sha256."""
    if write and owner_role != "parent":
        raise subject_state.WriterOwnershipError(
            f"Only owner_role='parent' may mutate document preparation state (got {owner_role!r})"
        )
    _require_int(render_dpi, "render_dpi", minimum=1)
    norm_retention = _normalize_render_retention(render_retention)
    # Validate split arguments upfront even when no PDFs are present.
    plan_page_slices(
        0,
        split_threshold=split_threshold,
        max_slice_pages=max_slice_pages,
        max_slice_units=max_slice_units,
    )
    canonical = subject_state.resolve_subject_root(root)
    inv = _load_inventory(canonical, inventory_doc)
    raw_files = inv.get("files") if isinstance(inv.get("files"), dict) else {}
    raw_overrides = load_overrides(canonical, overrides_path) if overrides is None else overrides
    overrides_map = _normalize_overrides_map(raw_overrides)
    tools = detect_pdf_tools()
    active_renders = updates.list_active_disposable_renders(canonical) if (write and render_pages) else {}
    render_cache: dict[tuple[str, int, int], dict[str, Any]] = {}

    files_out: dict[str, dict[str, Any]] = {}
    seen_canonical: dict[str, str] = {}
    prepared_by_sha: dict[str, dict[str, Any]] = {}
    newly_extracted = 0
    reused_from_cache = 0
    duplicate_pdfs_skipped = 0
    fallback_pdfs = 0
    rendered_pages_count = 0
    reused_renders_count = 0
    registered_render_ids: set[str] = set()
    split_pdfs = 0
    total_slices = 0
    disclosures = list(tools["disclosures"])

    for rel in sorted(raw_files.keys()):
        inv_entry = raw_files[rel]
        if not isinstance(inv_entry, dict) or inv_entry.get("file_type") != "pdf":
            continue

        try:
            norm_rel = subject_state.normalize_rel_posix(rel)
        except ValueError as exc:
            unsafe_meta = _status_entry(
                sha256=None,
                status="skipped_unsafe_path",
                classification="unknown",
                disclosures=[f"Skipped unsafe PDF locator: {exc}"],
            )
            unsafe_meta.update(_empty_slice_fields(split_threshold))
            files_out[rel] = _file_entry(rel, inv_entry, unsafe_meta)
            continue

        symlink_part = _find_symlink_component(canonical, norm_rel)
        if symlink_part is not None:
            sym_meta = _status_entry(
                sha256=None,
                status="skipped_unsafe_path",
                classification="unknown",
                disclosures=[f"Skipped symlinked PDF path component {symlink_part!r}; original left untouched."],
            )
            sym_meta.update(_empty_slice_fields(split_threshold))
            files_out[norm_rel] = _file_entry(norm_rel, inv_entry, sym_meta)
            continue

        pdf_path = canonical / norm_rel
        if not pdf_path.is_file():
            missing_meta = _status_entry(
                sha256=None,
                status="unreadable",
                classification="unknown",
                disclosures=[f"PDF file is missing or not a regular file: {norm_rel}"],
            )
            missing_meta.update(_empty_slice_fields(split_threshold))
            files_out[norm_rel] = _file_entry(norm_rel, inv_entry, missing_meta)
            continue

        digest = inv_entry.get("sha256")
        if not isinstance(digest, str) or not _SHA256_RE.match(digest):
            try:
                digest = subject_state.sha256_file(pdf_path)
            except OSError as exc:
                unreadable_meta = _status_entry(
                    sha256=None,
                    status="unreadable",
                    classification="unknown",
                    disclosures=[f"Could not read PDF file {norm_rel}: {exc}"],
                )
                unreadable_meta.update(_empty_slice_fields(split_threshold))
                files_out[norm_rel] = _file_entry(norm_rel, inv_entry, unreadable_meta)
                continue

        duplicate_of: str | None = None
        if digest in seen_canonical:
            duplicate_of = seen_canonical[digest]
            meta = prepared_by_sha[digest]
            cache_hit = True
            duplicate_pdfs_skipped += 1
        else:
            seen_canonical[digest] = norm_rel
            cached = (
                None
                if force
                else _load_valid_cache_entry(
                    canonical,
                    digest,
                    tools=tools,
                    min_text_chars=min_text_chars,
                    min_image_dim=min_image_dim,
                )
            )
            if cached is not None:
                meta = cached
                cache_hit = True
                reused_from_cache += 1
            else:
                meta = _extract_and_cache_pdf(
                    canonical,
                    pdf_path,
                    digest,
                    tools=tools,
                    min_text_chars=min_text_chars,
                    min_image_dim=min_image_dim,
                    write=write,
                )
                cache_hit = False
                if meta["status"] == "prepared":
                    newly_extracted += 1
                elif meta["status"] == "fallback_no_tools":
                    fallback_pdfs += 1
            prepared_by_sha[digest] = meta

        effective_meta = _apply_overrides_to_metadata(
            meta,
            locator=norm_rel,
            sha256=digest,
            manifest_override=inv_entry.get("classification_override"),
            overrides_map=overrides_map,
        )
        rendered_pages, new_renders, reused_renders, render_ids, render_disclosures = _attach_page_renders(
            canonical,
            pdf_path,
            list(effective_meta.get("pages") or []),
            sha256=digest,
            pdftoppm_bin=tools["cli"].get("pdftoppm"),
            active_renders=active_renders,
            render_cache=render_cache,
            render_pages=render_pages,
            render_dpi=render_dpi,
            render_retention=norm_retention,
            force=force,
            write=write,
        )
        effective_meta = _attach_page_slices(
            effective_meta,
            rendered_pages,
            split_threshold=split_threshold,
            max_slice_pages=max_slice_pages,
            max_slice_units=max_slice_units,
        )
        if render_disclosures:
            effective_meta["disclosures"] = [*list(effective_meta.get("disclosures") or []), *render_disclosures]
        rendered_pages_count += new_renders
        reused_renders_count += reused_renders
        registered_render_ids.update(render_ids)
        if effective_meta.get("is_split"):
            split_pdfs += 1
        total_slices += len(effective_meta.get("slices") or [])
        files_out[norm_rel] = _file_entry(
            norm_rel,
            inv_entry,
            effective_meta,
            cache_hit=cache_hit,
            duplicate_of=duplicate_of,
        )

    manifest: dict[str, Any] = {
        "schema_version": DOC_PREP_SCHEMA_VERSION,
        "detected_tools": tools,
        "unique_pdfs": len(seen_canonical),
        "newly_extracted": newly_extracted,
        "reused_from_cache": reused_from_cache,
        "duplicate_pdfs_skipped": duplicate_pdfs_skipped,
        "fallback_pdfs": fallback_pdfs,
        "cache_hits": reused_from_cache + duplicate_pdfs_skipped,
        "split_threshold": split_threshold,
        "split_pdfs": split_pdfs,
        "total_slices": total_slices,
        "render_dpi": render_dpi,
        "render_retention": norm_retention,
        "rendered_pages_count": rendered_pages_count,
        "reused_renders_count": reused_renders_count,
        "registered_render_ids": sorted(registered_render_ids),
        "files": files_out,
        "disclosures": disclosures,
        "prepared_at": _utc_now(),
    }
    if write:
        subject_state.ensure_state_dir(canonical)
        subject_state.atomic_write_json(canonical / PREP_MANIFEST_REL, manifest, mode=0o600)
    return manifest


def read_cached_pages(
    root: str | Path,
    sha256: str,
    *,
    start_page: int = 1,
    end_page: int | None = None,
) -> dict[str, Any]:
    """Read cached per-page text for a prepared PDF sha256 with explicit page boundaries."""
    if not isinstance(sha256, str) or not _SHA256_RE.match(sha256):
        raise ValueError(f"Invalid sha256 digest: {sha256!r}")
    if start_page < 1:
        raise ValueError(f"start_page must be >= 1 (got {start_page})")
    if end_page is not None and end_page < 1:
        raise ValueError(f"end_page must be >= 1 (got {end_page})")
    canonical = subject_state.resolve_subject_root(root)
    meta_path = _resolve_safe_cache_file(canonical, sha256, f"{PREP_DIR_REL}/{sha256}/metadata.json")
    if meta_path is None or not meta_path.is_file():
        return {"ok": False, "sha256": sha256, "error": f"No prepared cache found for sha256 {sha256}"}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        return {"ok": False, "sha256": sha256, "error": f"Corrupt cache metadata for sha256 {sha256}: {exc}"}
    if not isinstance(meta, dict) or meta.get("sha256") != sha256 or not isinstance(meta.get("pages"), list):
        return {"ok": False, "sha256": sha256, "error": f"Invalid cache metadata for sha256 {sha256}"}
    all_pages = meta["pages"]
    raw_total = meta.get("page_count")
    total = int(raw_total) if isinstance(raw_total, int) and not isinstance(raw_total, bool) else len(all_pages)
    effective_end = total if end_page is None else min(end_page, total)
    if effective_end < start_page and total > 0:
        raise ValueError(f"end_page ({effective_end}) must be >= start_page ({start_page})")

    selected: list[dict[str, Any]] = []
    texts: list[str] = []
    for entry in all_pages:
        if not isinstance(entry, dict):
            return {"ok": False, "sha256": sha256, "error": f"Invalid page entry in cache for sha256 {sha256}"}
        raw_pnum = entry.get("page")
        if not isinstance(raw_pnum, int) or isinstance(raw_pnum, bool):
            return {"ok": False, "sha256": sha256, "error": f"Invalid page number in cache for sha256 {sha256}"}
        if raw_pnum < start_page or raw_pnum > effective_end:
            continue
        text_file = _resolve_safe_cache_file(canonical, sha256, entry.get("text_file"))
        if text_file is None or not text_file.is_file():
            return {
                "ok": False,
                "sha256": sha256,
                "error": f"Cached text file missing or unsafe for page {raw_pnum} of sha256 {sha256}",
            }
        try:
            text = text_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return {"ok": False, "sha256": sha256, "error": f"Could not read cached page {raw_pnum}: {exc}"}
        selected.append({**entry, "text": text})
        texts.append(text)
    return {
        "ok": True,
        "sha256": sha256,
        "page_count": total,
        "start_page": start_page,
        "end_page": effective_end,
        "pages": selected,
        "text": format_paged_text(texts, start_page=start_page, total_pages=total),
    }


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    parser = argparse.ArgumentParser(description="Prepare PDFs with stdlib tools and SHA-256 caching.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_detect = sub.add_parser("detect-tools", help="Detect optional local PDF CLI tools and Python libraries.")
    p_detect.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    p_prep = sub.add_parser("prepare", help="Classify PDFs and cache extracted per-page text by sha256.")
    p_prep.add_argument("--root", default=None, help="Explicit subject root directory.")
    p_prep.add_argument("--inventory", default=None, help="Optional inventory JSON file path.")
    p_prep.add_argument("--overrides", default=None, help="Optional classification overrides JSON file path.")
    p_prep.add_argument("--min-text-chars", type=int, default=DEFAULT_MIN_TEXT_CHARS, help="Non-whitespace char threshold for searchable pages.")
    p_prep.add_argument("--min-image-dim", type=int, default=DEFAULT_MIN_IMAGE_DIM, help="Minimum width and height (px) for substantial embedded images.")
    p_prep.add_argument("--split-threshold", type=int, default=DEFAULT_SPLIT_THRESHOLD, help="Split PDFs exceeding this page count into bounded page-range slices.")
    p_prep.add_argument("--max-slice-pages", type=int, default=None, help="Optional maximum pages per slice when splitting large PDFs.")
    p_prep.add_argument("--render-dpi", type=int, default=DEFAULT_RENDER_DPI, help="DPI for rendering scanned/diagram-heavy pages to PNG.")
    p_prep.add_argument("--render-retention", choices=list(RENDER_RETENTIONS), default="remove", help="Disposable render retention policy recorded in prep manifest (forward to updates.py cleanup-renders --retention).")
    p_prep.add_argument("--no-render", action="store_true", help="Skip rendering scanned or diagram-heavy pages to PNG.")
    p_prep.add_argument("--force", action="store_true", help="Re-extract even when a valid sha256 cache exists.")
    p_prep.add_argument("--no-write", action="store_true", help="Do not persist .exam-prep/prep/ cache or manifest.")
    p_prep.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    p_read = sub.add_parser("read-cache", help="Read cached per-page text with explicit page boundaries.")
    p_read.add_argument("--root", default=None, help="Explicit subject root directory.")
    p_read.add_argument("--sha256", required=True, help="64-character lowercase hex SHA-256 digest.")
    p_read.add_argument("--start-page", type=int, default=1, help="First 1-indexed page to read.")
    p_read.add_argument("--end-page", type=int, default=None, help="Last 1-indexed page to read (inclusive).")
    p_read.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    args = parser.parse_args(argv)
    try:
        if args.command == "detect-tools":
            info = detect_pdf_tools()
            if args.as_json:
                print(json.dumps({"ok": True, **info}, ensure_ascii=False))
            else:
                print(f"preferred_text_extractor={info['preferred_text_extractor'] or 'none'}")
                for name, path in info["cli"].items():
                    print(f"cli {name}: {path or 'missing'}")
                for name, found in info["python_libs"].items():
                    print(f"python_lib {name}: {'installed' if found else 'missing'}")
                for note in info["disclosures"]:
                    print(f"disclosure: {note}")
            return 0

        if args.command == "prepare":
            inv_doc = None
            if args.inventory:
                inv_doc = json.loads(Path(args.inventory).read_text(encoding="utf-8"))
            manifest = prepare_documents(
                args.root,
                inventory_doc=inv_doc,
                overrides_path=args.overrides,
                min_text_chars=args.min_text_chars,
                min_image_dim=args.min_image_dim,
                split_threshold=args.split_threshold,
                max_slice_pages=args.max_slice_pages,
                render_pages=not args.no_render,
                render_dpi=args.render_dpi,
                render_retention=args.render_retention,
                force=args.force,
                write=not args.no_write,
            )
            if args.as_json:
                print(json.dumps({"ok": True, **manifest}, ensure_ascii=False))
            else:
                print(
                    f"Prepared {manifest['unique_pdfs']} unique PDF(s): "
                    f"extracted={manifest['newly_extracted']}, "
                    f"reused={manifest['reused_from_cache']}, "
                    f"duplicates_skipped={manifest['duplicate_pdfs_skipped']}, "
                    f"fallback={manifest['fallback_pdfs']}, "
                    f"split={manifest['split_pdfs']}, "
                    f"slices={manifest['total_slices']}, "
                    f"rendered={manifest['rendered_pages_count']}"
                )
                for note in manifest["disclosures"]:
                    print(f"disclosure: {note}")
            return 0

        if args.command == "read-cache":
            result = read_cached_pages(
                args.root,
                args.sha256,
                start_page=args.start_page,
                end_page=args.end_page,
            )
            if args.as_json:
                print(json.dumps(result, ensure_ascii=False))
            elif result.get("ok"):
                sys.stdout.write(result["text"])
            else:
                print(result.get("error", "Cache read failed"), file=sys.stderr)
            return 0 if result.get("ok") else 1
    except (ValueError, FileNotFoundError, subject_state.UnsafeRootError, subject_state.WriterOwnershipError, json.JSONDecodeError) as exc:
        if getattr(args, "as_json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(str(exc), file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
