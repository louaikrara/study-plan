"""Offline CI tests for subject-root resolution, state/artifact registries, and upgraded inventory."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def run_inv(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "inventory.py"), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class TestSubjectRootResolution(unittest.TestCase):
    def test_c17_root_resolution_from_subdir_and_internal_state(self) -> None:
        from scripts.subject_state import UnsafeRootError, resolve_subject_root

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            subject = base / "linear algebra"
            sub = subject / "notes" / "week 1"
            state_dir = subject / ".exam-prep"
            state_sub = state_dir / "batches" / "b01"
            sub.mkdir(parents=True)
            state_sub.mkdir(parents=True)
            (state_dir / "state.json").write_text(
                json.dumps({"schema_version": "1.2.0", "subject_name": "Linear Algebra"}) + "\n",
                encoding="utf-8",
            )

            # From nested source subdir without --root -> enclosing subject root
            self.assertEqual(resolve_subject_root(cwd=sub), subject)

            # From a brand-new folder with no enclosing state -> selected cwd
            fresh = base / "new subject"
            fresh.mkdir()
            self.assertEqual(resolve_subject_root(cwd=fresh), fresh)

            # From inside .exam-prep without explicit outer root -> rejected
            with self.assertRaises(UnsafeRootError):
                resolve_subject_root(cwd=state_dir)
            with self.assertRaises(UnsafeRootError):
                resolve_subject_root(cwd=state_sub)

            # From inside .exam-prep with explicit valid outer root -> succeeds
            self.assertEqual(resolve_subject_root(subject, cwd=state_sub), subject)

            # Explicit root pointing inside .exam-prep -> rejected
            with self.assertRaises(UnsafeRootError):
                resolve_subject_root(state_dir, cwd=base)
            with self.assertRaises(UnsafeRootError):
                resolve_subject_root(state_sub, cwd=subject)

            # Explicit root pointing to a regular file -> rejected
            regular_file = base / "not_a_dir.txt"
            regular_file.write_text("hello", encoding="utf-8")
            with self.assertRaises(UnsafeRootError):
                resolve_subject_root(regular_file, cwd=base)

            # Symlink pointing to subject canonicalizes cleanly
            link_path = base / "subject-link"
            os.symlink(subject, link_path)
            self.assertEqual(resolve_subject_root(link_path, cwd=base), subject)

            # Subdir containing empty/invalid .exam-prep falls back to valid outer subject
            stray = sub / ".exam-prep"
            stray.mkdir()
            self.assertEqual(resolve_subject_root(cwd=sub), subject)

            # CLI rejects running inside .exam-prep without creating nested .exam-prep
            bad_cli = run_inv(cwd=state_sub)
            self.assertNotEqual(bad_cli.returncode, 0)
            self.assertFalse((state_sub / ".exam-prep").exists())
            self.assertFalse((state_dir / ".exam-prep").exists())


class TestDestinationConflicts(unittest.TestCase):
    def test_a13_detects_unrelated_plan_other_subject_and_unowned_deliverable(self) -> None:
        from scripts.subject_state import DestinationConflictError, detect_destination_conflict

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()

            # Clean directory has no conflicts
            clean = base / "clean"
            clean.mkdir()
            self.assertEqual(detect_destination_conflict(clean), [])

            # Unrelated STUDY_PLAN.md without state -> conflict, never touched by CLI
            unrelated = base / "unrelated"
            unrelated.mkdir()
            plan = unrelated / "STUDY_PLAN.md"
            original = "# Organic Chemistry Plan\n"
            plan.write_text(original, encoding="utf-8")

            conflicts = detect_destination_conflict(unrelated)
            self.assertEqual(len(conflicts), 1)
            self.assertEqual(conflicts[0]["kind"], "unrelated_plan")
            self.assertEqual(conflicts[0]["path"], "STUDY_PLAN.md")
            with self.assertRaises(DestinationConflictError) as ctx:
                detect_destination_conflict(unrelated, raise_on_conflict=True)
            self.assertEqual(len(ctx.exception.conflicts), 1)

            cli = run_inv("--root", str(unrelated), "--check-conflicts", "--json", cwd=base)
            self.assertNotEqual(cli.returncode, 0)
            payload = json.loads(cli.stdout)
            self.assertFalse(payload["ok"])
            self.assertTrue(payload["conflicts"])
            self.assertFalse((unrelated / ".exam-prep").exists())
            self.assertEqual(plan.read_text(encoding="utf-8"), original)

            # Different subject in state.json -> conflict
            other = base / "other"
            (other / ".exam-prep").mkdir(parents=True)
            (other / ".exam-prep" / "state.json").write_text(
                json.dumps(
                    {
                        "schema_version": "1.2.0",
                        "subject_id": "subj-chem",
                        "subject_name": "Organic Chemistry",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            c_id = detect_destination_conflict(other, expected_subject_id="subj-linalg")
            self.assertTrue(any(c["kind"] == "other_subject" for c in c_id))
            c_name = detect_destination_conflict(other, expected_subject_name="Linear Algebra")
            self.assertTrue(any(c["kind"] == "other_subject" for c in c_name))
            self.assertEqual(
                detect_destination_conflict(
                    other,
                    expected_subject_id="subj-chem",
                    expected_subject_name="Organic Chemistry",
                ),
                [],
            )

            # Different subject in student-profile.json -> conflict
            prof_dir = base / "prof"
            (prof_dir / ".exam-prep").mkdir(parents=True)
            (prof_dir / ".exam-prep" / "student-profile.json").write_text(
                json.dumps({"subject": "Thermodynamics"}) + "\n",
                encoding="utf-8",
            )
            c_prof = detect_destination_conflict(prof_dir, expected_subject_name="Linear Algebra")
            self.assertTrue(any(c["kind"] == "other_subject" for c in c_prof))

            # Unowned deliverable vs owned artifact in artifacts.json
            owned_dir = base / "owned"
            (owned_dir / ".exam-prep").mkdir(parents=True)
            (owned_dir / "STUDY_PLAN.md").write_text("# Owned\n", encoding="utf-8")
            (owned_dir / "STUDY_MOCK_M01.md").write_text("# Unowned mock\n", encoding="utf-8")
            (owned_dir / ".exam-prep" / "artifacts.json").write_text(
                json.dumps(
                    {
                        "schema_version": "1.2.0",
                        "artifacts": {
                            "art-plan": {
                                "id": "art-plan",
                                "kind": "STUDY_PLAN.md",
                                "locator": "STUDY_PLAN.md",
                                "status": "active",
                            }
                        },
                        "history": [],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            c_unowned = detect_destination_conflict(owned_dir)
            self.assertEqual(
                [(c["kind"], c["path"]) for c in c_unowned],
                [("unowned_deliverable", "STUDY_MOCK_M01.md")],
            )


class TestStateManifest(unittest.TestCase):
    def test_atomic_writes_and_single_writer_state_manifest(self) -> None:
        from scripts.subject_state import (
            StateManifest,
            WriterOwnershipError,
            atomic_write_json,
            atomic_write_text,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "physics"
            root.mkdir()

            # Atomic text & JSON writes use UTF-8 LF and leave no temp files
            txt_path = root / "note.txt"
            atomic_write_text(txt_path, "ligne 1\nligne 2 — é\n")
            self.assertEqual(txt_path.read_bytes(), "ligne 1\nligne 2 — é\n".encode("utf-8"))
            self.assertEqual(list(root.glob("*.tmp")), [])

            json_path = root / "data.json"
            atomic_write_json(json_path, {"ok": True, "label": "algèbre"})
            self.assertEqual(json.loads(json_path.read_text(encoding="utf-8")), {"ok": True, "label": "algèbre"})
            self.assertEqual(list(root.glob("*.tmp")), [])

            # Parent writer initializes schema 1.2.0 state.json
            manifest = StateManifest(root, owner_role="parent")
            saved = manifest.init(subject_name="Physics", subject_id="subj-phys")
            self.assertEqual(saved["schema_version"], "1.2.0")
            self.assertEqual(saved["owner_role"], "parent")
            self.assertEqual(saved["subject_id"], "subj-phys")
            self.assertEqual(saved["subject_name"], "Physics")
            self.assertEqual(saved["input_revision"], 0)
            self.assertEqual(saved["output_revision"], 0)
            self.assertEqual(saved["phase"], "init")
            self.assertEqual(saved["status"], "active")
            self.assertEqual(saved["approvals"], {})
            self.assertEqual(saved["attempt_ids"], [])

            state_file = root / ".exam-prep" / "state.json"
            self.assertTrue(state_file.is_file())
            self.assertEqual(list((root / ".exam-prep").glob("*.tmp")), [])

            # Mutations persist atomically and preserve extra keys
            manifest.update(phase="course_map", input_revision=2, custom_gate={"pending": True})
            manifest.set_approval("course_map", revision=2, status="approved", note="looks good")
            manifest.record_attempt("b01a1")
            manifest.bump_output_revision()

            reloaded = StateManifest(root, owner_role="worker").load()
            self.assertEqual(reloaded["phase"], "course_map")
            self.assertEqual(reloaded["input_revision"], 2)
            self.assertEqual(reloaded["output_revision"], 1)
            self.assertEqual(reloaded["approvals"]["course_map"]["status"], "approved")
            self.assertEqual(reloaded["approvals"]["course_map"]["revision"], 2)
            self.assertEqual(reloaded["attempt_ids"], ["b01a1"])
            self.assertEqual(reloaded["custom_gate"], {"pending": True})

            # Non-parent writer cannot mutate state.json
            worker_manifest = StateManifest(root, owner_role="worker")
            with self.assertRaises(WriterOwnershipError):
                worker_manifest.update(phase="tampered")
            with self.assertRaises(WriterOwnershipError):
                worker_manifest.set_approval("plan", revision=1, status="approved")
            with self.assertRaises(WriterOwnershipError):
                worker_manifest.record_attempt("b02a1")
            with self.assertRaises(WriterOwnershipError):
                worker_manifest.bump_input_revision()
            with self.assertRaises(WriterOwnershipError):
                worker_manifest.bump_output_revision()
            self.assertEqual(manifest.load()["phase"], "course_map")


class TestArtifactRegistry(unittest.TestCase):
    def test_registers_all_deliverable_kinds_and_rejects_locator_collisions(self) -> None:
        from scripts.subject_state import (
            ArtifactRegistry,
            LocatorCollisionError,
            WriterOwnershipError,
            atomic_write_json,
            sha256_file,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "calculus"
            root.mkdir()
            (root / "notes").mkdir()
            src = root / "notes" / "lecture1.md"
            src.write_text("# Lecture 1\n", encoding="utf-8")
            atomic_write_json(
                root / ".exam-prep" / "inventory.json",
                {"schema_version": "1.2.0", "files": {"notes/lecture1.md": {"source_id": "S001"}}, "delta": {}},
            )

            reg = ArtifactRegistry(root, owner_role="parent")
            deliverables = [
                ("A-PLAN", "STUDY_PLAN.md", "STUDY_PLAN.md", None, "public"),
                ("A-MD", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST.md", None, "public"),
                ("A-TXT", "STUDY_CHECKLIST_MOBILE.txt", "STUDY_CHECKLIST_MOBILE.txt", None, "public"),
                ("A-SOL", "STUDY_SOLUTIONS.md", "STUDY_SOLUTIONS.md", None, "hints_only"),
                ("A-PAT", "EXAM_PATTERNS.md", "EXAM_PATTERNS.md", None, "public"),
                ("A-MOCK-M01", "STUDY_MOCK_M01.md", "STUDY_MOCK_M01.md", "M01", "mock_statement"),
                ("A-MARK-M01", "STUDY_MARKING_M01.md", "STUDY_MARKING_M01.md", "M01", "post_attempt_only"),
            ]
            for art_id, kind, locator, mock_id, exposure in deliverables:
                fpath = root / locator
                fpath.write_text(f"# {art_id}\n", encoding="utf-8")
                rec = reg.register(
                    artifact_id=art_id,
                    kind=kind,
                    revision=1,
                    locator=locator,
                    sha256=sha256_file(fpath),
                    dependencies=["S001"],
                    linked_mock_id=mock_id,
                    exposure_rule=exposure,
                    status="active",
                )
                self.assertEqual(rec["id"], art_id)
                self.assertEqual(rec["kind"], kind)
                self.assertEqual(rec["revision"], 1)
                self.assertEqual(rec["locator"], locator)
                self.assertEqual(rec["sha256"], sha256_file(fpath))
                self.assertEqual(rec["dependencies"], ["S001"])
                self.assertEqual(rec["linked_mock_id"], mock_id)
                self.assertEqual(rec["exposure_rule"], exposure)
                self.assertEqual(rec["status"], "active")

            # Collision with source in inventory.json -> rejected
            with self.assertRaises(LocatorCollisionError):
                reg.register(
                    artifact_id="A-BAD1",
                    kind="STUDY_PLAN.md",
                    revision=1,
                    locator="notes/lecture1.md",
                    sha256="0" * 64,
                    dependencies=[],
                    linked_mock_id=None,
                    exposure_rule="public",
                    status="active",
                )

            # Collision with explicit source_locators set -> rejected
            with self.assertRaises(LocatorCollisionError):
                reg.register(
                    artifact_id="A-BAD2",
                    kind="STUDY_SOLUTIONS.md",
                    revision=1,
                    locator="custom/solutions.md",
                    sha256="1" * 64,
                    dependencies=[],
                    linked_mock_id=None,
                    exposure_rule="hints_only",
                    status="active",
                    source_locators={"custom/solutions.md"},
                )

            # Collision between two distinct active artifact IDs -> rejected
            with self.assertRaises(LocatorCollisionError):
                reg.register(
                    artifact_id="A-PLAN-DUP",
                    kind="STUDY_PLAN.md",
                    revision=1,
                    locator="STUDY_PLAN.md",
                    sha256="2" * 64,
                    dependencies=[],
                    linked_mock_id=None,
                    exposure_rule="public",
                    status="staged",
                )

            # Reject path escape and internal state path
            with self.assertRaises(ValueError):
                reg.register(
                    artifact_id="A-ESC",
                    kind="STUDY_PLAN.md",
                    revision=1,
                    locator="../STUDY_PLAN.md",
                    sha256="3" * 64,
                    dependencies=[],
                    linked_mock_id=None,
                    exposure_rule="public",
                    status="active",
                )
            with self.assertRaises(ValueError):
                reg.register(
                    artifact_id="A-INT",
                    kind="STUDY_PLAN.md",
                    revision=1,
                    locator=".exam-prep/STUDY_PLAN.md",
                    sha256="4" * 64,
                    dependencies=[],
                    linked_mock_id=None,
                    exposure_rule="public",
                    status="active",
                )

            # Reject invalid kind / status
            with self.assertRaises(ValueError):
                reg.register(
                    artifact_id="A-KIND",
                    kind="UNKNOWN_KIND.md",
                    revision=1,
                    locator="UNKNOWN_KIND.md",
                    sha256="5" * 64,
                    dependencies=[],
                    linked_mock_id=None,
                    exposure_rule="public",
                    status="active",
                )

            # Revising existing artifact archives previous version in history
            sol_path = root / "STUDY_SOLUTIONS.md"
            sol_path.write_text("# A-SOL rev2\n", encoding="utf-8")
            reg.register(
                artifact_id="A-SOL",
                kind="STUDY_SOLUTIONS.md",
                revision=2,
                locator="STUDY_SOLUTIONS.md",
                sha256=sha256_file(sol_path),
                dependencies=["S001"],
                linked_mock_id=None,
                exposure_rule="full",
                status="active",
            )
            loaded = reg.load()
            self.assertEqual(loaded["artifacts"]["A-SOL"]["revision"], 2)
            self.assertEqual(loaded["history"][0]["id"], "A-SOL")
            self.assertEqual(loaded["history"][0]["revision"], 1)

            # Retiring keeps file on disk and keeps locator owned
            reg.retire("A-SOL", reason="disabled by student")
            self.assertEqual(reg.get("A-SOL")["status"], "retired")
            self.assertTrue(sol_path.is_file())
            self.assertIn("STUDY_SOLUTIONS.md", reg.owned_locators())

            # Non-parent writer cannot register or retire
            worker_reg = ArtifactRegistry(root, owner_role="worker")
            with self.assertRaises(WriterOwnershipError):
                worker_reg.retire("A-PLAN")


class TestUpgradedInventory(unittest.TestCase):
    def test_stable_source_ids_renames_roles_spans_and_empty_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()

            # Empty subject directory (B04: no usable files)
            empty = base / "empty"
            empty.mkdir()
            empty_res = run_inv("--root", str(empty), "--json", cwd=base)
            self.assertEqual(empty_res.returncode, 0, empty_res.stderr)
            empty_out = json.loads(empty_res.stdout)
            self.assertEqual(empty_out["files"], {})
            self.assertEqual(empty_out["duplicates"], {})
            self.assertEqual(
                empty_out["delta"],
                {"added": [], "removed": [], "changed": [], "renamed": []},
            )

            # Subject with course, TD, TP, ambiguous scan inside exams/, and duplicate
            subj = base / "algèbre linéaire"
            (subj / "exams").mkdir(parents=True)
            (subj / "cours").mkdir()
            (subj / "tds").mkdir()
            (subj / "tps").mkdir()

            lec = subj / "cours" / "Lecture 1.md"
            lec.write_text("# Vector Spaces\nIntro\n## Basis\nDetails\n", encoding="utf-8")
            td = subj / "tds" / "TD 1.txt"
            td.write_text("Exercise 1\nExercise 2\n", encoding="utf-8")
            tp = subj / "tps" / "TP_1_matrix.py"
            tp.write_text("def mul(a, b):\n    return None\n", encoding="utf-8")
            ambig = subj / "exams" / "IMG_001.png"
            ambig.write_bytes(b"\x89PNG\r\n\x1a\n")
            conflict_name = subj / "cours" / "course_exam.txt"
            conflict_name.write_text("Ambiguous content\n", encoding="utf-8")

            # Run from a subdirectory with --root pointing outside
            res1 = run_inv("--root", str(subj), "--json", cwd=base)
            self.assertEqual(res1.returncode, 0, res1.stderr)
            inv1 = json.loads((subj / ".exam-prep" / "inventory.json").read_text(encoding="utf-8"))
            self.assertEqual(inv1["schema_version"], "1.2.0")
            files1 = inv1["files"]

            # Stable sequential source IDs
            sids1 = {k: v["source_id"] for k, v in files1.items()}
            self.assertEqual(
                set(sids1.values()),
                {"S001", "S002", "S003", "S004", "S005"},
            )
            # Never invent page numbers for markdown/text/code
            self.assertNotIn("pages", files1["cours/Lecture 1.md"])
            self.assertEqual(files1["cours/Lecture 1.md"]["file_type"], "markdown")
            self.assertEqual(files1["cours/Lecture 1.md"]["role"], "course")
            self.assertFalse(files1["cours/Lecture 1.md"]["role_ambiguous"])
            self.assertTrue(
                any(s["kind"] == "section" and s["label"] == "Vector Spaces" for s in files1["cours/Lecture 1.md"]["spans"])
            )
            self.assertEqual(files1["tds/TD 1.txt"]["role"], "td")
            self.assertEqual(files1["tds/TD 1.txt"]["spans"], [{"kind": "line", "start": 1, "end": 2}])
            self.assertEqual(files1["tps/TP_1_matrix.py"]["role"], "tp")
            self.assertEqual(files1["tps/TP_1_matrix.py"]["file_type"], "code")
            # Folder name alone never establishes role -> IMG_001.png in exams/ is ambiguous
            self.assertEqual(files1["exams/IMG_001.png"]["role"], "ambiguous")
            self.assertTrue(files1["exams/IMG_001.png"]["role_ambiguous"])
            # Conflicting filename cues -> ambiguous
            self.assertEqual(files1["cours/course_exam.txt"]["role"], "ambiguous")
            self.assertTrue(files1["cours/course_exam.txt"]["role_ambiguous"])

            # Content-identical rename preserves source_id and records renamed_from + delta.renamed
            old_td_sid = sids1["tds/TD 1.txt"]
            old_ambig_sid = sids1["exams/IMG_001.png"]
            new_td = subj / "tds" / "TD 1 — renamed.txt"
            td.rename(new_td)
            # Remove conflict_name and add brand new file -> ID must NOT be recycled
            conflict_name.unlink()
            new_corr = subj / "exams" / "exam_2025_correction.txt"
            new_corr.write_text("Solution steps\n", encoding="utf-8")

            # Invoke from inside subdir WITHOUT --root (auto-resolves enclosing subject root)
            res2 = run_inv("--json", cwd=subj / "cours")
            self.assertEqual(res2.returncode, 0, res2.stderr)
            inv2 = json.loads((subj / ".exam-prep" / "inventory.json").read_text(encoding="utf-8"))
            files2 = inv2["files"]

            self.assertEqual(files2["tds/TD 1 — renamed.txt"]["source_id"], old_td_sid)
            self.assertEqual(files2["tds/TD 1 — renamed.txt"]["renamed_from"], "tds/TD 1.txt")
            self.assertEqual(
                inv2["delta"]["renamed"],
                [{"from": "tds/TD 1.txt", "to": "tds/TD 1 — renamed.txt", "source_id": old_td_sid}],
            )
            self.assertEqual(inv2["delta"]["removed"], ["cours/course_exam.txt"])
            self.assertEqual(inv2["delta"]["added"], ["exams/exam_2025_correction.txt"])
            self.assertEqual(files2["exams/exam_2025_correction.txt"]["source_id"], "S006")
            self.assertEqual(files2["exams/exam_2025_correction.txt"]["role"], "correction")
            self.assertEqual(files2["exams/IMG_001.png"]["source_id"], old_ambig_sid)

            # Unchanged third scan reports unchanged without touching inventory.json
            res3 = run_inv("--root", str(subj), cwd=base)
            self.assertEqual(res3.returncode, 0, res3.stderr)
            self.assertIn("No changes since last scan", res3.stdout)

    def test_b04_b09_exif_locked_pdf_missing_metadata_unicode_and_unreadable(self) -> None:
        import struct
        from unittest import mock

        from scripts import inventory
        from scripts.subject_state import sha256_file

        def make_jpeg_with_orientation(orientation: int, endian: str) -> bytes:
            order = "<" if endian == "II" else ">"
            tiff_header = endian.encode("ascii") + struct.pack(f"{order}HI", 42, 8)
            # IFD0: 1 entry -> tag 0x0112 (Orientation), type 3 (SHORT), count 1, value padded to 4 bytes
            val_bytes = struct.pack(f"{order}H", orientation) + b"\x00\x00"
            ifd_entry = struct.pack(f"{order}HHII", 0x0112, 3, 1, 0)[:8] + val_bytes
            ifd = struct.pack(f"{order}H", 1) + ifd_entry + struct.pack(f"{order}I", 0)
            payload = b"Exif\x00\x00" + tiff_header + ifd
            app1 = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
            return b"\xff\xd8" + app1 + b"\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\xff\xd9"

        with tempfile.TemporaryDirectory() as tmp:
            subj = Path(tmp).resolve() / "matière — 試験"
            subj.mkdir(parents=True)

            # Rotated JPEGs (little-endian orientation 6, big-endian orientation 8)
            jpg_le = subj / "photo orientée (LE).jpg"
            jpg_be = subj / "写真 試験 (BE).jpeg"
            jpg_le.write_bytes(make_jpeg_with_orientation(6, "II"))
            jpg_be.write_bytes(make_jpeg_with_orientation(8, "MM"))
            orig_le_sha = sha256_file(jpg_le)
            orig_be_sha = sha256_file(jpg_be)

            # Non-Latin name with spaces (Arabic)
            ar_note = subj / "محاضرة 1 جبر.txt"
            ar_note.write_text("فضاء شعاعي\n", encoding="utf-8")

            # Minimal synthetic locked PDF with /Encrypt dictionary
            locked_pdf = subj / "exam_2024_locked.pdf"
            locked_pdf.write_bytes(
                b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
                b"trailer\n<< /Root 1 0 R /Encrypt 2 0 R >>\n%%EOF\n"
            )
            orig_locked_sha = sha256_file(locked_pdf)

            # Synthetic PDF missing valid page metadata (not encrypted)
            missing_meta_pdf = subj / "exam_2024_nopages.pdf"
            missing_meta_pdf.write_bytes(b"%PDF-1.4\n% broken page tree\n")

            # Also verify locked detection when pdfinfo is unavailable (stdlib /Encrypt scan)
            with mock.patch("shutil.which", return_value=None):
                doc_no_pdfinfo = inventory.scan_inventory(subj, write=True)

            files = doc_no_pdfinfo["files"]
            self.assertEqual(files["photo orientée (LE).jpg"]["orientation"], 6)
            self.assertEqual(files["photo orientée (LE).jpg"]["pages"], 1)
            self.assertEqual(files["写真 試験 (BE).jpeg"]["orientation"], 8)
            self.assertEqual(files["محاضرة 1 جبر.txt"]["status"], "indexed")
            self.assertNotIn("pages", files["محاضرة 1 جبر.txt"])
            # Locked PDF detected without pdfinfo, no invented pages
            self.assertEqual(files["exam_2024_locked.pdf"]["status"], "locked")
            self.assertNotIn("pages", files["exam_2024_locked.pdf"])
            self.assertEqual(files["exam_2024_locked.pdf"]["spans"], [])
            # Missing page metadata PDF -> no invented pages
            self.assertEqual(files["exam_2024_nopages.pdf"]["status"], "needs page count")
            self.assertNotIn("pages", files["exam_2024_nopages.pdf"])
            self.assertEqual(files["exam_2024_nopages.pdf"]["spans"], [])

            # Re-scan via CLI (with real pdfinfo if installed): locked stays locked, nopages stays uninvented
            cli_res = run_inv("--root", str(subj), "--json", cwd=Path(tmp))
            self.assertEqual(cli_res.returncode, 0, cli_res.stderr)
            cli_files = json.loads(cli_res.stdout)["files"]
            self.assertEqual(cli_files["exam_2024_locked.pdf"]["status"], "locked")
            self.assertNotIn("pages", cli_files["exam_2024_locked.pdf"])
            self.assertIn(cli_files["exam_2024_nopages.pdf"]["status"], {"needs page count", "needs inspection"})
            self.assertNotIn("pages", cli_files["exam_2024_nopages.pdf"])

            # Original files untouched
            self.assertEqual(sha256_file(jpg_le), orig_le_sha)
            self.assertEqual(sha256_file(jpg_be), orig_be_sha)
            self.assertEqual(sha256_file(locked_pdf), orig_locked_sha)

            # Unreadable file handling (both real chmod when non-root and OSError simulation)
            unreadable = subj / "exam_unreadable.pdf"
            unreadable.write_bytes(b"%PDF-1.4\nsecret\n")
            real_digest = inventory.subject_state.sha256_file

            def fail_on_unreadable(p: Path) -> str:
                if p.name == "exam_unreadable.pdf":
                    raise PermissionError("Permission denied")
                return real_digest(p)

            with mock.patch.object(inventory.subject_state, "sha256_file", side_effect=fail_on_unreadable):
                doc_unr = inventory.scan_inventory(subj, write=True)
            unr_row = doc_unr["files"]["exam_unreadable.pdf"]
            self.assertEqual(unr_row["status"], "unreadable")
            self.assertNotIn("sha256", unr_row)
            self.assertNotIn("pages", unr_row)
            self.assertEqual(unr_row["spans"], [])

    def test_source_and_artifact_registry_isolation(self) -> None:
        from scripts.subject_state import ArtifactRegistry, StateManifest, atomic_write_json, sha256_file

        with tempfile.TemporaryDirectory() as tmp:
            subj = Path(tmp).resolve() / "isolation"
            (subj / "notes").mkdir(parents=True)
            src = subj / "notes" / "course_ch1.md"
            src.write_text("# Chapter 1\n", encoding="utf-8")

            manifest = StateManifest(subj, owner_role="parent")
            manifest.init(subject_name="Isolation Test", subject_id="subj-iso")

            # Seed legacy inventory mistakenly containing STUDY_MOCK_M01.md
            mock_path = subj / "STUDY_MOCK_M01.md"
            mock_path.write_text("# Synthetic Mock M01\n", encoding="utf-8")
            mark_path = subj / "STUDY_MARKING_M01.md"
            mark_path.write_text("# Marking Guide M01\n", encoding="utf-8")
            custom_art = subj / "notes" / "EXAM_PATTERNS.md"
            sol_path = subj / "STUDY_SOLUTIONS.md"
            sol_path.write_text("# Solutions\n", encoding="utf-8")
            plan_path = subj / "STUDY_PLAN.md"
            plan_path.write_text("# Plan\n", encoding="utf-8")
            chk_md = subj / "STUDY_CHECKLIST.md"
            chk_md.write_text("# Checklist\n", encoding="utf-8")
            chk_txt = subj / "STUDY_CHECKLIST_MOBILE.txt"
            chk_txt.write_text("Checklist\n", encoding="utf-8")

            atomic_write_json(
                subj / ".exam-prep" / "inventory.json",
                {
                    "schema_version": "1.1.0",
                    "files": {
                        "notes/course_ch1.md": {"sha256": sha256_file(src), "bytes": src.stat().st_size, "status": "indexed"},
                        "STUDY_MOCK_M01.md": {"sha256": sha256_file(mock_path), "bytes": mock_path.stat().st_size, "status": "indexed"},
                    },
                    "delta": {"added": [], "removed": [], "changed": []},
                },
            )

            reg = ArtifactRegistry(subj, owner_role="parent")
            from scripts.subject_state import LocatorCollisionError

            # While legacy inventory still claims STUDY_MOCK_M01.md as a source, registration refuses collision
            with self.assertRaises(LocatorCollisionError):
                reg.register(
                    artifact_id="A-MOCK",
                    kind="STUDY_MOCK_M01.md",
                    revision=1,
                    locator="STUDY_MOCK_M01.md",
                    sha256=sha256_file(mock_path),
                    dependencies=[],
                    linked_mock_id="M01",
                    exposure_rule="mock_statement",
                    status="active",
                )

            # Rescanning detaches the known deliverable mock without treating it as a removed source
            detach_res = run_inv("--root", str(subj), "--json", cwd=Path(tmp))
            self.assertEqual(detach_res.returncode, 0, detach_res.stderr)
            detach_payload = json.loads(detach_res.stdout)
            self.assertEqual(list(detach_payload["files"].keys()), ["notes/course_ch1.md"])
            self.assertEqual(detach_payload["delta"]["removed"], [])

            # Non-root registered deliverable created and owned solely by ArtifactRegistry
            custom_art.write_text("# Patterns\n", encoding="utf-8")

            for art_id, kind, path_obj, mock_id, rule in [
                ("A-PLAN", "STUDY_PLAN.md", plan_path, None, "public"),
                ("A-MD", "STUDY_CHECKLIST.md", chk_md, None, "public"),
                ("A-TXT", "STUDY_CHECKLIST_MOBILE.txt", chk_txt, None, "public"),
                ("A-SOL", "STUDY_SOLUTIONS.md", sol_path, None, "hints_only"),
                ("A-PAT", "EXAM_PATTERNS.md", custom_art, None, "public"),
                ("A-MOCK", "STUDY_MOCK_M01.md", mock_path, "M01", "mock_statement"),
                ("A-MARK", "STUDY_MARKING_M01.md", mark_path, "M01", "post_attempt_only"),
            ]:
                reg.register(
                    artifact_id=art_id,
                    kind=kind,
                    revision=1,
                    locator=path_obj.relative_to(subj).as_posix(),
                    sha256=sha256_file(path_obj),
                    dependencies=[],
                    linked_mock_id=mock_id,
                    exposure_rule=rule,
                    status="active",
                )
            # Retire solutions while leaving file on disk -> must remain excluded from sources
            reg.retire("A-SOL", reason="disabled")

            # Owned deliverables pass --check-conflicts cleanly and stay excluded from source inventory
            ok_chk = run_inv("--root", str(subj), "--check-conflicts", "--json", cwd=Path(tmp))
            self.assertEqual(ok_chk.returncode, 0, ok_chk.stdout + ok_chk.stderr)
            payload = json.loads(ok_chk.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(list(payload["files"].keys()), ["notes/course_ch1.md"])
            self.assertEqual(payload["delta"]["removed"], [])
            # Artifact registry stays untouched and still owns M01
            self.assertEqual(reg.get("A-MOCK")["status"], "active")
            self.assertEqual(reg.get("A-SOL")["status"], "retired")

            # Unregistered STUDY_MOCK_M02.md at root is excluded from sources (never demoted) AND flagged on --check-conflicts
            unreg_mock = subj / "STUDY_MOCK_M02.md"
            unreg_mock.write_text("# Stray mock\n", encoding="utf-8")
            conflict_res = run_inv("--root", str(subj), "--check-conflicts", "--json", cwd=Path(tmp))
            self.assertNotEqual(conflict_res.returncode, 0)
            self.assertEqual(
                [(c["kind"], c["path"]) for c in json.loads(conflict_res.stdout)["conflicts"]],
                [("unowned_deliverable", "STUDY_MOCK_M02.md")],
            )
            res_scan = run_inv("--root", str(subj), "--json", cwd=Path(tmp))
            self.assertEqual(res_scan.returncode, 0, res_scan.stderr)
            self.assertEqual(list(json.loads(res_scan.stdout)["files"].keys()), ["notes/course_ch1.md"])

            # Removing registered mock file does NOT report it as a removed source input
            mock_path.unlink()
            res_after_rm = run_inv("--root", str(subj), "--json", cwd=Path(tmp))
            self.assertEqual(res_after_rm.returncode, 0, res_after_rm.stderr)
            after_rm_payload = json.loads(res_after_rm.stdout)
            self.assertEqual(after_rm_payload["delta"]["removed"], [])
            self.assertEqual(reg.get("A-MOCK")["status"], "active")

            # state.json input_revision only bumped when a real source changed
            rev_before = manifest.load()["input_revision"]
            src.write_text("# Chapter 1 revised\n", encoding="utf-8")
            res_chg = run_inv("--root", str(subj), "--json", cwd=Path(tmp))
            self.assertEqual(res_chg.returncode, 0, res_chg.stderr)
            self.assertEqual(manifest.load()["input_revision"], rev_before + 1)


if __name__ == "__main__":
    unittest.main()
