"""Tests for disjoint targeted reading tasks, verbatim labels, justifications, and reading_minimality review (#37)."""
from __future__ import annotations

import copy
import io
from contextlib import redirect_stdout
import json
import tempfile
import unittest
from pathlib import Path

from scripts import checklist, curriculum, progress, review_flow, subject_state, synthesis
from tests.publication_fixture import review_for_publication


def _make_disjoint_fixture(root: Path, *, reverse_passages: bool = False) -> tuple[dict, dict, dict]:
    course_01 = "Courses/Course 01 [Binary].pdf"
    course_02 = "Courses/Course 02.pdf"
    td_01 = "TD/TD 01 [Bases].pdf"
    exam_2024 = "Exams/2024 exam.pdf"
    for rel in (course_01, course_02, td_01, exam_2024):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1.4\n%%EOF\n")

    passages = [
        {
            "passage_id": "bin-conv",
            "source_id": "C01",
            "locator": course_01,
            "pages": [9, 12],
            "section_heading": "Binary conversion",
            "justification": {
                "without_it": "SENTINEL_BIN_CONV_RATIONALE: base-2 division steps are required before TD 01 Ex 1.",
            },
        },
        {
            "passage_id": "twos-comp",
            "source_id": "C01",
            "locator": course_01,
            "pages": [18, 20],
            "worked_example": "Worked Example 2.4: Two's complement",
            "justification": {
                "without_it": "SENTINEL_TWOS_COMP_RATIONALE: signed subtraction steps are required before exam Q1b.",
            },
        },
        {
            "passage_id": "overflow-rule",
            "source_id": "C02",
            "locator": course_02,
            "pages": [3, 4],
            "passage_title": "Signed overflow check",
            "justification": {
                "without_it": "SENTINEL_OVERFLOW_RATIONALE: overflow bit rule prevents wrong answers in Q1b.",
            },
        },
    ]
    if reverse_passages:
        passages = list(reversed(passages))

    course_map = {
        "schema_version": "1.2.0",
        "topics": [
            {
                "topic_id": "binary_rep",
                "title": "Binary representation",
                "source_id": "C01",
                "locator": course_01,
                "pages": [9, 20],
                "passages": passages,
                "prerequisites": [],
                "emphasized": True,
                "td_links": [
                    {
                        "td_id": "td01-ex1",
                        "source_id": "TD01",
                        "locator": td_01,
                        "pages": [1, 2],
                        "exercise": "Exercise 1: Base conversions",
                        "subpart": "parts (a)–(c)",
                    }
                ],
            }
        ],
    }

    reconciled = {
        "assessments": [
            {
                "canonical_assessment_id": "ex-2024",
                "sitting_id": "ex-2024",
                "year": 2024,
                "assessment_type": "final",
                "instructor": "Prof A",
                "syllabus_period": "2023-2025",
                "readability": "readable",
                "statement_sources": [exam_2024],
                "source_locator": exam_2024,
            },
            {
                "canonical_assessment_id": "ex-2023",
                "sitting_id": "ex-2023",
                "year": 2023,
                "assessment_type": "final",
                "instructor": "Prof A",
                "syllabus_period": "2023-2025",
                "readability": "readable",
                "statement_sources": [exam_2024],
                "source_locator": exam_2024,
            },
        ],
        "question_bank": [
            {
                "canonical_id": "q-2024-1b",
                "canonical_assessment_id": "ex-2024",
                "sitting_id": "ex-2024",
                "year": 2024,
                "family_id": "signed_arith",
                "pattern_label": "Signed arithmetic",
                "topic_ids": ["binary_rep"],
                "prompt": "Compute 8-bit two's complement sum and flag overflow.",
                "action": "compute",
                "technique": "two's complement",
                "variant_id": "overflow",
                "constraints": [],
                "source_locator": exam_2024,
                "pages": [2, 2],
                "exercise": "Exercise 1",
                "subpart": "part (b)",
                "final_scope": "in_scope",
            },
            {
                "canonical_id": "q-2023-1a",
                "canonical_assessment_id": "ex-2023",
                "sitting_id": "ex-2023",
                "year": 2023,
                "family_id": "signed_arith",
                "pattern_label": "Signed arithmetic",
                "topic_ids": ["binary_rep"],
                "prompt": "Convert decimal values to 8-bit two's complement.",
                "action": "convert",
                "technique": "two's complement",
                "variant_id": "overflow",
                "constraints": [],
                "source_locator": exam_2024,
                "pages": [1, 1],
                "exercise": "Exercise 1",
                "subpart": "part (a)",
                "final_scope": "in_scope",
            },
        ],
        "exclusions": [],
        "unreadable_sources": [],
    }
    products = synthesis.synthesize_evidence(reconciled, course_map=course_map, write=False)
    profile = {"module_name": "Architecture", "output_language": "english"}
    return course_map, products, profile


