"""Tests for persisted distinct-learning-value exercise selection and repetitive-drill guard (#57)."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from scripts import checklist, intake, review_flow, subject_state, synthesis


def _write_pdf(root: Path, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n%%EOF\n")


def _make_selection_fixture(root: Path, *, with_without_it: bool = True) -> tuple[dict, dict, dict]:
    _write_pdf(root, "Courses/ch1-eigen.pdf")
    _write_pdf(root, "Courses/ch2-diag.pdf")
    _write_pdf(root, "TD/td1.pdf")
    _write_pdf(root, "Exams/2023.pdf")
    _write_pdf(root, "Exams/2024.pdf")
    _write_pdf(root, "Exams/2025.pdf")

    eigen_just = (
        {"without_it": "Without the characteristic-polynomial derivation, students cannot set up det(A - lambda I) = 0."}
        if with_without_it
        else {}
    )
    diag_just = (
        {"without_it": "Without the eigenbasis similarity proof, students cannot construct P and P^-1."}
        if with_without_it
        else {}
    )

    course_map = {
        "schema_version": "1.2.0",
        "topics": [
            {
                "topic_id": "eigenvalues",
                "title": "Eigenvalues",
                "source_id": "C01",
                "locator": "Courses/ch1-eigen.pdf",
                "pages": [1, 4],
                "passage_label": "Characteristic polynomial",
                "prerequisites": [],
                "emphasized": True,
                "td_links": [
                    {
                        "td_id": "td1-ex1",
                        "source_id": "TD01",
                        "locator": "TD/td1.pdf",
                        "pages": [1, 1],
                        "exercise": "Exercise 1",
                        "label": "2x2 characteristic polynomial",
                    },
                    {
                        "td_id": "td1-ex1-dup",
                        "source_id": "TD01",
                        "locator": "TD/td1.pdf",
                        "pages": [1, 1],
                        "exercise": "Exercise 1",
                        "label": "2x2 characteristic polynomial",
                    },
                ],
                **({"justification": eigen_just} if eigen_just else {}),
            },
            {
                "topic_id": "diagonalization",
                "title": "Diagonalization",
                "source_id": "C02",
                "locator": "Courses/ch2-diag.pdf",
                "pages": [1, 5],
                "passage_label": "Similarity transform",
                "prerequisites": ["eigenvalues"],
                "emphasized": False,
                "td_links": [],
                **({"justification": diag_just} if diag_just else {}),
            },
        ],
    }

    reconciled = {
        "assessments": [
            {
                "canonical_assessment_id": f"a-{yr}",
                "sitting_id": f"a-{yr}",
                "year": yr,
                "assessment_type": "final",
                "instructor": "Prof A",
                "syllabus_period": "2023-2025",
                "readability": "readable",
                "statement_sources": [f"Exams/{yr}.pdf"],
                "source_locator": f"Exams/{yr}.pdf",
            }
            for yr in (2023, 2024, 2025)
        ],
        "question_bank": [
            # Two identical-variant questions for FAM-eigen (one selected, one skipped as repetitive drill)
            {
                "canonical_id": "q-2024-1",
                "canonical_assessment_id": "a-2024",
                "sitting_id": "a-2024",
                "year": 2024,
                "family_id": "FAM-eigen",
                "pattern_label": "Compute eigenvalues of a 3x3 matrix",
                "variant_id": "standard-3x3",
                "constraints": ["real_roots"],
                "topic_ids": ["eigenvalues"],
                "final_scope": "in_scope",
                "source_locator": "Exams/2024.pdf",
                "pages": [1, 1],
                "exercise": "Exercise 1",
            },
            {
                "canonical_id": "q-2025-1",
                "canonical_assessment_id": "a-2025",
                "sitting_id": "a-2025",
                "year": 2025,
                "family_id": "FAM-eigen",
                "pattern_label": "Compute eigenvalues of a 3x3 matrix",
                "variant_id": "standard-3x3",
                "constraints": ["real_roots"],
                "topic_ids": ["eigenvalues"],
                "final_scope": "in_scope",
                "source_locator": "Exams/2025.pdf",
                "pages": [1, 1],
                "exercise": "Exercise 1",
            },
            # Distinct harder variant for FAM-eigen -> lands in Road to Excellence
            {
                "canonical_id": "q-2023-2",
                "canonical_assessment_id": "a-2023",
                "sitting_id": "a-2023",
                "year": 2023,
                "family_id": "FAM-eigen",
                "pattern_label": "Compute eigenvalues of a 3x3 matrix",
                "variant_id": "edge-repeated-roots",
                "constraints": ["repeated_root", "multiplicities"],
                "topic_ids": ["eigenvalues"],
                "final_scope": "in_scope",
                "source_locator": "Exams/2023.pdf",
                "pages": [2, 2],
                "exercise": "Exercise 2",
            },
            # Optional topic question
            {
                "canonical_id": "q-2024-3",
                "canonical_assessment_id": "a-2024",
                "sitting_id": "a-2024",
                "year": 2024,
                "family_id": "FAM-diag",
                "pattern_label": "Diagonalize a 3x3 matrix with parameter",
                "variant_id": "parameter-check",
                "constraints": ["real_parameter"],
                "topic_ids": ["diagonalization"],
                "final_scope": "in_scope",
                "source_locator": "Exams/2024.pdf",
                "pages": [3, 3],
                "exercise": "Exercise 3",
            },
        ],
    }
    products = synthesis.synthesize_evidence(reconciled, course_map=course_map)
    profile = {
        "module_name": "Linear Algebra",
        "output_language": "en",
        "execution": "interactive",
    }
    return course_map, products, profile


def _run_cli(args: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = synthesis.main(args)
    return code, json.loads(buf.getvalue())


def _init_interactive_subject(root: Path, profile: dict) -> Path:
    state_dir = subject_state.ensure_state_dir(root)
    subject_state.atomic_write_json(state_dir / "student-profile.json", profile)
    subject_state.StateManifest(root).init(subject_name="Linear Algebra")
    manifest = subject_state.StateManifest(root)
    st = manifest.load()
    st["execution"] = "interactive"
    st["gate_revision"] = 1
    st.setdefault("approvals", {})["draft"] = {"revision": 1, "status": "approved", "note": "ok"}
    st["approvals"]["adjudicated_plan"] = {"revision": 1, "status": "approved", "note": "ok"}
    st["approvals"]["checklists"] = {"revision": 1, "status": "approved", "note": "ok"}
    manifest.save(st)
    return state_dir


class TestSelectionRationalePersistence(unittest.TestCase):
    def test_build_study_plan_persists_valid_selection_rationale_and_records_skipped_drills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_selection_fixture(root)
            plan = synthesis.build_study_plan(
                products,
                course_map=course_map,
                profile=profile,
                root=root,
                write=True,
            )

            rationale_path = root / synthesis.SELECTION_RATIONALE_REL
            self.assertTrue(rationale_path.is_file())
            self.assertEqual(plan["selection_rationale_rel"], synthesis.SELECTION_RATIONALE_REL)
            self.assertTrue(plan["requires_selection_rationale"])

            rationale = synthesis.load_selection_rationale(root)
            self.assertIsNotNone(rationale)
            self.assertEqual(rationale["schema_version"], synthesis.SELECTION_RATIONALE_SCHEMA_VERSION)
            self.assertEqual(rationale["stage"], "selection_rationale")
            self.assertTrue(rationale["validation"]["ok"], rationale["validation"]["violations"])

            # Every reading task appears with its passage-specific minimality justification.
            all_tasks = plan["tasks"] + plan["optional_tasks"]
            read_ids = {t["id"] for t in all_tasks if t["kind"] == "read"}
            self.assertEqual({r["task_id"] for r in rationale["readings"]}, read_ids)
            for reading in rationale["readings"]:
                self.assertTrue(reading["needed_by_task_ids"])
                self.assertTrue(reading["without_it"])

            # Every exercise task carries a concrete distinct_learning_value.
            ex_ids = {t["id"] for t in all_tasks if t["kind"] != "read"}
            self.assertEqual({e["task_id"] for e in rationale["selected_exercises"]}, ex_ids)
            for ex in rationale["selected_exercises"]:
                self.assertGreaterEqual(len(ex["distinct_learning_value"]), 8)

            # Duplicate exam question q-2024-1 (covered by q-2025-1, most recent year) is skipped with valid task ID.
            skipped_by_id = {s["drill_id"]: s for s in rationale["skipped_drills"]}
            self.assertIn("q-2024-1", skipped_by_id)
            covered_id = skipped_by_id["q-2024-1"]["covered_by_task_id"]
            self.assertIn(covered_id, ex_ids)
            covering_task = next(t for t in all_tasks if t["id"] == covered_id)
            self.assertEqual(covering_task["question_id"], "q-2025-1")

            # Duplicate TD link is also recorded with its covering TD task ID.
            self.assertTrue(
                any(s["kind"] == "td_tp" and s["covered_by_task_id"] in ex_ids for s in rationale["skipped_drills"]),
                rationale["skipped_drills"],
            )

            # Deterministic validator agrees when cross-checked against the plan.
            res = synthesis.validate_selection_rationale(rationale, study_plan=plan)
            self.assertTrue(res["ok"], res["violations"])


class TestRepetitiveDrillGuardAndCoverage(unittest.TestCase):
    def test_unexcused_repetitive_drills_rejected_in_core_and_excellence(self) -> None:
        base_reading = {
            "task_id": "T01",
            "topic_id": "eigenvalues",
            "section": "core",
            "needed_by_task_ids": ["T02"],
            "without_it": "Without the characteristic-polynomial derivation, students cannot set up det(A - lambda I) = 0.",
        }
        first_ex = {
            "task_id": "T02",
            "kind": "exam_practice",
            "section": "core",
            "topic_id": "eigenvalues",
            "family_id": "FAM-eigen",
            "skill_key": "exam_practice:eigenvalues:fam-eigen:standard-3x3:real_roots",
            "variant_id": "standard-3x3",
            "constraints": ["real_roots"],
            "distinct_learning_value": "Introduces computing eigenvalues of a 3x3 matrix with distinct real roots.",
        }

        for section, label in (("core", "Essential (80/20)"), ("optional", "Road to Excellence")):
            with self.subTest(section=section):
                repeat_ex = {
                    "task_id": "T03",
                    "kind": "exam_practice",
                    "section": section,
                    "topic_id": "eigenvalues",
                    "family_id": "FAM-eigen",
                    "skill_key": "exam_practice:eigenvalues:fam-eigen:standard-3x3:real_roots",
                    "variant_id": "standard-3x3",
                    "constraints": ["real_roots"],
                    "distinct_learning_value": "Practices the same 3x3 real-roots eigenvalue computation on a second paper.",
                }
                doc = {
                    "schema_version": synthesis.SELECTION_RATIONALE_SCHEMA_VERSION,
                    "readings": [base_reading],
                    "selected_exercises": [first_ex, repeat_ex],
                    "skipped_drills": [],
                }
                res = synthesis.validate_selection_rationale(doc)
                self.assertFalse(res["ok"])
                kinds = [v["kind"] for v in res["violations"]]
                self.assertIn("unexcused_repetitive_drill", kinds)
                self.assertTrue(any(label in v["message"] for v in res["violations"]))

                with self.assertRaises(synthesis.SelectionRationaleError):
                    synthesis.validate_selection_rationale(doc, raise_on_error=True)

    def test_explicit_repetition_reason_allows_repeat_and_rejects_boilerplate(self) -> None:
        base_reading = {
            "task_id": "T01",
            "topic_id": "eigenvalues",
            "section": "core",
            "needed_by_task_ids": ["T02"],
            "without_it": "Without the characteristic-polynomial derivation, students cannot set up det(A - lambda I) = 0.",
        }
        first_ex = {
            "task_id": "T02",
            "kind": "exam_practice",
            "section": "core",
            "topic_id": "eigenvalues",
            "family_id": "FAM-eigen",
            "variant_id": "standard-3x3",
            "constraints": ["real_roots"],
            "distinct_learning_value": "Introduces computing eigenvalues of a 3x3 matrix with distinct real roots.",
        }
        # Concrete repetition_reason allowed in Road to Excellence and Essential (80/20).
        for section, reason in (
            ("core", "Exam-speed fluency under timed 15-minute midterm conditions."),
            ("optional", "Distinct edge case where two eigenvalues nearly cancel numerically."),
        ):
            with self.subTest(section=section, reason=reason):
                doc = {
                    "readings": [base_reading],
                    "selected_exercises": [
                        first_ex,
                        {
                            **first_ex,
                            "task_id": "T03",
                            "section": section,
                            "is_repetitive": True,
                            "repetition_reason": reason,
                        },
                    ],
                    "skipped_drills": [],
                }
                res = synthesis.validate_selection_rationale(doc)
                self.assertTrue(res["ok"], res["violations"])
                self.assertEqual(res["summary"]["excused_repetitive_count"], 1)

        # Vague/boilerplate repetition_reason rejected.
        for bad_reason in ("", "   ", "ok", "none", "tbd", "more practice", "repeat"):
            with self.subTest(bad_reason=bad_reason):
                doc = {
                    "readings": [base_reading],
                    "selected_exercises": [
                        first_ex,
                        {
                            **first_ex,
                            "task_id": "T03",
                            "section": "optional",
                            "is_repetitive": True,
                            "repetition_reason": bad_reason,
                        },
                    ],
                    "skipped_drills": [],
                }
                res = synthesis.validate_selection_rationale(doc)
                self.assertFalse(res["ok"])
                self.assertIn("unexcused_repetitive_drill", [v["kind"] for v in res["violations"]])

    def test_explicit_skill_key_collision_across_topics_requires_repetition_reason(self) -> None:
        doc = {
            "readings": [],
            "selected_exercises": [
                {
                    "task_id": "T01",
                    "kind": "td_tp",
                    "section": "core",
                    "topic_id": "matrices",
                    "skill_key": "pivot-counting",
                    "distinct_learning_value": "Introduces counting pivots via Gaussian elimination.",
                },
                {
                    "task_id": "T02",
                    "kind": "td_tp",
                    "section": "optional",
                    "topic_id": "rank",
                    "skill_key": "pivot-counting",
                    "distinct_learning_value": "Applies the same pivot-counting procedure to rank computation.",
                },
            ],
            "skipped_drills": [],
        }
        res = synthesis.validate_selection_rationale(doc)
        self.assertFalse(res["ok"])
        self.assertIn("unexcused_repetitive_drill", [v["kind"] for v in res["violations"]])

    def test_rejects_vague_distinct_learning_value_and_incomplete_reading_minimality(self) -> None:
        for bad_dlv in ("", "ok", "representative", "distinct_variation", "extra practice", "extra practice for exam", "placeholder text", "todo"):
            with self.subTest(bad_dlv=bad_dlv):
                doc = {
                    "readings": [],
                    "selected_exercises": [
                        {
                            "task_id": "T01",
                            "kind": "td_tp",
                            "section": "core",
                            "topic_id": "matrices",
                            "distinct_learning_value": bad_dlv,
                        }
                    ],
                    "skipped_drills": [],
                }
                res = synthesis.validate_selection_rationale(doc)
                self.assertFalse(res["ok"])
                self.assertIn("missing_distinct_learning_value", [v["kind"] for v in res["violations"]])

        doc_bad_read = {
            "readings": [
                {
                    "task_id": "T01",
                    "topic_id": "matrices",
                    "needed_by_task_ids": ["T02"],
                    "without_it": "placeholder",
                }
            ],
            "selected_exercises": [
                {
                    "task_id": "T02",
                    "kind": "td_tp",
                    "section": "core",
                    "topic_id": "matrices",
                    "distinct_learning_value": "Teaches row reduction to echelon form on a 3x4 matrix.",
                }
            ],
            "skipped_drills": [],
        }
        res = synthesis.validate_selection_rationale(doc_bad_read)
        self.assertFalse(res["ok"])
        self.assertIn("incomplete_reading_minimality", [v["kind"] for v in res["violations"]])

    def test_skipped_drill_coverage_checks(self) -> None:
        readings = [
            {
                "task_id": "T01",
                "topic_id": "eigenvalues",
                "needed_by_task_ids": ["T02"],
                "without_it": "Without the characteristic-polynomial derivation, students cannot set up det(A - lambda I) = 0.",
            }
        ]
        selected = [
            {
                "task_id": "T02",
                "kind": "exam_practice",
                "section": "core",
                "topic_id": "eigenvalues",
                "family_id": "FAM-eigen",
                "skill_key": "exam_practice:eigenvalues:fam-eigen:std:",
                "distinct_learning_value": "Introduces standard 3x3 eigenvalue computation.",
            },
            {
                "task_id": "T03",
                "kind": "exam_practice",
                "section": "optional",
                "topic_id": "diagonalization",
                "family_id": "FAM-diag",
                "skill_key": "exam_practice:diagonalization:fam-diag:param:",
                "distinct_learning_value": "Introduces parameter-based diagonalization check.",
            },
        ]

        cases = [
            (
                "missing_covered_by_task_id",
                {"drill_id": "q-dup-1", "kind": "exam_practice", "topic_id": "eigenvalues", "family_id": "FAM-eigen"},
            ),
            (
                "invalid_covered_by_task_id",
                {"drill_id": "q-dup-2", "kind": "exam_practice", "topic_id": "eigenvalues", "family_id": "FAM-eigen", "covered_by_task_id": "T99"},
            ),
            (
                "covering_task_not_exercise",
                {"drill_id": "q-dup-3", "kind": "exam_practice", "topic_id": "eigenvalues", "family_id": "FAM-eigen", "covered_by_task_id": "T01"},
            ),
            (
                "covering_task_skill_mismatch",
                {"drill_id": "q-dup-4", "kind": "exam_practice", "topic_id": "eigenvalues", "family_id": "FAM-eigen", "covered_by_task_id": "T03"},
            ),
            (
                "covering_task_skill_mismatch",
                {
                    "drill_id": "q-dup-5",
                    "kind": "exam_practice",
                    "topic_id": "eigenvalues",
                    "family_id": "FAM-eigen",
                    "skill_key": "exam_practice:eigenvalues:fam-eigen:other:",
                    "covered_by_task_id": "T02",
                },
            ),
            (
                "covering_task_skill_mismatch",
                {
                    "drill_id": "q-dup-6",
                    "kind": "td_tp",
                    "covered_by_task_id": "T02",
                },
            ),
        ]
        for expected_kind, skipped_entry in cases:
            with self.subTest(expected_kind=expected_kind, drill_id=skipped_entry["drill_id"]):
                res = synthesis.validate_selection_rationale(
                    {"readings": readings, "selected_exercises": selected, "skipped_drills": [skipped_entry]}
                )
                self.assertFalse(res["ok"])
                self.assertIn(expected_kind, [v["kind"] for v in res["violations"]])

    def test_selection_cli_brief_summary_and_parent_writer_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_selection_fixture(root)
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)

            # Worker cannot overwrite selection-rationale.json.
            with self.assertRaises(subject_state.WriterOwnershipError):
                synthesis.build_selection_rationale(plan, root=root, write=True, owner_role="exam_reader")

            # CLI validate-selection succeeds on valid persisted artifact.
            code, res = _run_cli(["validate-selection", "--root", str(root), "--json"])
            self.assertEqual(code, 0)
            self.assertTrue(res["ok"])

            # Planner brief summarizes selection rationale and references it.
            brief = synthesis.build_planner_brief(products, profile=profile, study_plan=plan, root=root, write=True)
            self.assertIn("selection_rationale_summary", brief)
            self.assertEqual(brief["selection_rationale_summary"]["skipped_drill_count"], 2)
            self.assertIn(synthesis.SELECTION_RATIONALE_REL, brief["deeper_lookup_references"])

            # CLI selection rebuilds and validate-selection catches tampered unexcused repeat.
            rationale_path = root / synthesis.SELECTION_RATIONALE_REL
            tampered = json.loads(rationale_path.read_text(encoding="utf-8"))
            tampered["selected_exercises"].append({
                **tampered["selected_exercises"][1],
                "task_id": "T99",
                "section": "optional",
                "is_repetitive": True,
                "repetition_reason": None,
            })
            rationale_path.write_text(json.dumps(tampered), encoding="utf-8")
            code_bad, res_bad = _run_cli(["validate-selection", "--root", str(root), "--json"])
            self.assertEqual(code_bad, 1)
            self.assertFalse(res_bad["ok"])
            self.assertIn("unexcused_repetitive_drill", [v["kind"] for v in res_bad["violations"]])

            # CLI selection --write regenerates a clean artifact.
            code_regen, res_regen = _run_cli(["selection", "--root", str(root), "--write", "--json"])
            self.assertEqual(code_regen, 0)
            self.assertTrue(res_regen["validation"]["ok"])

            # CLI selection --skipped rejects missing or non-list files instead of silently ignoring them.
            code_miss, res_miss = _run_cli(["selection", "--root", str(root), "--skipped", str(root / "missing.json"), "--json"])
            self.assertEqual(code_miss, 2)
            self.assertFalse(res_miss["ok"])
            bad_skipped = root / "bad-skipped.json"
            bad_skipped.write_text('{"not": "a list"}', encoding="utf-8")
            code_bad_sk, res_bad_sk = _run_cli(["selection", "--root", str(root), "--skipped", str(bad_skipped), "--json"])
            self.assertEqual(code_bad_sk, 2)
            self.assertFalse(res_bad_sk["ok"])

    def test_multi_topic_exam_question_produces_valid_skipped_drill_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, _, profile = _make_selection_fixture(root)
            reconciled = {
                "assessments": [
                    {
                        "canonical_assessment_id": f"a-{yr}",
                        "sitting_id": f"a-{yr}",
                        "year": yr,
                        "assessment_type": "final",
                        "instructor": "Prof A",
                        "syllabus_period": "2023-2025",
                        "readability": "readable",
                        "statement_sources": [f"Exams/{yr}.pdf"],
                        "source_locator": f"Exams/{yr}.pdf",
                    }
                    for yr in (2024, 2025)
                ],
                "question_bank": [
                    {
                        "canonical_id": "q-multi-2025",
                        "canonical_assessment_id": "a-2025",
                        "sitting_id": "a-2025",
                        "year": 2025,
                        "family_id": "FAM-shared",
                        "pattern_label": "Compute eigenvalues and diagonalize a 3x3 matrix",
                        "variant_id": "std",
                        "constraints": ["real_roots"],
                        "topic_ids": ["eigenvalues", "diagonalization"],
                        "final_scope": "in_scope",
                        "source_locator": "Exams/2025.pdf",
                        "pages": [1, 1],
                        "exercise": "Exercise 1",
                    },
                    {
                        "canonical_id": "q-multi-2024",
                        "canonical_assessment_id": "a-2024",
                        "sitting_id": "a-2024",
                        "year": 2024,
                        "family_id": "FAM-shared",
                        "pattern_label": "Compute eigenvalues and diagonalize a 3x3 matrix",
                        "variant_id": "std",
                        "constraints": ["real_roots"],
                        "topic_ids": ["eigenvalues", "diagonalization"],
                        "final_scope": "in_scope",
                        "source_locator": "Exams/2024.pdf",
                        "pages": [1, 1],
                        "exercise": "Exercise 1",
                    },
                ],
            }
            products = synthesis.synthesize_evidence(reconciled, course_map=course_map)
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            rationale = synthesis.load_selection_rationale(root)
            res = synthesis.validate_selection_rationale(rationale, study_plan=plan)
            self.assertTrue(res["ok"], res["violations"])
            self.assertTrue(any(s["drill_id"] == "q-multi-2024" for s in rationale["skipped_drills"]))

    def test_rationale_cannot_shadow_plan_repetition_flags_or_bypass_cleared_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_selection_fixture(root)
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            rationale = synthesis.load_selection_rationale(root)

            # Mark a task repetitive in study_plan with a valid repetition_reason.
            target_task = next(t for t in plan["optional_tasks"] if t["kind"] == "exam_practice")
            target_task["is_repetitive"] = True
            target_task["repetition_reason"] = "Exam-speed fluency under timed conditions."

            # Shadowing is_repetitive=False and clearing repetition_reason="" in rationale MUST fail validation.
            tampered = json.loads(json.dumps(rationale))
            entry = next(e for e in tampered["selected_exercises"] if e["task_id"] == target_task["id"])
            entry["is_repetitive"] = False
            entry["repetition_reason"] = ""
            res = synthesis.validate_selection_rationale(tampered, study_plan=plan)
            self.assertFalse(res["ok"])
            self.assertIn("unexcused_repetitive_drill", [v["kind"] for v in res["violations"]])

            # Keeping a concrete repetition_reason allows it end-to-end.
            entry["is_repetitive"] = True
            entry["repetition_reason"] = "Exam-speed fluency under timed conditions."
            res_ok = synthesis.validate_selection_rationale(tampered, study_plan=plan)
            self.assertTrue(res_ok["ok"], res_ok["violations"])


class TestSelectionRationaleReviewAndPublicationGates(unittest.TestCase):
    def test_fresh_run_requires_valid_selection_rationale_before_review_and_publication(self) -> None:
        from tests.publication_fixture import READING_AUDIT, review_for_publication
        from tests.test_intake import make_base_capabilities

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_selection_fixture(root)
            _init_interactive_subject(root, profile)

            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            brief = synthesis.build_planner_brief(products, profile=profile, study_plan=plan, root=root, write=True)
            dispatch = review_flow.prepare_planner_dispatch(root, brief=brief, capabilities=make_base_capabilities(), write=True)
            draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": plan,
                "omissions": [],
                "tradeoffs": ["One representative per variant; harder edge case deferred to Road to Excellence."],
            }
            rationale_path = root / synthesis.SELECTION_RATIONALE_REL
            valid_rationale_bytes = rationale_path.read_bytes()

            # Valid persisted artifact passes reviewer bundle and is attached.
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
            self.assertEqual(bundle["selection_rationale_rel"], synthesis.SELECTION_RATIONALE_REL)
            self.assertEqual(bundle["selection_rationale"]["schema_version"], synthesis.SELECTION_RATIONALE_SCHEMA_VERSION)

            review_for_publication(root, plan)

            # Deleting selection-rationale.json blocks review bundle, adjudication, and publication.
            rationale_path.unlink()
            with self.assertRaisesRegex(review_flow.ReviewerBundleError, "selection-rationale"):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=draft,
                    student_requirements=profile,
                    course_map=course_map,
                    evidence_products=products,
                    raw_subparts=[],
                    planner_context_id=dispatch["context_id"],
                    simplified_planning=True,
                )
            with self.assertRaisesRegex(ValueError, "selection-rationale"):
                review_flow.record_adjudication(
                    root,
                    draft=draft,
                    review_output={
                        "findings": [],
                        "reading_minimality_audit": READING_AUDIT,
                        "checked_evidence": [{"target": "eigenvalues", "check": "Checked distinct learning values"}],
                    },
                    decisions=[],
                    budget_free=True,
                )
            with self.assertRaisesRegex(review_flow.GateBlockedError, "selection_rationale"):
                checklist.publish_module_outputs(
                    root,
                    module_name="Linear Algebra",
                    study_plan=plan,
                    synthesis_products=products,
                )
            self.assertFalse((root / "Linear Algebra plan.md").exists())

            # Deleting selection-rationale.json automatically invalidated approvals (gate_revision bumped).
            rev = subject_state.StateManifest(root).load()["gate_revision"]
            self.assertEqual(rev, 2)
            intake.approve_gate(root, "draft", revision=rev)

            # Corrupting selection-rationale.json (bad covered_by_task_id) also blocks review and publication.
            corrupt = json.loads(valid_rationale_bytes.decode("utf-8"))
            corrupt["skipped_drills"][0]["covered_by_task_id"] = "T99"
            rationale_path.write_text(json.dumps(corrupt), encoding="utf-8")
            with self.assertRaisesRegex(review_flow.ReviewerBundleError, "covered_by_task_id|unassigned|unknown"):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=draft,
                    student_requirements=profile,
                    course_map=course_map,
                    evidence_products=products,
                    raw_subparts=[],
                    revision=rev,
                    planner_context_id=dispatch["context_id"],
                    simplified_planning=True,
                )
            with self.assertRaisesRegex((ValueError, review_flow.GateBlockedError), "covered_by_task_id|unassigned|unknown|adjudicated_plan"):
                checklist.publish_module_outputs(
                    root,
                    module_name="Linear Algebra",
                    study_plan=plan,
                    synthesis_products=products,
                )

            # Restoring the valid persisted artifact and re-approving at the new revision allows publication to succeed.
            rationale_path.write_bytes(valid_rationale_bytes)
            review_for_publication(root, plan)
            rev = subject_state.StateManifest(root).load()["gate_revision"]
            for stage in ("adjudicated_plan", "checklists"):
                intake.approve_gate(root, stage, revision=rev)
            pub = checklist.publish_module_outputs(
                root,
                module_name="Linear Algebra",
                study_plan=plan,
                synthesis_products=products,
            )
            self.assertTrue(pub["ok"])
            self.assertTrue((root / "Linear Algebra plan.md").is_file())

    def test_legacy_v2_state_remains_readable_without_selection_rationale(self) -> None:
        from tests.publication_fixture import READING_AUDIT, review_for_publication
        from tests.test_intake import make_base_capabilities

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_selection_fixture(root)
            state_dir = _init_interactive_subject(root, profile)

            # Legacy v2.0.0 plan written directly without selection-rationale.json or markers.
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, write=False)
            self.assertNotIn("requires_selection_rationale", plan)
            plan_dir = state_dir / "planning"
            plan_dir.mkdir(parents=True, exist_ok=True)
            subject_state.atomic_write_json(plan_dir / "study-plan.json", plan)

            draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": plan,
                "omissions": [],
                "tradeoffs": ["Legacy v2.0.0 plan without selection rationale."],
            }
            brief = synthesis.build_planner_brief(products, profile=profile, study_plan=plan, root=root, write=True)
            dispatch = review_flow.prepare_planner_dispatch(root, brief=brief, capabilities=make_base_capabilities(), write=True)

            # Without explicit requirement, legacy v2.0.0 remains readable through review & publication.
            bundle = review_flow.prepare_reviewer_bundle(
                root,
                draft=draft,
                student_requirements=profile,
                course_map=course_map,
                evidence_products=products,
                raw_subparts=[],
                planner_context_id=dispatch["context_id"],
                simplified_planning=True,
            )
            self.assertNotIn("selection_rationale", bundle)

            review_for_publication(root, plan)
            pub = checklist.publish_module_outputs(
                root,
                module_name="Linear Algebra",
                study_plan=plan,
                synthesis_products=products,
            )
            self.assertTrue(pub["ok"])

            # Explicit Track 3 strict flag rejects the missing artifact.
            with self.assertRaisesRegex(review_flow.ReviewerBundleError, "selection-rationale"):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=draft,
                    student_requirements=profile,
                    course_map=course_map,
                    evidence_products=products,
                    raw_subparts=[],
                    planner_context_id=dispatch["context_id"],
                    simplified_planning=True,
                    require_selection_rationale=True,
                )
            with self.assertRaisesRegex(ValueError, "selection-rationale"):
                review_flow.record_adjudication(
                    root,
                    draft=draft,
                    review_output={
                        "findings": [],
                        "reading_minimality_audit": READING_AUDIT,
                        "checked_evidence": [{"target": "eigenvalues", "check": "Checked distinct learning values"}],
                    },
                    decisions=[],
                    budget_free=True,
                    require_selection_rationale=True,
                )

    def test_end_to_end_repetition_reason_exception_and_unexcused_repeat_block(self) -> None:
        from tests.publication_fixture import READING_AUDIT, review_for_publication
        from tests.test_intake import make_base_capabilities

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_selection_fixture(root)
            state_dir = _init_interactive_subject(root, profile)
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)

            # Inject a repeated exam_practice drill into Road to Excellence WITHOUT repetition_reason.
            first_exam = next(t for t in plan["tasks"] if t["kind"] == "exam_practice")
            unexcused_dup = {
                **first_exam,
                "id": "T90",
                "section": "optional",
                "question_id": "q-2024-1",
                "source_locator": "Exams/2024.pdf",
                "is_repetitive": True,
                "repetition_reason": None,
            }
            plan["optional_tasks"].append(unexcused_dup)
            plan["optional_topics"][0]["tasks"].append(unexcused_dup)
            subject_state.atomic_write_json(state_dir / "planning" / "study-plan.json", plan)
            synthesis.build_prerequisite_graph(
                products,
                course_map=course_map,
                profile=profile,
                study_plan=plan,
                root=root,
                write=True,
            )
            synthesis.build_selection_rationale(plan, root=root, write=True)

            brief = synthesis.build_planner_brief(products, profile=profile, study_plan=plan, root=root, write=True)
            dispatch = review_flow.prepare_planner_dispatch(root, brief=brief, capabilities=make_base_capabilities(), write=True)
            draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": plan,
                "omissions": [],
                "tradeoffs": ["Test unexcused repeat vs explicit repetition_reason."],
            }
            with self.assertRaisesRegex(review_flow.ReviewerBundleError, "unexcused|repetition_reason"):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=draft,
                    student_requirements=profile,
                    course_map=course_map,
                    evidence_products=products,
                    raw_subparts=[],
                    planner_context_id=dispatch["context_id"],
                    simplified_planning=True,
                )

            # Tagging the repeated drill with a concrete repetition_reason unblocks review and publication.
            unexcused_dup["repetition_reason"] = "Exam-speed fluency under timed conditions."
            subject_state.atomic_write_json(state_dir / "planning" / "study-plan.json", plan)
            synthesis.build_selection_rationale(plan, root=root, write=True, require_valid=True)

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
            self.assertEqual(bundle["selection_rationale"]["summary"]["excused_repetitive_count"], 1)
            review_for_publication(root, plan)
            pub = checklist.publish_module_outputs(
                root,
                module_name="Linear Algebra",
                study_plan=plan,
                synthesis_products=products,
            )
            self.assertTrue(pub["ok"])

