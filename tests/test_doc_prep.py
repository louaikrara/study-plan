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


if __name__ == "__main__":
    unittest.main()