class TestDisjointReadingPassagesAndKeys(unittest.TestCase):
    def test_reconciled_passages_reach_planner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course, products, profile = _make_disjoint_fixture(root)
            topic = course["topics"][0]
            first, second, third = topic["passages"]
            partial = {k: v for k, v in second.items() if k != "justification"}
            chunks = [
                {"topics": [dict(topic, passages=[first, partial])]},
                {"topics": [dict(topic, passages=[second, third], missing_foundations=["place value"])]},
            ]
            reconciled = curriculum.reconcile_material_findings(root, material_chunks=chunks)
            plan = synthesis.build_study_plan(products, course_map=reconciled, profile=profile)
            reads = [t for t in plan["tasks"] if t["kind"] == "read"]
            self.assertEqual([t["pages"] for t in reads], [[9, 12], [18, 20], [3, 4]])
            self.assertEqual([t["justification"]["without_it"] for t in reads],
                             [p["justification"]["without_it"] for p in topic["passages"]])
            self.assertTrue(any(t.get("missing_foundations") for t in plan["tasks"]))

    def test_task_identity_key_distinguishes_passages_and_keeps_legacy_form(self) -> None:
        self.assertEqual(
            synthesis.task_identity_key({"kind": "read", "topic_id": "Binary"}),
            "read:binary",
        )
        k_span1 = synthesis.task_identity_key(
            {"kind": "read", "topic_id": "binary", "source_id": "C01", "pages": [9, 12]}
        )
        k_span2 = synthesis.task_identity_key(
            {"kind": "read", "topic_id": "binary", "source_id": "C01", "pages": [18, 20]}
        )
        k_other_src = synthesis.task_identity_key(
            {"kind": "read", "topic_id": "binary", "source_id": "C02", "pages": [9, 12]}
        )
        k_pid1 = synthesis.task_identity_key(
            {"kind": "read", "topic_id": "binary", "source_id": "C01", "pages": [9, 9], "passage_id": "def-1"}
        )
        k_pid2 = synthesis.task_identity_key(
            {"kind": "read", "topic_id": "binary", "source_id": "C01", "pages": [9, 9], "passage_id": "we-1"}
        )
        k_lbl1 = synthesis.task_identity_key(
            {"kind": "read", "topic_id": "binary", "source_id": "C01", "pages": [9, 9], "passage_label": "Definition 2.1"}
        )
        k_lbl2 = synthesis.task_identity_key(
            {"kind": "read", "topic_id": "binary", "source_id": "C01", "pages": [9, 9], "passage_label": "Worked Example 2.1"}
        )
        keys = [k_span1, k_span2, k_other_src, k_pid1, k_pid2, k_lbl1, k_lbl2]
        self.assertEqual(len(set(keys)), len(keys), keys)
        self.assertNotIn("read:binary", keys)

    def test_topic_emits_separate_disjoint_reading_tasks_with_stable_ids_and_pdf_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_disjoint_fixture(root)
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile)
            reads = [t for t in plan["tasks"] if t["kind"] == "read"]
            self.assertEqual(len(reads), 3)
            self.assertEqual(len({t["id"] for t in reads}), 3)
            self.assertEqual(len({t["task_key"] for t in reads}), 3)

            # Reordering passages preserves exact task IDs via passage-aware task_key.
            rev_course_map, _, _ = _make_disjoint_fixture(root, reverse_passages=True)
            rebuilt = synthesis.build_study_plan(
                products,
                course_map=rev_course_map,
                profile=profile,
                previous_plan=copy.deepcopy(plan),
            )
            old_map = {t["task_key"]: t["id"] for t in reads}
            new_reads = [t for t in rebuilt["tasks"] if t["kind"] == "read"]
            new_map = {t["task_key"]: t["id"] for t in new_reads}
            self.assertEqual(new_map, old_map)

            outputs, _ = checklist.render_module_outputs(
                module_name="Architecture",
                study_plan=plan,
                synthesis_products=products,
                root=root,
            )
            plan_md = outputs["Architecture plan.md"]
            mobile_txt = outputs["Architecture plan mobile.txt"]
            for target_frag in ("#page=9", "#page=18", "#page=3"):
                self.assertIn(target_frag, plan_md)
            for t in reads:
                self.assertIn(f"- [ ] {t['id']} ", plan_md)
                self.assertIn(f"[ ] {t['id']} ", mobile_txt)


