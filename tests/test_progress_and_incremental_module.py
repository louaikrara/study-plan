"""Observable acceptance tests for issue #25: progress preservation, migration, and incremental updates."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.publication_fixture import review_for_publication
from scripts import checklist, intake, inventory, markdown_lint, progress, review_flow, subject_state, synthesis, updates
from tests.sim_host import FakeClock, SimulatedHost


def _make_course_map(course_loc: str, td_loc: str, poly_loc: str) -> dict:
    return {
        "schema_version": "1.2.0",
        "topics": [
            {
                "topic_id": "inheritance",
                "title": "Inheritance",
                "source_id": "S001",
                "locator": course_loc,
                "pages": [12, 18],
                "prerequisites": [],
                "emphasized": True,
                "td_links": [
                    {
                        "td_id": "td04-ex2",
                        "source_id": "S002",
                        "locator": td_loc,
                        "pages": [2, 3],
                        "exercise": "exercise 2",
                    }
                ],
            },
            {
                "topic_id": "polymorphism",
                "title": "Polymorphism",
                "source_id": "S003",
                "locator": poly_loc,
                "pages": [20, 26],
                "prerequisites": [],
                "emphasized": False,
                "td_links": [{"td_id": "practice", "locator": poly_loc, "exercise": "Trace dynamic dispatch"}],
            },
        ],
    }


class TestStableTaskIdentity(unittest.TestCase):
    def test_task_ids_stay_stable_across_reordering_rename_first_exam_and_removed_paper(self) -> None:
        cm1 = _make_course_map("Courses/Course 03.pdf", "TD/TD 04.pdf", "Courses/Course 04.pdf")
        no_exam_reconciled = {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []}
        syn_no_exam = synthesis.synthesize_evidence(no_exam_reconciled, course_map=cm1, write=False)
        plan1 = synthesis.build_study_plan(syn_no_exam, strategy="80/20", course_map=cm1)

        def _all_tasks(plan: dict) -> list[dict]:
            return list(plan.get("tasks") or ()) + list(plan.get("optional_tasks") or ())

        id_by_key_1 = {
            (t["kind"], t["topic_id"], t.get("exercise") or t.get("question_id") or ""): t["id"]
            for t in _all_tasks(plan1)
        }
        inh_read_id = id_by_key_1[("read", "inheritance", "")]
        inh_td_id = id_by_key_1[("td_tp", "inheritance", "exercise 2")]
        poly_read_id = id_by_key_1[("read", "polymorphism", "")]

        # Now: rename Course 03 -> Course 03 renamed.pdf (same source_id S001),
        # add first past paper (2024 exam) that makes polymorphism higher priority than inheritance!
        cm2 = _make_course_map("Courses/Course 03 renamed.pdf", "TD/TD 04.pdf", "Courses/Course 04.pdf")
        exam_2024_reconciled = {
            "assessments": [
                {
                    "canonical_assessment_id": "ex-2024",
                    "sitting_id": "ex-2024",
                    "year": 2024,
                    "assessment_type": "final",
                    "readability": "readable",
                    "statement_sources": ["Exams/2024 exam.pdf"],
                    "source_locator": "Exams/2024 exam.pdf",
                }
            ],
            "question_bank": [
                {
                    "canonical_id": "q-2024-poly",
                    "canonical_assessment_id": "ex-2024",
                    "sitting_id": "ex-2024",
                    "year": 2024,
                    "family_id": "dynamic_dispatch",
                    "pattern_label": "Trace dynamic dispatch",
                    "topic_ids": ["polymorphism"],
                    "prompt": "Trace polymorphic calls.",
                    "source_locator": "Exams/2024 exam.pdf",
                    "pages": [2, 2],
                    "exercise": "exercise 1",
                    "final_scope": "in_scope",
                }
            ],
            "exclusions": [],
            "unreadable_sources": [],
        }
        syn_with_exam = synthesis.synthesize_evidence(exam_2024_reconciled, course_map=cm2, write=False)
        plan2 = synthesis.build_study_plan(
            syn_with_exam,
            strategy="80/20",
            course_map=cm2,
            previous_plan=plan1,
        )

        # Polymorphism moved ahead of Inheritance in priority order, yet existing task IDs stayed identical!
        self.assertEqual(plan2["core_topics"][0]["topic_id"], "polymorphism")
        id_by_key_2 = {
            (t["kind"], t["topic_id"], t.get("exercise") or t.get("question_id") or ""): t["id"]
            for t in _all_tasks(plan2)
        }
        self.assertEqual(id_by_key_2[("read", "inheritance", "")], inh_read_id)
        self.assertEqual(id_by_key_2[("td_tp", "inheritance", "exercise 2")], inh_td_id)
        self.assertEqual(id_by_key_2[("read", "polymorphism", "")], poly_read_id)
        exam_2024_task_id = id_by_key_2[("exam_practice", "polymorphism", "exercise 1")]
        self.assertNotIn(exam_2024_task_id, {inh_read_id, inh_td_id, poly_read_id})

        # Remove 2024 exam and replace with 2025 exam: removed task ID must NOT be recycled!
        exam_2025_reconciled = {
            "assessments": [
                {
                    "canonical_assessment_id": "ex-2025",
                    "sitting_id": "ex-2025",
                    "year": 2025,
                    "assessment_type": "final",
                    "readability": "readable",
                    "statement_sources": ["Exams/2025 exam.pdf"],
                    "source_locator": "Exams/2025 exam.pdf",
                }
            ],
            "question_bank": [
                {
                    "canonical_id": "q-2025-poly",
                    "canonical_assessment_id": "ex-2025",
                    "sitting_id": "ex-2025",
                    "year": 2025,
                    "family_id": "dynamic_dispatch",
                    "pattern_label": "Trace dynamic dispatch",
                    "topic_ids": ["polymorphism"],
                    "prompt": "Trace interface polymorphism.",
                    "source_locator": "Exams/2025 exam.pdf",
                    "pages": [3, 3],
                    "exercise": "exercise 2",
                    "final_scope": "in_scope",
                }
            ],
            "exclusions": [],
            "unreadable_sources": [],
        }
        syn_2025 = synthesis.synthesize_evidence(exam_2025_reconciled, course_map=cm2, write=False)
        plan3 = synthesis.build_study_plan(
            syn_2025,
            strategy="80/20",
            course_map=cm2,
            previous_plan=plan2,
        )
        id_by_key_3 = {
            (t["kind"], t["topic_id"], t.get("exercise") or t.get("question_id") or ""): t["id"]
            for t in _all_tasks(plan3)
        }
        self.assertEqual(id_by_key_3[("read", "inheritance", "")], inh_read_id)
        self.assertEqual(id_by_key_3[("read", "polymorphism", "")], poly_read_id)
        exam_2025_task_id = id_by_key_3[("exam_practice", "polymorphism", "exercise 2")]
        self.assertNotEqual(exam_2025_task_id, exam_2024_task_id)


class TestModuleProgressNotesAndUndo(unittest.TestCase):
    def test_cross_device_sync_notes_undo_stale_and_unversioned_conflict_without_legacy_tasks_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("Courses/Course 03.pdf", "TD/TD 04.pdf", "Courses/Course 04.pdf"):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"%PDF-1.4\n%%EOF\n")

            cm = _make_course_map("Courses/Course 03.pdf", "TD/TD 04.pdf", "Courses/Course 04.pdf")
            reconciled = {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []}
            syn = synthesis.synthesize_evidence(reconciled, course_map=cm, write=False)
            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="POO", phase="published")
            subject_state.atomic_write_json(
                state_dir / "student-profile.json",
                {"schema_version": "1.2.0", "module_name": "POO", "subject": "POO", "strategy": "80/20"},
            )
            plan = synthesis.build_study_plan(syn, strategy="80/20", course_map=cm, root=root, write=True)
            review_for_publication(root, plan)
            pub = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan, synthesis_products=syn, revision=1
            )
            self.assertTrue(pub["ok"])
            self.assertFalse((state_dir / "tasks.json").exists())

            # Conflicting/concurrent device edits:
            # Desktop checks T01 + adds note; phone checks T02 + adds note (T01 still blank on phone).
            md_path = root / "POO plan.md"
            txt_path = root / "POO plan mobile.txt"
            md_text = md_path.read_text(encoding="utf-8")
            md_text = md_text.replace("- [ ] T01 ", "- [x] T01 ", 1)
            md_text = md_text.replace(
                "\n- [ ] T02 ",
                "\n  - Note — Review constructor chaining carefully.\n- [ ] T02 ",
                1,
            )
            md_path.write_text(md_text, encoding="utf-8")

            txt_text = txt_path.read_text(encoding="utf-8")
            txt_text = txt_text.replace("[ ] T02 ", "[x] T02 ", 1)
            txt_text = txt_text.replace(
                "[x] T02 ",
                "[x] T02 ",
                1,
            )
            # Append a phone note directly under T02
            txt_lines = txt_text.splitlines()
            t02_idx = next(i for i, ln in enumerate(txt_lines) if ln.startswith("[x] T02 "))
            txt_lines.insert(t02_idx + 1, "  Note: Redo exercise 2 without hints")
            txt_path.write_text("\n".join(txt_lines) + "\n", encoding="utf-8")

            # Auto-discover module outputs and import progress + notes without legacy tasks.json
            imp = progress.apply_import(root)
            self.assertTrue(imp["ok"])
            self.assertEqual(set(imp["merged_checked"]), {"T01", "T02"})
            self.assertIn("Review constructor chaining carefully.", imp["notes"].get("T01", []))
            self.assertIn("Redo exercise 2 without hints", imp["notes"].get("T02", []))
            notes_archive = (state_dir / "student-notes.md").read_text(encoding="utf-8")
            self.assertIn("Review constructor chaining carefully.", notes_archive)
            self.assertIn("Redo exercise 2 without hints", notes_archive)

            # Explicit undo on T01 bumps revision from 1 -> 2
            undone = progress.undo_task(root, "T01")
            self.assertTrue(undone["ok"])
            self.assertEqual(undone["undo_revision"], 2)
            self.assertFalse(undone["checked"])

            # Stale desktop copy (Revision: 1) still has [x] T01 -> ignored, T01 stays unchecked
            stale_imp = progress.apply_import(root)
            self.assertIn("T01", stale_imp["ignored_stale_undo"])
            self.assertNotIn("T01", stale_imp["merged_checked"])
            self.assertIn("T02", stale_imp["merged_checked"])

            # Unversioned legacy copy has [x] T01 -> conflict until confirmed
            unver_md = root / "legacy-unversioned.md"
            unver_md.write_text("# POO Study Plan\n\n### 1. Inheritance\n\n- [x] T01 Read Course 03\n", encoding="utf-8")
            conflict_imp = progress.apply_import(root, md_path=unver_md)
            self.assertNotIn("T01", conflict_imp["merged_checked"])
            self.assertEqual(len(conflict_imp["conflicts"]), 1)
            self.assertEqual(conflict_imp["conflicts"][0]["task_id"], "T01")
            unver_md.unlink()

            # Fresh phone copy at Revision: 2 re-checks T01 -> accepted!
            fresh_txt = txt_path.read_text(encoding="utf-8").replace("Revision: 1", "Revision: 2", 1)
            fresh_txt = fresh_txt.replace("[ ] T01 ", "[x] T01 ", 1)
            txt_path.write_text(fresh_txt, encoding="utf-8")
            fresh_imp = progress.apply_import(root)
            self.assertIn("T01", fresh_imp["merged_checked"])
            self.assertIn("T02", fresh_imp["merged_checked"])

    def test_progress_parser_ignores_localized_missing_foundation_callouts(self) -> None:
        cases = (
            (
                "en_md",
                "# Trees Study Plan\nRevision: 1\n\n## Essential — 80/20\n\n### 1. BST\n\n"
                "- [x] T01 Read **[Course](Course.pdf#page=1)**\n"
                "  - Note — Review node structure\n"
                "\n**Missing foundation:** Supplied materials skip basic tree terminology.\n\n"
                "- [ ] T02 Solve **[TD](TD.pdf#page=1)**\n"
                "  - **Missing foundation:** Indented callout should be ignored too.\n",
                {"T01": ["Review node structure"]},
            ),
            (
                "fr_md",
                "# Plan d'étude Arbres\nRevision: 1\n\n## Essentiel — 80/20\n\n### 1. ABR\n\n"
                "- [x] T01 Lire **[Cours](Cours.pdf#page=1)**\n"
                "  - Remarque — Revoir les pointeurs\n"
                "**Base manquante :** Les supports omettent la récursivité.\n"
                "- [ ] T02 Résoudre **[TD](TD.pdf#page=1)**\n",
                {"T01": ["Revoir les pointeurs"]},
            ),
            (
                "ar_md",
                "# خطة دراسة الأشجار\nRevision: 1\n\n## الأساسي — 80/20\n\n### 1. أشجار\n\n"
                "- [x] T01 اقرأ **[درس](درس.pdf#page=1)**\n"
                "  - ملاحظة — راجع التعريف\n"
                "\u200f**أساس مفقود:** المواد لا تغطي مفاهيم العقدة والجذر.\n"
                "- [ ] T02 حلّ **[تمرين](تمرين.pdf#page=1)**\n",
                {"T01": ["راجع التعريف"]},
            ),
            (
                "en_txt",
                "Trees Study Plan\nRevision: 1\n\nEssential — 80/20\n\n1. BST\n"
                "[x] T01 Read Course.pdf\n"
                "  Note: Keep my note\n"
                "  Missing foundation: Indented generated callout\n"
                "    wrapped continuation line\n"
                "Missing foundation: Unindented generated callout\n"
                "[ ] T02 Solve TD.pdf\n",
                {"T01": ["Keep my note"]},
            ),
            (
                "fr_txt",
                "Plan d'étude Arbres\nRevision: 1\n\nEssentiel — 80/20\n\n1. ABR\n"
                "[ ] T01 Lire Cours.pdf\n"
                "Base manquante : Les supports omettent la récursivité.\n"
                "[ ] T02 Résoudre TD.pdf\n",
                {},
            ),
            (
                "ar_txt",
                "خطة دراسة الأشجار\nRevision: 1\n\nالأساسي — 80/20\n\n1. أشجار\n"
                "[ ] T01 اقرأ درس.pdf\n"
                "أساس مفقود: المواد لا تغطي مفاهيم العقدة.\n"
                "[ ] T02 حلّ تمرين.pdf\n",
                {},
            ),
        )
        for label, content, expected_notes in cases:
            with self.subTest(case=label):
                parsed = progress.parse_checklist_progress(content)
                self.assertEqual(parsed["task_ids"], ["T01", "T02"])
                self.assertEqual(parsed["notes"], expected_notes)


class TestLegacyMigrationToModuleOutputs(unittest.TestCase):
    def test_unrelated_legacy_id_cannot_complete_new_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = subject_state.ensure_state_dir(root)
            subject_state.atomic_write_json(base / "tasks.json", {"tasks": [
                {"id": "T01", "title": "Compile the lab", "checked": True, "notes": ["old lab"]},
                {"id": "T09", "title": "Read Polymorphism", "checked": True},
            ]})
            course = _make_course_map("intro.pdf", "td.pdf", "poly.pdf")
            products = synthesis.synthesize_evidence({"question_bank": [], "assessments": []}, course_map=course)
            plan = synthesis.build_study_plan(products, course_map=course, root=root, write=True)
            tasks = plan["tasks"] + plan["optional_tasks"]
            self.assertNotIn("T01", [t["id"] for t in tasks])
            self.assertEqual(next(t["id"] for t in tasks if t["title"] == "Read Polymorphism"), "T09")
            review_for_publication(root, plan)
            checklist.publish_module_outputs(root, module_name="POO", study_plan=plan, synthesis_products=products)
            for name in ("POO plan.md", "POO plan mobile.txt"):
                text = (root / name).read_text(encoding="utf-8")
                self.assertNotIn("old lab", text)
                self.assertIn("[x] T09", text)
            self.assertIn("old lab", (base / "student-notes.md").read_text(encoding="utf-8"))

    def test_imports_progress_and_notes_before_retiring_owned_legacy_outputs_and_protects_unowned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("Courses/Course 03.pdf", "TD/TD 04.pdf", "Courses/Course 04.pdf"):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"%PDF-1.4\n%%EOF\n")
            orig_course_bytes = (root / "Courses/Course 03.pdf").read_bytes()

            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="POO", phase="legacy")
            subject_state.atomic_write_json(
                state_dir / "student-profile.json",
                {"schema_version": "1.2.0", "module_name": "POO", "subject": "POO", "strategy": "80/20"},
            )

            # Create owned legacy outputs with student progress + notes on both desktop and phone
            legacy_files = {
                "STUDY_PLAN.md": "# POO Legacy Plan\n",
                "STUDY_CHECKLIST.md": (
                    "# POO Checklist\n"
                    "Revision: 1\n\n"
                    "## D1\n\n"
                    "- [x] T01 (25 min) Read Inheritance\n"
                    "  - Note — Remember virtual destructors\n"
                    "- [ ] T02 (30 min) Solve TD 04\n"
                ),
                "STUDY_CHECKLIST_MOBILE.txt": (
                    "POO Checklist\n"
                    "Revision: 1\n\n"
                    "D1\n\n"
                    "[ ] T01 (25 min) Read Inheritance\n"
                    "[x] T02 (30 min) Solve TD 04\n"
                    "  Note: Redo Q2 on paper\n"
                ),
                "STUDY_SOLUTIONS.md": "# Legacy Solutions\n",
                "EXAM_PATTERNS.md": "# Legacy Exam Patterns\n",
            }
            reg = subject_state.ArtifactRegistry(root)
            for fname, content in legacy_files.items():
                fp = root / fname
                fp.write_text(content, encoding="utf-8")
                reg.register(
                    artifact_id=f"legacy-{fname}",
                    kind=fname,
                    revision=1,
                    locator=fname,
                    sha256=subject_state.sha256_file(fp),
                    exposure_rule="public",
                    status="active",
                )

            # Unowned deliverable + unrelated student file must be protected
            unowned_mock = root / "STUDY_MOCK_01.md"
            unowned_mock.write_text("# Student own mock\n", encoding="utf-8")
            unrelated = root / "my-custom-notes.md"
            unrelated.write_text("Keep this untouched\n", encoding="utf-8")

            cm = _make_course_map("Courses/Course 03.pdf", "TD/TD 04.pdf", "Courses/Course 04.pdf")
            reconciled = {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []}
            syn = synthesis.synthesize_evidence(reconciled, course_map=cm, write=False)
            plan = synthesis.build_study_plan(syn, strategy="80/20", course_map=cm, root=root, write=True)

            review_for_publication(root, plan)
            pub1 = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan, synthesis_products=syn
            )
            self.assertTrue(pub1["ok"])
            self.assertEqual(pub1["revision"], 1)
            self.assertEqual(set(pub1["preserved_checked"]), {"T01", "T02"})
            self.assertEqual(set(pub1["retired_outputs"]), set(legacy_files.keys()))
            self.assertIn("STUDY_MOCK_01.md", pub1["protected_unowned_files"])

            # Legacy owned files removed from root, unowned & unrelated & originals untouched
            for fname in legacy_files:
                self.assertFalse((root / fname).exists(), f"{fname} should be retired")
            self.assertEqual(unowned_mock.read_text(encoding="utf-8"), "# Student own mock\n")
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "Keep this untouched\n")
            self.assertEqual((root / "Courses/Course 03.pdf").read_bytes(), orig_course_bytes)

            # Both module outputs contain preserved checkmarks AND preserved notes, with parity
            plan_md = (root / "POO plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "POO plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn("- [x] T01 ", plan_md)
            self.assertIn("- [x] T02 ", plan_md)
            self.assertIn("Remember virtual destructors", plan_md)
            self.assertIn("Redo Q2 on paper", plan_md)
            self.assertIn("[x] T01 ", mobile_txt)
            self.assertIn("[x] T02 ", mobile_txt)
            self.assertIn("Remember virtual destructors", mobile_txt)
            self.assertIn("Redo Q2 on paper", mobile_txt)
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])
            self.assertTrue((state_dir / "student-notes.md").is_file())

            # state.json output_revision updated, and next publish increments revision monotonically
            state_doc = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_doc["output_revision"], 1)
            review_for_publication(root, plan)
            pub2 = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan, synthesis_products=syn
            )
            self.assertEqual(pub2["revision"], 2)
            state_doc2 = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state_doc2["output_revision"], 2)


class TestIncrementalRefreshAndLinkRepair(unittest.TestCase):
    def test_renamed_sources_repair_links_in_module_state_and_outputs_without_reextraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_rel = "Courses/Course 03.pdf"
            td_rel = "TD/TD 04.pdf"
            poly_rel = "Courses/Course 04.pdf"
            exam_rel = "Exams/2023 exam.pdf"
            for rel, body in (
                (course_rel, b"%PDF-1.4\n%course3-unique\n%%EOF\n"),
                (td_rel, b"%PDF-1.4\n%td4-unique\n%%EOF\n"),
                (poly_rel, b"%PDF-1.4\n%course4-unique\n%%EOF\n"),
                (exam_rel, b"%PDF-1.4\n%exam2023-unique\n%%EOF\n"),
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(body)

            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="POO", phase="published")
            subject_state.atomic_write_json(
                state_dir / "student-profile.json",
                {"schema_version": "1.2.0", "module_name": "POO", "subject": "POO", "strategy": "80/20"},
            )
            first_inv = inventory.scan_inventory(root, write=True)

            cm = _make_course_map(course_rel, td_rel, poly_rel)
            cm["topics"][0]["source_id"] = first_inv["files"][course_rel]["source_id"]
            cm["topics"][0]["td_links"][0]["source_id"] = first_inv["files"][td_rel]["source_id"]
            cm["topics"][1]["source_id"] = first_inv["files"][poly_rel]["source_id"]
            subject_state.atomic_write_json(state_dir / "course-map.json", cm)

            reconciled = {
                "assessments": [
                    {
                        "canonical_assessment_id": "ex-2023",
                        "sitting_id": "ex-2023",
                        "year": 2023,
                        "assessment_type": "final",
                        "readability": "readable",
                        "statement_sources": [exam_rel],
                        "source_locator": exam_rel,
                    }
                ],
                "question_bank": [
                    {
                        "canonical_id": "q-2023-ovr",
                        "canonical_assessment_id": "ex-2023",
                        "sitting_id": "ex-2023",
                        "year": 2023,
                        "family_id": "method_overriding",
                        "pattern_label": "Trace method overriding",
                        "topic_ids": ["inheritance"],
                        "prompt": "Trace overridden method call.",
                        "source_locator": exam_rel,
                        "pages": [2, 2],
                        "exercise": "exercise 1",
                        "final_scope": "in_scope",
                    }
                ],
                "exclusions": [],
                "unreadable_sources": [],
            }
            syn = synthesis.synthesize_evidence(reconciled, course_map=cm, root=root, write=True)
            plan = synthesis.build_study_plan(syn, strategy="80/20", course_map=cm, root=root, write=True)
            review_for_publication(root, plan)
            pub = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan, synthesis_products=syn, completed_ids=["T01"]
            )
            self.assertTrue(pub["ok"])

            subject_state.atomic_write_json(state_dir / "student-profile.json", {"strategy": "80/20"})
            self.assertTrue(checklist.verify_module_outputs(root)["ok"])
            # Add a desktop note on T01 before renaming sources
            plan_md_path = root / "POO plan.md"
            md_with_note = plan_md_path.read_text(encoding="utf-8").replace(
                "\n- [ ] T02 ",
                "\n  - Note — Important inheritance rule\n- [ ] T02 ",
                1,
            )
            plan_md_path.write_text(md_with_note, encoding="utf-8")

            nested = {
                ".exam-prep/exams/2023/statement.json": {"statement_sources": [exam_rel]},
                ".exam-prep/courses/03/topics.json": {"locator": course_rel},
            }
            for name, record in nested.items():
                subject_state.atomic_write_json(root / name, record)
            prior = {name: (root / name).read_bytes() for name in (
                *nested,
                ".exam-prep/inventory.json", ".exam-prep/course-map.json", ".exam-prep/student-profile.json",
                ".exam-prep/planning/study-plan.json", ".exam-prep/synthesis/question-bank.json",
                ".exam-prep/progress.json", "POO plan.md", "POO plan mobile.txt", "POO exam patterns.md",
            )}
            # Rename both a course PDF and an exam PDF (content identical)
            new_course_rel = "Courses/Course 03 [Renamed].pdf"
            new_exam_rel = "Exams/2023 Final [Renamed].pdf"
            (root / course_rel).rename(root / new_course_rel)
            (root / exam_rel).rename(root / new_exam_rel)

            state_path = state_dir / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            subject_state.atomic_write_json(state_path, {**state, "execution": "interactive"})
            blocked = subprocess.run(
                [sys.executable, str(ROOT / "scripts/updates.py"), "plan", "--root", str(root)],
                capture_output=True, encoding="utf-8",
            )
            self.assertNotEqual(blocked.returncode, 0)
            self.assertNotIn("Traceback", blocked.stderr)
            failure = json.loads(blocked.stdout)
            self.assertFalse(failure["ok"])
            self.assertIn("adjudicated_plan", failure["failure"])
            for name, body in prior.items():
                self.assertEqual((root / name).read_bytes(), body, name)
            subject_state.atomic_write_json(state_path, state)

            check_path = state_dir / "planning/final-check.json"
            check_record = check_path.read_bytes()
            check_path.unlink()
            with self.assertRaises(ValueError):
                updates.rescan_and_plan(root)
            self.assertEqual((state_dir / "inventory.json").read_bytes(), prior[".exam-prep/inventory.json"])
            check_path.write_bytes(check_record)
            second_inv = inventory.scan_inventory(root, write=True)
            upd_plan = updates.build_update_plan(first_inv, second_inv)
            self.assertEqual(upd_plan["classification"], "lightweight")
            self.assertEqual(upd_plan["sources_to_extract"], [])
            self.assertEqual(upd_plan["required_roles"], [])

            gate = state_dir / "planning/final-check.json"
            check = gate.read_bytes()
            gate.unlink()
            with self.assertRaises(ValueError):
                updates.apply_update_plan(root, upd_plan)
            for name, body in prior.items():
                if name != ".exam-prep/inventory.json":
                    self.assertEqual((root / name).read_bytes(), body, name)
            gate.write_bytes(check)
            applied = updates.apply_update_plan(root, upd_plan)
            self.assertTrue(any(
                all((folder / name).is_file() and (folder / name).read_bytes() == body
                    for name, body in prior.items())
                for folder in (state_dir / "history").iterdir()
            ))
            self.assertEqual(applied["status"], "lightweight_refresh_applied")
            self.assertTrue(applied.get("relinked_module_files"))

            # Verify study-plan.json, course-map.json, synthesis/*.json, AND published outputs all repaired!
            relinked_plan = json.loads((state_dir / "planning" / "study-plan.json").read_text(encoding="utf-8"))
            self.assertEqual(relinked_plan["tasks"][0]["source_locator"], new_course_rel)
            relinked_cm = json.loads((state_dir / "course-map.json").read_text(encoding="utf-8"))
            self.assertEqual(relinked_cm["topics"][0]["locator"], new_course_rel)
            relinked_qb = json.loads((state_dir / "synthesis" / "question-bank.json").read_text(encoding="utf-8"))
            self.assertEqual(relinked_qb["questions"][0]["source_locator"], new_exam_rel)

            # Republished module outputs have valid links to renamed files and preserve T01 checkmark + note
            plan_md = (root / "POO plan.md").read_text(encoding="utf-8")
            mobile_txt = (root / "POO plan mobile.txt").read_text(encoding="utf-8")
            report_md = (root / "POO exam patterns.md").read_text(encoding="utf-8")
            self.assertIn("Course%2003%20%5BRenamed%5D.pdf", plan_md)
            self.assertIn("2023%20Final%20%5BRenamed%5D.pdf", plan_md)
            self.assertIn("2023%20Final%20%5BRenamed%5D.pdf", report_md)
            self.assertIn("- [x] T01 ", plan_md)
            self.assertIn("Important inheritance rule", plan_md)
            self.assertIn("Important inheritance rule", mobile_txt)
            self.assertTrue(markdown_lint.lint_markdown(plan_md, doc_name="POO plan.md", root=root)["ok"])
            self.assertTrue(markdown_lint.lint_markdown(report_md, doc_name="POO exam patterns.md", root=root)["ok"])
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])

            history = state_dir / "history"
            existing = set(history.iterdir())
            (root / new_course_rel).rename(root / course_rel)
            self.assertEqual(updates.rescan_and_plan(root)["status"], "lightweight_refresh_applied")
            snapshot, = set(history.iterdir()) - existing
            for name in nested:
                self.assertEqual((snapshot / name).read_bytes(), prior[name])
            self.assertFalse((snapshot / ".exam-prep/history").exists())
            self.assertEqual((snapshot / "POO plan.md").read_text(encoding="utf-8"), plan_md)
            self.assertEqual(json.loads((snapshot / ".exam-prep/course-map.json").read_text(encoding="utf-8")), relinked_cm)

    def test_refresh_affected_evidence_reuses_unchanged_and_retires_removed_or_changed(self) -> None:
        reconciled = {
            "assessments": [
                {"canonical_assessment_id": "ex-2023", "source_locator": "Exams/2023.pdf", "statement_sources": ["Exams/2023.pdf"]},
                {"canonical_assessment_id": "ex-2024", "source_locator": "Exams/2024.pdf", "statement_sources": ["Exams/2024.pdf"]},
                {"canonical_assessment_id": "ex-2025", "source_locator": "Exams/2025.pdf", "statement_sources": ["Exams/2025.pdf"]},
            ],
            "question_bank": [
                {"canonical_id": "q-2023", "canonical_assessment_id": "ex-2023", "source_locator": "Exams/2023.pdf"},
                {"canonical_id": "q-2024", "canonical_assessment_id": "ex-2024", "source_locator": "Exams/2024.pdf"},
                {"canonical_id": "q-2025", "canonical_assessment_id": "ex-2025", "source_locator": "Exams/2025.pdf"},
            ],
            "exclusions": [],
            "unreadable_sources": ["Exams/2023.pdf"],
        }
        refreshed = updates.refresh_affected_evidence(
            reconciled,
            removed_locators=["Exams/2023.pdf"],
            changed_locators=["Exams/2024.pdf"],
            renamed_map={"Exams/2025.pdf": "Exams/2025 Final.pdf"},
        )
        # Only unchanged (and renamed) 2025 evidence survives; 2023 & 2024 retired for refresh
        self.assertEqual([a["canonical_assessment_id"] for a in refreshed["assessments"]], ["ex-2025"])
        self.assertEqual(refreshed["assessments"][0]["source_locator"], "Exams/2025 Final.pdf")
        self.assertEqual([q["canonical_id"] for q in refreshed["question_bank"]], ["q-2025"])
        self.assertEqual(refreshed["question_bank"][0]["source_locator"], "Exams/2025 Final.pdf")
        self.assertEqual(refreshed["unreadable_sources"], [])

    def test_priority_or_guidance_or_strategy_change_reopens_approvals_and_requires_review(self) -> None:
        for kind in ("exam_guidance", "strategy", "priority_order", "mastered_topics"):
            cls = updates.classify_update([kind])
            self.assertEqual(cls["classification"], "material", kind)
            self.assertTrue(cls["requires_new_draft"], kind)
            self.assertTrue(cls["requires_independent_reviewer"], kind)

    def test_newly_declared_mastered_topic_triggers_material_update_without_rereading_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_rel = "Courses/Course 03.pdf"
            td_rel = "TD/TD 04.pdf"
            poly_rel = "Courses/Course 04.pdf"
            for rel, body in (
                (course_rel, b"%PDF-1.4\n%c3\n%%EOF\n"),
                (td_rel, b"%PDF-1.4\n%td4\n%%EOF\n"),
                (poly_rel, b"%PDF-1.4\n%c4\n%%EOF\n"),
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(body)

            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="POO", phase="published")
            intake.init_approval_gates(root, execution="interactive")
            intake.approve_gate(root, "intake", revision=1)
            intake.approve_gate(root, "adjudicated_plan", revision=1)
            intake.approve_gate(root, "checklists", revision=1)
            profile = {"schema_version": "1.2.0", "module_name": "POO", "subject": "POO"}
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile)
            inv = inventory.scan_inventory(root, write=True)

            cm = _make_course_map(course_rel, td_rel, poly_rel)
            cm["topics"][0]["bridging_exercises"] = [
                {"source_id": "S002", "locator": td_rel, "pages": [1, 1], "exercise": "Warm-up 1", "title": "Basic inheritance warm-up"}
            ]
            subject_state.atomic_write_json(state_dir / "course-map.json", cm)
            cm_bytes = (state_dir / "course-map.json").read_bytes()

            syn = synthesis.synthesize_evidence(
                {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []},
                course_map=cm,
                root=root,
                write=True,
            )
            plan1 = synthesis.build_study_plan(syn, course_map=cm, profile=profile, root=root, write=True)
            inh_read_id = next(t["id"] for t in plan1["tasks"] if t["topic_id"] == "inheritance" and t["kind"] == "read")
            inh_bridge_id = next(t["id"] for t in plan1["tasks"] if t["topic_id"] == "inheritance" and t["kind"] == "bridging")
            poly_read_id = next(t["id"] for t in plan1["tasks"] + plan1["optional_tasks"] if t["topic_id"] == "polymorphism" and t["kind"] == "read")

            review_for_publication(root, plan1)
            checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan1, synthesis_products=syn, completed_ids=[inh_read_id]
            )

            # Student declares polymorphism mastered (unchanged source files, inh_read_id already checked)
            new_profile = dict(profile, mastered_topics=["polymorphism", "inheritance"])
            subject_state.atomic_write_json(state_dir / "student-profile.json", new_profile)

            # Auto-detected by rescan_and_plan comparing profile.mastered_topics vs study-plan.json
            upd = updates.rescan_and_plan(root)
            self.assertEqual(upd["classification"], "material")
            self.assertIn("mastered_topics", upd["change_kinds"])
            self.assertEqual(upd["sources_to_extract"], [])
            self.assertTrue(upd["course_map_preserved"])
            self.assertEqual((state_dir / "course-map.json").read_bytes(), cm_bytes)
            gates = intake.get_gate_status(root)["approvals"]
            self.assertEqual(gates["adjudicated_plan"]["status"], "pending")
            self.assertEqual(gates["checklists"]["status"], "invalidated")

            # Also verify build_update_plan detects newly declared mastered_topics via profile args
            inv_unchanged = inventory.scan_inventory(root, write=False)
            upd_explicit = updates.build_update_plan(
                inv, inv_unchanged, previous_profile=profile, current_profile=new_profile, completed_task_ids=[inh_read_id]
            )
            self.assertEqual(upd_explicit["classification"], "material")
            self.assertEqual(upd_explicit["sources_to_extract"], [])
            self.assertEqual(upd_explicit["completed_tasks_preserved"], [inh_read_id])

            # Rebuild affected sections and republish: checked inh_read_id preserved, unchecked bridge & poly_read skipped
            plan2 = synthesis.build_study_plan(
                syn, course_map=cm, profile=new_profile, previous_plan=plan1, root=root, write=True
            )
            rev = intake.get_gate_status(root)["gate_revision"]
            intake.approve_gate(root, "adjudicated_plan", revision=rev)
            intake.approve_gate(root, "checklists", revision=rev)
            review_for_publication(root, plan2)
            pub2 = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan2, synthesis_products=syn
            )
            plan_md2 = (root / "POO plan.md").read_text(encoding="utf-8")
            self.assertIn(f"- [x] {inh_read_id} ", plan_md2)
            self.assertNotIn(f" {inh_bridge_id} ", plan_md2)
            self.assertNotIn(f" {poly_read_id} ", plan_md2)
            self.assertIn(inh_read_id, pub2["preserved_checked"])


class TestEndToEndIssue25Workflows(unittest.TestCase):
    def test_unchanged_rerun_reuses_settled_answers_and_spawns_zero_agents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, body in (
                ("Courses/Course 03.pdf", b"%PDF-1.4\n%course3\n%%EOF\n"),
                ("TD/TD 04.pdf", b"%PDF-1.4\n%td4\n%%EOF\n"),
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(body)
            unrelated = root / "scratch.txt"
            unrelated.write_text("unrelated\n", encoding="utf-8")

            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="POO", phase="published")
            settled_profile = {
                "schema_version": "1.2.0",
                "module_name": "POO",
                "subject": "POO",
                "strategy": "80/20",
                "execution": "autonomous",
                "output_language": "english",
                "exam_format": "Written 2h",
                "professor_messages": "Focus on inheritance",
                "scope_topics": ["inheritance"],
                "exclusions": [],
                "role_selections": {
                    "material_extractor": {"provider": "alpha", "model_id": "alpha-fast", "effort": "medium"},
                    "exam_analyst": {"provider": "alpha", "model_id": "alpha-fast", "effort": "medium"},
                    "independent_reviewer": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                },
            }
            subject_state.atomic_write_json(state_dir / "student-profile.json", settled_profile)

            # Settled intake answers are reused without re-asking settled keys
            caps = {
                "main_agent": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                "session_inheritance": "guaranteed_with_effort",
                "providers": [
                    {"provider": "alpha", "model_id": "alpha-core", "supported_efforts": ["low", "medium", "high"], "available": True},
                    {"provider": "alpha", "model_id": "alpha-fast", "supported_efforts": ["low", "medium"], "available": True},
                ],
            }
            prompt = intake.build_intake_form(
                settled_profile,
                {"files": {}},
                caps,
                root=root,
            )
            asked_keys = {q["key"] for q in prompt["questions"]}
            for settled_key in ("strategy", "execution", "output_language", "exam_format", "professor_messages"):
                self.assertNotIn(settled_key, asked_keys)

            first_inv = inventory.scan_inventory(root, write=True)
            second_inv = inventory.scan_inventory(root, write=True)
            self.assertTrue(second_inv["unchanged"])

            upd = updates.build_update_plan(first_inv, second_inv)
            self.assertEqual(upd["classification"], "no_change")
            self.assertEqual(upd["sources_to_extract"], [])
            self.assertEqual(upd["required_roles"], [])
            applied = updates.apply_update_plan(root, upd)
            self.assertEqual(applied["status"], "validated_no_new_agent_work")

            host = SimulatedHost(caps, clock=FakeClock())
            dispatches = updates.dispatch_required_roles(host, applied, {})
            self.assertEqual(dispatches, [])
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "unrelated\n")

    def test_adding_first_exam_to_curriculum_only_plan_preserves_course_map_and_progress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_rel = "Courses/Course 03.pdf"
            td_rel = "TD/TD 04.pdf"
            poly_rel = "Courses/Course 04.pdf"
            for rel, body in (
                (course_rel, b"%PDF-1.4\n%c3\n%%EOF\n"),
                (td_rel, b"%PDF-1.4\n%td4\n%%EOF\n"),
                (poly_rel, b"%PDF-1.4\n%c4\n%%EOF\n"),
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(body)
            unrelated = root / "student-journal.txt"
            unrelated.write_text("my private journal\n", encoding="utf-8")

            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="POO", phase="published")
            subject_state.atomic_write_json(
                state_dir / "student-profile.json",
                {"schema_version": "1.2.0", "module_name": "POO", "subject": "POO", "strategy": "80/20"},
            )
            inv1 = inventory.scan_inventory(root, write=True)

            cm = _make_course_map(course_rel, td_rel, poly_rel)
            cm["topics"][0]["source_id"] = inv1["files"][course_rel]["source_id"]
            cm["topics"][0]["td_links"][0]["source_id"] = inv1["files"][td_rel]["source_id"]
            cm["topics"][1]["source_id"] = inv1["files"][poly_rel]["source_id"]
            subject_state.atomic_write_json(state_dir / "course-map.json", cm)
            cm_bytes_before = (state_dir / "course-map.json").read_bytes()

            syn1 = synthesis.synthesize_evidence(
                {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []},
                course_map=cm,
                root=root,
                write=True,
            )
            plan1 = synthesis.build_study_plan(syn1, strategy="80/20", course_map=cm, root=root, write=True)
            review_for_publication(root, plan1)
            pub1 = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan1, synthesis_products=syn1
            )
            self.assertEqual(set(pub1["published_files"]), {"POO plan.md", "POO plan mobile.txt"})
            self.assertFalse((root / "POO exam patterns.md").exists())

            # Student checks T01 and leaves a note before adding the first exam paper
            md1 = (root / "POO plan.md").read_text(encoding="utf-8")
            md1 = md1.replace("- [ ] T01 ", "- [x] T01 ", 1).replace(
                "\n- [ ] T02 ",
                "\n  - Note — Mastered virtual methods\n- [ ] T02 ",
                1,
            )
            (root / "POO plan.md").write_text(md1, encoding="utf-8")

            # Add first past paper
            exam_rel = "Exams/2025 exam.md"
            (root / exam_rel).parent.mkdir(parents=True, exist_ok=True)
            (root / exam_rel).write_text("# 2025 Exam\n\nExercise 1: Trace polymorphic calls.\n", encoding="utf-8")
            inv2 = inventory.scan_inventory(root, write=True)

            upd = updates.build_update_plan(inv1, inv2, completed_task_ids=["T01"])
            self.assertEqual(upd["classification"], "material")
            self.assertIsNotNone(upd["evidence_transition"])
            self.assertEqual([s["locator"] for s in upd["sources_to_extract"]], [exam_rel])
            self.assertIn("fresh_matching_planner", upd["required_roles"])
            self.assertIn("independent_reviewer", upd["required_roles"])

            applied = updates.apply_update_plan(root, upd)
            self.assertTrue(applied["course_map_preserved"])
            self.assertEqual((state_dir / "course-map.json").read_bytes(), cm_bytes_before)

            # Synthesize with first paper, replan with previous_plan, and publish 3 outputs
            reconciled_exam = {
                "assessments": [
                    {
                        "canonical_assessment_id": "ex-2025",
                        "sitting_id": "ex-2025",
                        "year": 2025,
                        "assessment_type": "final",
                        "readability": "readable",
                        "statement_sources": [exam_rel],
                        "source_locator": exam_rel,
                    }
                ],
                "question_bank": [
                    {
                        "canonical_id": "q-2025-poly",
                        "canonical_assessment_id": "ex-2025",
                        "sitting_id": "ex-2025",
                        "year": 2025,
                        "family_id": "dynamic_dispatch",
                        "pattern_label": "Trace dynamic dispatch",
                        "topic_ids": ["polymorphism"],
                        "prompt": "Trace polymorphic calls.",
                        "source_locator": exam_rel,
                        "pages": [2, 2],
                        "exercise": "exercise 1",
                        "final_scope": "in_scope",
                    }
                ],
                "exclusions": [],
                "unreadable_sources": [],
            }
            syn2 = synthesis.synthesize_evidence(reconciled_exam, course_map=cm, root=root, write=True)
            plan2 = synthesis.build_study_plan(
                syn2, strategy="80/20", course_map=cm, previous_plan=plan1, root=root, write=True
            )
            review_for_publication(root, plan2)
            pub2 = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan2, synthesis_products=syn2
            )
            self.assertEqual(
                set(pub2["published_files"]),
                {"POO plan.md", "POO plan mobile.txt", "POO exam patterns.md"},
            )
            self.assertEqual(pub2["revision"], 2)
            self.assertIn("T01", pub2["preserved_checked"])

            plan_md2 = (root / "POO plan.md").read_text(encoding="utf-8")
            mobile_txt2 = (root / "POO plan mobile.txt").read_text(encoding="utf-8")
            self.assertIn("- [x] T01 ", plan_md2)
            self.assertIn("Mastered virtual methods", plan_md2)
            self.assertIn("Mastered virtual methods", mobile_txt2)
            self.assertTrue(checklist.validate_module_parity(plan_md2, mobile_txt2)["ok"])
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "my private journal\n")

    def test_changed_and_removed_papers_refresh_affected_evidence_and_reopen_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_rel = "Courses/Course 03.pdf"
            td_rel = "TD/TD 04.pdf"
            poly_rel = "Courses/Course 04.pdf"
            exam_2023 = "Exams/2023 exam.pdf"
            exam_2024 = "Exams/2024 exam.pdf"
            for rel, body in (
                (course_rel, b"%PDF-1.4\n%c3\n%%EOF\n"),
                (td_rel, b"%PDF-1.4\n%td4\n%%EOF\n"),
                (poly_rel, b"%PDF-1.4\n%c4\n%%EOF\n"),
                (exam_2023, b"%PDF-1.4\n%e2023-v1\n%%EOF\n"),
                (exam_2024, b"%PDF-1.4\n%e2024-v1\n%%EOF\n"),
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(body)

            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="POO", phase="published")
            intake.init_approval_gates(root, execution="interactive")
            intake.approve_gate(root, "intake", revision=1)
            intake.approve_gate(root, "adjudicated_plan", revision=1)
            intake.approve_gate(root, "checklists", revision=1)
            subject_state.atomic_write_json(
                state_dir / "student-profile.json",
                {"schema_version": "1.2.0", "module_name": "POO", "subject": "POO", "strategy": "80/20"},
            )
            inv1 = inventory.scan_inventory(root, write=True)
            cm = _make_course_map(course_rel, td_rel, poly_rel)
            subject_state.atomic_write_json(state_dir / "course-map.json", cm)

            reconciled1 = {
                "assessments": [
                    {
                        "canonical_assessment_id": "ex-2023",
                        "sitting_id": "ex-2023",
                        "year": 2023,
                        "assessment_type": "final",
                        "readability": "readable",
                        "statement_sources": [exam_2023],
                        "source_locator": exam_2023,
                    },
                    {
                        "canonical_assessment_id": "ex-2024",
                        "sitting_id": "ex-2024",
                        "year": 2024,
                        "assessment_type": "final",
                        "readability": "readable",
                        "statement_sources": [exam_2024],
                        "source_locator": exam_2024,
                    },
                ],
                "question_bank": [
                    {
                        "canonical_id": "q-2023-ovr",
                        "canonical_assessment_id": "ex-2023",
                        "sitting_id": "ex-2023",
                        "year": 2023,
                        "family_id": "method_overriding",
                        "pattern_label": "Trace method overriding",
                        "topic_ids": ["inheritance"],
                        "prompt": "Trace overridden method.",
                        "source_locator": exam_2023,
                        "pages": [2, 2],
                        "exercise": "exercise 1",
                        "final_scope": "in_scope",
                    },
                    {
                        "canonical_id": "q-2024-ovr",
                        "canonical_assessment_id": "ex-2024",
                        "sitting_id": "ex-2024",
                        "year": 2024,
                        "family_id": "method_overriding",
                        "pattern_label": "Trace method overriding",
                        "topic_ids": ["inheritance"],
                        "prompt": "Trace overridden method v2.",
                        "source_locator": exam_2024,
                        "pages": [2, 2],
                        "exercise": "exercise 1",
                        "final_scope": "in_scope",
                    },
                ],
                "exclusions": [],
                "unreadable_sources": [],
            }
            syn1 = synthesis.synthesize_evidence(reconciled1, course_map=cm, root=root, write=True)
            plan1 = synthesis.build_study_plan(syn1, strategy="80/20", course_map=cm, root=root, write=True)
            review_for_publication(root, plan1)
            checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan1, synthesis_products=syn1, completed_ids=["T01"]
            )

            # Remove 2023 exam and change 2024 exam; leave course & TD untouched
            (root / exam_2023).unlink()
            (root / exam_2024).write_bytes(b"%PDF-1.4\n%e2024-v2-updated\n%%EOF\n")
            inv2 = inventory.scan_inventory(root, write=True)

            upd = updates.build_update_plan(inv1, inv2, completed_task_ids=["T01"])
            self.assertEqual(upd["classification"], "material")
            self.assertEqual([s["locator"] for s in upd["sources_to_extract"]], [exam_2024])
            self.assertEqual(upd["retire_claims_for"], [exam_2023])

            applied = updates.apply_update_plan(root, upd)
            self.assertIn("adjudicated_plan", applied["approvals_reopened"])
            gate_info = intake.get_gate_status(root)
            gates = gate_info["approvals"]
            self.assertEqual(gates["intake"]["status"], "approved")
            self.assertEqual(gates["adjudicated_plan"]["status"], "pending")
            self.assertEqual(gates["checklists"]["status"], "invalidated")
            self.assertGreater(gate_info["gate_revision"], 1)

            # Refresh affected evidence (retires 2023 & old 2024) then merge newly extracted 2024
            cleaned = updates.refresh_affected_evidence(
                reconciled1,
                removed_locators=upd["retire_claims_for"],
                changed_locators=upd["delta"]["changed"],
            )
            self.assertEqual(cleaned["assessments"], [])
            cleaned["assessments"].append({
                "canonical_assessment_id": "ex-2024-v2",
                "sitting_id": "ex-2024-v2",
                "year": 2024,
                "assessment_type": "final",
                "readability": "readable",
                "statement_sources": [exam_2024],
                "source_locator": exam_2024,
            })
            cleaned["question_bank"].append({
                "canonical_id": "q-2024-v2-ovr",
                "canonical_assessment_id": "ex-2024-v2",
                "sitting_id": "ex-2024-v2",
                "year": 2024,
                "family_id": "method_overriding",
                "pattern_label": "Trace method overriding",
                "topic_ids": ["inheritance"],
                "prompt": "Trace updated overridden method.",
                "source_locator": exam_2024,
                "pages": [3, 3],
                "exercise": "exercise 2",
                "final_scope": "in_scope",
            })
            syn2 = synthesis.synthesize_evidence(cleaned, course_map=cm, root=root, write=True)
            plan2 = synthesis.build_study_plan(
                syn2, strategy="80/20", course_map=cm, previous_plan=plan1, root=root, write=True
            )
            previous = (root / "POO plan.md").read_bytes()
            with self.assertRaises(review_flow.GateBlockedError):
                checklist.publish_module_outputs(root, module_name="POO", study_plan=plan2, synthesis_products=syn2)
            self.assertEqual((root / "POO plan.md").read_bytes(), previous)
            revision = intake.get_gate_status(root)["gate_revision"]
            intake.approve_gate(root, "adjudicated_plan", revision=revision)
            intake.approve_gate(root, "checklists", revision=revision)
            review_for_publication(root, plan2)
            pub2 = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan2, synthesis_products=syn2
            )
            self.assertIn("T01", pub2["preserved_checked"])
            plan_md2 = (root / "POO plan.md").read_text(encoding="utf-8")
            report_md2 = (root / "POO exam patterns.md").read_text(encoding="utf-8")
            self.assertIn("1/1", plan_md2)
            self.assertNotIn("2023%20exam.pdf", report_md2)
            self.assertIn("- [x] T01 ", plan_md2)

            # Removing ALL remaining papers transitions cleanly to 2 outputs and retires owned exam patterns report
            (root / exam_2024).unlink()
            inv3 = inventory.scan_inventory(root, write=True)
            upd3 = updates.build_update_plan(inv2, inv3, completed_task_ids=["T01"])
            self.assertEqual(upd3["retire_claims_for"], [exam_2024])
            cleaned_empty = updates.refresh_affected_evidence(cleaned, removed_locators=[exam_2024])
            syn3 = synthesis.synthesize_evidence(cleaned_empty, course_map=cm, root=root, write=True)
            plan3 = synthesis.build_study_plan(
                syn3, strategy="80/20", course_map=cm, previous_plan=plan2, root=root, write=True
            )
            review_for_publication(root, plan3)
            pub3 = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan3, synthesis_products=syn3
            )
            self.assertEqual(set(pub3["published_files"]), {"POO plan.md", "POO plan mobile.txt"})
            self.assertIn("POO exam patterns.md", pub3["retired_outputs"])
            self.assertFalse((root / "POO exam patterns.md").exists())
            self.assertIn("- [x] T01 ", (root / "POO plan.md").read_text(encoding="utf-8"))

    def test_priority_change_reopens_review_reorders_topics_and_preserves_progress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_rel = "Courses/Course 03.pdf"
            td_rel = "TD/TD 04.pdf"
            poly_rel = "Courses/Course 04.pdf"
            for rel, body in (
                (course_rel, b"%PDF-1.4\n%c3\n%%EOF\n"),
                (td_rel, b"%PDF-1.4\n%td4\n%%EOF\n"),
                (poly_rel, b"%PDF-1.4\n%c4\n%%EOF\n"),
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(body)

            state_dir = subject_state.ensure_state_dir(root)
            subject_state.StateManifest(root).init(subject_name="POO", phase="published")
            intake.init_approval_gates(root, execution="interactive")
            intake.approve_gate(root, "intake", revision=1)
            intake.approve_gate(root, "adjudicated_plan", revision=1)
            intake.approve_gate(root, "checklists", revision=1)
            subject_state.atomic_write_json(
                state_dir / "student-profile.json",
                {"schema_version": "1.2.0", "module_name": "POO", "subject": "POO", "strategy": "80/20"},
            )
            inv = inventory.scan_inventory(root, write=True)
            cm = _make_course_map(course_rel, td_rel, poly_rel)
            reconciled = {"assessments": [], "question_bank": [], "exclusions": [], "unreadable_sources": []}
            syn = synthesis.synthesize_evidence(reconciled, course_map=cm, root=root, write=True)
            plan1 = synthesis.build_study_plan(syn, strategy="80/20", course_map=cm, root=root, write=True)
            review_for_publication(root, plan1)
            checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan1, synthesis_products=syn, completed_ids=["T01"]
            )

            # Guidance changes priorities (emphasizes polymorphism!) -> material replan + review
            upd = updates.build_update_plan(inv, inv, changes=["exam_guidance"], completed_task_ids=["T01"])
            self.assertEqual(upd["classification"], "material")
            self.assertIn("fresh_matching_planner", upd["required_roles"])
            self.assertIn("independent_reviewer", upd["required_roles"])
            applied = updates.apply_update_plan(root, upd)
            self.assertEqual(applied["status"], "material_replanning_required")
            gates = intake.get_gate_status(root)["approvals"]
            self.assertEqual(gates["adjudicated_plan"]["status"], "pending")
            self.assertEqual(gates["checklists"]["status"], "invalidated")

            new_guidance = {"emphasized_topics": ["polymorphism"], "excluded_topics": []}
            plan2 = synthesis.build_study_plan(
                syn,
                strategy="80/20",
                course_map=cm,
                exam_guidance=new_guidance,
                previous_plan=plan1,
                root=root,
                write=True,
            )
            revision = intake.get_gate_status(root)["gate_revision"]
            intake.approve_gate(root, "adjudicated_plan", revision=revision)
            intake.approve_gate(root, "checklists", revision=revision)
            review_for_publication(root, plan2)
            pub2 = checklist.publish_module_outputs(
                root, module_name="POO", study_plan=plan2, synthesis_products=syn, exam_guidance=new_guidance
            )
            self.assertIn("T01", pub2["preserved_checked"])
            plan_md2 = (root / "POO plan.md").read_text(encoding="utf-8")
            self.assertIn("- [x] T01 ", plan_md2)
            self.assertTrue(checklist.validate_module_parity(plan_md2, (root / "POO plan mobile.txt").read_text(encoding="utf-8"))["ok"])


if __name__ == "__main__":
    unittest.main()
