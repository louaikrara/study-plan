"""End-to-end tests for zero-dependency stdlib PDF document preparation (ADR-0004, #51)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_HAS_POPPLER = all(shutil.which(tool) for tool in ("pdfinfo", "pdftotext", "pdfimages"))
_HAS_POPPLER_RENDER = _HAS_POPPLER and (shutil.which("pdftoppm") is not None)
_HAS_PDFTOTEXT = shutil.which("pdftotext") is not None

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def run_doc_prep(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "doc_prep.py"), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def build_synthetic_pdf(pages: list[dict[str, object]]) -> bytes:
    """Build a valid minimal PDF 1.4 with optional text and uncompressed RGB images."""
    objs: list[bytes] = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    cat_id = add(b"")
    pages_id = add(b"")
    font_id = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids: list[int] = []

    for page in pages:
        content_str = str(page.get("content", ""))
        res = f"/Font << /F1 {font_id} 0 R >>"
        img_spec = page.get("image")
        if isinstance(img_spec, tuple):
            w, h = img_spec
            raw = b"\xff\x00\x00" * (int(w) * int(h))
            xid = add(
                f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Length {len(raw)} >>\nstream\n".encode("ascii")
                + raw
                + b"\nendstream"
            )
            res += f" /XObject << /Im1 {xid} 0 R >>"
            if not page.get("omit_draw_image"):
                content_str = f"{content_str} q {w} 0 0 {h} 72 400 cm /Im1 Do Q".strip()
        content_bytes = content_str.encode("latin-1")
        cid = add(
            f"<< /Length {len(content_bytes)} >>\nstream\n".encode("ascii")
            + content_bytes
            + b"\nendstream"
        )
        pid = add(
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << {res} >> /Contents {cid} 0 R >>".encode("ascii")
        )
        kids.append(pid)

    objs[cat_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")
    kids_str = " ".join(f"{k} 0 R" for k in kids)
    objs[pages_id - 1] = f"<< /Type /Pages /Kids [{kids_str}] /Count {len(kids)} >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for idx, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root {cat_id} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


class TestDocPrepToolDetection(unittest.TestCase):
    def test_detects_poppler_and_python_libs_and_discloses_missing_tools(self) -> None:
        from scripts import doc_prep

        # All Poppler CLIs present, no optional Python libs installed
        def fake_which_all(name: str) -> str | None:
            return f"/usr/bin/{name}" if name in {"pdfinfo", "pdftotext", "pdfimages", "pdftoppm"} else None

        with mock.patch("shutil.which", side_effect=fake_which_all), mock.patch(
            "importlib.util.find_spec", return_value=None
        ):
            info = doc_prep.detect_pdf_tools()

        self.assertEqual(
            info["cli"],
            {
                "pdfinfo": "/usr/bin/pdfinfo",
                "pdftotext": "/usr/bin/pdftotext",
                "pdfimages": "/usr/bin/pdfimages",
                "pdftoppm": "/usr/bin/pdftoppm",
            },
        )
        self.assertTrue(info["has_text_extractor"])
        self.assertTrue(info["has_page_counter"])
        self.assertTrue(info["has_image_detector"])
        self.assertTrue(info["has_renderer"])
        self.assertEqual(info["preferred_text_extractor"], "pdftotext")
        self.assertFalse(any(info["python_libs"].values()))
        self.assertEqual(info["disclosures"], [])

        # No Poppler CLIs, only pypdf installed
        def fake_find_pypdf(name: str) -> object | None:
            return object() if name == "pypdf" else None

        with mock.patch("shutil.which", return_value=None), mock.patch(
            "importlib.util.find_spec", side_effect=fake_find_pypdf
        ):
            py_only = doc_prep.detect_pdf_tools()

        self.assertTrue(py_only["has_text_extractor"])
        self.assertEqual(py_only["preferred_text_extractor"], "pypdf")
        self.assertTrue(py_only["python_libs"]["pypdf"])
        self.assertFalse(py_only["has_image_detector"])
        self.assertFalse(py_only["has_renderer"])
        self.assertTrue(any("pdfimages" in d for d in py_only["disclosures"]))
        self.assertTrue(any("pdftoppm" in d for d in py_only["disclosures"]))

        # Neither Poppler CLIs nor Python PDF libs installed
        with mock.patch("shutil.which", return_value=None), mock.patch(
            "importlib.util.find_spec", return_value=None
        ):
            none_info = doc_prep.detect_pdf_tools()

        self.assertFalse(none_info["has_text_extractor"])
        self.assertIsNone(none_info["preferred_text_extractor"])
        self.assertTrue(any("no local pdf text extractor" in d.lower() for d in none_info["disclosures"]))

        # CLI JSON output
        with tempfile.TemporaryDirectory() as tmp:
            res = run_doc_prep("detect-tools", "--json", cwd=Path(tmp))
        self.assertEqual(res.returncode, 0, res.stderr)
        payload = json.loads(res.stdout)
        self.assertTrue(payload["ok"])
        self.assertIn("cli", payload)
        self.assertIn("python_libs", payload)
        self.assertIn("disclosures", payload)


class TestDocPrepClassificationAndCache(unittest.TestCase):
    @unittest.skipUnless(_HAS_POPPLER, "Requires Poppler pdfinfo, pdftotext, and pdfimages")
    def test_classifies_pages_and_caches_text_with_explicit_boundaries(self) -> None:
        from scripts import doc_prep, inventory, subject_state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "linear_algebra"
            (root / "cours").mkdir(parents=True)
            pdf_path = root / "cours" / "lecture_01.pdf"
            pdf_path.write_bytes(
                build_synthetic_pdf(
                    [
                        {
                            "content": (
                                "BT /F1 12 Tf 72 720 Td "
                                "(Page one has plenty of searchable text about linear algebra and vector spaces.) Tj ET"
                            ),
                        },
                        {
                            "content": "",
                            "image": (200, 200),
                        },
                        {
                            "content": (
                                "BT /F1 12 Tf 72 720 Td "
                                "(Page three explains eigenvalues with an embedded diagram right beside the text.) Tj ET"
                            ),
                            "image": (200, 200),
                        },
                        {
                            "content": (
                                "BT /F1 12 Tf 72 720 Td "
                                "(Page four has searchable text and only a tiny decorative logo icon that should not trigger visual mode.) Tj ET"
                            ),
                            "image": (24, 24),
                        },
                    ]
                )
            )
            orig_sha = subject_state.sha256_file(pdf_path)
            orig_bytes = pdf_path.read_bytes()

            inventory.scan_inventory(root, write=True)
            result = doc_prep.prepare_documents(root)

            self.assertEqual(result["schema_version"], "1.2.0")
            self.assertEqual(result["unique_pdfs"], 1)
            self.assertEqual(result["newly_extracted"], 1)
            self.assertEqual(result["duplicate_pdfs_skipped"], 0)
            self.assertEqual(result["cache_hits"], 0)

            entry = result["files"]["cours/lecture_01.pdf"]
            self.assertEqual(entry["sha256"], orig_sha)
            self.assertEqual(entry["status"], "prepared")
            self.assertEqual(entry["page_count"], 4)
            self.assertEqual(entry["classification"], "diagram_heavy")
            self.assertTrue(entry["needs_vision"])
            self.assertEqual(entry["reading_mode"], "text_and_image")
            self.assertEqual(entry["extractor"], "pdftotext")
            self.assertEqual(entry["image_detector"], "pdfimages")
            self.assertFalse(entry["cache_hit"])

            pages = entry["pages"]
            self.assertEqual([p["page"] for p in pages], [1, 2, 3, 4])
            self.assertEqual(pages[0]["classification"], "searchable")
            self.assertFalse(pages[0]["needs_vision"])
            self.assertEqual(pages[0]["reading_mode"], "text")

            self.assertEqual(pages[1]["classification"], "scanned")
            self.assertTrue(pages[1]["needs_vision"])
            self.assertEqual(pages[1]["reading_mode"], "visual")
            self.assertEqual(pages[1]["substantial_image_count"], 1)

            self.assertEqual(pages[2]["classification"], "diagram_heavy")
            self.assertTrue(pages[2]["needs_vision"])
            self.assertEqual(pages[2]["reading_mode"], "text_and_image")
            self.assertEqual(pages[2]["substantial_image_count"], 1)

            self.assertEqual(pages[3]["classification"], "searchable")
            self.assertEqual(pages[3]["image_count"], 1)
            self.assertEqual(pages[3]["substantial_image_count"], 0)

            cache_dir = root / ".exam-prep" / "prep" / orig_sha
            self.assertTrue((cache_dir / "metadata.json").is_file())
            combined_text = (cache_dir / "text.txt").read_text(encoding="utf-8")
            self.assertIn("=== PAGE 1 / 4 ===", combined_text)
            self.assertIn("vector spaces", combined_text)
            self.assertIn("=== PAGE 2 / 4 ===", combined_text)
            self.assertIn("=== PAGE 3 / 4 ===", combined_text)
            self.assertIn("eigenvalues", combined_text)
            self.assertIn("=== PAGE 4 / 4 ===", combined_text)
            self.assertIn("tiny decorative logo icon", combined_text)

            page1_cached = (cache_dir / "pages" / "page-0001.txt").read_text(encoding="utf-8")
            self.assertIn("vector spaces", page1_cached)
            self.assertNotIn("eigenvalues", page1_cached)

            subset = doc_prep.read_cached_pages(root, orig_sha, start_page=3, end_page=4)
            self.assertTrue(subset["ok"])
            self.assertEqual([p["page"] for p in subset["pages"]], [3, 4])
            self.assertIn("eigenvalues", subset["pages"][0]["text"])
            self.assertIn("decorative logo", subset["pages"][1]["text"])
            self.assertIn("=== PAGE 3 / 4 ===", subset["text"])
            self.assertNotIn("=== PAGE 1 / 4 ===", subset["text"])

            self.assertTrue((root / ".exam-prep" / "prep" / "manifest.json").is_file())
            # Original PDF untouched
            self.assertEqual(pdf_path.read_bytes(), orig_bytes)
            self.assertEqual(subject_state.sha256_file(pdf_path), orig_sha)

    @unittest.skipUnless(_HAS_POPPLER, "Requires Poppler pdfinfo, pdftotext, and pdfimages")
    def test_supports_manifest_and_user_overrides_without_clobbering_cache(self) -> None:
        from scripts import doc_prep, inventory, subject_state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "physics"
            (root / "cours").mkdir(parents=True)
            (root / "backup").mkdir(parents=True)
            pdf_bytes = build_synthetic_pdf(
                [
                    {"content": "BT /F1 12 Tf 72 720 Td (Page one has searchable text describing Newton laws and forces.) Tj ET"},
                    {"content": "BT /F1 12 Tf 72 720 Td (Page two has searchable text describing momentum and collisions.) Tj ET"},
                    {"content": "BT /F1 12 Tf 72 720 Td (Page three has searchable text describing work and kinetic energy.) Tj ET"},
                ]
            )
            orig = root / "cours" / "notes.pdf"
            copy = root / "backup" / "notes_copy.pdf"
            orig.write_bytes(pdf_bytes)
            copy.write_bytes(pdf_bytes)
            sha = subject_state.sha256_file(orig)

            inv = inventory.scan_inventory(root, write=True)
            # Manifest-level override on backup copy
            inv["files"]["backup/notes_copy.pdf"]["classification_override"] = "diagram-heavy"
            subject_state.atomic_write_json(root / ".exam-prep" / "inventory.json", inv)

            # User override on orig (page range 2-3 overridden as scanned/handwritten)
            user_overrides = {
                "cours/notes.pdf": {
                    "pages": {
                        "2-3": "scanned/handwritten",
                    }
                }
            }
            manifest = doc_prep.prepare_documents(root, overrides=user_overrides)
            orig_entry = manifest["files"]["cours/notes.pdf"]
            copy_entry = manifest["files"]["backup/notes_copy.pdf"]

            self.assertEqual(orig_entry["pages"][0]["classification"], "searchable")
            self.assertEqual(orig_entry["pages"][0]["classification_source"], "auto")
            self.assertEqual(orig_entry["pages"][1]["classification"], "scanned")
            self.assertEqual(orig_entry["pages"][1]["classification_source"], "override")
            self.assertTrue(orig_entry["pages"][1]["needs_vision"])
            self.assertEqual(orig_entry["pages"][2]["classification"], "scanned")
            self.assertEqual(orig_entry["pages"][2]["classification_source"], "override")
            self.assertEqual(orig_entry["classification"], "mixed")

            self.assertEqual(copy_entry["classification"], "diagram_heavy")
            self.assertEqual(copy_entry["classification_source"], "override")
            self.assertTrue(copy_entry["needs_vision"])
            self.assertEqual(copy_entry["pages"][0]["classification"], "diagram_heavy")
            self.assertEqual(copy_entry["pages"][0]["classification_source"], "override")

            # Raw content-addressed metadata remains auto-classified as searchable
            raw_meta = json.loads((root / ".exam-prep" / "prep" / sha / "metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(raw_meta["classification"], "searchable")
            self.assertEqual(raw_meta["classification_source"], "auto")

            # sha256-keyed override applies when no locator override wins
            sha_manifest = doc_prep.prepare_documents(root, overrides={sha: "diagram_heavy"})
            self.assertEqual(sha_manifest["files"]["cours/notes.pdf"]["classification"], "diagram_heavy")
            self.assertEqual(sha_manifest["files"]["cours/notes.pdf"]["classification_source"], "override")

            # Invalid override label is rejected loudly
            with self.assertRaises(ValueError):
                doc_prep.prepare_documents(root, overrides={"cours/notes.pdf": "bogus_class"})
            with self.assertRaises(ValueError):
                doc_prep.prepare_documents(root, overrides={"cours/notes.pdf": {"pages": {"3-1": "scanned"}}})

    @unittest.skipUnless(_HAS_POPPLER, "Requires Poppler pdfinfo, pdftotext, and pdfimages")
    def test_deduplicates_identical_pdfs_and_reuses_sha256_cache_across_runs(self) -> None:
        from scripts import doc_prep, inventory, subject_state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "algorithms"
            (root / "cours").mkdir(parents=True)
            (root / "copies").mkdir(parents=True)
            pdf_bytes = build_synthetic_pdf(
                [
                    {"content": "BT /F1 12 Tf 72 720 Td (Dynamic programming breaks problems into overlapping subproblems.) Tj ET"},
                    {"content": "BT /F1 12 Tf 72 720 Td (Memoization caches subproblem solutions to avoid recomputation.) Tj ET"},
                ]
            )
            p1 = root / "cours" / "dp_lecture.pdf"
            p2 = root / "copies" / "dp_lecture_duplicate.pdf"
            p1.write_bytes(pdf_bytes)
            p2.write_bytes(pdf_bytes)
            sha = subject_state.sha256_file(p1)
            inventory.scan_inventory(root, write=True)

            extract_calls = 0
            pdfinfo_calls = 0
            real_run = subprocess.run

            def counting_run(cmd, *args, **kwargs):
                nonlocal extract_calls, pdfinfo_calls
                if isinstance(cmd, (list, tuple)) and cmd:
                    stem = Path(str(cmd[0])).stem.lower()
                    if stem == "pdftotext":
                        extract_calls += 1
                    elif stem == "pdfinfo":
                        pdfinfo_calls += 1
                return real_run(cmd, *args, **kwargs)

            # First run extracts once and runs pdfinfo once for the shared sha256, skipping the duplicate copy
            with mock.patch("subprocess.run", side_effect=counting_run):
                first = doc_prep.prepare_documents(root)

            self.assertEqual(extract_calls, 1)
            self.assertEqual(pdfinfo_calls, 1)
            self.assertEqual(first["unique_pdfs"], 1)
            self.assertEqual(first["newly_extracted"], 1)
            self.assertEqual(first["reused_from_cache"], 0)
            self.assertEqual(first["duplicate_pdfs_skipped"], 1)
            self.assertEqual(first["cache_hits"], 1)

            e1 = first["files"]["copies/dp_lecture_duplicate.pdf"]
            e2 = first["files"]["cours/dp_lecture.pdf"]
            self.assertFalse(e1["cache_hit"])
            self.assertIsNone(e1["duplicate_of"])
            self.assertTrue(e2["cache_hit"])
            self.assertEqual(e2["duplicate_of"], "copies/dp_lecture_duplicate.pdf")
            self.assertEqual(e1["text_cache_rel"], e2["text_cache_rel"])
            self.assertEqual(e1["pages"][0]["text_file"], e2["pages"][0]["text_file"])

            # Second run reuses persistent cache with zero re-extractions
            with mock.patch("subprocess.run", side_effect=counting_run):
                second = doc_prep.prepare_documents(root)

            self.assertEqual(extract_calls, 1)
            self.assertEqual(second["newly_extracted"], 0)
            self.assertEqual(second["reused_from_cache"], 1)
            self.assertEqual(second["duplicate_pdfs_skipped"], 1)
            self.assertEqual(second["cache_hits"], 2)
            self.assertTrue(second["files"]["copies/dp_lecture_duplicate.pdf"]["cache_hit"])
            self.assertTrue(second["files"]["cours/dp_lecture.pdf"]["cache_hit"])

            # Missing cached page file invalidates reuse and cleanly re-extracts once
            (root / e1["pages"][0]["text_file"]).unlink()
            with mock.patch("subprocess.run", side_effect=counting_run):
                repaired = doc_prep.prepare_documents(root)
            self.assertEqual(extract_calls, 2)
            self.assertEqual(repaired["newly_extracted"], 1)
            self.assertTrue((root / e1["pages"][0]["text_file"]).is_file())

            # force=True re-extracts once for the unique sha256 even when cache is intact
            with mock.patch("subprocess.run", side_effect=counting_run):
                forced = doc_prep.prepare_documents(root, force=True)
            self.assertEqual(extract_calls, 3)
            self.assertEqual(forced["newly_extracted"], 1)
            self.assertEqual(forced["duplicate_pdfs_skipped"], 1)

            # Changing classification thresholds invalidates cached entry without force=True
            rethresholded = doc_prep.prepare_documents(root, min_text_chars=500)
            self.assertEqual(rethresholded["newly_extracted"], 1)
            self.assertEqual(rethresholded["reused_from_cache"], 0)
            self.assertEqual(rethresholded["files"]["copies/dp_lecture_duplicate.pdf"]["classification"], "scanned")
            self.assertEqual(rethresholded["files"]["copies/dp_lecture_duplicate.pdf"]["min_text_chars"], 500)

            rethresholded_img = doc_prep.prepare_documents(root, min_text_chars=500, min_image_dim=50)
            self.assertEqual(rethresholded_img["newly_extracted"], 1)
            self.assertEqual(rethresholded_img["files"]["copies/dp_lecture_duplicate.pdf"]["min_image_dim"], 50)


class TestDocPrepFallbacksAndCLI(unittest.TestCase):
    def test_missing_tools_degrades_cleanly_and_upgrades_when_tools_appear(self) -> None:
        from scripts import doc_prep, inventory, subject_state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "chemistry"
            (root / "cours").mkdir(parents=True)
            pdf_path = root / "cours" / "thermo.pdf"
            pdf_path.write_bytes(
                build_synthetic_pdf(
                    [{"content": "BT /F1 12 Tf 72 720 Td (Thermodynamics deals with entropy, enthalpy, and free energy.) Tj ET"}]
                )
            )
            orig_sha = subject_state.sha256_file(pdf_path)
            orig_bytes = pdf_path.read_bytes()
            inventory.scan_inventory(root, write=True)

            # No Poppler CLIs and no Python PDF libraries installed
            with mock.patch("shutil.which", return_value=None), mock.patch(
                "importlib.util.find_spec", return_value=None
            ):
                fallback = doc_prep.prepare_documents(root)

            entry = fallback["files"]["cours/thermo.pdf"]
            self.assertEqual(entry["status"], "fallback_no_tools")
            self.assertEqual(entry["classification"], "unknown")
            self.assertIsNone(entry["extractor"])
            self.assertIsNone(entry["text_cache_rel"])
            self.assertTrue(entry["disclosures"])
            self.assertTrue(any("no local pdf text extractor" in d.lower() for d in entry["disclosures"]))
            self.assertEqual(fallback["newly_extracted"], 0)
            self.assertEqual(fallback["reused_from_cache"], 0)
            self.assertEqual(fallback["fallback_pdfs"], 1)
            self.assertEqual(pdf_path.read_bytes(), orig_bytes)
            self.assertEqual(subject_state.sha256_file(pdf_path), orig_sha)

            # Overriding fallback_no_tools entry keeps reading_mode unavailable and discloses missing text/pages
            with mock.patch("shutil.which", return_value=None), mock.patch(
                "importlib.util.find_spec", return_value=None
            ):
                ov_fallback = doc_prep.prepare_documents(
                    root,
                    overrides={"cours/thermo.pdf": {"classification": "searchable", "pages": {"1": "scanned"}}},
                )
            ov_entry = ov_fallback["files"]["cours/thermo.pdf"]
            self.assertEqual(ov_entry["classification"], "searchable")
            self.assertEqual(ov_entry["classification_source"], "override")
            self.assertEqual(ov_entry["reading_mode"], "unavailable")
            self.assertFalse(ov_entry["needs_vision"])
            self.assertTrue(any("without cached text" in d.lower() for d in ov_entry["disclosures"]))
            self.assertTrue(any("page-level classification overrides" in d.lower() for d in ov_entry["disclosures"]))

            # When Poppler becomes available on a later run, fallback entry is NOT frozen as a cache hit
            if _HAS_POPPLER:
                upgraded = doc_prep.prepare_documents(root)
                up_entry = upgraded["files"]["cours/thermo.pdf"]
                self.assertEqual(up_entry["status"], "prepared")
                self.assertEqual(up_entry["classification"], "searchable")
                self.assertEqual(upgraded["newly_extracted"], 1)
                self.assertEqual(upgraded["fallback_pdfs"], 0)
                self.assertFalse(up_entry["cache_hit"])

    def test_python_pdf_library_fallback_when_poppler_absent(self) -> None:
        from scripts import doc_prep, inventory, subject_state

        fake_pypdf = types.ModuleType("pypdf")

        class _FakePage:
            def __init__(self, text: str) -> None:
                self._text = text

            def extract_text(self) -> str:
                return self._text

        class _FakeReader:
            def __init__(self, path: str) -> None:
                self.is_encrypted = False
                self.pages = [
                    _FakePage("First page extracted via pre-installed pypdf with sufficient text content."),
                    _FakePage(""),
                ]

        fake_pypdf.PdfReader = _FakeReader  # type: ignore[attr-defined]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "stats"
            (root / "cours").mkdir(parents=True)
            pdf_path = root / "cours" / "probability.pdf"
            pdf_path.write_bytes(build_synthetic_pdf([{"content": ""}]))
            sha = subject_state.sha256_file(pdf_path)
            inventory.scan_inventory(root, write=True)

            def fake_find_spec(name: str) -> object | None:
                return object() if name == "pypdf" else None

            with mock.patch("shutil.which", return_value=None), mock.patch(
                "importlib.util.find_spec", side_effect=fake_find_spec
            ), mock.patch.dict(sys.modules, {"pypdf": fake_pypdf}):
                res = doc_prep.prepare_documents(root)

            entry = res["files"]["cours/probability.pdf"]
            self.assertEqual(entry["status"], "prepared")
            self.assertEqual(entry["extractor"], "pypdf")
            self.assertIsNone(entry["image_detector"])
            self.assertEqual(entry["page_count"], 2)
            self.assertEqual(entry["pages"][0]["classification"], "searchable")
            self.assertEqual(entry["pages"][1]["classification"], "scanned")
            self.assertTrue(any("pdfimages" in d for d in entry["disclosures"]))
            cached = doc_prep.read_cached_pages(root, sha)
            self.assertTrue(cached["ok"])
            self.assertIn("pre-installed pypdf", cached["text"])

    def test_locked_symlink_non_pdf_and_writer_ownership(self) -> None:
        from scripts import doc_prep, inventory, subject_state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "edge_cases"
            (root / "cours").mkdir(parents=True)
            locked = root / "cours" / "exam_locked.pdf"
            locked.write_bytes(
                b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
                b"trailer\n<< /Root 1 0 R /Encrypt 2 0 R >>\n%%EOF\n"
            )
            outside = Path(tmp).resolve() / "secret.pdf"
            outside.write_bytes(build_synthetic_pdf([{"content": "BT /F1 12 Tf 72 720 Td (Outside secret) Tj ET"}]))
            link = root / "cours" / "linked.pdf"
            symlink_created = False
            try:
                link.symlink_to(outside)
                symlink_created = True
            except (OSError, NotImplementedError):
                pass
            note = root / "cours" / "syllabus.md"
            note.write_text("# Syllabus\n", encoding="utf-8")

            inv = inventory.scan_inventory(root, write=True)
            if symlink_created:
                inv["files"]["cours/linked.pdf"] = {
                    "locator": "cours/linked.pdf",
                    "file_type": "pdf",
                    "role": "course",
                    "source_id": "S999",
                }
            inv["files"]["../escape.pdf"] = {
                "locator": "../escape.pdf",
                "file_type": "pdf",
                "role": "course",
                "source_id": "S998",
            }

            with self.assertRaises(subject_state.WriterOwnershipError):
                doc_prep.prepare_documents(root, inventory_doc=inv, owner_role="worker", write=True)

            res = doc_prep.prepare_documents(root, inventory_doc=inv)
            self.assertNotIn("cours/syllabus.md", res["files"])
            self.assertEqual(res["files"]["cours/exam_locked.pdf"]["status"], "locked")
            self.assertEqual(res["files"]["cours/exam_locked.pdf"]["classification"], "locked")
            self.assertTrue(res["files"]["cours/exam_locked.pdf"]["disclosures"])
            self.assertEqual(res["files"]["../escape.pdf"]["status"], "skipped_unsafe_path")
            if symlink_created:
                self.assertEqual(res["files"]["cours/linked.pdf"]["status"], "skipped_unsafe_path")
                self.assertTrue(res["files"]["cours/linked.pdf"]["disclosures"])

    def test_pdfimages_failure_discloses_and_empty_pdftotext_without_pdfinfo_discloses(self) -> None:
        from scripts import doc_prep, inventory

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "poppler_failures"
            (root / "cours").mkdir(parents=True)
            pdf_path = root / "cours" / "slides.pdf"
            pdf_path.write_bytes(build_synthetic_pdf([{"content": ""}]))
            inventory.scan_inventory(root, write=True)

            def fake_which(name: str) -> str | None:
                return f"/usr/bin/{name}" if name in {"pdfinfo", "pdftotext", "pdfimages"} else None

            def fake_run(cmd, *args, **kwargs):
                tool = Path(str(cmd[0])).stem.lower()
                if tool == "pdfinfo":
                    return subprocess.CompletedProcess(cmd, 0, b"Pages: 1\nEncrypted: no\n", b"")
                if tool == "pdftotext":
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        b"This page has plenty of searchable text explaining graph traversal algorithms.\x0c",
                        b"",
                    )
                if tool == "pdfimages":
                    return subprocess.CompletedProcess(cmd, 1, b"", b"I/O error listing images")
                raise AssertionError(f"Unexpected command: {cmd}")

            with mock.patch("shutil.which", side_effect=fake_which), mock.patch("subprocess.run", side_effect=fake_run):
                res = doc_prep.prepare_documents(root)

            entry = res["files"]["cours/slides.pdf"]
            self.assertEqual(entry["status"], "prepared")
            self.assertIsNone(entry["image_detector"])
            self.assertTrue(any("pdfimages failed" in d.lower() for d in entry["disclosures"]))

            # Empty pdftotext output when pdfinfo is absent must emit an explicit disclosure
            def no_pdfinfo_which(name: str) -> str | None:
                return "/usr/bin/pdftotext" if name == "pdftotext" else None

            def empty_pdftotext_run(cmd, *args, **kwargs):
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with mock.patch("shutil.which", side_effect=no_pdfinfo_which), mock.patch(
                "subprocess.run", side_effect=empty_pdftotext_run
            ):
                empty_res = doc_prep.prepare_documents(root, force=True)

            empty_entry = empty_res["files"]["cours/slides.pdf"]
            self.assertEqual(empty_entry["classification"], "unknown")
            self.assertTrue(any("empty output" in d.lower() for d in empty_entry["disclosures"]))

    def test_pdfplumber_password_error_maps_to_locked(self) -> None:
        from scripts import doc_prep, inventory

        class PDFPasswordIncorrect(Exception):
            pass

        fake_plumber = types.ModuleType("pdfplumber")

        def fake_open(path: str):
            raise PDFPasswordIncorrect("password required")

        fake_plumber.open = fake_open  # type: ignore[attr-defined]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "plumber_locked"
            (root / "cours").mkdir(parents=True)
            pdf_path = root / "cours" / "secret.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n% no encrypt marker\n")
            inventory.scan_inventory(root, write=True)

            def fake_find_spec(name: str) -> object | None:
                return object() if name == "pdfplumber" else None

            with mock.patch("shutil.which", return_value=None), mock.patch(
                "importlib.util.find_spec", side_effect=fake_find_spec
            ), mock.patch.dict(sys.modules, {"pdfplumber": fake_plumber}):
                res = doc_prep.prepare_documents(root)

            entry = res["files"]["cours/secret.pdf"]
            self.assertEqual(entry["status"], "locked")
            self.assertEqual(entry["classification"], "locked")

    def test_read_cached_pages_rejects_traversal_symlinks_corrupt_meta_and_bad_bounds(self) -> None:
        from scripts import doc_prep, subject_state

        sha = "a" * 64
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "cache_safety"
            cache_dir = root / ".exam-prep" / "prep" / sha
            pages_dir = cache_dir / "pages"
            pages_dir.mkdir(parents=True)
            secret = root / "secret.txt"
            secret.write_text("TOP SECRET", encoding="utf-8")

            with self.assertRaises(ValueError):
                doc_prep.read_cached_pages(root, sha, start_page=1, end_page=0)

            # Corrupt JSON metadata
            (cache_dir / "metadata.json").write_text("{not valid json", encoding="utf-8")
            corrupt = doc_prep.read_cached_pages(root, sha)
            self.assertFalse(corrupt["ok"])

            # Traversal path in metadata.json
            subject_state.atomic_write_json(
                cache_dir / "metadata.json",
                {
                    "sha256": sha,
                    "page_count": 1,
                    "pages": [{"page": 1, "text_file": f".exam-prep/prep/{sha}/../../../secret.txt"}],
                },
            )
            trav = doc_prep.read_cached_pages(root, sha)
            self.assertFalse(trav["ok"])

            # Absolute path in metadata.json
            subject_state.atomic_write_json(
                cache_dir / "metadata.json",
                {
                    "sha256": sha,
                    "page_count": 1,
                    "pages": [{"page": 1, "text_file": str(secret)}],
                },
            )
            abs_res = doc_prep.read_cached_pages(root, sha)
            self.assertFalse(abs_res["ok"])

            # Missing cached page file returns ok=False rather than raising
            subject_state.atomic_write_json(
                cache_dir / "metadata.json",
                {
                    "sha256": sha,
                    "page_count": 1,
                    "pages": [{"page": 1, "text_file": f".exam-prep/prep/{sha}/pages/page-0001.txt"}],
                },
            )
            missing_res = doc_prep.read_cached_pages(root, sha)
            self.assertFalse(missing_res["ok"])

            # Symlinked cached page file rejected
            page_link = pages_dir / "page-0001.txt"
            try:
                page_link.symlink_to(secret)
            except (OSError, NotImplementedError):
                pass
            else:
                sym_res = doc_prep.read_cached_pages(root, sha)
                self.assertFalse(sym_res["ok"])

    @unittest.skipUnless(_HAS_PDFTOTEXT, "Requires Poppler pdftotext")
    def test_without_pdfinfo_derives_page_count_from_pdftotext(self) -> None:
        from scripts import doc_prep, inventory

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "no_pdfinfo"
            (root / "cours").mkdir(parents=True)
            pdf_path = root / "cours" / "two_page.pdf"
            pdf_path.write_bytes(
                build_synthetic_pdf(
                    [
                        {"content": "BT /F1 12 Tf 72 720 Td (Page one text without pdfinfo available on the machine.) Tj ET"},
                        {"content": "BT /F1 12 Tf 72 720 Td (Page two text derived strictly from form feed boundaries.) Tj ET"},
                    ]
                )
            )
            inventory.scan_inventory(root, write=True)

            real_which = doc_prep.shutil.which

            def no_pdfinfo(name: str) -> str | None:
                return None if name == "pdfinfo" else real_which(name)

            with mock.patch("shutil.which", side_effect=no_pdfinfo):
                res = doc_prep.prepare_documents(root)

            entry = res["files"]["cours/two_page.pdf"]
            self.assertEqual(entry["status"], "prepared")
            self.assertEqual(entry["page_count"], 2)
            self.assertTrue(any("pdfinfo" in d for d in entry["disclosures"]))

    @unittest.skipUnless(_HAS_POPPLER, "Requires Poppler pdfinfo, pdftotext, and pdfimages")
    def test_cli_prepare_and_read_cache_end_to_end(self) -> None:
        from scripts import inventory, subject_state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "cli_subject"
            (root / "cours").mkdir(parents=True)
            pdf_path = root / "cours" / "guide.pdf"
            pdf_path.write_bytes(
                build_synthetic_pdf(
                    [
                        {"content": "BT /F1 12 Tf 72 720 Td (CLI page one explains recursion and induction proofs clearly.) Tj ET"},
                        {"content": "BT /F1 12 Tf 72 720 Td (CLI page two explains master theorem recurrence bounds.) Tj ET"},
                    ]
                )
            )
            sha = subject_state.sha256_file(pdf_path)
            inventory.scan_inventory(root, write=True)
            overrides_file = Path(tmp).resolve() / "overrides.json"
            overrides_file.write_text(json.dumps({"cours/guide.pdf": {"pages": {"2": "diagram_heavy"}}}), encoding="utf-8")

            # --no-write skips writing manifest/cache
            dry = run_doc_prep("prepare", "--root", str(root), "--no-write", "--json", cwd=root)
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertFalse((root / ".exam-prep" / "prep" / "manifest.json").exists())

            # Full prepare with overrides file
            prep = run_doc_prep("prepare", "--root", str(root), "--overrides", str(overrides_file), "--json", cwd=root)
            self.assertEqual(prep.returncode, 0, prep.stderr)
            prep_out = json.loads(prep.stdout)
            self.assertTrue(prep_out["ok"])
            self.assertEqual(prep_out["files"]["cours/guide.pdf"]["pages"][1]["classification"], "diagram_heavy")
            self.assertEqual(prep_out["files"]["cours/guide.pdf"]["pages"][1]["classification_source"], "override")

            # Read cached page slice
            rc = run_doc_prep(
                "read-cache", "--root", str(root), "--sha256", sha, "--start-page", "2", "--end-page", "2", "--json", cwd=root
            )
            self.assertEqual(rc.returncode, 0, rc.stderr)
            rc_out = json.loads(rc.stdout)
            self.assertTrue(rc_out["ok"])
            self.assertIn("master theorem", rc_out["text"])
            self.assertNotIn("recursion and induction", rc_out["text"])

            # Missing sha256 cache exits non-zero
            missing = run_doc_prep("read-cache", "--root", str(root), "--sha256", "0" * 64, "--json", cwd=root)
            self.assertNotEqual(missing.returncode, 0)
            self.assertFalse(json.loads(missing.stdout)["ok"])


class TestDocPrepSplittingAndRendering(unittest.TestCase):
    def _assert_slices_cover_all_pages(self, slices: list[dict[str, object]], total_pages: int) -> None:
        if total_pages == 0:
            self.assertEqual(slices, [])
            return
        self.assertTrue(slices)
        expected_start = 1
        for idx, sl in enumerate(slices, start=1):
            start = int(sl["start_page"])
            end = int(sl["end_page"])
            self.assertEqual(sl["slice_index"], idx)
            self.assertEqual(sl["slice_total"], len(slices))
            self.assertEqual(start, expected_start, f"Gap or overlap before slice {idx}: {slices}")
            self.assertGreaterEqual(end, start)
            self.assertEqual(sl["page_count"], end - start + 1)
            expected_start = end + 1
        self.assertEqual(expected_start - 1, total_pages)

    def test_splits_pdfs_above_threshold_deterministically_without_overlap_or_gaps(self) -> None:
        from scripts import doc_prep

        # Exactly at default threshold (20) does not split
        at_limit = doc_prep.plan_page_slices(20)
        self.assertFalse(at_limit["is_split"])
        self.assertEqual(at_limit["split_threshold"], 20)
        self.assertEqual(len(at_limit["slices"]), 1)
        self._assert_slices_cover_all_pages(at_limit["slices"], 20)

        # Above default threshold (21, 25, 45) splits into bounded deterministic slices <= 12 pages
        for total in (21, 25, 45):
            first = doc_prep.plan_page_slices(total)
            second = doc_prep.plan_page_slices(total)
            self.assertEqual(first, second)
            self.assertTrue(first["is_split"])
            self.assertGreaterEqual(len(first["slices"]), 2)
            self._assert_slices_cover_all_pages(first["slices"], total)
            for sl in first["slices"]:
                self.assertLessEqual(sl["page_count"], 12)
                self.assertLessEqual(sl["estimated_units"], 12.0)

        # Custom threshold below 12 caps slice size to custom threshold when max_slice_pages omitted
        custom = doc_prep.plan_page_slices(10, split_threshold=8)
        self.assertTrue(custom["is_split"])
        self.assertEqual(len(custom["slices"]), 2)
        self._assert_slices_cover_all_pages(custom["slices"], 10)
        for sl in custom["slices"]:
            self.assertLessEqual(sl["page_count"], 8)

        # Heterogeneous page weights respect batch unit limit (12.0)
        heavy_pages = [{"classification": "diagram_heavy"} for _ in range(21)]
        heavy = doc_prep.plan_page_slices(21, pages=heavy_pages, split_threshold=20)
        self.assertTrue(heavy["is_split"])
        self._assert_slices_cover_all_pages(heavy["slices"], 21)
        for sl in heavy["slices"]:
            self.assertLessEqual(sl["estimated_units"], 12.0)

        # Zero pages yields no slices; invalid thresholds rejected
        empty = doc_prep.plan_page_slices(0)
        self.assertFalse(empty["is_split"])
        self.assertEqual(empty["slices"], [])
        with self.assertRaises(ValueError):
            doc_prep.plan_page_slices(5, split_threshold=0)
        with self.assertRaises(ValueError):
            doc_prep.plan_page_slices(5, max_slice_pages=0)
        with self.assertRaises(ValueError):
            doc_prep.plan_page_slices(5, max_slice_units=float("nan"))
        with self.assertRaises(ValueError):
            doc_prep.plan_page_slices(5, max_slice_units=float("inf"))
        with self.assertRaises(ValueError):
            doc_prep.plan_page_slices(5, pages=[{"classification": "searchable"}])

    @unittest.skipUnless(_HAS_POPPLER_RENDER, "Requires Poppler pdfinfo, pdftotext, pdfimages, and pdftoppm")
    def test_prepare_splits_large_pdf_and_renders_scan_and_diagram_pages_only(self) -> None:
        from scripts import doc_prep, inventory, subject_state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "calculus"
            (root / "cours").mkdir(parents=True)

            # 22-page searchable PDF (exceeds default 20-page threshold)
            large_pages = [
                {
                    "content": (
                        f"BT /F1 12 Tf 72 720 Td "
                        f"(Lecture page {i} covers integrals, series, and convergence theorems in full detail.) Tj ET"
                    )
                }
                for i in range(1, 23)
            ]
            large_pdf = root / "cours" / "long_course.pdf"
            large_pdf.write_bytes(build_synthetic_pdf(large_pages))
            large_orig_bytes = large_pdf.read_bytes()

            # 4-page mixed PDF: searchable, scanned, diagram_heavy, searchable->overridden handwritten
            mixed_pdf = root / "cours" / "mixed_notes.pdf"
            mixed_pdf.write_bytes(
                build_synthetic_pdf(
                    [
                        {
                            "content": "BT /F1 12 Tf 72 720 Td (Page one is pure searchable text about Taylor polynomials.) Tj ET"
                        },
                        {"content": "", "image": (160, 160)},
                        {
                            "content": "BT /F1 12 Tf 72 720 Td (Page three has searchable text alongside a labeled graph diagram.) Tj ET",
                            "image": (160, 160),
                        },
                        {
                            "content": "BT /F1 12 Tf 72 720 Td (Page four has minimal OCR text but user overrides it as handwritten.) Tj ET"
                        },
                    ]
                )
            )
            mixed_orig_bytes = mixed_pdf.read_bytes()
            mixed_sha = subject_state.sha256_file(mixed_pdf)

            inventory.scan_inventory(root, write=True)
            manifest = doc_prep.prepare_documents(
                root,
                overrides={"cours/mixed_notes.pdf": {"pages": {"4": "handwritten"}}},
                render_dpi=72,
            )

            self.assertEqual(manifest["split_threshold"], 20)
            self.assertEqual(manifest["split_pdfs"], 1)
            self.assertEqual(manifest["rendered_pages_count"], 3)

            # Large PDF split into bounded non-overlapping slices, zero renders
            large_entry = manifest["files"]["cours/long_course.pdf"]
            self.assertTrue(large_entry["is_split"])
            self.assertEqual(large_entry["page_count"], 22)
            self._assert_slices_cover_all_pages(large_entry["slices"], 22)
            for sl in large_entry["slices"]:
                self.assertLessEqual(sl["page_count"], 12)
                self.assertEqual(sl["rendered_pages"], [])
                self.assertEqual(len(sl["page_text_files"]), sl["page_count"])
                self.assertFalse(sl["needs_vision"])

            # Mixed PDF not split (4 <= 20), renders pages 2, 3, and overridden 4 (not page 1)
            mixed_entry = manifest["files"]["cours/mixed_notes.pdf"]
            self.assertFalse(mixed_entry["is_split"])
            self.assertEqual(len(mixed_entry["slices"]), 1)
            pages = mixed_entry["pages"]

            # Page 1: searchable -> no PNG
            self.assertEqual(pages[0]["classification"], "searchable")
            self.assertEqual(pages[0]["render_status"], "not_needed")
            self.assertIsNone(pages[0]["render_id"])
            self.assertIsNone(pages[0]["render_locator"])

            # Page 2: scanned -> PNG rendered for difficult_scan
            self.assertEqual(pages[1]["classification"], "scanned")
            self.assertEqual(pages[1]["reading_mode"], "visual")
            self.assertEqual(pages[1]["visual_reader"], "difficult_scan")
            self.assertEqual(pages[1]["render_status"], "rendered")
            p2_png = root / pages[1]["render_locator"]
            self.assertTrue(p2_png.is_file())
            self.assertTrue(p2_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

            # Page 3: diagram_heavy -> BOTH PNG and cached per-page text
            self.assertEqual(pages[2]["classification"], "diagram_heavy")
            self.assertEqual(pages[2]["reading_mode"], "text_and_image")
            self.assertEqual(pages[2]["render_status"], "rendered")
            p3_png = root / pages[2]["render_locator"]
            self.assertTrue(p3_png.is_file())
            self.assertTrue(p3_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertIn("labeled graph diagram", (root / pages[2]["text_file"]).read_text(encoding="utf-8"))

            # Page 4: overridden handwritten -> PNG rendered for difficult_scan
            self.assertEqual(pages[3]["classification"], "scanned")
            self.assertEqual(pages[3]["classification_source"], "override")
            self.assertEqual(pages[3]["visual_reader"], "difficult_scan")
            self.assertEqual(pages[3]["render_status"], "rendered")
            self.assertTrue((root / pages[3]["render_locator"]).is_file())

            # Slice aggregates rendered pages and text files
            sl0 = mixed_entry["slices"][0]
            self.assertEqual([rp["page"] for rp in sl0["rendered_pages"]], [2, 3, 4])
            self.assertEqual(sl0["missing_renders"], [])
            self.assertEqual(len(sl0["page_text_files"]), 4)

            # Durable cache metadata stays free of disposable render paths
            raw_meta = json.loads((root / ".exam-prep" / "prep" / mixed_sha / "metadata.json").read_text(encoding="utf-8"))
            for rp in raw_meta["pages"]:
                self.assertNotIn("render_locator", rp)
                self.assertNotIn("render_id", rp)

            # Original PDFs untouched
            self.assertEqual(large_pdf.read_bytes(), large_orig_bytes)
            self.assertEqual(mixed_pdf.read_bytes(), mixed_orig_bytes)

    @unittest.skipUnless(_HAS_POPPLER_RENDER, "Requires Poppler pdfinfo, pdftotext, pdfimages, and pdftoppm")
    def test_disposable_render_cleanup_lifecycle_and_durable_text_cache(self) -> None:
        from scripts import doc_prep, inventory, subject_state, updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "optics"
            (root / "cours").mkdir(parents=True)
            (root / "mirror").mkdir(parents=True)
            pdf_bytes = build_synthetic_pdf(
                [
                    {"content": "", "image": (160, 160)},
                    {
                        "content": "BT /F1 12 Tf 72 720 Td (Snell law refraction diagram with angle labels and indices.) Tj ET",
                        "image": (160, 160),
                    },
                ]
            )
            p1 = root / "cours" / "lenses.pdf"
            p2 = root / "mirror" / "lenses_copy.pdf"
            p1.write_bytes(pdf_bytes)
            p2.write_bytes(pdf_bytes)
            sha = subject_state.sha256_file(p1)
            inventory.scan_inventory(root, write=True)

            # Invalid retention rejected loudly
            with self.assertRaises(ValueError):
                doc_prep.prepare_documents(root, render_retention="forever")

            # Prepare with default retention ('remove') and verify duplicate shares render IDs
            prep = doc_prep.prepare_documents(root, render_dpi=72)
            self.assertEqual(prep["render_retention"], "remove")
            self.assertEqual(prep["rendered_pages_count"], 2)
            self.assertEqual(prep["reused_renders_count"], 2)
            self.assertEqual(len(prep["registered_render_ids"]), 2)

            e1 = prep["files"]["cours/lenses.pdf"]
            e2 = prep["files"]["mirror/lenses_copy.pdf"]
            self.assertEqual(e1["pages"][0]["render_id"], e2["pages"][0]["render_id"])
            self.assertEqual(e1["pages"][1]["render_locator"], e2["pages"][1]["render_locator"])

            render_paths = [root / e1["pages"][0]["render_locator"], root / e1["pages"][1]["render_locator"]]
            for rp in render_paths:
                self.assertTrue(rp.is_file())

            # Registered in disposable renders manifest
            renders_manifest = json.loads((root / ".exam-prep" / "renders" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(set(renders_manifest["renders"].keys()), set(prep["registered_render_ids"]))

            # Cleanup before validation refuses removal
            blocked = updates.cleanup_disposable_renders(root, retention=prep["render_retention"], validated=False)
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["code"], "validation_required")
            for rp in render_paths:
                self.assertTrue(rp.is_file())

            # Explicit keep retains rendered PNGs after validation
            kept = updates.cleanup_disposable_renders(root, retention="keep", validated=True)
            self.assertTrue(kept["ok"])
            self.assertTrue(kept["retained_for_debugging"])
            self.assertEqual(set(kept["retained"]), set(prep["registered_render_ids"]))
            for rp in render_paths:
                self.assertTrue(rp.is_file())

            # Default remove deletes rendered PNGs after validation while preserving durable text cache
            removed = updates.cleanup_disposable_renders(root, retention="remove", validated=True)
            self.assertTrue(removed["ok"])
            self.assertEqual(set(removed["removed"]), set(prep["registered_render_ids"]))
            for rp in render_paths:
                self.assertFalse(rp.exists())

            cached = doc_prep.read_cached_pages(root, sha)
            self.assertTrue(cached["ok"])
            self.assertIn("Snell law refraction diagram", cached["text"])

            # Re-running prepare_documents after cleanup re-renders PNGs while reusing cached text
            rerun = doc_prep.prepare_documents(root, render_dpi=72)
            self.assertEqual(rerun["newly_extracted"], 0)
            self.assertEqual(rerun["reused_from_cache"], 1)
            self.assertEqual(rerun["rendered_pages_count"], 2)
            for rp in render_paths:
                self.assertTrue(rp.is_file())

    @unittest.skipUnless(_HAS_POPPLER, "Requires Poppler pdfinfo, pdftotext, and pdfimages")
    def test_missing_pdftoppm_and_render_failure_disclose_without_crashing(self) -> None:
        from scripts import doc_prep, inventory, subject_state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "no_render"
            (root / "cours").mkdir(parents=True)
            pdf_path = root / "cours" / "diagrams.pdf"
            pdf_path.write_bytes(
                build_synthetic_pdf(
                    [
                        {"content": "", "image": (160, 160)},
                        {
                            "content": "BT /F1 12 Tf 72 720 Td (Circuit diagram page with Ohm law and Kirchhoff equations.) Tj ET",
                            "image": (160, 160),
                        },
                    ]
                )
            )
            orig_bytes = pdf_path.read_bytes()
            sha = subject_state.sha256_file(pdf_path)
            inventory.scan_inventory(root, write=True)

            # Missing pdftoppm: degrades cleanly with explicit disclosures while caching diagram text
            real_which = doc_prep.shutil.which

            def no_pdftoppm(name: str) -> str | None:
                return None if name == "pdftoppm" else real_which(name)

            with mock.patch("shutil.which", side_effect=no_pdftoppm):
                res = doc_prep.prepare_documents(root)

            entry = res["files"]["cours/diagrams.pdf"]
            self.assertEqual(entry["status"], "prepared")
            self.assertEqual(res["rendered_pages_count"], 0)
            self.assertEqual(entry["pages"][0]["render_status"], "unavailable_no_renderer")
            self.assertIsNone(entry["pages"][0]["render_locator"])
            self.assertNotIn("render_retention", entry["pages"][0])
            self.assertIn("pdftoppm", entry["pages"][0]["render_disclosure"].lower())
            self.assertEqual(entry["pages"][1]["render_status"], "unavailable_no_renderer")
            self.assertIn("pdftoppm", entry["pages"][1]["render_disclosure"].lower())
            self.assertTrue(any("pdftoppm" in d.lower() for d in entry["disclosures"]))
            self.assertEqual(entry["slices"][0]["missing_renders"], [1, 2])
            self.assertEqual(entry["slices"][0]["rendered_pages"], [])

            cached = doc_prep.read_cached_pages(root, sha)
            self.assertTrue(cached["ok"])
            self.assertIn("Kirchhoff equations", cached["text"])
            self.assertEqual(pdf_path.read_bytes(), orig_bytes)

            # pdftoppm installed but exits non-zero: per-page render_failed disclosure without crashing
            real_run = subprocess.run

            def failing_pdftoppm(cmd, *args, **kwargs):
                if isinstance(cmd, (list, tuple)) and cmd and Path(str(cmd[0])).stem.lower() == "pdftoppm":
                    return subprocess.CompletedProcess(cmd, 1, b"", b"corrupt image stream")
                return real_run(cmd, *args, **kwargs)

            with mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n == "pdftoppm" else real_which(n)), \
                 mock.patch("subprocess.run", side_effect=failing_pdftoppm):
                fail_res = doc_prep.prepare_documents(root)

            fail_entry = fail_res["files"]["cours/diagrams.pdf"]
            self.assertEqual(fail_entry["status"], "prepared")
            self.assertEqual(fail_entry["pages"][0]["render_status"], "render_failed")
            self.assertIn("corrupt image stream", fail_entry["pages"][0]["render_disclosure"])
            self.assertTrue(any("corrupt image stream" in d for d in fail_entry["disclosures"]))

            # --no-write skips creating renders directory
            with tempfile.TemporaryDirectory() as tmp2:
                nw_root = Path(tmp2).resolve() / "nw"
                (nw_root / "cours").mkdir(parents=True)
                (nw_root / "cours" / "d.pdf").write_bytes(pdf_path.read_bytes())
                inventory.scan_inventory(nw_root, write=True)
                nw = doc_prep.prepare_documents(nw_root, write=False)
                nw_entry = nw["files"]["cours/d.pdf"]
                self.assertEqual(nw_entry["pages"][0]["render_status"], "skipped_no_write")
                self.assertFalse((nw_root / ".exam-prep" / "renders").exists())

    @unittest.skipUnless(_HAS_POPPLER_RENDER, "Requires Poppler pdfinfo, pdftotext, pdfimages, and pdftoppm")
    def test_cli_prepare_supports_split_threshold_and_render_options(self) -> None:
        from scripts import inventory

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "cli_split"
            (root / "cours").mkdir(parents=True)
            pdf_path = root / "cours" / "notes.pdf"
            pdf_path.write_bytes(
                build_synthetic_pdf(
                    [
                        {"content": f"BT /F1 12 Tf 72 720 Td (Page {i} discusses finite state machines and regexes.) Tj ET"}
                        for i in range(1, 7)
                    ]
                    + [{"content": "", "image": (160, 160)}]
                )
            )
            inventory.scan_inventory(root, write=True)

            # Custom split threshold + max-slice-pages + keep retention + custom dpi
            res = run_doc_prep(
                "prepare",
                "--root",
                str(root),
                "--split-threshold",
                "4",
                "--max-slice-pages",
                "3",
                "--render-dpi",
                "72",
                "--render-retention",
                "keep",
                "--json",
                cwd=root,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            out = json.loads(res.stdout)
            self.assertTrue(out["ok"])
            self.assertEqual(out["split_threshold"], 4)
            self.assertEqual(out["render_retention"], "keep")
            self.assertEqual(out["render_dpi"], 72)
            self.assertEqual(out["rendered_pages_count"], 1)
            entry = out["files"]["cours/notes.pdf"]
            self.assertTrue(entry["is_split"])
            self._assert_slices_cover_all_pages(entry["slices"], 7)
            for sl in entry["slices"]:
                self.assertLessEqual(sl["page_count"], 3)

            # --no-render skips rendering and omits render_retention on skipped page
            nr = run_doc_prep(
                "prepare",
                "--root",
                str(root),
                "--split-threshold",
                "4",
                "--no-render",
                "--json",
                cwd=root,
            )
            self.assertEqual(nr.returncode, 0, nr.stderr)
            nr_out = json.loads(nr.stdout)
            self.assertEqual(nr_out["rendered_pages_count"], 0)
            self.assertEqual(nr_out["files"]["cours/notes.pdf"]["pages"][6]["render_status"], "skipped")
            self.assertNotIn("render_retention", nr_out["files"]["cours/notes.pdf"]["pages"][6])

    def test_pdfinfo_only_fallback_still_splits_large_pdf_and_unsafe_entries_have_slice_fields(self) -> None:
        from scripts import doc_prep, inventory

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "pdfinfo_only"
            (root / "cours").mkdir(parents=True)
            pdf_path = root / "cours" / "huge.pdf"
            pdf_path.write_bytes(build_synthetic_pdf([{"content": ""}]))
            inv = inventory.scan_inventory(root, write=True)
            inv["files"]["../escape.pdf"] = {
                "locator": "../escape.pdf",
                "file_type": "pdf",
                "role": "course",
                "source_id": "S999",
            }

            def only_pdfinfo(name: str) -> str | None:
                return "/usr/bin/pdfinfo" if name == "pdfinfo" else None

            def fake_pdfinfo_run(cmd, *args, **kwargs):
                return subprocess.CompletedProcess(cmd, 0, b"Pages: 25\nEncrypted: no\n", b"")

            with mock.patch("shutil.which", side_effect=only_pdfinfo), \
                 mock.patch("importlib.util.find_spec", return_value=None), \
                 mock.patch("subprocess.run", side_effect=fake_pdfinfo_run):
                res = doc_prep.prepare_documents(root, inventory_doc=inv)

            huge = res["files"]["cours/huge.pdf"]
            self.assertEqual(huge["status"], "fallback_no_tools")
            self.assertEqual(huge["page_count"], 25)
            self.assertTrue(huge["is_split"])
            self._assert_slices_cover_all_pages(huge["slices"], 25)
            self.assertTrue(huge["disclosures"])

            escaped = res["files"]["../escape.pdf"]
            self.assertEqual(escaped["status"], "skipped_unsafe_path")
            self.assertFalse(escaped["is_split"])
            self.assertEqual(escaped["split_threshold"], 20)
            self.assertEqual(escaped["slices"], [])


if __name__ == "__main__":
    unittest.main()