class TestLegacyReadIdentityCompatibility(unittest.TestCase):
    def test_single_reading_upgrade_preserves_legacy_read_id_and_checked_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_disjoint_fixture(root)
            single_cm = copy.deepcopy(course_map)
            single_cm["topics"][0].pop("passages")

            prev_plan = {
                "schema_version": "1.2.0",
                "planning_mode": "simplified",
                "tasks": [
                    {
                        "id": "T07",
                        "task_key": "read:binary_rep",
                        "kind": "read",
                        "section": "core",
                        "topic_id": "binary_rep",
                        "title": "Read Binary representation",
                        "source_id": "C01",
                        "source_locator": "Courses/Course 01 [Binary].pdf",
                        "pages": [9, 20],
                    }
                ],
                "optional_tasks": [],
                "task_id_map": {"read:binary_rep": "T07"},
            }
            base = subject_state.ensure_state_dir(root)
            progress.save_progress(
                base,
                {
                    "schema_version": subject_state.SCHEMA_VERSION,
                    "exported_revision": 1,
                    "exported_checked": ["T07"],
                    "undo_revisions": {},
                    "undo_history": [],
                    "notes": {},
                    "conflicts": [],
                    "attempt_history": [],
                    "task_id_map": {"read:binary_rep": "T07"},
                },
            )
            rebuilt = synthesis.build_study_plan(
                products,
                course_map=single_cm,
                profile=profile,
                previous_plan=prev_plan,
                root=root,
            )
            read_task = next(t for t in rebuilt["tasks"] if t["kind"] == "read")
            self.assertEqual(read_task["id"], "T07")
            self.assertEqual(rebuilt["task_id_map"]["read:binary_rep"], "T07")
            self.assertEqual(rebuilt["task_id_map"][read_task["task_key"]], "T07")

            from tests.publication_fixture import seed_legacy_study_plan

            seed_legacy_study_plan(root, prev_plan)
            review_for_publication(root, rebuilt)
            pub = checklist.publish_module_outputs(
                root,
                module_name="Architecture",
                study_plan=rebuilt,
                synthesis_products=products,
            )
            self.assertIn("T07", pub["preserved_checked"])
            self.assertIn("- [x] T07 ", (root / "Architecture plan.md").read_text(encoding="utf-8"))

            # Direct match_legacy_tasks matches 1:1 read task unambiguously
            self.assertEqual(
                progress.match_legacy_tasks({"T07": {"read:binary_rep"}}, [read_task]),
                {read_task["task_key"]: "T07"},
            )

    def test_expanding_legacy_read_preserves_exact_match_and_splitting_does_not_misassign(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_disjoint_fixture(root)
            prev_plan = {
                "schema_version": "1.2.0",
                "planning_mode": "simplified",
                "tasks": [
                    {
                        "id": "T07",
                        "task_key": "read:binary_rep",
                        "kind": "read",
                        "section": "core",
                        "topic_id": "binary_rep",
                        "title": "Read Binary representation",
                        "source_id": "C01",
                        "source_locator": "Courses/Course 01 [Binary].pdf",
                        "pages": [9, 20],
                    }
                ],
                "optional_tasks": [],
                "task_id_map": {"read:binary_rep": "T07"},
            }

            # Expanding by adding a second disjoint passage keeps T07 on the exact matching C01 [9, 20] passage.
            expanded_cm = copy.deepcopy(course_map)
            expanded_cm["topics"][0]["passages"] = [
                {
                    "passage_id": "full-bin",
                    "source_id": "C01",
                    "locator": "Courses/Course 01 [Binary].pdf",
                    "pages": [9, 20],
                    "section_heading": "Binary representation",
                },
                {
                    "passage_id": "overflow-rule",
                    "source_id": "C02",
                    "locator": "Courses/Course 02.pdf",
                    "pages": [3, 4],
                    "passage_title": "Signed overflow check",
                },
            ]
            expanded = synthesis.build_study_plan(
                products, course_map=expanded_cm, profile=profile, previous_plan=prev_plan
            )
            exp_reads = [t for t in expanded["tasks"] if t["kind"] == "read"]
            by_pid = {t["passage_id"]: t["id"] for t in exp_reads}
            self.assertEqual(by_pid["full-bin"], "T07")
            self.assertNotEqual(by_pid["overflow-rule"], "T07")

            # Splitting [9, 20] into narrower [9, 12] and [18, 20] must not falsely assign T07 to either half.
            split_plan = synthesis.build_study_plan(
                products, course_map=course_map, profile=profile, previous_plan=prev_plan
            )
            split_reads = [t for t in split_plan["tasks"] if t["kind"] == "read"]
            self.assertEqual(len(split_reads), 3)
            self.assertNotIn("T07", {t["id"] for t in split_reads})
            self.assertEqual(
                progress.match_legacy_tasks({"T07": {"read:binary_rep"}}, split_reads),
                {},
            )


class TestVerbatimReadingAndPracticeLabels(unittest.TestCase):
    def test_reading_td_tp_and_exam_rows_render_verbatim_labels_on_desktop_and_mobile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_disjoint_fixture(root)
            # Also add a verbatim exercise label distinct from exercise ID on TD link.
            course_map["topics"][0]["td_links"][0]["label"] = "Conversion binaire [ABR]"
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile)
            outputs, _ = checklist.render_module_outputs(
                module_name="Architecture",
                study_plan=plan,
                synthesis_products=products,
                root=root,
            )
            plan_md = outputs["Architecture plan.md"]
            mobile_txt = outputs["Architecture plan mobile.txt"]

            # Disjoint reading rows carry verbatim heading / worked example / passage title after page range on desktop,
            # and split across task head, intact path line, and locator line on mobile (#38).
            expected_read_tails = (
                "pp. 9–12, Binary conversion",
                "pp. 18–20, Worked Example 2.4: Two's complement",
                "pp. 3–4, Signed overflow check",
            )
            for tail in expected_read_tails:
                self.assertIn(tail, plan_md)
            mob_norm = " ".join(mobile_txt.split())
            for expected_mob in (
                "[ ] T01 Read — Binary conversion\n  Courses/Course 01 [Binary].pdf · pp. 9–12",
                "[ ] T02 Read — Worked Example 2.4: Two's\n    complement\n  Courses/Course 01 [Binary].pdf · pp. 18–20",
                "[ ] T03 Read — Signed overflow check\n  Courses/Course 02.pdf · pp. 3–4",
            ):
                self.assertIn(expected_mob, mobile_txt)

            # TD/TP row preserves verbatim exercise, subpart, exercise_label, and topic label.
            for expected in (
                "Exercise 1: Base conversions",
                "parts (a)–(c)",
                "Conversion binaire [ABR]",
                "Binary representation",
            ):
                self.assertIn(expected, plan_md)
                self.assertIn(expected, mob_norm)

            # Exam practice row preserves verbatim exercise, subpart, and family label while omitting redundant enclosing topic (#42).
            exam_lines_md = [ln for ln in plan_md.splitlines() if "2024 exam" in ln]
            self.assertEqual(len(exam_lines_md), 1, plan_md)
            for expected in ("2024 exam.pdf", "Exercise 1", "part (b)", "Signed arithmetic"):
                self.assertIn(expected, exam_lines_md[0])
            self.assertNotIn("Binary representation", exam_lines_md[0])

            mob_blocks = [b for b in mobile_txt.split("\n\n") if "Exams/2024 exam.pdf" in b]
            self.assertEqual(len(mob_blocks), 1, mobile_txt)
            exam_block_norm = " ".join(mob_blocks[0].split())
            for expected in ("Exercise 1", "part (b)", "Signed arithmetic"):
                self.assertIn(expected, exam_block_norm)
            self.assertNotIn("Binary representation", exam_block_norm)

            # Single-reading legacy topic also shows verbatim section_heading / title on desktop and mobile.
            single_cm = copy.deepcopy(course_map)
            single_cm["topics"][0].pop("passages")
            single_cm["topics"][0]["section_heading"] = "Section 2.1 — Représentation binaire"
            single_plan = synthesis.build_study_plan(products, course_map=single_cm, profile=profile)
            single_out, _ = checklist.render_module_outputs(
                module_name="Architecture",
                study_plan=single_plan,
                synthesis_products=products,
                root=root,
            )
            self.assertIn("pp. 9–20, Section 2.1 — Représentation binaire", single_out["Architecture plan.md"])
            single_mob_norm = " ".join(single_out["Architecture plan mobile.txt"].split())
            self.assertIn("Section 2.1 — Représentation binaire", single_mob_norm)
            self.assertIn("pp. 9–20", single_mob_norm)

            # Parity & lint remain green.
            self.assertTrue(checklist.validate_module_parity(plan_md, mobile_txt)["ok"])


