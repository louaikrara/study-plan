"""Zero-dependency stdlib PDF document preparation, classification, and SHA-256 text cache (ADR-0004)."""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from scripts import inventory, subject_state
except ImportError:
    import inventory
    import subject_state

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
            needs_vision, reading_mode = _reading_mode_for(override_cls)
            page["classification"] = override_cls
            page["classification_source"] = "override"
            page["needs_vision"] = needs_vision
            page["reading_mode"] = reading_mode
        new_pages.append(page)
    updated["pages"] = new_pages

    eff_file_override = loc_file or sha_file or man_file
    if new_pages:
        has_any_page_override = bool(loc_pages or sha_pages or man_pages)
        if eff_file_override is not None and not has_any_page_override:
            needs_vision, reading_mode = _reading_mode_for(eff_file_override)
            updated["classification"] = eff_file_override
            updated["classification_source"] = "override"
            updated["needs_vision"] = needs_vision
            updated["reading_mode"] = reading_mode
        else:
            doc_cls = classify_document(new_pages)
            if any(p.get("classification_source") == "override" for p in new_pages):
                doc_cls["classification_source"] = "override"
            updated.update(doc_cls)
    elif eff_file_override is not None:
        needs_vision, reading_mode = _reading_mode_for(eff_file_override)
        updated["classification"] = eff_file_override
        updated["classification_source"] = "override"
        updated["needs_vision"] = needs_vision
        updated["reading_mode"] = reading_mode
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
    needs_vision, reading_mode = _reading_mode_for(cls)
    return {
        "char_count": char_count,
        "image_count": image_count,
        "substantial_image_count": substantial_image_count,
        "classification": cls,
        "classification_source": "auto",
        "needs_vision": needs_vision,
        "reading_mode": reading_mode,
    }


