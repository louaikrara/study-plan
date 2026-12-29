"""End-to-end tests for prepared-slice dispatch, non-exam visual routing, duplicate skipping, and slice-level retries (#62)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import checkpoints, curriculum, doc_prep, inventory, queue_manager as qm, subject_state, timer
from tests.sim_host import FakeClock, SimulatedHost
from tests.test_doc_prep import build_synthetic_pdf

ROOT = Path(__file__).resolve().parent.parent


def _has_poppler_render() -> bool:
    return all(shutil.which(tool) for tool in ("pdfinfo", "pdftotext", "pdfimages", "pdftoppm"))


class NonExamVisualRoutingTests(unittest.TestCase):
    def test_routes_visual_slices_from_all_source_roles_to_difficult_scan_including_no_exam_runs(self) -> None:
        items = [
            # Plain text course / TD / TP stay on text readers.
            {"id": "c_text", "locator": "course/ch1.pdf", "pages": 3, "role": "course", "classification": "searchable", "needs_vision": False},
            {"id": "td_text", "locator": "td/td1.pdf", "pages": 2, "role": "td", "classification": "searchable", "needs_vision": False},
            {"id": "tp_text", "locator": "tp/tp1.pdf", "pages": 2, "role": "tp", "classification": "searchable", "needs_vision": False},
            # Visual course / TD / TP route to difficult_scan (including course-only / no-exam runs).
            {"id": "c_scan", "locator": "course/scan.pdf", "pages": 2, "role": "course", "classification": "scanned", "needs_vision": True},
            {"id": "c_hw", "locator": "course/handwritten.pdf", "pages": 2, "role": "course", "handwritten": True},
            {"id": "c_ord_scan", "locator": "course/old_scan.pdf", "pages": 2, "role": "course", "content_class": "ordinary_scan"},
            {"id": "td_diag", "locator": "td/diagrams.pdf", "pages": 2, "role": "td", "classification": "diagram_heavy", "needs_vision": True},
            {"id": "tp_mixed", "locator": "tp/lab_mixed.pdf", "pages": 2, "role": "tp", "classification": "mixed", "needs_vision": True},
            # Visual exam and correction route to difficult_scan in exam runs, skipped in no-exam runs.
            {"id": "ex_scan", "locator": "exams/ex_scan.pdf", "pages": 2, "role": "exam", "classification": "scanned", "needs_vision": True},
            {"id": "corr_diag", "locator": "exams/corr_diag.pdf", "pages": 2, "role": "correction", "classification": "diagram_heavy", "needs_vision": True},
            # Legacy ordinary_scan exam stays on exam_reader.
            {"id": "ex_ord", "locator": "exams/ex_ord.pdf", "pages": 2, "role": "exam", "content_class": "ordinary_scan"},
            # Explicit opt-out keeps searchable override on course_reader.
            {"id": "c_optout", "locator": "course/optout.pdf", "pages": 2, "role": "course", "classification": "diagram_heavy", "needs_visual_escalation": False},
        ]

        # Full run (exams present).
        full_batches = qm.plan_batches(items)
        role_by_id = {it["id"]: b["role"] for b in full_batches for it in b["items"]}
        self.assertEqual(role_by_id["c_text"], "course_reader")
        self.assertEqual(role_by_id["c_optout"], "course_reader")
        self.assertEqual(role_by_id["td_text"], "td_tp_reader")
        self.assertEqual(role_by_id["tp_text"], "td_tp_reader")
        self.assertEqual(role_by_id["ex_ord"], "exam_reader")
        for visual_id in ("c_scan", "c_hw", "c_ord_scan", "td_diag", "tp_mixed", "ex_scan", "corr_diag"):
            self.assertEqual(role_by_id[visual_id], "difficult_scan", visual_id)

        # Course-only / no-exam run keeps non-exam difficult_scan slices while skipping exams and corrections.
        no_exam_batches = qm.plan_batches(items, has_exams=False)
        ne_role_by_id = {it["id"]: b["role"] for b in no_exam_batches for it in b["items"]}
        self.assertEqual(ne_role_by_id["c_text"], "course_reader")
        self.assertEqual(ne_role_by_id["td_text"], "td_tp_reader")
        self.assertEqual(ne_role_by_id["tp_text"], "td_tp_reader")
        for non_exam_visual_id in ("c_scan", "c_hw", "c_ord_scan", "td_diag", "tp_mixed"):
            self.assertEqual(ne_role_by_id[non_exam_visual_id], "difficult_scan", non_exam_visual_id)
        for exam_id in ("ex_scan", "corr_diag", "ex_ord"):
            self.assertNotIn(exam_id, ne_role_by_id)

        # Queue, timer, checkpoints, and curriculum accept non-exam difficult_scan when has_exams=False,
        # while still rejecting exam_reader and exam/correction sources.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subject_state.StateManifest(root).init(subject_name="Optics", phase="reading")
            assignments = {
                "course_reader": {"provider": "alpha", "model_id": "a-course", "effort": "medium"},
                "td_tp_reader": {"provider": "alpha", "model_id": "a-tdtp", "effort": "medium"},
                "difficult_scan": {"provider": "alpha", "model_id": "a-vis", "effort": "high"},
            }
            q = qm.DispatchQueue(root, batches=no_exam_batches, has_exams=False, role_assignments=assignments, host_capacity=5)
            clock = FakeClock()
            host = SimulatedHost(
                {
                    "concurrency_cap": 5,
                    "providers": [
                        {"provider": "alpha", "model_id": "a-course", "supported_efforts": ["medium"], "vision": False, "available": True},
                        {"provider": "alpha", "model_id": "a-tdtp", "supported_efforts": ["medium"], "vision": False, "available": True},
                        {"provider": "alpha", "model_id": "a-vis", "supported_efforts": ["high"], "vision": True, "available": True},
                    ],
                },
                clock=clock,
            )
            launched = q.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"],
                    role=c["role"],
                    provider=c["assignment"]["provider"],
                    model_id=c["assignment"]["model_id"],
                    effort=c["assignment"]["effort"],
                    batch_id=c["batch_id"],
                    idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )
            self.assertIn("difficult_scan", {c["role"] for c in launched})
            self.assertNotIn("exam_reader", {c["role"] for c in launched})

            scan_claim = next(c for c in launched if c["role"] == "difficult_scan")
            timer.arm_timer(
                root, scan_claim["attempt_id"], model="alpha/a-vis@high", units=4.0,
                role="difficult_scan", has_exams=False, now=clock.now,
            )
            checkpoints.register_attempt(
                root, attempt_id=scan_claim["attempt_id"], batch_id=scan_claim["batch_id"],
                role="difficult_scan", has_exams=False,
                assigned_spans=[{"source": "course/scan.pdf", "pages": [1, 2]}],
                expected_source_versions={"course/scan.pdf": "sha256:scan"},
                now=clock.now,
            )
            scan_chunk = {
                "schema_version": "1.2.0",
                "chunk_id": "sc-c1",
                "attempt_id": scan_claim["attempt_id"],
                "batch_id": scan_claim["batch_id"],
                "version": 1,
                "source_versions": {"course/scan.pdf": "sha256:scan"},
                "spans": [{"source": "course/scan.pdf", "pages": [1, 2], "disposition": "extracted"}],
                "topics": [{"topic_id": "TOP-VIS", "title": "Wavefronts", "locator": "course/scan.pdf", "span": {"kind": "page", "start": 1, "end": 2}, "prerequisites": []}],
                "coverage": {"span_count": 1, "topic_count": 1},
            }
            checkpoints.write_worker_chunk(root, scan_claim["attempt_id"], scan_chunk, owner_role="worker")
            checkpoints.close_attempt_success(root, scan_claim["attempt_id"], now=clock.advance(10.0))

            # Reconciled course map includes topics extracted by difficult_scan!
            reconciled = curriculum.reconcile_material_findings(root, write=True)
            self.assertIn("TOP-VIS", {t["topic_id"] for t in reconciled["topics"]})

            # No-exam report counts zero exam worker dispatches because difficult_scan only read non-exam material.
            rep = q.report()
            self.assertEqual(rep["exam_worker_dispatches"], 0)
            self.assertIn("difficult_scan", rep["roles_dispatched"])

            # No-exam invariant validator accepts non-exam difficult_scan but still rejects exam_reader and exam-source difficult_scan.
            timers = [timer.load_timer(root, scan_claim["attempt_id"])]
            ok_check = curriculum.validate_no_exam_invariants(
                {"dispatches": host.snapshot()["dispatches"]},
                q.to_dict(),
                timers,
                {},
                "No past exams supplied; scanned course read via difficult_scan.",
            )
            self.assertTrue(ok_check["ok"], ok_check["violations"])

            bad_exam_scan = curriculum.validate_no_exam_invariants(
                {},
                {"batches": [{"batch_id": "BX", "role": "difficult_scan", "source_role": "exam"}]},
                [],
                {},
                "",
            )
            self.assertFalse(bad_exam_scan["ok"])
            self.assertIn("exam_reader_dispatch", {v["code"] for v in bad_exam_scan["violations"]})


class PreparedSliceDispatchAndDedupTests(unittest.TestCase):
    def _synthetic_prep_manifest(self) -> dict:
        sha_course = "a" * 64
        sha_td = "b" * 64
        sha_locked = "c" * 64
        # 22-page course PDF split across 3 slices: searchable, mixed (5 text + 1 diagram_heavy = 8 units), scanned
        course_pages = (
            [
                {
                    "page": p,
                    "classification": "searchable",
                    "needs_vision": False,
                    "reading_mode": "text",
                    "text_file": f".exam-prep/prep/{sha_course}/pages/page-{p:04d}.txt",
                    "render_id": None,
                    "render_locator": None,
                    "visual_reader": None,
                }
                for p in range(1, 11)
            ]
            + [
                {
                    "page": p,
                    "classification": "searchable" if p < 16 else "diagram_heavy",
                    "needs_vision": p == 16,
                    "reading_mode": "text" if p < 16 else "text_and_image",
                    "text_file": f".exam-prep/prep/{sha_course}/pages/page-{p:04d}.txt",
                    "render_id": f"r-{p}" if p == 16 else None,
                    "render_locator": f".exam-prep/renders/r-{p}/page-{p:04d}-150dpi.png" if p == 16 else None,
                    "visual_reader": "difficult_scan" if p == 16 else None,
                }
                for p in range(11, 17)
            ]
            + [
                {
                    "page": p,
                    "classification": "scanned",
                    "needs_vision": True,
                    "reading_mode": "visual",
                    "text_file": f".exam-prep/prep/{sha_course}/pages/page-{p:04d}.txt",
                    "render_id": f"r-{p}",
                    "render_locator": f".exam-prep/renders/r-{p}/page-{p:04d}-150dpi.png",
                    "visual_reader": "difficult_scan",
                }
                for p in range(17, 23)
            ]
        )
        course_slices = [
            {
                "slice_id": "slice-001",
                "slice_index": 1,
                "slice_total": 3,
                "start_page": 1,
                "end_page": 10,
                "page_count": 10,
                "estimated_units": 10.0,
                "classification": "searchable",
                "needs_vision": False,
                "reading_mode": "text",
                "page_text_files": [p["text_file"] for p in course_pages[:10]],
                "rendered_pages": [],
                "missing_renders": [],
            },
            {
                "slice_id": "slice-002",
                "slice_index": 2,
                "slice_total": 3,
                "start_page": 11,
                "end_page": 16,
                "page_count": 6,
                "estimated_units": 8.0,
                "classification": "diagram_heavy",
                "needs_vision": True,
                "reading_mode": "text_and_image",
                "page_text_files": [p["text_file"] for p in course_pages[10:16]],
                "rendered_pages": [
                    {
                        "page": 16,
                        "classification": "diagram_heavy",
                        "render_id": "r-16",
                        "locator": ".exam-prep/renders/r-16/page-0016-150dpi.png",
                        "visual_reader": "difficult_scan",
                    }
                ],
                "missing_renders": [],
            },
            {
                "slice_id": "slice-003",
                "slice_index": 3,
                "slice_total": 3,
                "start_page": 17,
                "end_page": 22,
                "page_count": 6,
                "estimated_units": 12.0,
                "classification": "scanned",
                "needs_vision": True,
                "reading_mode": "visual",
                "page_text_files": [p["text_file"] for p in course_pages[16:22]],
                "rendered_pages": [
                    {
                        "page": p,
                        "classification": "scanned",
                        "render_id": f"r-{p}",
                        "locator": f".exam-prep/renders/r-{p}/page-{p:04d}-150dpi.png",
                        "visual_reader": "difficult_scan",
                    }
                    for p in range(17, 23)
                ],
                "missing_renders": [],
            },
        ]
        return {
            "schema_version": doc_prep.DOC_PREP_SCHEMA_VERSION,
            "files": {
                "course/ch1.pdf": {
                    "locator": "course/ch1.pdf",
                    "source_id": "S001",
                    "role": "course",
                    "sha256": sha_course,
                    "status": "prepared",
                    "cache_hit": False,
                    "duplicate_of": None,
                    "page_count": 22,
                    "classification": "diagram_heavy",
                    "needs_vision": True,
                    "reading_mode": "text_and_image",
                    "is_split": True,
                    "pages": course_pages,
                    "slices": course_slices,
                    "disclosures": [],
                },
                "mirror/ch1_copy.pdf": {
                    "locator": "mirror/ch1_copy.pdf",
                    "source_id": "S002",
                    "role": "course",
                    "sha256": sha_course,
                    "status": "prepared",
                    "cache_hit": True,
                    "duplicate_of": "course/ch1.pdf",
                    "page_count": 22,
                    "classification": "diagram_heavy",
                    "needs_vision": True,
                    "reading_mode": "text_and_image",
                    "is_split": True,
                    "pages": course_pages,
                    "slices": course_slices,
                    "disclosures": [],
                },
                "td/td1.pdf": {
                    "locator": "td/td1.pdf",
                    "source_id": "S003",
                    "role": "td",
                    "sha256": sha_td,
                    "status": "prepared",
                    "cache_hit": True,
                    "duplicate_of": None,
                    "page_count": 2,
                    "classification": "searchable",
                    "needs_vision": False,
                    "reading_mode": "text",
                    "is_split": False,
                    "pages": [
                        {
                            "page": p,
                            "classification": "searchable",
                            "needs_vision": False,
                            "reading_mode": "text",
                            "text_file": f".exam-prep/prep/{sha_td}/pages/page-{p:04d}.txt",
                            "render_id": None,
                            "render_locator": None,
                            "visual_reader": None,
                        }
                        for p in (1, 2)
                    ],
                    "slices": [
                        {
                            "slice_id": "slice-001",
                            "slice_index": 1,
                            "slice_total": 1,
                            "start_page": 1,
                            "end_page": 2,
                            "page_count": 2,
                            "estimated_units": 2.0,
                            "classification": "searchable",
                            "needs_vision": False,
                            "reading_mode": "text",
                            "page_text_files": [
                                f".exam-prep/prep/{sha_td}/pages/page-0001.txt",
                                f".exam-prep/prep/{sha_td}/pages/page-0002.txt",
                            ],
                            "rendered_pages": [],
                            "missing_renders": [],
                        }
                    ],
                    "disclosures": [],
                },
                "course/locked.pdf": {
                    "locator": "course/locked.pdf",
                    "source_id": "S004",
                    "role": "course",
                    "sha256": sha_locked,
                    "status": "locked",
                    "cache_hit": False,
                    "duplicate_of": None,
                    "page_count": None,
                    "classification": "locked",
                    "needs_vision": False,
                    "reading_mode": "unavailable",
                    "is_split": False,
                    "pages": [],
                    "slices": [],
                    "disclosures": ["PDF is encrypted/locked."],
                },
            },
        }

    def test_consumes_prepared_slices_deduplicates_by_hash_and_preserves_slice_unit_pricing(self) -> None:
        manifest = self._synthetic_prep_manifest()
        plan = qm.build_queue_plan_from_prep(manifest, has_exams=False)

        # Duplicate mirror/ch1_copy.pdf skipped; locked.pdf surfaced as non-dispatchable.
        self.assertEqual([d["locator"] for d in plan["skipped_duplicates"]], ["mirror/ch1_copy.pdf"])
        self.assertEqual(plan["skipped_duplicates"][0]["duplicate_of"], "course/ch1.pdf")
        self.assertEqual([n["locator"] for n in plan["skipped_non_dispatchable"]], ["course/locked.pdf"])

        all_items = [it for b in plan["batches"] for it in b["items"]]
        self.assertEqual({it["locator"] for it in all_items}, {"course/ch1.pdf", "td/td1.pdf"})

        # Exact 3 slices for course/ch1.pdf — mixed slice-002 stays 8.0 units (NOT re-split to 18.0!).
        ch1_items = sorted([it for it in all_items if it["locator"] == "course/ch1.pdf"], key=lambda x: x["slice_index"])
        self.assertEqual([it["page_range"] for it in ch1_items], [[1, 10], [11, 16], [17, 22]])
        self.assertEqual([it["units"] for it in ch1_items], [10.0, 8.0, 12.0])
        self.assertEqual([it["worker_role"] for it in ch1_items], ["course_reader", "difficult_scan", "difficult_scan"])
        self.assertEqual(len(ch1_items[0]["page_text_files"]), 10)
        self.assertEqual(ch1_items[0]["rendered_pages"], [])
        self.assertEqual([rp["page"] for rp in ch1_items[1]["rendered_pages"]], [16])
        self.assertEqual([rp["page"] for rp in ch1_items[2]["rendered_pages"]], [17, 18, 19, 20, 21, 22])

        # plan_batches also deduplicates duplicate sha256 items even without duplicate_of flag.
        dup_sha = "d" * 64
        direct_batches = qm.plan_batches([
            {"id": "f1#s1", "locator": "course/orig.pdf", "parent_item_id": "course/orig.pdf", "role": "course", "sha256": dup_sha, "page_range": [1, 4], "pages": 4, "content_class": "text"},
            {"id": "f1#s2", "locator": "course/orig.pdf", "parent_item_id": "course/orig.pdf", "role": "course", "sha256": dup_sha, "page_range": [5, 8], "pages": 4, "content_class": "text"},
            {"id": "f2#s1", "locator": "course/dup.pdf", "parent_item_id": "course/dup.pdf", "role": "course", "sha256": dup_sha, "page_range": [1, 4], "pages": 4, "content_class": "text"},
            {"id": "f1#s1_dup", "locator": "course/orig.pdf", "parent_item_id": "course/orig.pdf", "role": "course", "sha256": dup_sha, "page_range": [1, 4], "pages": 4, "content_class": "text"},
        ])
        direct_items = [it for b in direct_batches for it in b["items"]]
        self.assertEqual([it["id"] for it in direct_items], ["f1#s1", "f1#s2"])

        # CLI plan --prep-manifest persists skipped_duplicates and exposes them via status.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prep_path = root / "prep-manifest.json"
            prep_path.write_text(json.dumps(manifest), encoding="utf-8")
            script = str(ROOT / "scripts" / "queue_manager.py")
            res = subprocess.run(
                [sys.executable, script, "plan", "--root", str(root), "--prep-manifest", str(prep_path), "--no-exams", "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            payload = json.loads(res.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["duplicate_count"], 1)
            self.assertEqual([d["locator"] for d in payload["skipped_duplicates"]], ["mirror/ch1_copy.pdf"])
            self.assertEqual([n["locator"] for n in payload["skipped_non_dispatchable"]], ["course/locked.pdf"])

            st_res = subprocess.run(
                [sys.executable, script, "status", "--root", str(root), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            st_payload = json.loads(st_res.stdout)
            self.assertEqual(st_payload["duplicate_count"], 1)
            self.assertEqual(st_payload["skipped_duplicates"][0]["duplicate_of"], "course/ch1.pdf")

    @unittest.skipUnless(_has_poppler_render(), "Requires Poppler pdfinfo, pdftotext, pdfimages, and pdftoppm")
    def test_end_to_end_doc_prep_to_queue_sets_visual_reader_on_diagram_heavy_pages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "course_only"
            (root / "cours").mkdir(parents=True)
            (root / "mirror").mkdir(parents=True)
            pages = [
                {"content": f"BT /F1 12 Tf 72 720 Td (Page {i} explains eigenvalues, eigenvectors, and spectral proofs cleanly.) Tj ET"}
                for i in range(1, 5)
            ] + [
                {
                    "content": "BT /F1 12 Tf 72 720 Td (Labeled architecture diagram showing inheritance hierarchy and dispatch table.) Tj ET",
                    "image": (160, 160),
                },
                {"content": "", "image": (160, 160)},
            ]
            pdf_bytes = build_synthetic_pdf(pages)
            (root / "cours" / "notes.pdf").write_bytes(pdf_bytes)
            (root / "mirror" / "notes_dup.pdf").write_bytes(pdf_bytes)

            inventory.scan_inventory(root, write=True)
            manifest = doc_prep.prepare_documents(root, split_threshold=3, max_slice_pages=2, render_dpi=72)
            # Diagram-heavy page 5 AND scanned page 6 both carry visual_reader="difficult_scan".
            notes_entry = manifest["files"]["cours/notes.pdf"]
            self.assertEqual(notes_entry["pages"][4]["classification"], "diagram_heavy")
            self.assertEqual(notes_entry["pages"][4]["visual_reader"], "difficult_scan")
            self.assertEqual(notes_entry["pages"][5]["classification"], "scanned")
            self.assertEqual(notes_entry["pages"][5]["visual_reader"], "difficult_scan")

            plan = qm.build_queue_plan_from_prep(manifest, has_exams=False)
            self.assertEqual(len(plan["skipped_duplicates"]), 1)
            self.assertEqual(plan["skipped_duplicates"][0]["locator"], "mirror/notes_dup.pdf")
            items = sorted(
                [it for b in plan["batches"] for it in b["items"]],
                key=lambda x: x["slice_index"],
            )
            self.assertEqual([it["page_range"] for it in items], [[1, 2], [3, 4], [5, 6]])
            self.assertEqual([it["worker_role"] for it in items], ["course_reader", "course_reader", "difficult_scan"])
            self.assertEqual([rp["page"] for rp in items[2]["rendered_pages"]], [5, 6])
            self.assertEqual(items[0]["rendered_pages"], [])


class SliceLevelRetryAndReconciliationTests(unittest.TestCase):
    def test_empty_result_cannot_certify_slice_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            items = [{"id": "S1", "locator": "course.pdf", "role": "course",
                      "page_range": [1, 1], "pages": 1}]
            queue = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items))
            claim = queue.claim_next_eligible(now=0)
            queue.on_terminal_event(claim["attempt_id"], outcome="completed", now=1)
            lineage = queue.reconcile_lineage_slices("B001")
            self.assertFalse(lineage["ok"])
            self.assertEqual(lineage["covered_pages"], {})

    def test_explicit_empty_coverage_does_not_fall_back_to_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            items = [
                {"id": "S1", "locator": "course.pdf", "role": "course", "page_range": [1, 1], "pages": 1, "group_id": "g1"},
                {"id": "S2", "locator": "course.pdf", "role": "course", "page_range": [2, 2], "pages": 1, "group_id": "g1"},
            ]
            # Full completed with explicit coverage={} and non-empty result.
            q1 = qm.DispatchQueue(Path(tmp) / "full", batches=qm.plan_batches(items))
            c1 = q1.claim_next_eligible(now=0)
            q1.on_terminal_event(
                c1["attempt_id"], outcome="completed", coverage={}, result={"topics": ["T1"]}, now=1,
            )
            lin1 = q1.reconcile_lineage_slices("B001")
            self.assertFalse(lin1["ok"])
            self.assertEqual(lin1["covered_pages"], {})

            # Partial retry with explicit coverage={} and non-empty result.
            q2 = qm.DispatchQueue(Path(tmp) / "partial", batches=qm.plan_batches(items))
            c2 = q2.claim_next_eligible(now=0)
            q2.on_terminal_event(
                c2["attempt_id"], outcome="completed", coverage={}, result={"topics": ["T1"]}, now=1,
                validate_fn=lambda _ev: {"ok": False, "accepted_slices": ["S1"], "rejected_slices": ["S2"]},
            )
            self.assertEqual(q2.accepted_slices["B001"]["S1"]["coverage"], {})
            lin2 = q2.reconcile_lineage_slices("B001")
            self.assertFalse(lin2["ok"])
            self.assertEqual(lin2["covered_pages"], {})

    def test_empty_completion_does_not_poison_accepted_slices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            items = [{"id": "S1", "locator": "course.pdf", "role": "course", "page_range": [1, 1], "pages": 1}]
            q = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items))
            c1 = q.claim_next_eligible(now=0)
            q.on_terminal_event(c1["attempt_id"], outcome="completed", result={}, now=1)
            self.assertFalse(q.reconcile_lineage_slices("B001")["ok"])
            q._persist_accepted_slice("B001", items[0], batch_id="B001", attempt_id="retry-1", coverage={"topics": ["T1"]}, now=2)
            self.assertEqual(q.accepted_slices["B001"]["S1"]["coverage"], {"topics": ["T1"]})
            self.assertTrue(q.reconcile_lineage_slices("B001")["ok"])
            # Once non-empty coverage is accepted, later overwrites are ignored.
            q._persist_accepted_slice("B001", items[0], batch_id="B001", attempt_id="retry-2", coverage={"topics": ["ROGUE"]}, now=3)
            self.assertEqual(q.accepted_slices["B001"]["S1"]["coverage"], {"topics": ["T1"]})

    def test_partial_retry_isolates_slice_keyed_and_marks_unscoped_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            items = [
                {"id": "S1", "locator": "course.pdf", "role": "course", "page_range": [1, 1], "pages": 1, "group_id": "g1"},
                {"id": "S2", "locator": "course.pdf", "role": "course", "page_range": [2, 2], "pages": 1, "group_id": "g1"},
            ]
            # Slice-keyed result isolates S1 without leaking rejected S2.
            q1 = qm.DispatchQueue(Path(tmp) / "keyed", batches=qm.plan_batches(items))
            c1 = q1.claim_next_eligible(now=0)
            q1.on_terminal_event(
                c1["attempt_id"], outcome="completed",
                result={"S1": {"topics": ["T1"]}, "S2": {"topics": ["BAD_S2"]}}, now=1,
                validate_fn=lambda _ev: {"ok": False, "accepted_slices": ["S1"], "rejected_slices": {"S2": "bad"}},
            )
            self.assertEqual(q1.accepted_slices["B001"]["S1"]["coverage"], {"topics": ["T1"]})

            # Unstructured multi-slice result preserves S1 (F4) and tags coverage_scope="batch_unscoped".
            q2 = qm.DispatchQueue(Path(tmp) / "unscoped", batches=qm.plan_batches(items))
            c2 = q2.claim_next_eligible(now=0)
            q2.on_terminal_event(
                c2["attempt_id"], outcome="completed",
                result={"topics": ["T1", "UNVERIFIED_S2"]}, now=1,
                validate_fn=lambda _ev: {"ok": False, "accepted_slices": ["S1"], "rejected_slices": {"S2": "bad"}},
            )
            self.assertEqual(q2.accepted_slices["B001"]["S1"]["coverage"], {"topics": ["T1", "UNVERIFIED_S2"]})
            self.assertEqual(q2.accepted_slices["B001"]["S1"]["coverage_scope"], "batch_unscoped")

    def test_domain_records_with_question_ids_are_not_stripped_as_slice_filtered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            items = [{"id": "S1", "locator": "exam.pdf", "role": "exam", "page_range": [1, 2], "pages": 2}]
            q = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items))
            c1 = q.claim_next_eligible(now=0)
            payload = {"records": [{"id": "Q1", "prompt": "Solve x+1=0"}]}
            q.on_terminal_event(c1["attempt_id"], outcome="completed", result=payload, now=1)
            lin = q.reconcile_lineage_slices("B001")
            self.assertTrue(lin["ok"])
            self.assertEqual(lin["slices"][0]["coverage"], payload)

    def test_partial_retry_repairs_empty_coverage_placeholder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            items = [
                {"id": "S1", "locator": "course.pdf", "role": "course", "page_range": [1, 1], "pages": 1, "group_id": "g1"},
                {"id": "S2", "locator": "course.pdf", "role": "course", "page_range": [2, 2], "pages": 1, "group_id": "g1"},
            ]
            q = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items))
            c1 = q.claim_next_eligible(now=0)
            q.on_terminal_event(c1["attempt_id"], outcome="completed", result={}, now=1)
            self.assertFalse(q.reconcile_lineage_slices("B001")["ok"])
            # Now simulate a partial retry on the same lineage supplying real coverage for S1 while rejecting S2.
            q.batches["B001"]["status"] = "pending"
            q.batches["B001"]["active_attempt_id"] = None
            c2 = q.claim_next_eligible(now=2)
            rec = q.on_terminal_event(
                c2["attempt_id"],
                outcome="completed",
                result={"topics": ["T1"]},
                now=3,
                validate_fn=lambda _ev: {
                    "ok": False,
                    "accepted_slices": ["S1"],
                    "rejected_slices": ["S2"],
                    "accepted_coverage": {"S1": {"topics": ["T1"]}},
                },
            )
            self.assertEqual(rec["accepted_slice_ids"], ["S1"])
            self.assertEqual(rec["retry_slice_ids"], ["S2"])
            self.assertEqual(q.accepted_slices["B001"]["S1"]["coverage"], {"topics": ["T1"]})

    def test_first_attempt_records_accepted_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            items = [{"id": sid, "locator": "course.pdf", "role": "course",
                      "page_range": [i, i], "pages": 1, "group_id": "g1"} for i, sid in enumerate(("S1", "S2"), 1)]
            queue = qm.DispatchQueue(Path(tmp), batches=qm.plan_batches(items))
            claim = queue.claim_next_eligible(now=0)
            queue.on_terminal_event(
                {"attempt_id": claim["attempt_id"], "event_type": "completed",
                 "result": {"topics": ["T1"]}}, now=1,
                validate_fn=lambda _: {"ok": True, "accepted_slices": ["S1", "S2"]})
            lineage = queue.reconcile_lineage_slices("B001")
            self.assertTrue(lineage["ok"])
            self.assertEqual(len(lineage["slices"]), 2)

    def test_partial_validation_persists_accepted_slices_and_retries_only_missing_or_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clock = FakeClock()
            host = SimulatedHost(
                {
                    "concurrency_cap": 2,
                    "providers": [{"provider": "alpha", "model_id": "m1", "supported_efforts": ["medium"], "vision": False, "available": True}],
                },
                clock=clock,
            )
            items = [
                {"id": "S1", "locator": "course/ch1.pdf", "role": "course", "page_range": [1, 3], "pages": 3, "content_class": "text", "group_id": "g1"},
                {"id": "S2", "locator": "course/ch1.pdf", "role": "course", "page_range": [4, 6], "pages": 3, "content_class": "text", "group_id": "g1"},
                {"id": "S3", "locator": "course/ch1.pdf", "role": "course", "page_range": [7, 9], "pages": 3, "content_class": "text", "group_id": "g1"},
            ]
            batches = qm.plan_batches(items)
            self.assertEqual(len(batches), 1)
            q = qm.DispatchQueue(root, batches=batches, host_capacity=2)
            spawn_fn = lambda c: host.spawn(
                c["attempt_id"],
                role=c["role"],
                provider="alpha",
                model_id="m1",
                effort="medium",
                batch_id=c["batch_id"],
                idempotency_key=c["idempotency_key"],
            )

            # Attempt 1: S1 valid, S2 rejected, S3 missing.
            c1 = q.dispatch_available(spawn_fn=spawn_fn, now=clock.now)[0]
            host.complete(c1["attempt_id"], result={"topics": ["T1"]}, delay=0.0)
            ev1 = [e for e in host.poll_events() if e.event_type == "completed"][0]
            rec1 = q.on_terminal_event(
                ev1,
                now=clock.advance(10.0),
                spawn_fn=spawn_fn,
                validate_fn=lambda _ev: {
                    "ok": False,
                    "accepted_slices": ["S1"],
                    "rejected_slices": {"S2": "invalid citation"},
                    "missing_slices": ["S3"],
                },
            )
            self.assertTrue(rec1["released"])
            self.assertTrue(rec1["partial"])
            self.assertEqual(rec1["accepted_slice_ids"], ["S1"])
            self.assertEqual(rec1["rejected_slice_ids"], ["S2"])
            self.assertEqual(rec1["missing_slice_ids"], ["S3"])
            self.assertEqual(rec1["retry_slice_ids"], ["S2", "S3"])
            self.assertEqual(len(rec1["dispatched"]), 1)
            r1 = rec1["dispatched"][0]
            self.assertEqual([it["id"] for it in r1["batch"]["items"]], ["S2", "S3"])
            self.assertEqual(r1["batch"]["units"], 6.0)

            # Reload from disk to verify durable persistence of S1 and slice_retries.
            reloaded = qm.DispatchQueue.load(root)
            self.assertEqual(reloaded.batches["B001"]["status"], "exhausted")
            self.assertEqual(reloaded.report()["slice_retries"], 1)
            self.assertIn("S1", reloaded.accepted_slices["B001"])

            # Attempt 2 (retry B001-r1): S2 accepted, S3 rejected; rogue S1 overwrite ignored!
            host.complete(r1["attempt_id"], result={"slices": ["S1", "S2"]}, delay=0.0)
            ev2 = [e for e in host.poll_events() if e.event_type == "completed"][0]
            rec2 = reloaded.on_terminal_event(
                ev2,
                now=clock.advance(10.0),
                spawn_fn=spawn_fn,
                validate_fn=lambda _ev: {
                    "ok": False,
                    "accepted_slices": ["S1", "S2"],
                    "rejected_slices": ["S3"],
                    "accepted_coverage": {"S1": {"topics": ["OVERWRITE"]}, "S2": {"topics": ["T2"]}},
                },
            )
            self.assertTrue(rec2["partial"])
            self.assertEqual(rec2["retry_slice_ids"], ["S3"])
            r2 = rec2["dispatched"][0]
            self.assertEqual([it["id"] for it in r2["batch"]["items"]], ["S3"])
            self.assertEqual(r2["batch"]["units"], 3.0)
            self.assertEqual(reloaded.accepted_slices["B001"]["S1"]["coverage"], {"topics": ["T1"]})

            # Attempt 3 (retry B001-r2): S3 accepted cleanly -> lineage complete, zero duplicates.
            host.complete(r2["attempt_id"], result={"topics": ["T3"]}, delay=0.0)
            ev3 = [e for e in host.poll_events() if e.event_type == "completed"][0]
            reloaded.on_terminal_event(
                ev3,
                now=clock.advance(10.0),
                spawn_fn=spawn_fn,
                validate_fn=lambda _ev: True,
            )
            self.assertTrue(reloaded.is_complete())
            self.assertEqual(reloaded.report()["slice_retries"], 2)

            recon = reloaded.reconcile_lineage_slices("B001")
            self.assertTrue(recon["ok"])
            self.assertEqual([s["slice_id"] for s in recon["slices"]], ["S1", "S2", "S3"])
            self.assertEqual(recon["missing_slice_ids"], [])
            self.assertEqual(
                [s["coverage"] for s in recon["slices"]],
                [{"topics": ["T1"]}, {"topics": ["T2"]}, {"topics": ["T3"]}],
            )
            self.assertEqual(recon["covered_pages"], {"course/ch1.pdf": list(range(1, 10))})

    def test_zero_accepted_slices_keeps_whole_batch_retryable_and_legacy_queue_loads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            items = [
                {"id": "S1", "locator": "course/ch1.pdf", "role": "course", "page_range": [1, 2], "pages": 2, "content_class": "text", "group_id": "g1"},
                {"id": "S2", "locator": "course/ch1.pdf", "role": "course", "page_range": [3, 4], "pages": 2, "content_class": "text", "group_id": "g1"},
            ]
            q = qm.DispatchQueue(root, batches=qm.plan_batches(items), host_capacity=1)
            claim = q.claim_next_eligible(now=0.0)
            assert claim is not None
            rec = q.on_terminal_event(
                claim["attempt_id"],
                outcome="completed",
                result={"bad": True},
                now=5.0,
                validate_fn=lambda _ev: {"ok": False, "accepted_slices": [], "rejected_slices": ["S1", "S2"]},
            )
            self.assertFalse(rec.get("partial", False))
            self.assertEqual(rec["outcome"], "failed")
            self.assertEqual(q.batches["B001"]["status"], "retryable")
            self.assertEqual(q.report()["slice_retries"], 0)

            # Legacy v2.0.0 queue.json missing new keys loads cleanly.
            q_path = root / ".exam-prep" / "queue.json"
            raw = json.loads(q_path.read_text(encoding="utf-8"))
            for key in ("skipped_duplicates", "accepted_slices", "slice_retries"):
                raw.pop(key, None)
            q_path.write_text(json.dumps(raw), encoding="utf-8")
            legacy = qm.DispatchQueue.load(root)
            self.assertEqual(legacy.skipped_duplicates, [])
            self.assertEqual(legacy.accepted_slices, {})
            self.assertEqual(legacy.slice_retries, 0)

    def test_checkpoint_lineage_slice_retry_and_deduplicated_page_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subject_state.StateManifest(root).init(subject_name="Linear Algebra", phase="reading")
            clock = FakeClock()
            host = SimulatedHost(
                {
                    "concurrency_cap": 1,
                    "cancellation_mode": "supported",
                    "providers": [{"provider": "alpha", "model_id": "m1", "supported_efforts": ["medium"], "vision": False, "available": True}],
                },
                clock=clock,
            )
            batches = qm.plan_batches([{"id": "ch1", "locator": "course/ch1.pdf", "role": "course", "pages": 8, "content_class": "text"}])
            q = qm.DispatchQueue(root, batches=batches, host_capacity=1)
            claim = q.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role=c["role"], provider="alpha", model_id="m1", effort="medium",
                    batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )[0]
            aid, bid = claim["attempt_id"], claim["batch_id"]
            checkpoints.register_attempt(
                root, attempt_id=aid, batch_id=bid, lineage_id=bid, role="course_reader",
                assigned_spans=[{"source": "course/ch1.pdf", "pages": [1, 8], "units": 8.0}],
                expected_source_versions={"course/ch1.pdf": "sha256:ch1"},
                max_retries=2, now=clock.now,
            )
            # Chunk 1 (pages 1-4) valid; Chunk 2 (pages 5-8) fails validation (missing coverage object).
            checkpoints.write_worker_chunk(
                root, aid,
                {
                    "schema_version": "1.2.0",
                    "chunk_id": "c1-p1-4",
                    "attempt_id": aid,
                    "batch_id": bid,
                    "version": 1,
                    "source_versions": {"course/ch1.pdf": "sha256:ch1"},
                    "spans": [{"source": "course/ch1.pdf", "pages": [1, 4], "disposition": "extracted"}],
                    "topics": [{"topic_id": "TOP01", "title": "Vectors", "locator": "course/ch1.pdf", "span": {"kind": "page", "start": 1, "end": 4}}],
                    "coverage": {"span_count": 1, "topic_count": 1},
                },
                owner_role="worker",
            )
            checkpoints.write_worker_chunk(
                root, aid,
                {
                    "schema_version": "1.2.0",
                    "chunk_id": "c2-p5-8-bad",
                    "attempt_id": aid,
                    "batch_id": bid,
                    "version": 1,
                    "source_versions": {"course/ch1.pdf": "sha256:ch1"},
                    "spans": [{"source": "course/ch1.pdf", "pages": [5, 8], "disposition": "extracted"}],
                    "topics": [{"topic_id": "TOP02", "title": "Matrices", "locator": "course/ch1.pdf"}],
                },
                owner_role="worker",
            )
            stall = checkpoints.handle_timeout_or_stall(
                root, aid, now=clock.advance(200.0), host=host, queue=q, desired_parts=1,
            )
            self.assertEqual(stall["status"], "retry_scheduled")
            self.assertEqual(len(stall["replacements"]), 1)
            repl = stall["replacements"][0]
            self.assertEqual(repl["spans"][0]["pages"], [5, 8])
            self.assertEqual(repl["units"], 4.0)
            q.enqueue_replacement(repl, replaces_batch_id=bid)

            # Dispatch retry for pages 5-8 only; worker overlaps page 4 with duplicate TOP01 + valid TOP02.
            retry_claim = q.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"], role=c["role"], provider="alpha", model_id="m1", effort="medium",
                    batch_id=c["batch_id"], idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )[0]
            raid, rbid = retry_claim["attempt_id"], retry_claim["batch_id"]
            checkpoints.register_attempt(
                root, attempt_id=raid, batch_id=rbid, lineage_id=bid, role="course_reader",
                assigned_spans=[{"source": "course/ch1.pdf", "pages": [4, 8], "units": 5.0}],
                expected_source_versions={"course/ch1.pdf": "sha256:ch1"},
                now=clock.now,
            )
            checkpoints.write_worker_chunk(
                root, raid,
                {
                    "schema_version": "1.2.0",
                    "chunk_id": "r1-p4-8",
                    "attempt_id": raid,
                    "batch_id": rbid,
                    "version": 1,
                    "source_versions": {"course/ch1.pdf": "sha256:ch1"},
                    "spans": [{"source": "course/ch1.pdf", "pages": [4, 8], "disposition": "extracted"}],
                    "topics": [
                        {"topic_id": "TOP01", "title": "Vectors DUPLICATE", "locator": "course/ch1.pdf", "span": {"kind": "page", "start": 4, "end": 4}},
                        {"topic_id": "TOP02", "title": "Matrices", "locator": "course/ch1.pdf", "span": {"kind": "page", "start": 5, "end": 8}},
                    ],
                    "coverage": {"span_count": 1, "topic_count": 2},
                },
                owner_role="worker",
            )
            checkpoints.close_attempt_success(root, raid, now=clock.advance(20.0))

            lineage = checkpoints.reconcile_lineage_slices(root, bid)
            self.assertTrue(lineage["complete"])
            self.assertEqual(lineage["missing_spans"], [])
            self.assertEqual(lineage["covered_units"], [f"course/ch1.pdf#p{p}" for p in range(1, 9)])
            self.assertEqual(lineage["deduplicated_units"], ["course/ch1.pdf#p4"])
            # First accepted TOP01 preserved, zero duplicate TOP01!
            self.assertEqual([t["topic_id"] for t in lineage["topics"]], ["TOP01", "TOP02"])
            self.assertEqual(lineage["topics"][0]["title"], "Vectors")


class ReviewEdgeCaseRegressionTests(unittest.TestCase):
    def test_prepared_correction_and_unsplit_mixed_resplit_preserve_absolute_ranges_and_assets(self) -> None:
        sha = "e" * 64
        # 22-page searchable correction split by doc_prep into [1, 10] and [11, 22].
        # With +0.5/page correction bonus, [11, 22] = 18 units -> must sub-split into [11, 16] and [17, 22] (NOT [1, 6]/[7, 12]).
        corr_pages = [
            {
                "page": p,
                "classification": "searchable",
                "needs_vision": False,
                "reading_mode": "text",
                "text_file": f".exam-prep/prep/{sha}/pages/page-{p:04d}.txt",
                "render_id": None,
                "render_locator": None,
                "visual_reader": None,
            }
            for p in range(1, 23)
        ]
        # 14-page unsplit mixed course PDF (pp 1-10 searchable, pp 11-14 scanned).
        # Must sub-split cleanly in page order with searchable sub-slice -> course_reader, scanned -> difficult_scan.
        sha_mix = "f" * 64
        mix_pages = [
            {
                "page": p,
                "classification": "searchable" if p <= 10 else "scanned",
                "needs_vision": p > 10,
                "reading_mode": "text" if p <= 10 else "visual",
                "text_file": f".exam-prep/prep/{sha_mix}/pages/page-{p:04d}.txt",
                "render_id": f"rm-{p}" if p > 10 else None,
                "render_locator": f".exam-prep/renders/rm-{p}/page-{p:04d}-150dpi.png" if p > 10 else None,
                "visual_reader": "difficult_scan" if p > 10 else None,
            }
            for p in range(1, 15)
        ]
        manifest = {
            "files": {
                "exams/corr.pdf": {
                    "locator": "exams/corr.pdf",
                    "source_id": "EX1",
                    "role": "correction",
                    "sha256": sha,
                    "status": "prepared",
                    "pages": corr_pages,
                    "slices": [
                        {"slice_id": "slice-001", "slice_index": 1, "slice_total": 2, "start_page": 1, "end_page": 10, "classification": "searchable", "needs_vision": False, "reading_mode": "text"},
                        {"slice_id": "slice-002", "slice_index": 2, "slice_total": 2, "start_page": 11, "end_page": 22, "classification": "searchable", "needs_vision": False, "reading_mode": "text"},
                    ],
                },
                "course/mix.pdf": {
                    "locator": "course/mix.pdf",
                    "source_id": "C1",
                    "role": "course",
                    "sha256": sha_mix,
                    "status": "prepared",
                    "pages": mix_pages,
                    "slices": [
                        {"slice_id": "slice-001", "slice_index": 1, "slice_total": 1, "start_page": 1, "end_page": 14, "classification": "mixed", "needs_vision": True, "reading_mode": "text_and_image"},
                    ],
                },
            }
        }
        plan = qm.build_queue_plan_from_prep(manifest)
        corr_items = sorted([it for it in plan["items"] if it["locator"] == "exams/corr.pdf"], key=lambda x: x["page_range"][0])
        covered_corr = [p for it in corr_items for p in range(it["page_range"][0], it["page_range"][1] + 1)]
        self.assertEqual(covered_corr, list(range(1, 23)))
        self.assertTrue(all(it["parent_item_id"] == "EX1" for it in corr_items))
        for it in corr_items:
            lo, hi = it["page_range"]
            self.assertEqual(len(it["page_text_files"]), hi - lo + 1)
            self.assertTrue(all(f"page-{p:04d}.txt" in it["page_text_files"][p - lo] for p in range(lo, hi + 1)))
        self.assertTrue(all(b["units"] <= qm.MAX_BATCH_UNITS for b in plan["batches"]))

        mix_items = sorted([it for it in plan["items"] if it["locator"] == "course/mix.pdf"], key=lambda x: x["page_range"][0])
        covered_mix = [p for it in mix_items for p in range(it["page_range"][0], it["page_range"][1] + 1)]
        self.assertEqual(covered_mix, list(range(1, 15)))
        self.assertEqual(mix_items[0]["worker_role"], "course_reader")
        self.assertEqual(mix_items[0]["rendered_pages"], [])
        self.assertEqual(mix_items[-1]["worker_role"], "difficult_scan")
        for rp in mix_items[-1]["rendered_pages"]:
            self.assertTrue(mix_items[-1]["page_range"][0] <= rp["page"] <= mix_items[-1]["page_range"][1])

        # Direct plan_batches re-splitting an item with non-1 starting page_range also offsets and filters assets.
        direct = qm.plan_batches([{
            "id": "S1#slice-002",
            "parent_item_id": "S1",
            "locator": "course/direct.pdf",
            "role": "course",
            "page_range": [11, 24],
            "pages": 14,
            "content_class": "text",
            "page_text_files": [f".exam-prep/prep/{sha}/pages/page-{p:04d}.txt" for p in range(11, 25)],
            "rendered_pages": [{"page": 12, "locator": "r12.png"}, {"page": 22, "locator": "r22.png"}],
            "missing_renders": [13, 23],
        }])
        d_items = sorted([it for b in direct for it in b["items"]], key=lambda x: x["page_range"][0])
        self.assertEqual([it["page_range"] for it in d_items], [[11, 17], [18, 24]])
        self.assertTrue(all(it["parent_item_id"] == "S1" for it in d_items))
        self.assertEqual([rp["page"] for rp in d_items[0]["rendered_pages"]], [12])
        self.assertEqual([rp["page"] for rp in d_items[1]["rendered_pages"]], [22])
        self.assertEqual(d_items[0]["missing_renders"], [13])
        self.assertEqual(d_items[1]["missing_renders"], [23])
        self.assertEqual(len(d_items[0]["page_text_files"]), 7)
        self.assertTrue(d_items[1]["page_text_files"][0].endswith("page-0018.txt"))

    def test_duplicate_of_filtered_exam_keeps_course_copy_and_dedups_unsliced_items(self) -> None:
        shared_sha = "1" * 64
        manifest = {
            "files": {
                "archive/exam_copy.pdf": {
                    "locator": "archive/exam_copy.pdf",
                    "source_id": "E1",
                    "role": "exam",
                    "sha256": shared_sha,
                    "status": "prepared",
                    "duplicate_of": None,
                    "slices": [{"slice_id": "slice-001", "start_page": 1, "end_page": 2, "classification": "searchable", "needs_vision": False}],
                },
                "course/original.pdf": {
                    "locator": "course/original.pdf",
                    "source_id": "C1",
                    "role": "course",
                    "sha256": shared_sha,
                    "status": "prepared",
                    "duplicate_of": "archive/exam_copy.pdf",
                    "slices": [{"slice_id": "slice-001", "start_page": 1, "end_page": 2, "classification": "searchable", "needs_vision": False}],
                },
                "mirror/second_copy.pdf": {
                    "locator": "mirror/second_copy.pdf",
                    "source_id": "C2",
                    "role": "course",
                    "sha256": shared_sha,
                    "status": "prepared",
                    "duplicate_of": "archive/exam_copy.pdf",
                    "slices": [{"slice_id": "slice-001", "start_page": 1, "end_page": 2, "classification": "searchable", "needs_vision": False}],
                },
            }
        }
        plan = qm.build_queue_plan_from_prep(manifest, has_exams=False)
        self.assertEqual([it["locator"] for it in plan["items"]], ["course/original.pdf"])
        self.assertEqual(len(plan["skipped_duplicates"]), 1)
        self.assertEqual(plan["skipped_duplicates"][0]["locator"], "mirror/second_copy.pdf")
        self.assertEqual(plan["skipped_duplicates"][0]["duplicate_of"], "course/original.pdf")

        # Unsliced duplicates (page_range=None) for the same owner & sha256 are also deduplicated.
        unsliced = qm.plan_batches([
            {"id": "u1", "locator": "course/u.pdf", "role": "course", "sha256": shared_sha, "pages": 2, "content_class": "text"},
            {"id": "u2", "locator": "course/u.pdf", "role": "course", "sha256": shared_sha, "pages": 2, "content_class": "text"},
        ])
        self.assertEqual([it["id"] for b in unsliced for it in b["items"]], ["u1"])

    def test_lineage_unknown_missing_chunk_cross_pool_dedup_and_exam_gap_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subject_state.StateManifest(root).init(subject_name="Physics", phase="reading")

            # Unknown lineage returns ok=False / complete=False.
            q = qm.DispatchQueue(
                root,
                batches=qm.plan_batches([
                    {"id": "S1", "locator": "course/a.pdf", "role": "course", "page_range": [1, 2], "pages": 2, "content_class": "text", "group_id": "g1"},
                    {"id": "S2", "locator": "course/a.pdf", "role": "course", "page_range": [3, 4], "pages": 2, "content_class": "text", "group_id": "g1"},
                ]),
                host_capacity=2,
            )
            self.assertFalse(q.reconcile_lineage_slices("UNKNOWN")["ok"])
            self.assertFalse(checkpoints.reconcile_lineage_slices(root, "UNKNOWN")["complete"])

            # enqueue_replacement propagates lineage_id from replaces_batch_id.
            q.enqueue_replacement(
                {"batch_id": "B001-r9", "role": "course_reader", "items": [], "files": ["course/a.pdf"], "file_count": 1, "units": 2.0},
                replaces_batch_id="B001",
            )
            self.assertEqual(q.batches["B001-r9"]["lineage_id"], "B001")

            # _is_exam_dispatch inspects batch items even when has_exams is False.
            q_bad = qm.DispatchQueue(
                root / "bad",
                batches=[{
                    "batch_id": "BX",
                    "role": "difficult_scan",
                    "items": [{"id": "e1", "role": "exam", "locator": "exams/e1.pdf", "units": 2.0}],
                    "files": ["exams/e1.pdf"],
                    "file_count": 1,
                    "units": 2.0,
                }],
                has_exams=False,
                host_capacity=1,
            )
            bx_claim = q_bad.claim_next_eligible(now=0.0)
            assert bx_claim is not None
            self.assertEqual(q_bad.report()["exam_worker_dispatches"], 1)

            # validate_fn dict cannot turn a failed terminal event into completed/partial,
            # and an abandoned partial attempt marks batch exhausted cleanly.
            q2 = qm.DispatchQueue(
                root / "q2",
                batches=qm.plan_batches([
                    {"id": "S1", "locator": "course/b.pdf", "role": "course", "page_range": [1, 2], "pages": 2, "content_class": "text", "group_id": "g1"},
                    {"id": "S2", "locator": "course/b.pdf", "role": "course", "page_range": [3, 4], "pages": 2, "content_class": "text", "group_id": "g1"},
                ]),
                host_capacity=2,
            )
            c_fail = q2.claim_next_eligible(now=0.0)
            assert c_fail is not None
            rec_fail = q2.on_terminal_event(
                c_fail["attempt_id"],
                outcome="failed",
                now=5.0,
                validate_fn=lambda _ev: {"ok": True, "accepted_slices": ["S1", "S2"]},
            )
            self.assertEqual(rec_fail["outcome"], "failed")
            self.assertEqual(q2.batches["B001"]["status"], "retryable")

            c_ab = q2.claim_next_eligible(now=10.0)
            assert c_ab is not None
            q2.attempts[c_ab["attempt_id"]]["user_abandoned"] = True
            rec_ab = q2.on_terminal_event(
                c_ab["attempt_id"],
                outcome="completed",
                now=15.0,
                validate_fn=lambda _ev: {"ok": False, "accepted_slices": ["S1"], "rejected_slices": {"S2": "bad"}},
            )
            self.assertTrue(rec_ab["partial"])
            self.assertEqual(q2.batches["B001"]["status"], "exhausted")

            # checkpoints.reconcile_lineage_slices: cross-pool questions/records dedup, gap upgrade, missing chunk error.
            checkpoints.register_attempt(
                root, attempt_id="lin-a1", batch_id="L1", lineage_id="L1", role="difficult_scan",
                assigned_spans=[{"source": "exams/ex1.pdf", "pages": [1, 2]}],
                expected_source_versions={"exams/ex1.pdf": "sha256:e1"}, now=0.0,
            )
            checkpoints.write_worker_chunk(
                root, "lin-a1",
                {
                    "schema_version": "1.2.0",
                    "chunk_id": "ch1",
                    "attempt_id": "lin-a1",
                    "batch_id": "L1",
                    "version": 1,
                    "source_versions": {"exams/ex1.pdf": "sha256:e1"},
                    "spans": [
                        {"source": "exams/ex1.pdf", "pages": [1, 1], "disposition": "extracted"},
                        {"source": "exams/ex1.pdf", "pages": [2, 2], "disposition": "gap", "reason": "blurry"},
                    ],
                    "questions": [{"id": "Q1", "prompt": "Solve x"}],
                    "coverage": {"span_count": 2, "question_count": 1},
                },
                owner_role="worker",
            )
            checkpoints.close_attempt_success(root, "lin-a1", now=5.0)
            # Retry upgrades page 2 from gap -> extracted and repeats Q1 under "records".
            checkpoints.register_attempt(
                root, attempt_id="lin-a2", batch_id="L1-r1", lineage_id="L1", role="difficult_scan",
                assigned_spans=[{"source": "exams/ex1.pdf", "pages": [2, 2]}],
                expected_source_versions={"exams/ex1.pdf": "sha256:e1"}, now=10.0,
            )
            checkpoints.write_worker_chunk(
                root, "lin-a2",
                {
                    "schema_version": "1.2.0",
                    "chunk_id": "ch2",
                    "attempt_id": "lin-a2",
                    "batch_id": "L1-r1",
                    "version": 1,
                    "source_versions": {"exams/ex1.pdf": "sha256:e1"},
                    "spans": [{"source": "exams/ex1.pdf", "pages": [2, 2], "disposition": "extracted"}],
                    "records": [{"id": "Q1", "prompt": "Solve x duplicate"}],
                    "coverage": {"span_count": 1, "question_count": 1},
                },
                owner_role="worker",
            )
            checkpoints.close_attempt_success(root, "lin-a2", now=15.0)
            lin = checkpoints.reconcile_lineage_slices(root, "L1")
            self.assertTrue(lin["complete"])
            self.assertEqual(lin["span_dispositions"]["exams/ex1.pdf#p2"]["disposition"], "extracted")
            self.assertEqual(len(lin["questions"]) + len(lin["records"]), 1)

            # Exam-only difficult_scan attempt's gaps MUST NOT leak into material reconciliation!
            reconciled = curriculum.reconcile_material_findings(root, write=False)
            self.assertFalse(any(g.get("attempt_id") == "lin-a1" for g in reconciled["gaps"]))

            # Missing accepted chunk file surfaces an error and complete=False.
            (checkpoints.chunk_dir(root, "lin-a2") / "ch2.json").unlink()
            lin_missing = checkpoints.reconcile_lineage_slices(root, "L1")
            self.assertFalse(lin_missing["complete"])
            self.assertTrue(lin_missing["errors"])


if __name__ == "__main__":
    unittest.main()
