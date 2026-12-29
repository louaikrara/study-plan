"""Tests for persisted recursive prerequisite graph stage and deterministic validator (#49)."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from scripts import checklist, curriculum, intake, review_flow, subject_state, synthesis


def _write_pdf(root: Path, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n%%EOF\n")


def _make_chain_fixture(root: Path) -> tuple[dict, dict, dict]:
    _write_pdf(root, "Courses/ch1-matrices.pdf")
    _write_pdf(root, "Courses/ch2-determinants.pdf")
    _write_pdf(root, "Courses/ch3-eigenvalues.pdf")
    _write_pdf(root, "TD/td1.pdf")
    _write_pdf(root, "Exams/2024.pdf")
    _write_pdf(root, "Exams/2025.pdf")

    course_map = {
        "schema_version": "1.2.0",
        "topics": [
            {
                "topic_id": "matrices",
                "title": "Matrix operations",
                "source_id": "C01",
                "locator": "Courses/ch1-matrices.pdf",
                "pages": [1, 6],
                "prerequisites": [],
                "emphasized": False,
                "td_links": [],
                "justification": {
                    "without_it": "Without matrix multiplication rules, students cannot compute determinants or powers."
                },
            },
            {
                "topic_id": "determinants",
                "title": "Determinants",
                "source_id": "C02",
                "locator": "Courses/ch2-determinants.pdf",
                "pages": [1, 5],
                "prerequisites": ["matrices"],
                "emphasized": False,
                "td_links": [],
                "justification": {
                    "without_it": "Without cofactor expansion, students cannot evaluate det(A - lambda I)."
                },
            },
            {
                "topic_id": "eigenvalues",
                "title": "Eigenvalues and eigenvectors",
                "source_id": "C03",
                "locator": "Courses/ch3-eigenvalues.pdf",
                "pages": [1, 8],
                "prerequisites": ["determinants"],
                "emphasized": True,
                "justification": {
                    "without_it": "Without the characteristic-equation method, students cannot solve TD 1 Exercise 1."
                },
                "td_links": [
                    {
                        "td_id": "td1-ex1",
                        "source_id": "TD01",
                        "locator": "TD/td1.pdf",
                        "pages": [1, 2],
                        "exercise": "Exercise 1",
                    }
                ],
            },
        ],
    }

    reconciled = {
        "assessments": [
            {
                "canonical_assessment_id": "a-2024",
                "sitting_id": "a-2024",
                "year": 2024,
                "assessment_type": "final",
                "instructor": "Prof A",
                "syllabus_period": "2023-2025",
                "readability": "readable",
                "statement_sources": ["Exams/2024.pdf"],
                "source_locator": "Exams/2024.pdf",
            },
            {
                "canonical_assessment_id": "a-2025",
                "sitting_id": "a-2025",
                "year": 2025,
                "assessment_type": "final",
                "instructor": "Prof A",
                "syllabus_period": "2023-2025",
                "readability": "readable",
                "statement_sources": ["Exams/2025.pdf"],
                "source_locator": "Exams/2025.pdf",
            },
        ],
        "question_bank": [
            {
                "canonical_id": "q-2024-1",
                "canonical_assessment_id": "a-2024",
                "sitting_id": "a-2024",
                "year": 2024,
                "family_id": "FAM-eigen",
                "pattern_label": "Compute eigenvalues of a 3x3 matrix",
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
                "topic_ids": ["eigenvalues"],
                "final_scope": "in_scope",
                "source_locator": "Exams/2025.pdf",
                "pages": [1, 1],
                "exercise": "Exercise 1",
            },
        ],
        "exclusions": [],
        "unreadable_sources": [],
    }
    products = synthesis.synthesize_evidence(reconciled, course_map=course_map, write=False)
    profile = {"module_name": "Linear Algebra", "subject": "Linear Algebra"}
    return course_map, products, profile


class TestPrerequisiteGraph(unittest.TestCase):
    def test_direct_write_persists_graph_before_task_ids_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course, products, profile = _make_chain_fixture(root)
            observed = []

            class TaskIds(dict):
                def items(self):
                    observed.append(synthesis.load_prerequisite_graph(root))
                    return super().items()

            synthesis.build_study_plan(products, course_map=course, profile=profile,
                                       root=root, write=True, task_id_map=TaskIds({"unused": "T99"}))
            self.assertTrue(observed)
            self.assertEqual(observed[0]["targets"]["study_tasks"], [])
            last_good = synthesis.load_prerequisite_graph(root)

            class BrokenIds(dict):
                def items(self):
                    raise ValueError("invalid task IDs")

            with self.assertRaisesRegex(ValueError, "invalid task IDs"):
                synthesis.build_study_plan(products, course_map=course, profile=profile,
                                           root=root, write=True, task_id_map=BrokenIds())
            self.assertEqual(synthesis.load_prerequisite_graph(root), last_good)

    def test_direct_write_honors_custom_predraft_graph_ordering_and_preserves_edges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "topic_id": "A",
                        "title": "Topic A",
                        "prerequisites": [],
                        "locator": "course.pdf",
                        "pages": [1, 2],
                        "passages": [{"label": "Sec 1", "pages": [1, 2], "locator": "course.pdf", "covers": ["A"]}],
                    },
                    {
                        "topic_id": "B",
                        "title": "Topic B",
                        "prerequisites": [],
                        "locator": "course.pdf",
                        "pages": [3, 4],
                        "passages": [{"label": "Sec 2", "pages": [3, 4], "locator": "course.pdf", "covers": ["B"]}],
                    },
                ],
            }
            products = {
                "topic_priorities": {
                    "schema_version": "1.2.0",
                    "priorities": [
                        {"family_id": "FA", "topic_id": "A", "topic_ids": ["A"], "label": "Task A", "tier": "core", "rank": 1},
                        {"family_id": "FB", "topic_id": "B", "topic_ids": ["B"], "label": "Task B", "tier": "core", "rank": 2},
                    ],
                },
                "frequency_matrix": {
                    "schema_version": "1.2.0",
                    "total_comparable_exams": 2,
                    "by_topic": {
                        "A": {"total_present_sittings": 2, "is_recurring_any_cohort": True},
                        "B": {"total_present_sittings": 1, "is_recurring_any_cohort": False},
                    },
                    "by_family": {
                        "FA": {"total_present_sittings": 2, "is_recurring_any_cohort": True},
                        "FB": {"total_present_sittings": 1, "is_recurring_any_cohort": False},
                    },
                },
                "td_tp_mapping": {
                    "schema_version": "1.2.0",
                    "bridges": [
                        {"family_id": "FA", "topic_id": "A", "source_ref": "td1.pdf#page=1", "exercise": "TD1 Ex1", "skill": "skill a"},
                        {"family_id": "FB", "topic_id": "B", "source_ref": "td1.pdf#page=2", "exercise": "TD1 Ex2", "skill": "skill b"},
                    ],
                },
            }
            profile = {"execution": "autonomous", "has_exams": True}

            pre_graph = synthesis.build_prerequisite_graph(
                products, course_map=course_map, profile=profile, root=root, write=True
            )
            # Inject a valid pre-draft dependency edge A -> B absent from course_map/topic_priorities.
            pre_graph["nodes"]["topic:A"]["prerequisites"].append("topic:B")
            pre_graph["nodes"]["topic:A"]["termination"] = None
            pre_graph = synthesis._finalize_prerequisite_graph_validation(pre_graph) if hasattr(
                synthesis, "_finalize_prerequisite_graph_validation"
            ) else pre_graph
            subject_state.atomic_write_json(root / synthesis.PREREQUISITE_GRAPH_REL, pre_graph)
            synthesis.validate_prerequisite_graph(pre_graph, raise_on_error=True)

            plan = synthesis.build_study_plan(
                products, course_map=course_map, profile=profile, root=root, write=True
            )
            order = [t["topic_id"] for t in plan["tasks"] if t.get("topic_id") in {"A", "B"}]
            self.assertLess(order.index("B"), order.index("A"), f"Expected B before A, got {order}")
            persisted = synthesis.load_prerequisite_graph(root)
            self.assertIn("topic:B", persisted["nodes"]["topic:A"]["prerequisites"])

    def test_direct_write_rebuilds_stale_predraft_graph_when_inputs_grow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course1 = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "id": "TOP01",
                        "title": "Topic 1",
                        "prerequisites": [],
                        "source_ref": "course.pdf#page=1",
                        "passages": [{"label": "Sec 1", "pages": [1, 2], "source_ref": "course.pdf#page=1", "covers": ["t1"]}],
                    }
                ],
            }
            products1 = {
                "topic_priorities": {
                    "schema_version": "1.2.0",
                    "priorities": [{"family_id": "F1", "topic_id": "TOP01", "topic_ids": ["TOP01"], "label": "Fam 1", "tier": "core", "rank": 1}],
                },
                "frequency_matrix": {
                    "schema_version": "1.2.0",
                    "total_comparable_exams": 2,
                    "by_topic": {"TOP01": {"total_present_sittings": 2, "is_recurring_any_cohort": True}},
                    "by_family": {"F1": {"total_present_sittings": 2, "is_recurring_any_cohort": True}},
                },
                "question_bank": {"schema_version": "1.2.0", "questions": []},
            }
            profile = {"execution": "autonomous", "has_exams": True}
            synthesis.build_prerequisite_graph(products1, course_map=course1, profile=profile, root=root, write=True)

            course2 = {
                "schema_version": "1.2.0",
                "topics": [
                    *course1["topics"],
                    {
                        "id": "TOP02",
                        "title": "Topic 2",
                        "prerequisites": [],
                        "source_ref": "course.pdf#page=3",
                        "passages": [{"label": "Sec 2", "pages": [3, 4], "source_ref": "course.pdf#page=3", "covers": ["t2"]}],
                    },
                ],
            }
            products2 = {
                "topic_priorities": {
                    "schema_version": "1.2.0",
                    "priorities": [
                        *products1["topic_priorities"]["priorities"],
                        {"family_id": "F2", "topic_id": "TOP02", "topic_ids": ["TOP02"], "label": "Fam 2", "tier": "core", "rank": 2},
                    ],
                },
                "frequency_matrix": {
                    "schema_version": "1.2.0",
                    "total_comparable_exams": 2,
                    "by_topic": {
                        "TOP01": {"total_present_sittings": 2, "is_recurring_any_cohort": True},
                        "TOP02": {"total_present_sittings": 2, "is_recurring_any_cohort": True},
                    },
                    "by_family": {
                        "F1": {"total_present_sittings": 2, "is_recurring_any_cohort": True},
                        "F2": {"total_present_sittings": 2, "is_recurring_any_cohort": True},
                    },
                },
                "question_bank": {
                    "schema_version": "1.2.0",
                    "questions": [
                        {
                            "canonical_id": "Q01",
                            "family_id": "F2",
                            "topic_ids": ["TOP02"],
                            "prompt": "Solve TOP02 problem",
                            "source_locator": "exam1.pdf",
                        }
                    ],
                },
            }
            plan = synthesis.build_study_plan(products2, course_map=course2, profile=profile, root=root, write=True)
            persisted = synthesis.load_prerequisite_graph(root)
            self.assertIn("topic:TOP02", persisted["nodes"])
            self.assertIn("qt:F2", persisted["nodes"])
            self.assertTrue(synthesis.validate_prerequisite_graph(persisted, study_plan=plan)["ok"])

    def test_custom_shared_concept_gap_preserved_and_mastery_or_exclusion_rebuilds_stale_graph(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "shared"
            course_map = {
                "schema_version": "1.2.0",
                "topics": [
                    {"topic_id": "A", "title": "Topic A", "prerequisites": [], "locator": "course.pdf", "pages": [1, 2]},
                    {"topic_id": "B", "title": "Topic B", "prerequisites": [], "locator": "course.pdf", "pages": [3, 4]},
                ],
            }
            products = {
                "topic_priorities": {
                    "schema_version": "1.2.0",
                    "priorities": [
                        {"family_id": "FA", "topic_id": "A", "topic_ids": ["A"], "label": "Task A", "tier": "core", "rank": 1},
                        {"family_id": "FB", "topic_id": "B", "topic_ids": ["B"], "label": "Task B", "tier": "core", "rank": 2},
                    ],
                },
                "frequency_matrix": {
                    "schema_version": "1.2.0",
                    "total_comparable_exams": 2,
                    "by_topic": {
                        "A": {"total_present_sittings": 2, "is_recurring_any_cohort": True},
                        "B": {"total_present_sittings": 2, "is_recurring_any_cohort": True},
                    },
                    "by_family": {
                        "FA": {"total_present_sittings": 2, "is_recurring_any_cohort": True},
                        "FB": {"total_present_sittings": 2, "is_recurring_any_cohort": True},
                    },
                },
                "td_tp_mapping": {
                    "schema_version": "1.2.0",
                    "bridges": [
                        {"family_id": "FA", "topic_id": "A", "source_ref": "td1.pdf#page=1", "exercise": "TD1 Ex1", "skill": "skill a"},
                        {"family_id": "FB", "topic_id": "B", "source_ref": "td1.pdf#page=2", "exercise": "TD1 Ex2", "skill": "skill b"},
                    ],
                },
            }
            profile = {"execution": "autonomous", "has_exams": True}
            pre = synthesis.build_prerequisite_graph(products, course_map=course_map, profile=profile, root=root, write=True)
            pre["nodes"]["concept:shared_lemma"] = {
                "id": "concept:shared_lemma",
                "kind": "concept",
                "label": "Shared lemma",
                "prerequisites": [],
                "mastered": False,
                "source_locator": "course.pdf",
                "evidence_gap": None,
                "termination": "source_backed_foundation",
            }
            pre["nodes"]["topic:A"]["prerequisites"].append("concept:shared_lemma")
            pre["nodes"]["topic:A"]["termination"] = None
            pre["nodes"]["topic:B"]["prerequisites"].append("concept:shared_lemma")
            pre["nodes"]["topic:B"]["termination"] = None
            subject_state.atomic_write_json(root / synthesis.PREREQUISITE_GRAPH_REL, pre)

            synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            persisted = synthesis.load_prerequisite_graph(root)
            self.assertIn("concept:shared_lemma", persisted["nodes"]["topic:A"]["prerequisites"])
            self.assertIn("concept:shared_lemma", persisted["nodes"]["topic:B"]["prerequisites"])

        # Mastery flip invalidates stale pre-draft graph instead of reusing mastered=False.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mastery"
            course_map = {
                "schema_version": "1.2.0",
                "topics": [
                    {"topic_id": "A", "title": "Topic A", "prerequisites": ["B"], "locator": "course.pdf", "pages": [1, 2]},
                    {"topic_id": "B", "title": "Topic B", "prerequisites": [], "locator": "course.pdf", "pages": [3, 4]},
                ],
            }
            products = {
                "topic_priorities": {
                    "schema_version": "1.2.0",
                    "priorities": [{"family_id": "FA", "topic_id": "A", "topic_ids": ["A"], "label": "Task A", "tier": "core", "rank": 1}],
                },
                "frequency_matrix": {
                    "schema_version": "1.2.0",
                    "total_comparable_exams": 2,
                    "by_topic": {"A": {"total_present_sittings": 2, "is_recurring_any_cohort": True}},
                    "by_family": {"FA": {"total_present_sittings": 2, "is_recurring_any_cohort": True}},
                },
            }
            synthesis.build_prerequisite_graph(products, course_map=course_map, profile={"execution": "autonomous"}, root=root, write=True)
            # Now mark B mastered AND remove A->B edge in course_map (stale graph still has mastered=False and B).
            course_map_mastered = {
                "schema_version": "1.2.0",
                "topics": [
                    {"topic_id": "A", "title": "Topic A", "prerequisites": [], "locator": "course.pdf", "pages": [1, 2]},
                    {"topic_id": "B", "title": "Topic B", "prerequisites": [], "locator": "course.pdf", "pages": [3, 4]},
                ],
            }
            profile_mastered = {"execution": "autonomous", "mastered_topics": ["B"]}
            synthesis.build_study_plan(products, course_map=course_map_mastered, profile=profile_mastered, root=root, write=True)
            persisted = synthesis.load_prerequisite_graph(root)
            self.assertNotIn("topic:B", persisted["nodes"]["topic:A"]["prerequisites"])

    def test_valid_recursive_chain_persists_before_study_plan_drafting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_chain_fixture(root)

            pre_graph = synthesis.build_prerequisite_graph(
                products,
                course_map=course_map,
                profile=profile,
                root=root,
                write=True,
            )
            graph_path = root / subject_state.STATE_DIR_NAME / "planning" / "prerequisite-graph.json"
            self.assertTrue(graph_path.is_file())
            self.assertEqual(pre_graph["schema_version"], synthesis.PREREQUISITE_GRAPH_SCHEMA_VERSION)
            self.assertTrue(pre_graph["validation"]["ok"])
            self.assertIn("qt:FAM-eigen", pre_graph["targets"]["question_types"])
            self.assertEqual(pre_graph["targets"]["study_tasks"], [])
            self.assertEqual(
                pre_graph["chains"]["qt:FAM-eigen"],
                [["qt:FAM-eigen", "topic:eigenvalues", "topic:determinants", "topic:matrices"]],
            )
            self.assertEqual(pre_graph["nodes"]["topic:matrices"]["termination"], "source_backed_foundation")
            self.assertIn("topic:matrices", pre_graph["terminal_endpoints"]["source_backed_foundations"])

            # Loading back returns the exact persisted document.
            loaded = synthesis.load_prerequisite_graph(root)
            self.assertEqual(loaded, pre_graph)

            # Independent validation confirms every chain terminates cleanly.
            val = synthesis.validate_prerequisite_graph(loaded, raise_on_error=True)
            self.assertTrue(val["ok"])
            self.assertEqual(val["violations"], [])

            # Drafting the study plan attaches study_task nodes linked to the persisted graph.
            plan = synthesis.build_study_plan(
                products,
                course_map=course_map,
                profile=profile,
                root=root,
                write=True,
            )
            self.assertEqual(plan["prerequisite_graph_rel"], synthesis.PREREQUISITE_GRAPH_REL)
            self.assertTrue(plan["requires_prerequisite_graph"])
            persisted = json.loads(graph_path.read_text(encoding="utf-8"))
            all_task_ids = [f"task:{t['id']}" for t in plan["tasks"] + plan["optional_tasks"]]
            self.assertEqual(sorted(persisted["targets"]["study_tasks"]), sorted(all_task_ids))
            exam_task = next(t for t in plan["tasks"] if t.get("family_id") == "FAM-eigen")
            self.assertIn(
                [f"task:{exam_task['id']}", "qt:FAM-eigen", "topic:eigenvalues", "topic:determinants", "topic:matrices"],
                persisted["chains"][f"task:{exam_task['id']}"],
            )
            val_with_plan = synthesis.validate_prerequisite_graph(persisted, study_plan=plan, raise_on_error=True)
            self.assertTrue(val_with_plan["ok"])

    def test_mastered_topic_terminates_recursion_without_hiding_downstream_ungrounded_prereq(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_chain_fixture(root)
            # Remove matrices (making determinants' upstream prerequisite ungrounded/missing)
            # and declare determinants mastered.
            course_map["topics"] = [t for t in course_map["topics"] if t["topic_id"] != "matrices"]
            course_map["topics"][0]["prerequisites"] = ["missing_arithmetic_basics"]
            if isinstance(products.get("frequency_matrix", {}).get("by_topic"), dict):
                products["frequency_matrix"]["by_topic"].pop("matrices", None)
            profile_mastered = {**profile, "mastered_topics": ["determinants"]}

            graph = synthesis.build_prerequisite_graph(
                products,
                course_map=course_map,
                profile=profile_mastered,
                root=root,
                write=True,
            )
            self.assertEqual(graph["nodes"]["topic:determinants"]["termination"], "mastered_topic")
            self.assertTrue(graph["nodes"]["topic:determinants"]["mastered"])
            self.assertEqual(graph["nodes"]["topic:determinants"]["prerequisites"], [])
            self.assertEqual(graph["nodes"]["topic:determinants"]["stopped_prerequisites"], ["missing_arithmetic_basics"])
            self.assertNotIn("topic:missing_arithmetic_basics", graph["nodes"])
            self.assertIn("topic:determinants", graph["terminal_endpoints"]["mastered_topics"])
            self.assertEqual(
                graph["chains"]["qt:FAM-eigen"],
                [["qt:FAM-eigen", "topic:eigenvalues", "topic:determinants"]],
            )

            # Downstream study plan skips unchecked intro readings/bridging for mastered topic
            # while still building tasks for eigenvalues.
            plan = synthesis.build_study_plan(
                products,
                course_map=course_map,
                profile=profile_mastered,
                root=root,
                write=True,
            )
            self.assertFalse(any(g["kind"] == "missing_foundation" for g in plan["gaps"]))

            # A downstream ungrounded sibling prerequisite on eigenvalues is NOT masked by determinants' mastery.
            persisted = synthesis.load_prerequisite_graph(root)
            assert persisted is not None
            tampered = json.loads(json.dumps(persisted))
            tampered["nodes"]["topic:ungrounded_sibling"] = {
                "id": "topic:ungrounded_sibling",
                "kind": "topic",
                "label": "Ungrounded sibling",
                "topic_id": "ungrounded_sibling",
                "prerequisites": [],
                "mastered": False,
                "evidence_gap": None,
                "termination": None,
            }
            tampered["nodes"]["topic:eigenvalues"]["prerequisites"].append("topic:ungrounded_sibling")
            res = synthesis.validate_prerequisite_graph(tampered, study_plan=plan)
            self.assertFalse(res["ok"])
            self.assertTrue(any(v["kind"] == "ungrounded_prerequisite" and v.get("node_id") == "topic:ungrounded_sibling" for v in res["violations"]))

    def test_mastered_topic_declared_outside_course_map_terminates_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_chain_fixture(root)
            course_map["topics"][0]["prerequisites"] = ["high_school_algebra"]
            profile_mastered = {**profile, "mastered_topics": ["high_school_algebra"]}
            graph = synthesis.build_prerequisite_graph(
                products,
                course_map=course_map,
                profile=profile_mastered,
            )
            self.assertEqual(graph["nodes"]["topic:high_school_algebra"]["termination"], "mastered_topic")
            self.assertTrue(graph["nodes"]["topic:high_school_algebra"]["mastered"])
            self.assertIn("topic:high_school_algebra", graph["terminal_endpoints"]["mastered_topics"])

    def test_missing_foundation_evidence_gaps_and_inline_callout_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_chain_fixture(root)
            # Remove matrices' locator so it becomes an auto-detected missing foundation,
            # and add an explicit missing foundation targeting the exam_practice task on eigenvalues.
            course_map["topics"][0]["locator"] = ""
            course_map["topics"][2]["missing_foundations"] = [
                {
                    "foundation": "Complex numbers",
                    "detail": "Characteristic polynomials can yield complex roots; review complex arithmetic first.",
                    "dependent_task_kind": "exam_practice",
                }
            ]

            pre_graph = synthesis.build_prerequisite_graph(
                products,
                course_map=course_map,
                profile=profile,
                root=root,
                write=True,
            )
            self.assertTrue(pre_graph["validation"]["ok"])
            self.assertEqual(pre_graph["nodes"]["topic:matrices"]["termination"], "missing_foundation_gap")
            self.assertEqual(pre_graph["nodes"]["topic:matrices"]["evidence_gap"]["kind"], "missing_foundation")
            self.assertIn("topic:matrices", pre_graph["terminal_endpoints"]["missing_foundation_gaps"])

            plan = synthesis.build_study_plan(
                products,
                course_map=course_map,
                profile=profile,
                root=root,
                write=True,
            )
            graph = synthesis.load_prerequisite_graph(root)
            assert graph is not None
            self.assertTrue(synthesis.validate_prerequisite_graph(graph, study_plan=plan)["ok"])
            # Explicit task-specific missing foundation is bound to the exam_practice task node.
            exam_task = next(t for t in plan["tasks"] if t["kind"] == "exam_practice")
            read_eigen = next(t for t in plan["tasks"] if t["kind"] == "read" and t["topic_id"] == "eigenvalues")
            self.assertTrue(any("complex" in p for p in graph["nodes"][f"task:{exam_task['id']}"]["prerequisites"]))
            self.assertFalse(any("complex" in p for p in graph["nodes"][f"task:{read_eigen['id']}"]["prerequisites"]))

            # Removing the inline callout from the dependent task causes validation to reject.
            stripped_plan = json.loads(json.dumps(plan))
            for task in stripped_plan["tasks"]:
                task.pop("missing_foundations", None)
            res = synthesis.validate_prerequisite_graph(graph, study_plan=stripped_plan)
            self.assertFalse(res["ok"])
            self.assertTrue(any(v["kind"] == "unflagged_missing_foundation" for v in res["violations"]))

            # Placing the callout ONLY on a later task after an earlier dependent task jumps ahead is rejected.
            late_plan = json.loads(json.dumps(plan))
            for task in late_plan["tasks"]:
                task.pop("missing_foundations", None)
            late_plan["optional_tasks"] = list(late_plan["optional_tasks"]) + [
                {
                    "id": "T99",
                    "kind": "exam_practice",
                    "topic_id": "eigenvalues",
                    "title": "Later task carrying callout",
                    "missing_foundations": [
                        {"foundation": "Complex numbers", "detail": "Too late for earlier task."}
                    ],
                }
            ]
            res_late = synthesis.validate_prerequisite_graph(graph, study_plan=late_plan)
            self.assertFalse(res_late["ok"])
            self.assertTrue(
                any(
                    v["kind"] == "unflagged_missing_foundation" and v.get("task_id") == exam_task["id"]
                    for v in res_late["violations"]
                )
            )

    def test_rejects_cycles_dangling_refs_and_ungrounded_leaves(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_chain_fixture(root)

            # 1. Multi-node cycle in course_map prevents persisting either artifact.
            cyclic_cm = json.loads(json.dumps(course_map))
            cyclic_cm["topics"][0]["prerequisites"] = ["eigenvalues"]
            with self.assertRaises(synthesis.PrerequisiteGraphError) as ctx:
                synthesis.build_prerequisite_graph(products, course_map=cyclic_cm, profile=profile, root=root, write=True)
            self.assertTrue(any(v["kind"] == "cycle" for v in ctx.exception.violations))
            graph_path = root / subject_state.STATE_DIR_NAME / "planning" / "prerequisite-graph.json"
            plan_path = root / subject_state.STATE_DIR_NAME / "planning" / "study-plan.json"
            self.assertFalse(graph_path.exists())

            with self.assertRaises(synthesis.PrerequisiteGraphError):
                synthesis.build_study_plan(products, course_map=cyclic_cm, profile=profile, root=root, write=True)
            self.assertFalse(plan_path.exists())

            # 2. Self-loop cycle rejected by validator.
            self_loop = {
                "schema_version": synthesis.PREREQUISITE_GRAPH_SCHEMA_VERSION,
                "nodes": {
                    "topic:a": {
                        "id": "topic:a",
                        "kind": "topic",
                        "label": "A",
                        "prerequisites": ["topic:a"],
                        "mastered": False,
                        "evidence_gap": None,
                        "termination": None,
                    }
                },
                "targets": {"question_types": [], "study_tasks": []},
            }
            res_loop = synthesis.validate_prerequisite_graph(self_loop)
            self.assertFalse(res_loop["ok"])
            self.assertTrue(any(v["kind"] == "cycle" for v in res_loop["violations"]))

            # 3. Dangling prerequisite and target references rejected.
            dangling = {
                "schema_version": synthesis.PREREQUISITE_GRAPH_SCHEMA_VERSION,
                "nodes": {
                    "topic:a": {
                        "id": "topic:a",
                        "kind": "topic",
                        "label": "A",
                        "prerequisites": ["topic:missing"],
                        "mastered": False,
                        "evidence_gap": None,
                        "termination": None,
                    }
                },
                "targets": {"question_types": ["qt:ghost"], "study_tasks": []},
            }
            res_dang = synthesis.validate_prerequisite_graph(dangling)
            self.assertFalse(res_dang["ok"])
            dangling_kinds = [v["kind"] for v in res_dang["violations"]]
            self.assertEqual(dangling_kinds.count("dangling_reference"), 2)

            # 4. Invalid termination claim (source_backed_foundation without locator) rejected.
            bad_term = {
                "schema_version": synthesis.PREREQUISITE_GRAPH_SCHEMA_VERSION,
                "nodes": {
                    "topic:a": {
                        "id": "topic:a",
                        "kind": "topic",
                        "label": "A",
                        "prerequisites": [],
                        "mastered": False,
                        "evidence_gap": None,
                        "termination": "source_backed_foundation",
                    }
                },
                "targets": {"question_types": [], "study_tasks": []},
            }
            res_term = synthesis.validate_prerequisite_graph(bad_term)
            self.assertFalse(res_term["ok"])
            self.assertTrue(any(v["kind"] == "invalid_termination" for v in res_term["violations"]))

            # 5. build_study_plan rejects an explicitly supplied invalid prerequisite_graph before writing.
            with self.assertRaises(synthesis.PrerequisiteGraphError):
                synthesis.build_study_plan(
                    products,
                    course_map=course_map,
                    profile=profile,
                    prerequisite_graph=dangling,
                    root=root,
                    write=True,
                )
            self.assertFalse(plan_path.exists())

    def test_cli_prerequisites_validate_prerequisites_and_brief_linkage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_chain_fixture(root)
            state_dir = subject_state.ensure_state_dir(root)
            synth_dir = state_dir / "synthesis"
            synth_dir.mkdir(parents=True, exist_ok=True)
            for key, fname in synthesis.SYNTHESIS_FILENAMES.items():
                subject_state.atomic_write_json(synth_dir / fname, products[key])
            subject_state.atomic_write_json(state_dir / curriculum.COURSE_MAP_FILENAME, course_map)
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile)

            def _run_cli(argv: list[str]) -> tuple[int, dict]:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = synthesis.main(argv)
                return code, json.loads(buf.getvalue())

            # Missing persisted graph fails validation CLI with exit code 2.
            code_missing, res_missing = _run_cli(["validate-prerequisites", "--root", str(root), "--json"])
            self.assertEqual(code_missing, 2)
            self.assertFalse(res_missing["ok"])

            # Explicit stage command emits persisted prerequisite-graph.json before study-plan drafting.
            code_build, res_build = _run_cli(["prerequisites", "--root", str(root), "--write", "--json"])
            self.assertEqual(code_build, 0)
            self.assertTrue(res_build["ok"])
            graph_path = state_dir / "planning" / "prerequisite-graph.json"
            self.assertTrue(graph_path.is_file())
            self.assertFalse((state_dir / "planning" / "study-plan.json").exists())

            code_val, res_val = _run_cli(["validate-prerequisites", "--root", str(root), "--json"])
            self.assertEqual(code_val, 0)
            self.assertTrue(res_val["ok"])

            # Brief references the persisted graph and includes a compact summary.
            brief = synthesis.build_planner_brief(products, profile=profile, root=root, write=True)
            self.assertIn(synthesis.PREREQUISITE_GRAPH_REL, brief["deeper_lookup_references"])
            self.assertEqual(brief["prerequisite_graph_summary"]["question_type_count"], 1)
            self.assertIn("topic:matrices", brief["prerequisite_graph_summary"]["terminal_endpoints"]["source_backed_foundations"])

            # Tampering with persisted graph (cycle) causes validate-prerequisites CLI to exit 1.
            tampered = json.loads(graph_path.read_text(encoding="utf-8"))
            tampered["nodes"]["topic:matrices"]["prerequisites"] = ["topic:eigenvalues"]
            tampered["nodes"]["topic:matrices"]["termination"] = None
            graph_path.write_text(json.dumps(tampered), encoding="utf-8")
            code_bad, res_bad = _run_cli(["validate-prerequisites", "--root", str(root), "--json"])
            self.assertEqual(code_bad, 1)
            self.assertFalse(res_bad["ok"])
            self.assertTrue(any(v["kind"] == "cycle" for v in res_bad["violations"]))

    def test_fresh_run_requires_valid_graph_before_review_and_publication(self) -> None:
        from tests.publication_fixture import READING_AUDIT, review_for_publication
        from tests.test_intake import make_base_capabilities

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_chain_fixture(root)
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

            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            brief = synthesis.build_planner_brief(products, profile=profile, study_plan=plan, root=root, write=True)
            dispatch = review_flow.prepare_planner_dispatch(root, brief=brief, capabilities=make_base_capabilities(), write=True)
            draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": plan,
                "omissions": [],
                "tradeoffs": ["Matrix basics precede determinants and eigenvalues."],
            }
            graph_path = state_dir / "planning" / "prerequisite-graph.json"
            valid_graph_bytes = graph_path.read_bytes()

            # Valid persisted graph succeeds in reviewer bundle and is attached for review.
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
            self.assertEqual(bundle["prerequisite_graph_rel"], synthesis.PREREQUISITE_GRAPH_REL)
            self.assertEqual(bundle["prerequisite_graph"]["schema_version"], synthesis.PREREQUISITE_GRAPH_SCHEMA_VERSION)

            review_for_publication(root, plan)

            # Deleting prerequisite-graph.json blocks review bundle, adjudication, and publication.
            graph_path.unlink()
            with self.assertRaisesRegex(review_flow.ReviewerBundleError, "prerequisite-graph"):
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
            with self.assertRaisesRegex(ValueError, "prerequisite-graph"):
                review_flow.record_adjudication(
                    root,
                    draft=draft,
                    review_output={
                        "findings": [],
                        "reading_minimality_audit": READING_AUDIT,
                        "checked_evidence": [{"target": "eigenvalues", "check": "Checked prereq chain"}],
                    },
                    decisions=[],
                    budget_free=True,
                )
            with self.assertRaisesRegex(review_flow.GateBlockedError, "prerequisite_graph"):
                checklist.publish_module_outputs(
                    root,
                    module_name="Linear Algebra",
                    study_plan=plan,
                    synthesis_products=products,
                )
            self.assertFalse((root / "Linear Algebra plan.md").exists())

            # Deleting prerequisite-graph.json automatically invalidated approvals (gate_revision bumped).
            rev = subject_state.StateManifest(root).load()["gate_revision"]
            self.assertEqual(rev, 2)
            intake.approve_gate(root, "draft", revision=rev)

            # Corrupting prerequisite-graph.json (cycle) also blocks review and publication.
            corrupt = json.loads(valid_graph_bytes.decode("utf-8"))
            corrupt["nodes"]["topic:matrices"]["prerequisites"] = ["topic:eigenvalues"]
            corrupt["nodes"]["topic:matrices"]["termination"] = None
            graph_path.write_text(json.dumps(corrupt), encoding="utf-8")
            with self.assertRaisesRegex(review_flow.ReviewerBundleError, "[Cc]yclic"):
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
            with self.assertRaisesRegex((ValueError, review_flow.GateBlockedError), "[Cc]yclic|adjudicated_plan"):
                checklist.publish_module_outputs(
                    root,
                    module_name="Linear Algebra",
                    study_plan=plan,
                    synthesis_products=products,
                )

            # Restoring the valid persisted graph and re-approving at the new revision allows publication to succeed.
            graph_path.write_bytes(valid_graph_bytes)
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

    def test_legacy_v2_subject_state_remains_readable_without_prerequisite_graph(self) -> None:
        from tests.publication_fixture import READING_AUDIT, review_for_publication
        from tests.test_intake import make_base_capabilities

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_chain_fixture(root)
            state_dir = subject_state.ensure_state_dir(root)
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile)
            subject_state.StateManifest(root).init(subject_name="Linear Algebra")
            manifest = subject_state.StateManifest(root)
            st = manifest.load()
            st["execution"] = "interactive"
            st["gate_revision"] = 1
            st["approvals"] = {
                stage: {"revision": 1, "status": "approved", "note": "legacy"}
                for stage in ("intake", "course_map", "evidence_synthesis", "draft", "adjudicated_plan", "checklists")
            }
            manifest.save(st)

            # Construct legacy v2.0.0 study-plan.json (schema_version 1.2.0, no prerequisite_graph_rel / no graph file).
            legacy_plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, write=False)
            self.assertNotIn("prerequisite_graph_rel", legacy_plan)
            self.assertNotIn("requires_prerequisite_graph", legacy_plan)
            subject_state.atomic_write_json(state_dir / "planning" / "study-plan.json", legacy_plan)
            self.assertIsNone(synthesis.load_prerequisite_graph(root))

            draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": legacy_plan,
                "omissions": [],
                "tradeoffs": ["Legacy v2.0.0 plan without persisted prerequisite graph."],
            }
            brief = synthesis.build_planner_brief(products, profile=profile, study_plan=legacy_plan, root=root, write=True)
            dispatch = review_flow.prepare_planner_dispatch(root, brief=brief, capabilities=make_base_capabilities(), write=True)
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
            self.assertNotIn("prerequisite_graph", bundle)

            review_for_publication(root, legacy_plan)
            review_flow.record_adjudication(
                root,
                draft=draft,
                review_output={
                    "findings": [],
                    "reading_minimality_audit": READING_AUDIT,
                    "checked_evidence": [{"target": "eigenvalues", "check": "Legacy upgrade checked"}],
                },
                decisions=[],
                budget_free=True,
                write=True,
            )
            review_flow.require_verified_publication(state_dir, manifest.load(), profile, legacy_plan)

    def test_review_fix_regressions(self) -> None:
        from tests.publication_fixture import READING_AUDIT
        from tests.test_intake import make_base_capabilities

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            course_map, products, profile = _make_chain_fixture(root)

            # (c.1) Exam-backed root topic lacking a course reading locator builds cleanly without crashing.
            c1_cm = json.loads(json.dumps(course_map))
            c1_cm["topics"] = [dict(c1_cm["topics"][2], prerequisites=[], locator="")]
            c1_plan = synthesis.build_study_plan(products, course_map=c1_cm, profile=profile, root=root / "c1", write=True)
            self.assertTrue(any(g["kind"] == "missing_reading_evidence" for g in c1_plan["gaps"]))

            # (c.2) Ungrounded prerequisite topic with its own TD/TP task attaches inline callout and builds cleanly.
            c2_cm = json.loads(json.dumps(course_map))
            c2_cm["topics"][0]["locator"] = ""
            c2_cm["topics"][0]["td_links"] = [
                {"td_id": "td0-ex1", "source_id": "TD00", "locator": "TD/td1.pdf", "pages": [1, 1], "exercise": "Warmup"}
            ]
            c2_plan = synthesis.build_study_plan(products, course_map=c2_cm, profile=profile, root=root / "c2", write=True)
            mat_task = next(t for t in c2_plan["tasks"] if t["topic_id"] == "matrices")
            self.assertTrue(mat_task.get("missing_foundations"))

            # (c.3) Scope expansion stops at mastered topic and does not pull unmastered upstream prerequisite.
            c3_cm = json.loads(json.dumps(course_map))
            c3_cm["topics"][0]["locator"] = ""
            c3_profile = {**profile, "mastered_topics": ["determinants"], "scope_topics": ["eigenvalues"]}
            c3_graph = synthesis.build_prerequisite_graph(products, course_map=c3_cm, profile=c3_profile)
            self.assertNotIn("topic:matrices", c3_graph["nodes"])
            self.assertEqual(c3_graph["terminal_endpoints"]["mastered_topics"], ["topic:determinants"])
            self.assertEqual(c3_graph["terminal_endpoints"]["missing_foundation_gaps"], [])

            # (c.4) Blank detail in inline callout rejected; nested-only task in core_topics checked.
            c4_plan = synthesis.build_study_plan(products, course_map=c2_cm, profile=profile, root=root / "c4", write=True)
            c4_graph = synthesis.load_prerequisite_graph(root / "c4")
            assert c4_graph is not None
            blank_detail = json.loads(json.dumps(c4_plan))
            for task in blank_detail["tasks"]:
                for mf in task.get("missing_foundations") or ():
                    mf["detail"] = "   "
            res_blank = synthesis.validate_prerequisite_graph(c4_graph, study_plan=blank_detail)
            self.assertFalse(res_blank["ok"])
            self.assertTrue(any(v["kind"] == "unflagged_missing_foundation" for v in res_blank["violations"]))

            nested_only = {
                "tasks": [],
                "optional_tasks": [],
                "core_topics": [{"topic_id": "eigenvalues", "tasks": [{"id": "T99", "kind": "read", "topic_id": "eigenvalues"}]}],
            }
            res_nested = synthesis.validate_prerequisite_graph(c4_graph, study_plan=nested_only)
            self.assertFalse(res_nested["ok"])
            self.assertTrue(any(v["kind"] == "missing_task_node" and v.get("task_id") == "T99" for v in res_nested["violations"]))

            # (c.5) mastered=true with termination=None treated consistently as terminal (ignores upstream cycle/dangling).
            mastered_none = {
                "schema_version": synthesis.PREREQUISITE_GRAPH_SCHEMA_VERSION,
                "nodes": {
                    "topic:m": {
                        "id": "topic:m",
                        "kind": "topic",
                        "label": "Mastered",
                        "prerequisites": ["topic:missing_upstream"],
                        "mastered": True,
                        "evidence_gap": None,
                        "termination": None,
                    }
                },
                "targets": {"question_types": [], "study_tasks": []},
            }
            self.assertTrue(synthesis.validate_prerequisite_graph(mastered_none)["ok"])

            # (c.6) study_task leaf with source_locator and no prerequisites is rejected.
            orphan_task = {
                "schema_version": synthesis.PREREQUISITE_GRAPH_SCHEMA_VERSION,
                "nodes": {
                    "task:T01": {
                        "id": "task:T01",
                        "kind": "study_task",
                        "label": "Orphan",
                        "prerequisites": [],
                        "source_locator": "TD/td1.pdf",
                        "mastered": False,
                        "evidence_gap": None,
                        "termination": None,
                    }
                },
                "targets": {"question_types": [], "study_tasks": ["task:T01"]},
            }
            self.assertFalse(synthesis.validate_prerequisite_graph(orphan_task)["ok"])

            # (c.7) Colliding concept gap slugs with different details do not overwrite each other.
            c7_cm = json.loads(json.dumps(course_map))
            c7_cm["topics"][0]["missing_foundations"] = [{"foundation": "Set-theory", "detail": "Detail A"}]
            c7_cm["topics"][1]["missing_foundations"] = [{"foundation": "Set theory", "detail": "Detail B"}]
            c7_graph = synthesis.build_prerequisite_graph(products, course_map=c7_cm, profile=profile)
            gap_details = {
                (n.get("evidence_gap") or {}).get("detail")
                for n in c7_graph["nodes"].values()
                if n.get("kind") == "concept"
            }
            self.assertEqual(gap_details, {"Detail A", "Detail B"})

            # (a.2) Valid-but-empty supplied prerequisite_graph cannot be silently discarded by build_study_plan.
            empty_valid = {
                "schema_version": synthesis.PREREQUISITE_GRAPH_SCHEMA_VERSION,
                "nodes": {},
                "targets": {"question_types": [], "study_tasks": []},
            }
            with self.assertRaises(synthesis.PrerequisiteGraphError):
                synthesis.build_study_plan(products, course_map=course_map, profile=profile, prerequisite_graph=empty_valid)

            # (a.1) Stripping plan markers and deleting graph still blocks review when state.json recorded fresh run.
            a1_root = root / "a1"
            state_dir = subject_state.ensure_state_dir(a1_root)
            subject_state.atomic_write_json(state_dir / "student-profile.json", profile)
            subject_state.StateManifest(a1_root).init(subject_name="Linear Algebra")
            manifest = subject_state.StateManifest(a1_root)
            st = manifest.load()
            st["execution"] = "interactive"
            st["gate_revision"] = 1
            st.setdefault("approvals", {})["draft"] = {"revision": 1, "status": "approved", "note": "ok"}
            manifest.save(st)
            a1_plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=a1_root, write=True)
            a1_state = manifest.load()
            self.assertTrue(a1_state.get("requires_prerequisite_graph"))
            self.assertEqual(a1_state.get("prerequisite_graph_rel"), synthesis.PREREQUISITE_GRAPH_REL)
            (state_dir / "planning" / "prerequisite-graph.json").unlink()
            stripped_plan = {k: v for k, v in a1_plan.items() if k not in {"prerequisite_graph_rel", "requires_prerequisite_graph"}}
            subject_state.atomic_write_json(state_dir / "planning" / "study-plan.json", stripped_plan)
            brief = synthesis.build_planner_brief(products, profile=profile, study_plan=stripped_plan, root=a1_root, write=True)
            dispatch = review_flow.prepare_planner_dispatch(a1_root, brief=brief, capabilities=make_base_capabilities(), write=True)
            stripped_draft = {"author_role": "fresh_planner", "planning_mode": "simplified", "complete": True, "study_plan": stripped_plan, "omissions": [], "tradeoffs": ["ok"]}
            with self.assertRaisesRegex(review_flow.ReviewerBundleError, "prerequisite-graph"):
                review_flow.prepare_reviewer_bundle(
                    a1_root, draft=stripped_draft, student_requirements=profile, course_map=course_map,
                    evidence_products=products, raw_subparts=[], planner_context_id=dispatch["context_id"],
                    simplified_planning=True,
                )
            with self.assertRaisesRegex(review_flow.ReviewerValidationError, "prerequisite-graph"):
                review_flow.record_adjudication(
                    a1_root, draft=stripped_draft,
                    review_output={"findings": [], "reading_minimality_audit": READING_AUDIT, "checked_evidence": [{"target": "eigenvalues", "check": "Checked prereq chain"}]},
                    decisions=[], budget_free=True,
                )


if __name__ == "__main__":
    unittest.main()