def classify_document(pages: list[dict[str, Any]]) -> dict[str, Any]:
    """Roll up per-page classifications to a document-level classification."""
    if not pages:
        return {"classification": "unknown", "classification_source": "unavailable", "needs_vision": False, "reading_mode": "unavailable"}
    classes = {str(p["classification"]) for p in pages}
    if len(classes) == 1:
        cls = next(iter(classes))
    elif "diagram_heavy" in classes:
        cls = "diagram_heavy"
    else:
        cls = "mixed"
    needs_vision, reading_mode = _reading_mode_for(cls)
    return {
        "classification": cls,
        "classification_source": "auto",
        "needs_vision": needs_vision,
        "reading_mode": reading_mode,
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


def _get_pdf_page_count(pdf_path: Path, pdfinfo_bin: str | None) -> int | None:
    if not pdfinfo_bin:
        return None
    try:
        res = _run_poppler([pdfinfo_bin, str(pdf_path.resolve())], timeout=30)
        match = re.search(rb"^Pages:\s+(\d+)", res.stdout, re.M)
        if match:
            return int(match.group(1))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None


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
) -> dict[int, tuple[int, int]]:
    """Return {page_num: (total_images, substantial_images)} from `pdfimages -list`."""
    try:
        res = _run_poppler([pdfimages_bin, "-list", str(pdf_path.resolve())], timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if res.returncode != 0:
        return {}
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
    return counts


def _write_cache_entry(
    root: Path,
    sha256: str,
    page_texts: list[str],
    page_entries: list[dict[str, Any]],
    doc_cls: dict[str, Any],
    *,
    extractor: str | None,
    image_detector: str | None,
    disclosures: list[str],
) -> dict[str, Any]:
    cache_dir_rel = f"{PREP_DIR_REL}/{sha256}"
    cache_dir = root / cache_dir_rel
    pages_dir_rel = f"{cache_dir_rel}/pages"
    pages_dir = root / pages_dir_rel
    pages_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    total = len(page_texts)
    stored_pages: list[dict[str, Any]] = []
    for idx, (body, meta) in enumerate(zip(page_texts, page_entries), start=1):
        fname = _page_filename(idx, total)
        rel_page = f"{pages_dir_rel}/{fname}"
        clean = body.replace("\r\n", "\n").replace("\r", "\n")
        subject_state.atomic_write_text(root / rel_page, clean, mode=0o600)
        stored_pages.append({"page": idx, **meta, "text_file": rel_page})

    text_cache_rel = f"{cache_dir_rel}/text.txt"
    subject_state.atomic_write_text(root / text_cache_rel, format_paged_text(page_texts), mode=0o600)

    metadata: dict[str, Any] = {
        "schema_version": DOC_PREP_SCHEMA_VERSION,
        "sha256": sha256,
        "status": "prepared",
        "page_count": total,
        **doc_cls,
        "extractor": extractor,
        "image_detector": image_detector,
        "cache_dir_rel": cache_dir_rel,
        "text_cache_rel": text_cache_rel,
        "pages_dir_rel": pages_dir_rel,
        "pages": stored_pages,
        "disclosures": list(disclosures),
        "prepared_at": _utc_now(),
    }
    subject_state.atomic_write_json(cache_dir / "metadata.json", metadata, mode=0o600)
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
        with mod.open(str(pdf_path)) as pdf:
            return [str(page.extract_text() or "") for page in pdf.pages]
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


def _is_locked_pdf(pdf_path: Path, pdfinfo_bin: str | None) -> bool:
    if pdfinfo_bin:
        try:
            res = _run_poppler([pdfinfo_bin, str(pdf_path.resolve())], timeout=30)
            if re.search(rb"^Encrypted:\s+yes", res.stdout, re.M) or b"password" in res.stderr.lower():
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass
    return inventory.detect_pdf_encrypt_marker(pdf_path)


def _status_entry(
    *,
    sha256: str | None,
    status: str,
    classification: str,
    disclosures: list[str],
    extractor: str | None = None,
    image_detector: str | None = None,
    page_count: int | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": DOC_PREP_SCHEMA_VERSION,
        "sha256": sha256,
        "status": status,
        "page_count": page_count,
        "classification": classification,
        "classification_source": "unavailable",
        "needs_vision": False,
        "reading_mode": "unavailable",
        "extractor": extractor,
        "image_detector": image_detector,
        "cache_dir_rel": None,
        "text_cache_rel": None,
        "pages_dir_rel": None,
        "pages": [],
        "disclosures": list(disclosures),
        "prepared_at": _utc_now(),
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
    if _is_locked_pdf(pdf_path, tools["cli"]["pdfinfo"]):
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
        )

    try:
        if extractor == "pdftotext":
            expected_pages = _get_pdf_page_count(pdf_path, tools["cli"]["pdfinfo"])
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

    img_counts = (
        _detect_images_pdfimages(pdf_path, tools["cli"]["pdfimages"], min_image_dim=min_image_dim)
        if tools["cli"]["pdfimages"]
        else {}
    )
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
    image_detector = "pdfimages" if tools["cli"]["pdfimages"] else None

    if write:
        return _write_cache_entry(
            root,
            digest,
            page_texts,
            page_meta,
            doc_cls,
            extractor=extractor,
            image_detector=image_detector,
            disclosures=tools["disclosures"],
        )

    cache_dir_rel = f"{PREP_DIR_REL}/{digest}"
    pages_dir_rel = f"{cache_dir_rel}/pages"
    total = len(page_texts)
    return {
        "schema_version": DOC_PREP_SCHEMA_VERSION,
        "sha256": digest,
        "status": "prepared",
        "page_count": total,
        **doc_cls,
        "extractor": extractor,
        "image_detector": image_detector,
        "cache_dir_rel": cache_dir_rel,
        "text_cache_rel": f"{cache_dir_rel}/text.txt",
        "pages_dir_rel": pages_dir_rel,
        "pages": [
            {"page": idx, **meta, "text_file": f"{pages_dir_rel}/{_page_filename(idx, total)}"}
            for idx, meta in enumerate(page_meta, start=1)
        ],
        "disclosures": list(tools["disclosures"]),
        "prepared_at": _utc_now(),
    }


def _load_valid_cache_entry(root: Path, sha256: str, *, tools: dict[str, Any]) -> dict[str, Any] | None:
    """Return cached metadata if intact and still suitable for the currently available tools."""
    meta_path = root / PREP_DIR_REL / sha256 / "metadata.json"
    if not meta_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(meta, dict) or meta.get("sha256") != sha256:
        return None
    if meta.get("status") != "prepared":
        return None
    if meta.get("image_detector") is None and tools.get("has_image_detector"):
        return None
    text_rel = meta.get("text_cache_rel")
    if not isinstance(text_rel, str) or not (root / text_rel).is_file():
        return None
    pages = meta.get("pages")
    if not isinstance(pages, list):
        return None
    for page in pages:
        if not isinstance(page, dict):
            return None
        p_rel = page.get("text_file")
        if not isinstance(p_rel, str) or not (root / p_rel).is_file():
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


def prepare_documents(
    root: str | Path,
    *,
    inventory_doc: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    overrides_path: str | Path | None = None,
    min_text_chars: int = DEFAULT_MIN_TEXT_CHARS,
    min_image_dim: int = DEFAULT_MIN_IMAGE_DIM,
    force: bool = False,
    write: bool = True,
    owner_role: str = "parent",
) -> dict[str, Any]:
    """Prepare all PDFs under root using stdlib tools, classifying pages and caching text by sha256."""
    if write and owner_role != "parent":
        raise subject_state.WriterOwnershipError(
            f"Only owner_role='parent' may mutate document preparation state (got {owner_role!r})"
        )
    canonical = subject_state.resolve_subject_root(root)
    inv = _load_inventory(canonical, inventory_doc)
    raw_files = inv.get("files") if isinstance(inv.get("files"), dict) else {}
    raw_overrides = load_overrides(canonical, overrides_path) if overrides is None else overrides
    overrides_map = _normalize_overrides_map(raw_overrides)
    tools = detect_pdf_tools()

    files_out: dict[str, dict[str, Any]] = {}
    seen_canonical: dict[str, str] = {}
    prepared_by_sha: dict[str, dict[str, Any]] = {}
    newly_extracted = 0
    reused_from_cache = 0
    duplicate_pdfs_skipped = 0
    fallback_pdfs = 0
    disclosures = list(tools["disclosures"])

    for rel in sorted(raw_files.keys()):
        inv_entry = raw_files[rel]
        if not isinstance(inv_entry, dict) or inv_entry.get("file_type") != "pdf":
            continue

        try:
            norm_rel = subject_state.normalize_rel_posix(rel)
        except ValueError as exc:
            files_out[rel] = {
                "locator": rel,
                "source_id": inv_entry.get("source_id"),
                "role": inv_entry.get("role"),
                "cache_hit": False,
                "duplicate_of": None,
                **_status_entry(
                    sha256=None,
                    status="skipped_unsafe_path",
                    classification="unknown",
                    disclosures=[f"Skipped unsafe PDF locator: {exc}"],
                ),
            }
            continue

        symlink_part = _find_symlink_component(canonical, norm_rel)
        if symlink_part is not None:
            files_out[norm_rel] = {
                "locator": norm_rel,
                "source_id": inv_entry.get("source_id"),
                "role": inv_entry.get("role"),
                "cache_hit": False,
                "duplicate_of": None,
                **_status_entry(
                    sha256=None,
                    status="skipped_unsafe_path",
                    classification="unknown",
                    disclosures=[f"Skipped symlinked PDF path component {symlink_part!r}; original left untouched."],
                ),
            }
            continue

        pdf_path = canonical / norm_rel
        if not pdf_path.is_file():
            files_out[norm_rel] = {
                "locator": norm_rel,
                "source_id": inv_entry.get("source_id"),
                "role": inv_entry.get("role"),
                "cache_hit": False,
                "duplicate_of": None,
                **_status_entry(
                    sha256=None,
                    status="unreadable",
                    classification="unknown",
                    disclosures=[f"PDF file is missing or not a regular file: {norm_rel}"],
                ),
            }
            continue

        digest = inv_entry.get("sha256")
        if not isinstance(digest, str) or not _SHA256_RE.match(digest):
            try:
                digest = subject_state.sha256_file(pdf_path)
            except OSError as exc:
                files_out[norm_rel] = {
                    "locator": norm_rel,
                    "source_id": inv_entry.get("source_id"),
                    "role": inv_entry.get("role"),
                    "cache_hit": False,
                    "duplicate_of": None,
                    **_status_entry(
                        sha256=None,
                        status="unreadable",
                        classification="unknown",
                        disclosures=[f"Could not read PDF file {norm_rel}: {exc}"],
                    ),
                }
                continue

        duplicate_of: str | None = None
        if digest in seen_canonical:
            duplicate_of = seen_canonical[digest]
            meta = prepared_by_sha[digest]
            cache_hit = True
            duplicate_pdfs_skipped += 1
        else:
            seen_canonical[digest] = norm_rel
            cached = None if force else _load_valid_cache_entry(canonical, digest, tools=tools)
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
        files_out[norm_rel] = {
            "locator": norm_rel,
            "source_id": inv_entry.get("source_id"),
            "role": inv_entry.get("role"),
            "cache_hit": cache_hit,
            "duplicate_of": duplicate_of,
            **effective_meta,
        }

    manifest: dict[str, Any] = {
        "schema_version": DOC_PREP_SCHEMA_VERSION,
        "detected_tools": tools,
        "unique_pdfs": len(seen_canonical),
        "newly_extracted": newly_extracted,
        "reused_from_cache": reused_from_cache,
        "duplicate_pdfs_skipped": duplicate_pdfs_skipped,
        "fallback_pdfs": fallback_pdfs,
        "cache_hits": reused_from_cache + duplicate_pdfs_skipped,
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
    canonical = subject_state.resolve_subject_root(root)
    meta_path = canonical / PREP_DIR_REL / sha256 / "metadata.json"
    if not meta_path.is_file():
        return {"ok": False, "sha256": sha256, "error": f"No prepared cache found for sha256 {sha256}"}
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    all_pages = meta.get("pages") if isinstance(meta.get("pages"), list) else []
    total = int(meta.get("page_count") or len(all_pages))
    if start_page < 1:
        raise ValueError(f"start_page must be >= 1 (got {start_page})")
    effective_end = total if end_page is None else min(end_page, total)
    if effective_end < start_page and total > 0:
        raise ValueError(f"end_page ({effective_end}) must be >= start_page ({start_page})")

    selected: list[dict[str, Any]] = []
    texts: list[str] = []
    for entry in all_pages:
        pnum = int(entry["page"])
        if pnum < start_page or pnum > effective_end:
            continue
        text_file = canonical / str(entry["text_file"])
        text = text_file.read_text(encoding="utf-8")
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
                    f"fallback={manifest['fallback_pdfs']}"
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