class TestPrivateReadingJustifications(unittest.TestCase):
    def test_justifications_persist_in_private_planning_json_and_never_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_disjoint_fixture(root)
            # Supply explicit needed_by_task_ids on passage 0, omit on passages 1 & 2 to test auto-derivation.
            course_map["topics"][0]["passages"][0]["justification"]["needed_by_task_ids"] = ["T04"]
            plan = synthesis.build_study_plan(
                products,
                course_map=course_map,
                profile=profile,
                root=root,
                write=True,
            )
            on_disk = json.loads((root / ".exam-prep/planning/study-plan.json").read_text(encoding="utf-8"))
            reads = [t for t in on_disk["tasks"] if t["kind"] == "read"]
            practice_ids = [t["id"] for t in on_disk["tasks"] if t["kind"] in {"td_tp", "exam_practice"}]
            self.assertEqual(len(reads), 3)
            self.assertTrue(practice_ids)

            just_map = on_disk["reading_justifications"]
            self.assertEqual(set(just_map.keys()), {t["id"] for t in reads})
            for rt in reads:
                self.assertEqual(rt["justification"], just_map[rt["id"]])
                self.assertIsInstance(rt["justification"]["needed_by_task_ids"], list)
                self.assertTrue(rt["justification"]["needed_by_task_ids"])
                self.assertIsInstance(rt["justification"]["without_it"], str)
                self.assertTrue(rt["justification"]["without_it"].strip())

            # Explicit override preserved; omitted ones derived from actual dependent task IDs.
            by_pid = {t["passage_id"]: t for t in reads}
            self.assertEqual(by_pid["bin-conv"]["justification"]["needed_by_task_ids"], ["T04"])
            self.assertIn("SENTINEL_BIN_CONV_RATIONALE", by_pid["bin-conv"]["justification"]["without_it"])
            self.assertEqual(by_pid["twos-comp"]["justification"]["needed_by_task_ids"], practice_ids)
            self.assertEqual(by_pid["overflow-rule"]["justification"]["needed_by_task_ids"], practice_ids)

            # Publish and assert zero leakage across all student-facing deliverables.
            review_for_publication(root, plan)
            pub = checklist.publish_module_outputs(
                root,
                module_name="Architecture",
                study_plan=plan,
                synthesis_products=products,
            )
            for fname in pub["published_files"]:
                body = (root / fname).read_text(encoding="utf-8")
                self.assertNotIn("needed_by_task_ids", body)
                self.assertNotIn("without_it", body)
                for sentinel in (
                    "SENTINEL_BIN_CONV_RATIONALE",
                    "SENTINEL_TWOS_COMP_RATIONALE",
                    "SENTINEL_OVERFLOW_RATIONALE",
                ):
                    self.assertNotIn(sentinel, body)

            # Leaking a private rationale into student-facing text is blocked by render_module_outputs.
            leaked_plan = copy.deepcopy(plan)
            leaked_plan["tasks"][0]["passage_label"] = by_pid["bin-conv"]["justification"]["without_it"]
            with self.assertRaisesRegex(ValueError, "justification"):
                checklist.render_module_outputs(
                    module_name="Architecture",
                    study_plan=leaked_plan,
                    synthesis_products=products,
                    root=root,
                )

            # Literal private field names are blocked in validate_module_parity.
            outputs, _ = checklist.render_module_outputs(
                module_name="Architecture",
                study_plan=plan,
                synthesis_products=products,
                root=root,
            )
            bad_parity = checklist.validate_module_parity(
                outputs["Architecture plan.md"] + "\nwithout_it: secret\n",
                outputs["Architecture plan mobile.txt"],
            )
            self.assertFalse(bad_parity["ok"])
            self.assertTrue(any("justification" in v.lower() for v in bad_parity["violations"]))

    def test_missing_without_it_and_prereq_only_topic_derive_justification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_disjoint_fixture(root)
            # Strip explicit justification and add a prerequisite-only topic with its own passage.
            course_map["topics"][0]["passages"] = [
                {
                    "passage_id": "bin-conv",
                    "source_id": "C01",
                    "locator": "Courses/Course 01 [Binary].pdf",
                    "pages": [9, 12],
                    "section_heading": "Binary conversion",
                }
            ]
            course_map["topics"][0]["prerequisites"] = ["num_basics"]
            course_map["topics"].append(
                {
                    "topic_id": "num_basics",
                    "title": "Number bases",
                    "source_id": "C01",
                    "locator": "Courses/Course 01 [Binary].pdf",
                    "pages": [1, 3],
                    "prerequisites": [],
                    "td_links": [],
                }
            )
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile)
            reads = {t["topic_id"]: t for t in plan["tasks"] if t["kind"] == "read"}
            self.assertIn("num_basics", reads)
            self.assertIn("binary_rep", reads)
            # Prerequisite-only topic points to dependent topic tasks; neither leaks into published output.
            nb_just = reads["num_basics"]["justification"]
            self.assertTrue(nb_just["needed_by_task_ids"])
            self.assertIn(reads["binary_rep"]["id"], nb_just["needed_by_task_ids"])
            self.assertFalse(nb_just["without_it"])
            self.assertTrue(nb_just["requires_resolution"])
            self.assertEqual(plan["reading_justifications"][reads["num_basics"]["id"]], nb_just)


class TestReadingMinimalityReviewFlow(unittest.TestCase):
    def test_incomplete_passage_evidence_blocks_approval_even_with_audit(self) -> None:
        from tests.publication_fixture import READING_AUDIT
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cm, products, profile = _make_disjoint_fixture(root)
            review = {"findings": [], "checked_evidence": [{"target": "T01", "check": "Checked division steps"}],
                      "reading_minimality_audit": READING_AUDIT}
            for bad in ({}, {"without_it": "Required by T04 to teach the steps in Binary conversion before attempting dependent tasks."},
                        {"without_it": "Cannot perform division by two", "needed_by_task_ids": []},
                        {"without_it": "Cannot perform division by two", "needed_by_task_ids": ["T99"]}):
                with self.subTest(bad=bad):
                    cm["topics"][0]["passages"][0]["justification"] = bad
                    plan = synthesis.build_study_plan(products, course_map=cm, profile=profile, root=root, write=True)
                    self.assertTrue(plan["reading_justifications"]["T01"]["requires_resolution"])
                    with self.assertRaisesRegex(review_flow.ReviewerValidationError, "T01"):
                        review_flow.record_adjudication(root, review_output=review, decisions=[], draft=plan)

    def test_stale_topic_copy_cannot_hide_invalid_flat_reading(self) -> None:
        from tests.publication_fixture import READING_AUDIT
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cm, products, profile = _make_disjoint_fixture(root)
            synthesis.build_study_plan(products, course_map=cm, profile=profile, root=root, write=True)
            plan = json.loads((root / ".exam-prep/planning/study-plan.json").read_text(encoding="utf-8"))
            plan["tasks"][0]["justification"]["needed_by_task_ids"] = []
            review = {"findings": [], "checked_evidence": [{"target": "T01", "check": "Checked division steps"}],
                      "reading_minimality_audit": READING_AUDIT}
            result = review_flow.validate_reviewer_output(review, draft=plan)
            self.assertFalse(result["clean_review"])
            self.assertIn("T01", " ".join(result["errors"]))

    def test_cli_and_adjudication_require_all_checks_for_saved_readings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cm, products, profile = _make_disjoint_fixture(root)
            plan = synthesis.build_study_plan(products, course_map=cm, profile=profile, root=root, write=True)
            review = {"findings": [], "checked_evidence": [{"target": "T01", "check": "Checked division steps"}]}
            def validate(*options):
                with redirect_stdout(io.StringIO()) as stdout:
                    code = review_flow.main(["validate-review", "--root", tmp, "--json", *options,
                                             "--review", json.dumps(review)])
                return code, json.loads(stdout.getvalue())

            code, result = validate("--budget-free")
            self.assertEqual(code, 1)
            self.assertFalse(result["clean_review"])
            self.assertEqual(len(result["missing_reading_minimality_checks"]), 3)
            with self.assertRaisesRegex(review_flow.ReviewerValidationError, "audits"):
                review_flow.record_adjudication(root, review_output=review, decisions=[], draft={"study_plan": plan})
            review["reading_minimality_audit"] = {"shorten_passage": "T01 needs both division examples"}
            self.assertEqual(validate("--draft", json.dumps(plan))[0], 1)
            with self.assertRaisesRegex(review_flow.ReviewerValidationError, "audits"):
                review_flow.record_adjudication(root, review_output=review, decisions=[], budget_free=True)

            # A bundle can carry simplified mode even if the supplied draft omitted it.
            bundle = {"planning_mode": "simplified", "draft": {"tasks": [{"kind": "read", "id": "T01"}]}}
            subject_state.atomic_write_json(root / ".exam-prep/planning/reviewer-bundle.json", bundle)
            self.assertEqual(validate()[0], 1)
            from tests.publication_fixture import FIVE_AUDITS
            no_reads = {"planning_mode": "simplified", "tasks": [{"kind": "td_tp", "id": "T01"}]}
            del review["reading_minimality_audit"]
            review["audits"] = FIVE_AUDITS
            self.assertEqual(validate("--draft", json.dumps(no_reads))[0], 0)

    def test_end_to_end_reviewer_bundle_includes_justifications_and_reading_minimality(self) -> None:
        from tests.test_intake import make_base_capabilities

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_disjoint_fixture(root)
            plan = synthesis.build_study_plan(
                products,
                course_map=course_map,
                profile=profile,
                root=root,
                write=True,
            )
            brief = synthesis.build_planner_brief(
                products,
                profile=profile,
                study_plan=plan,
                root=root,
                write=True,
            )
            caps = make_base_capabilities()
            dispatch = review_flow.prepare_planner_dispatch(root, brief=brief, capabilities=caps, write=True)
            draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": plan,
                "omissions": [],
                "tradeoffs": ["Three disjoint reading passages avoid intervening irrelevant pages."],
            }
            manifest = subject_state.StateManifest(root)
            st = manifest.load() if manifest.exists() else {"execution": "interactive", "approvals": {}}
            st.setdefault("approvals", {})["draft"] = {"revision": 1, "status": "approved", "note": "ok"}
            manifest.save(st)

            bundle = review_flow.prepare_reviewer_bundle(
                root,
                draft=draft,
                student_requirements=profile,
                course_map=course_map,
                evidence_products=products,
                raw_subparts=[],
                planner_context_id=dispatch["context_id"],
                simplified_planning=True,
                write=True,
            )
            areas = bundle["review_instructions"]["challenge_areas"]
            self.assertIn("reading_minimality", areas)
            self.assertNotIn("strategy_fit", areas)
            self.assertIn("strategy_fit", review_flow.CHALLENGE_AREAS)

            rm_audit = bundle["review_instructions"]["reading_minimality_audit"]
            self.assertTrue(rm_audit["enabled"])
            self.assertEqual(
                set(rm_audit["required_checks"]),
                {"shorten_passage", "remove_unneeded_reading", "replace_with_tighter_passage"},
            )

            reads = [t for t in plan["tasks"] if t["kind"] == "read"]
            bundle_just = bundle["reading_justifications"]
            self.assertEqual(set(bundle_just.keys()), {t["id"] for t in reads})
            for rt in reads:
                entry = bundle_just[rt["id"]]
                self.assertEqual(entry["needed_by_task_ids"], rt["justification"]["needed_by_task_ids"])
                self.assertEqual(entry["without_it"], rt["justification"]["without_it"])
                self.assertEqual(entry["source_locator"], rt["source_locator"])
                self.assertEqual(entry["pages"], rt["pages"])
                self.assertEqual(entry["passage_label"], rt["passage_label"])

            # Reject retired strategy_fit finding area in budget_free mode.
            bad_area = review_flow.validate_reviewer_output(
                {
                    "findings": [
                        {
                            "id": "R1",
                            "area": "strategy_fit",
                            "impact": "medium",
                            "location": reads[0]["id"],
                            "evidence": "Checked Course 01 pp. 9-12 against retired strategy rubric.",
                            "smallest_fix": "Use reading_minimality instead.",
                        }
                    ],
                    "checked_evidence": [{"target": reads[0]["id"], "check": "audited pp. 9-12 directly"}],
                },
                budget_free=True,
            )
            self.assertFalse(bad_area["ok"])
            self.assertTrue(any("strategy_fit" in e for e in bad_area["errors"]))

            # Missing reading_minimality_audit fails when required; vague entry fails always.
            missing_rm = review_flow.validate_reviewer_output(
                {
                    "findings": [],
                    "checked_evidence": [{"target": reads[0]["id"], "check": "audited pp. 9-12 directly"}],
                },
                budget_free=True,
                require_reading_minimality=True,
            )
            self.assertFalse(missing_rm["ok"])
            self.assertTrue(missing_rm["missing_reading_minimality_checks"])

            vague_rm = review_flow.validate_reviewer_output(
                {
                    "findings": [],
                    "checked_evidence": [{"target": reads[0]["id"], "check": "audited pp. 9-12 directly"}],
                    "reading_minimality_audit": {"shorten_passage": "ok"},
                },
                budget_free=True,
            )
            self.assertFalse(vague_rm["ok"])

            # Valid reading_minimality finding + audit passes cleanly.
            valid_rm = review_flow.validate_reviewer_output(
                {
                    "findings": [
                        {
                            "id": "R1",
                            "area": "reading_minimality",
                            "impact": "medium",
                            "location": reads[0]["id"],
                            "evidence": "Course 01 pp. 9-10 repeat intro prose; pp. 11-12 cover the conversion steps needed for TD 01.",
                            "smallest_fix": "Shorten T01 to pp. 11-12, Binary conversion.",
                        }
                    ],
                    "checked_evidence": [
                        {"target": reads[0]["id"], "ref": "Course 01 [Binary].pdf#page=9", "check": "verified needed_by_task_ids and without_it rationale"},
                        {"target": reads[1]["id"], "ref": "Course 01 [Binary].pdf#page=18", "check": "confirmed Worked Example 2.4 needed for signed arith"},
                    ],
                    "reading_minimality_audit": {
                        "shorten_passage": "T01 can trim pp. 9-10; T02 and T03 cannot be shortened further.",
                        "remove_unneeded_reading": "All three passages teach steps exercised in TD 01 or 2024 exam Q1b.",
                        "replace_with_tighter_passage": "No tighter worked example exists in Course 01 or Course 02.",
                    },
                },
                budget_free=True,
                require_reading_minimality=True,
            )
            self.assertTrue(valid_rm["ok"], valid_rm["errors"])
            self.assertEqual(valid_rm["missing_reading_minimality_checks"], [])

            # Adjudicate and publish cleanly with zero justification leakage.
            from tests.publication_fixture import FIVE_AUDITS
            adj = review_flow.record_adjudication(
                root,
                review_output={**valid_rm, "audits": FIVE_AUDITS},
                decisions=[
                    {
                        "finding_id": "R1",
                        "disposition": "reject",
                        "reason": "pp. 9-10 introduce radix notation required for zero-prior-knowledge start.",
                        "evidence": "Course 01 [Binary].pdf#page=9",
                        "material": False,
                    }
                ],
                draft=draft,
                revision=1,
                budget_free=True,
                write=True,
            )
            self.assertFalse(adj["requires_rereview"])
            st = manifest.load()
            st.setdefault("approvals", {})["adjudicated_plan"] = {"revision": 1, "status": "approved", "note": "ok"}
            st.setdefault("approvals", {})["checklists"] = {"revision": 1, "status": "approved", "note": "ok"}
            manifest.save(st)
            review_for_publication(root, plan)
            pub = checklist.publish_module_outputs(
                root,
                module_name="Architecture",
                study_plan=plan,
                synthesis_products=products,
            )
            self.assertTrue(pub["ok"])
            for fname in pub["published_files"]:
                body = (root / fname).read_text(encoding="utf-8")
                self.assertNotIn("SENTINEL_BIN_CONV_RATIONALE", body)
                self.assertNotIn("SENTINEL_TWOS_COMP_RATIONALE", body)
                self.assertNotIn("SENTINEL_OVERFLOW_RATIONALE", body)
