"""Automated CI tests for evidence synthesis, denominators, TD/TP bridges, and traceability (B12, D02, D03, D04, D14)."""
from __future__ import annotations

import tempfile
from pathlib import Path
import unittest

from scripts import checklist, curriculum, evidence, subject_state, synthesis


class TestPatternLabelValidation(unittest.TestCase):
    def test_rejects_vague_chapter_only_labels_and_accepts_actionable_patterns(self) -> None:
        vague_labels = [
            "",
            "   ",
            "Trees",
            "Algebra",
            "Linear algebra",
            "Chapter 2",
            "Chapter 2: Trees",
            "Ch. 3 - Graphs",
            "Unit 4",
            "Section 1.2",
            "Binary trees",
            "Sorting",
            "Trees and graphs",
        ]
        for label in vague_labels:
            with self.subTest(label=label):
                with self.assertRaises(synthesis.VaguePatternLabelError):
                    synthesis.validate_pattern_label(label)

        valid_labels = [
            "Sort a queue in descending order using insertion sort",
            "Trace iterative DFS on a directed graph",
            "Draw an expression tree from postfix tokens",
            "Implement matrix multiplication with dimension check",
            "Prove invertibility via the determinant criterion",
        ]
        for label in valid_labels:
            with self.subTest(label=label):
                result = synthesis.validate_pattern_label(label)
                self.assertTrue(result["valid"])
                self.assertTrue(result["action_verb"])

    def test_distinguishes_draw_vs_code_trace_vs_prove_and_recursive_vs_iterative(self) -> None:
        draw_info = synthesis.validate_pattern_label("Draw an expression tree from postfix tokens")
        code_info = synthesis.validate_pattern_label("Implement an expression tree evaluator in C")
        trace_info = synthesis.validate_pattern_label("Trace recursive DFS traversal on a directed graph")
        prove_info = synthesis.validate_pattern_label("Prove termination of iterative DFS traversal")

        self.assertEqual(draw_info["modality"], "draw")
        self.assertEqual(code_info["modality"], "code")
        self.assertNotEqual(draw_info["modality"], code_info["modality"])

        self.assertEqual(trace_info["modality"], "trace")
        self.assertEqual(prove_info["modality"], "prove")
        self.assertNotEqual(trace_info["modality"], prove_info["modality"])

        self.assertEqual(trace_info["recursion_style"], "recursive")
        self.assertEqual(prove_info["recursion_style"], "iterative")
        self.assertNotEqual(trace_info["recursion_style"], prove_info["recursion_style"])


class TestRelationshipTaxonomy(unittest.TestCase):
    def test_exact_repetition_counts_for_recurrence(self) -> None:
        src = {"id": "Q1", "action": "trace", "technique": "dfs", "input": "graph", "direction": "forward"}
        tgt = {"id": "Q2", "action": "trace", "technique": "dfs", "input": "graph", "direction": "forward"}
        rel = synthesis.classify_relationship(
            src,
            tgt,
            declared_kind="exact_repetition",
            evidence="Same DFS trace with renamed vertices",
            confidence="high",
        )
        self.assertEqual(rel["relationship"], "exact_repetition")
        self.assertTrue(rel["counts_for_recurrence"])
        self.assertEqual(rel["changes"], [])
        self.assertEqual(rel["confidence"], "high")

    def test_modified_repetition_requires_naming_every_detected_change(self) -> None:
        td_item = {
            "id": "TD1-Q2",
            "action": "sort",
            "technique": "insertion_sort",
            "input": "array",
            "direction": "ascending",
        }
        exam_item = {
            "id": "Q1",
            "action": "sort",
            "technique": "insertion_sort",
            "input": "queue",
            "direction": "descending",
        }
        # Reject empty changes
        with self.assertRaises(synthesis.RelationshipValidationError):
            synthesis.classify_relationship(
                td_item, exam_item, declared_kind="modified_repetition", changes=[]
            )

        # Reject naming only direction reversal when input also changed (array -> queue)
        with self.assertRaises(synthesis.RelationshipValidationError):
            synthesis.classify_relationship(
                td_item,
                exam_item,
                declared_kind="modified_repetition",
                changes=[
                    {
                        "dimension": "direction",
                        "from": "ascending",
                        "to": "descending",
                        "description": "reverse order",
                    }
                ],
            )

        # Accept when both changes are explicitly named
        rel = synthesis.classify_relationship(
            td_item,
            exam_item,
            declared_kind="modified_repetition",
            changes=[
                {
                    "dimension": "input",
                    "from": "array",
                    "to": "queue",
                    "description": "FIFO queue replaces random-access array",
                },
                {
                    "dimension": "direction",
                    "from": "ascending",
                    "to": "descending",
                    "description": "reverse ordering from ascending to descending",
                },
            ],
            evidence="TD sort adapted to queue in descending order",
            confidence="high",
        )
        self.assertEqual(rel["relationship"], "modified_repetition")
        self.assertTrue(rel["counts_for_recurrence"])
        self.assertEqual({c["dimension"] for c in rel["changes"]}, {"input", "direction"})

    def test_combined_repetition_preserves_components_and_combined_family(self) -> None:
        src = {"id": "Q1", "action": "combine", "technique": "sort_and_tree"}
        tgt = {"id": "Q4", "action": "combine", "technique": "sort_and_tree"}
        with self.assertRaises(synthesis.RelationshipValidationError):
            synthesis.classify_relationship(
                src, tgt, declared_kind="combined_repetition", component_ids=["Q1"]
            )
        with self.assertRaises(synthesis.RelationshipValidationError):
            synthesis.classify_relationship(
                src,
                tgt,
                declared_kind="combined_repetition",
                component_ids=["Q1", "Q2"],
                combined_family_id="",
            )
        rel = synthesis.classify_relationship(
            src,
            tgt,
            declared_kind="combined_repetition",
            component_ids=["Q1", "Q2"],
            component_families=["FAM-sort-array", "FAM-draw-tree"],
            combined_family_id="FAM-sort-then-build-tree",
            evidence="Combines queue sorting with expression tree construction",
            confidence="high",
        )
        self.assertEqual(rel["relationship"], "combined_repetition")
        self.assertTrue(rel["counts_for_recurrence"])
        self.assertEqual(rel["component_ids"], ["Q1", "Q2"])
        self.assertEqual(rel["component_families"], ["FAM-sort-array", "FAM-draw-tree"])
        self.assertEqual(rel["combined_family_id"], "FAM-sort-then-build-tree")

    def test_chapter_only_similarity_is_excluded_from_recurrence(self) -> None:
        src = {"id": "Q1", "action": "sort", "technique": "insertion_sort"}
        tgt = {"id": "Q3", "action": "draw", "technique": "expression_tree"}
        rel = synthesis.classify_relationship(
            src,
            tgt,
            declared_kind="chapter_only_similarity",
            evidence="Both sit in Data Structures chapter without sharing the sorting skill",
            confidence="high",
        )
        self.assertEqual(rel["relationship"], "chapter_only_similarity")
        self.assertFalse(rel["counts_for_recurrence"])

    def test_invalid_relationship_type_rejected(self) -> None:
        with self.assertRaises(synthesis.RelationshipValidationError):
            synthesis.classify_relationship({"id": "Q1"}, {"id": "Q2"}, declared_kind="vague_match")


class TestSharedMarksPreservation(unittest.TestCase):
    def test_eight_point_exercise_with_two_techniques_stays_shared_never_double_counted(self) -> None:
        exercises = [
            {
                "canonical_exercise_id": "E001",
                "canonical_assessment_id": "A001",
                "printed_marks": 8,
                "correction_marks": None,
            }
        ]
        subquestions = [
            {
                "canonical_id": "Q001",
                "canonical_exercise_id": "E001",
                "canonical_assessment_id": "A001",
                "family_id": "FAM-sort-queue",
                "topic_ids": ["TOP01"],
                "final_scope": "in_scope",
                "printed_marks": None,
            },
            {
                "canonical_id": "Q002",
                "canonical_exercise_id": "E001",
                "canonical_assessment_id": "A001",
                "family_id": "FAM-prove-invariant",
                "topic_ids": ["TOP02"],
                "final_scope": "in_scope",
                "printed_marks": None,
            },
        ]
        result = synthesis.allocate_marks(exercises, subquestions)
        self.assertEqual(result["total_unique_marks"], 8)
        self.assertIn("E001", result["shared_pools"])
        self.assertEqual(result["shared_pools"]["E001"]["shared_total"], 8)
        self.assertEqual(result["shared_pools"]["E001"]["techniques"], ["FAM-prove-invariant", "FAM-sort-queue"])

        for qid in ("Q001", "Q002"):
            alloc = result["by_question"][qid]
            self.assertEqual(alloc["status"], "shared")
            self.assertTrue(alloc["shared"])
            self.assertEqual(alloc["parent_exercise_id"], "E001")
            self.assertEqual(alloc["shared_total"], 8)
            self.assertIsNone(alloc["allocated_marks"])

        for fid in ("FAM-sort-queue", "FAM-prove-invariant"):
            fam_marks = result["by_family"][fid]
            self.assertEqual(fam_marks["direct_marks"], 0)
            self.assertEqual(fam_marks["shared_pool_ids"], ["E001"])
            self.assertEqual(fam_marks["shared_marks_upper_bound"], 8)
            self.assertIsNone(fam_marks["exclusive_total"])

    def test_printed_submarks_allocated_once_and_excluded_marks_never_transferred(self) -> None:
        exercises = [
            {"canonical_exercise_id": "E002", "canonical_assessment_id": "A001", "printed_marks": 10},
            {"canonical_exercise_id": "E003", "canonical_assessment_id": "A001", "printed_marks": None},
        ]
        subquestions = [
            {
                "canonical_id": "Q010",
                "canonical_exercise_id": "E002",
                "family_id": "FAM-compute-det",
                "topic_ids": ["TOP01"],
                "final_scope": "in_scope",
                "printed_marks": 6,
            },
            {
                "canonical_id": "Q011",
                "canonical_exercise_id": "E002",
                "family_id": "FAM-old-legacy",
                "topic_ids": [],
                "final_scope": "excluded",
                "printed_marks": 4,
            },
            {
                "canonical_id": "Q012",
                "canonical_exercise_id": "E003",
                "family_id": "FAM-trace-bfs",
                "topic_ids": ["TOP03"],
                "final_scope": "in_scope",
                "printed_marks": None,
            },
        ]
        result = synthesis.allocate_marks(exercises, subquestions)
        self.assertEqual(result["by_question"]["Q010"]["allocated_marks"], 6)
        self.assertEqual(result["by_question"]["Q010"]["status"], "direct")
        self.assertEqual(result["by_family"]["FAM-compute-det"]["direct_marks"], 6)
        self.assertEqual(result["total_unique_marks"], 6)

        self.assertEqual(len(result["excluded_marks"]), 1)
        excl = result["excluded_marks"][0]
        self.assertEqual(excl["canonical_id"], "Q011")
        self.assertEqual(excl["marks"], 4)
        self.assertFalse(excl["transferred"])
        self.assertIsNone(excl["reassigned_to"])

        # Unknown mark stays None, never 0
        self.assertEqual(result["by_question"]["Q012"]["status"], "unknown")
        self.assertIsNone(result["by_question"]["Q012"]["allocated_marks"])


class TestFrequencyMatrix(unittest.TestCase):
    def test_shared_family_credits_only_matching_questions_and_falls_back_for_untagged(self):
        assessments = [{"canonical_assessment_id": sid, "type": "final"} for sid in "123"]
        questions = [
            {"canonical_id": str(i), "canonical_assessment_id": sid, "family_id": "F",
             "topic_ids": tids, "source_locator": f"{i}.pdf"}
            for i, (sid, tids) in enumerate([("1", ["A"]), ("1", ["A"]), ("2", ["B"]), ("3", [])])
        ]
        matrix = synthesis.build_frequency_matrix([{"family_id": "F", "topic_ids": ["A", "B"]}],
                                                  assessments, questions)
        row = matrix["by_topic"]["A"]["cohorts"][0]
        self.assertEqual(row["present_sittings"], ["1", "3"])
        self.assertEqual(row["source_locators"], ["0.pdf", "1.pdf", "3.pdf"])
        self.assertEqual(row["question_types"][0]["ratio"], "2/3")
        self.assertEqual(matrix["by_topic"]["B"]["cohorts"][0]["present_sittings"], ["2", "3"])
        self.assertEqual(matrix["by_family"]["F"]["total_present_sittings"], 3)

    def test_shared_family_plan_counts_and_examples_match_the_topic(self):
        course = {"topics": [{"topic_id": tid, "title": tid} for tid in ("Trees", "Graphs")]}
        records = {
            "assessments": [{"canonical_assessment_id": sid, "type": "final"} for sid in "123"],
            "question_bank": [
                {"canonical_id": sid, "canonical_assessment_id": sid, "family_id": "F",
                 "action": "trace", "technique": "traversal", "topic_ids": [tid],
                 "source_locator": f"{sid}.pdf", "pages": [1, 1], "final_scope": "in_scope"}
                for sid, tid in [("1", "Trees"), ("2", "Graphs"), ("3", "Trees")]
            ],
        }
        products = synthesis.synthesize_evidence(records, course_map=course)
        plan = synthesis.build_study_plan(products, course_map=course)
        topics = {t["topic_id"]: t for t in plan["core_topics"] + plan["optional_topics"]}
        self.assertEqual(topics["Trees"]["recurrence"]["ratio"], "2/3")
        self.assertEqual(topics["Graphs"]["question_types"][0]["present_sittings"], 1)
        self.assertEqual([t["source_locator"] for t in topics["Graphs"]["tasks"]
                          if t["kind"] == "exam_practice"], ["2.pdf"])

    def test_b12_five_readable_finals_with_three_occurrences_and_two_indeterminate_scans(self) -> None:
        assessments = [
            {"canonical_assessment_id": f"A00{i}", "sitting_id": f"SIT00{i}", "year": 2019 + i, "type": "final", "instructor": "Prof. North", "course_edition": "current"}
            for i in range(1, 8)
        ]
        # SIT001, SIT002 (two subparts -> still counted once!), SIT003 contain FAM-trace-dfs
        # SIT004, SIT005 readable without FAM-trace-dfs (confirmed absent)
        # SIT006, SIT007 indeterminate (unreadable/missing pages)
        question_bank = [
            {"canonical_id": "Q1", "canonical_assessment_id": "A001", "sitting_id": "SIT001", "family_id": "FAM-trace-dfs", "final_scope": "in_scope", "printed_marks": 4, "constraints": ["directed"], "variant_id": "VAR-base", "confidence": "high"},
            {"canonical_id": "Q2", "canonical_assessment_id": "A002", "sitting_id": "SIT002", "family_id": "FAM-trace-dfs", "final_scope": "in_scope", "printed_marks": 3, "constraints": ["directed"], "variant_id": "VAR-base", "confidence": "high"},
            {"canonical_id": "Q3", "canonical_assessment_id": "A002", "sitting_id": "SIT002", "family_id": "FAM-trace-dfs", "final_scope": "in_scope", "printed_marks": 2, "constraints": ["weighted"], "variant_id": "VAR-weighted", "confidence": "high"},
            {"canonical_id": "Q4", "canonical_assessment_id": "A003", "sitting_id": "SIT003", "family_id": "FAM-trace-dfs", "final_scope": "in_scope", "printed_marks": 5, "constraints": ["undirected"], "variant_id": "VAR-undir", "confidence": "high"},
            # Chapter-only similarity on SIT004 must NOT count toward FAM-trace-dfs recurrence
            {"canonical_id": "Q5", "canonical_assessment_id": "A004", "sitting_id": "SIT004", "family_id": "FAM-draw-tree", "final_scope": "in_scope", "printed_marks": 5},
            {"canonical_id": "Q6", "canonical_assessment_id": "A005", "sitting_id": "SIT005", "family_id": "FAM-draw-tree", "final_scope": "in_scope", "printed_marks": 5},
        ]
        readability = {
            "SIT001": "readable",
            "SIT002": "readable",
            "SIT003": "readable",
            "SIT004": "readable",
            "SIT005": "readable",
            "SIT006": "indeterminate",
            "SIT007": "indeterminate",
        }
        families = [
            {"family_id": "FAM-trace-dfs", "label": "Trace iterative DFS on a directed graph"},
            {"family_id": "FAM-draw-tree", "label": "Draw an expression tree from postfix tokens"},
        ]
        relationships = [
            {
                "from_id": "Q1",
                "to_id": "Q5",
                "relationship": "chapter_only_similarity",
                "counts_for_recurrence": False,
            }
        ]
        matrix = synthesis.build_frequency_matrix(
            families,
            assessments,
            question_bank,
            readability_by_assessment=readability,
            relationships=relationships,
        )
        entry = matrix["by_family"]["FAM-trace-dfs"]["cohorts"][0]
        self.assertEqual(entry["occurrences"], 3)
        self.assertEqual(entry["readable_denominator"], 5)
        self.assertEqual(entry["indeterminate_count"], 2)
        self.assertEqual(entry["subpart_appearances"], 4)
        self.assertEqual(entry["ratio"], "3/5")
        self.assertEqual(entry["summary"], "3 of 5 readable finals, 2 additional papers indeterminate")
        self.assertEqual(entry["present_sittings"], ["SIT001", "SIT002", "SIT003"])
        self.assertEqual(entry["absent_sittings"], ["SIT004", "SIT005"])
        self.assertEqual(entry["indeterminate_sittings"], ["SIT006", "SIT007"])
        self.assertEqual(entry["years"], [2020, 2021, 2022])
        self.assertEqual(entry["latest_year"], 2022)
        self.assertTrue(entry["is_recurring"])
        self.assertNotIn("percentage", entry)
        self.assertEqual(entry["predicted_probability"], "unavailable")

    def test_separates_finals_resits_quizzes_instructors_and_syllabus_periods(self) -> None:
        assessments = [
            {"canonical_assessment_id": "A1", "sitting_id": "S1", "year": 2024, "type": "final", "instructor": "Prof. North", "course_edition": "2024"},
            {"canonical_assessment_id": "A2", "sitting_id": "S2", "year": 2024, "type": "resit", "instructor": "Prof. North", "course_edition": "2024"},
            {"canonical_assessment_id": "A3", "sitting_id": "S3", "year": 2024, "assessment_type": "quiz", "instructor": "Prof. North", "course_edition": "2024"},
            {"canonical_assessment_id": "A4", "sitting_id": "S4", "year": 2023, "type": "final", "instructor": "Prof. South", "course_edition": "2024"},
            {"canonical_assessment_id": "A5", "sitting_id": "S5", "year": 2021, "type": "final", "instructor": "Prof. North", "course_edition": "2021-legacy"},
            {"canonical_assessment_id": "A6", "sitting_id": "S6", "year": 2025, "type": "final", "instructor": "Prof. North", "course_edition": "2024", "synthetic": True},
        ]
        question_bank = [
            {"canonical_id": "Q1", "canonical_assessment_id": "A1", "sitting_id": "S1", "family_id": "FAM-sort-queue", "final_scope": "in_scope"},
            {"canonical_id": "Q2", "canonical_assessment_id": "A2", "sitting_id": "S2", "family_id": "FAM-sort-queue", "final_scope": "in_scope"},
            {"canonical_id": "Q3", "canonical_assessment_id": "A3", "sitting_id": "S3", "family_id": "FAM-sort-queue", "final_scope": "in_scope"},
            {"canonical_id": "Q4", "canonical_assessment_id": "A4", "sitting_id": "S4", "family_id": "FAM-sort-queue", "final_scope": "in_scope"},
            {"canonical_id": "Q5", "canonical_assessment_id": "A5", "sitting_id": "S5", "family_id": "FAM-sort-queue", "final_scope": "in_scope"},
            {"canonical_id": "Q6", "canonical_assessment_id": "A6", "sitting_id": "S6", "family_id": "FAM-sort-queue", "final_scope": "in_scope"},
        ]
        families = [{"family_id": "FAM-sort-queue", "label": "Sort a queue in descending order"}]
        matrix = synthesis.build_frequency_matrix(families, assessments, question_bank)
        cohorts = matrix["by_family"]["FAM-sort-queue"]["cohorts"]
        # Five non-synthetic cohorts stay completely separated; synthetic A6 is excluded
        self.assertEqual(len(cohorts), 5)
        cohort_keys = {
            (c["assessment_type"], c["instructor"], c["syllabus_period"]) for c in cohorts
        }
        self.assertEqual(
            cohort_keys,
            {
                ("final", "Prof. North", "2024"),
                ("resit", "Prof. North", "2024"),
                ("quiz", "Prof. North", "2024"),
                ("final", "Prof. South", "2024"),
                ("final", "Prof. North", "2021-legacy"),
            },
        )
        # Each cohort has only 1 sitting -> never marked recurring!
        for c in cohorts:
            self.assertEqual(c["occurrences"], 1)
            self.assertEqual(c["readable_denominator"], 1)
            self.assertFalse(c["is_recurring"])

    def test_unavailable_denominator_returns_insufficient_evidence(self) -> None:
        assessments = [
            {"canonical_assessment_id": "A1", "sitting_id": "S1", "year": 2024, "type": "final", "instructor": "Prof. North", "course_edition": "2024"}
        ]
        families = [{"family_id": "FAM-prove-bound", "label": "Prove upper bound via induction"}]
        matrix = synthesis.build_frequency_matrix(
            families,
            assessments,
            question_bank=[],
            readability_by_assessment={"S1": "indeterminate"},
        )
        entry = matrix["by_family"]["FAM-prove-bound"]["cohorts"][0]
        self.assertEqual(entry["ratio"], "insufficient_evidence")
        self.assertEqual(entry["status"], "insufficient_evidence")
        self.assertEqual(entry["readable_denominator"], 0)
        self.assertEqual(entry["indeterminate_count"], 1)
        self.assertEqual(entry["summary"], "insufficient_evidence (0 readable finals, 1 additional paper indeterminate)")
        self.assertEqual(entry["predicted_probability"], "unavailable")
        self.assertNotIn("percentage", entry)

    def test_topic_recurrence_uses_union_of_matching_sittings_across_overlapping_types(self) -> None:
        assessments = [
            {
                "canonical_assessment_id": f"A00{i}",
                "sitting_id": f"SIT00{i}",
                "year": 2019 + i,
                "session": "regular",
                "type": "final",
                "instructor": "Prof. Ada",
                "course_edition": "2024",
            }
            for i in range(1, 8)
        ]
        # 6 readable comparable finals (SIT001..SIT006) + 1 unreadable extra paper (SIT007).
        # Topic TOP-inheritance has 3 question types whose counts sum to 5 + 4 + 2 = 11:
        #   - Method overriding: SIT001..SIT005 (SIT002 has 2 repeated subparts) -> 5/6
        #   - Constructor order: SIT001..SIT004 -> 4/6
        #   - Abstract classes: SIT002, SIT005 -> 2/6
        # SIT006 is readable with only TOP-exceptions; union for TOP-inheritance must stay 5/6.
        question_bank = [
            {"canonical_id": "Q1", "canonical_assessment_id": "A001", "sitting_id": "SIT001", "family_id": "FAM-trace-override", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2020.pdf", "pages": [1, 1], "subpart": "1"},
            {"canonical_id": "Q2", "canonical_assessment_id": "A002", "sitting_id": "SIT002", "family_id": "FAM-trace-override", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2021.pdf", "pages": [1, 1], "subpart": "1a"},
            {"canonical_id": "Q3", "canonical_assessment_id": "A002", "sitting_id": "SIT002", "family_id": "FAM-trace-override", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2021.pdf", "pages": [1, 1], "subpart": "1b"},
            {"canonical_id": "Q4", "canonical_assessment_id": "A003", "sitting_id": "SIT003", "family_id": "FAM-trace-override", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2022.pdf", "pages": [2, 2], "subpart": "2"},
            {"canonical_id": "Q5", "canonical_assessment_id": "A004", "sitting_id": "SIT004", "family_id": "FAM-trace-override", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2023.pdf", "pages": [2, 2], "subpart": "2"},
            {"canonical_id": "Q6", "canonical_assessment_id": "A005", "sitting_id": "SIT005", "family_id": "FAM-trace-override", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2024.pdf", "pages": [1, 1], "subpart": "1"},
            {"canonical_id": "Q7", "canonical_assessment_id": "A001", "sitting_id": "SIT001", "family_id": "FAM-compute-ctor", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2020.pdf", "pages": [2, 2], "subpart": "2"},
            {"canonical_id": "Q8", "canonical_assessment_id": "A002", "sitting_id": "SIT002", "family_id": "FAM-compute-ctor", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2021.pdf", "pages": [2, 2], "subpart": "2"},
            {"canonical_id": "Q9", "canonical_assessment_id": "A003", "sitting_id": "SIT003", "family_id": "FAM-compute-ctor", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2022.pdf", "pages": [3, 3], "subpart": "3"},
            {"canonical_id": "Q10", "canonical_assessment_id": "A004", "sitting_id": "SIT004", "family_id": "FAM-compute-ctor", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2023.pdf", "pages": [3, 3], "subpart": "3"},
            {"canonical_id": "Q11", "canonical_assessment_id": "A002", "sitting_id": "SIT002", "family_id": "FAM-design-abstract", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2021.pdf", "pages": [3, 3], "subpart": "3"},
            {"canonical_id": "Q12", "canonical_assessment_id": "A005", "sitting_id": "SIT005", "family_id": "FAM-design-abstract", "topic_ids": ["TOP-inheritance"], "final_scope": "in_scope", "source_locator": "exams/2024.pdf", "pages": [2, 2], "subpart": "2"},
            {"canonical_id": "Q13", "canonical_assessment_id": "A006", "sitting_id": "SIT006", "family_id": "FAM-trace-exception", "topic_ids": ["TOP-exceptions"], "final_scope": "in_scope", "source_locator": "exams/2025.pdf", "pages": [1, 1], "subpart": "1"},
        ]
        families = [
            {"family_id": "FAM-trace-override", "label": "Trace overridden method calls", "topic_ids": ["TOP-inheritance"]},
            {"family_id": "FAM-compute-ctor", "label": "Determine constructor execution order", "topic_ids": ["TOP-inheritance"]},
            {"family_id": "FAM-design-abstract", "label": "Design an abstract class hierarchy", "topic_ids": ["TOP-inheritance"]},
            {"family_id": "FAM-trace-exception", "label": "Trace exception propagation", "topic_ids": ["TOP-exceptions"]},
        ]
        course_map = {
            "topics": [
                {"topic_id": "TOP-inheritance", "title": "Inheritance"},
                {"topic_id": "TOP-exceptions", "title": "Exceptions"},
                {"topic_id": "TOP-generics", "title": "Generics"},
            ]
        }
        readability = {f"SIT00{i}": "readable" for i in range(1, 7)} | {"SIT007": "indeterminate"}
        matrix = synthesis.build_frequency_matrix(
            families,
            assessments,
            question_bank,
            readability_by_assessment=readability,
            course_map=course_map,
        )

        inh = matrix["by_topic"]["TOP-inheritance"]
        self.assertEqual(inh["title"], "Inheritance")
        self.assertEqual(inh["family_ids"], ["FAM-compute-ctor", "FAM-design-abstract", "FAM-trace-override"])
        inh_coh = inh["cohorts"][0]
        self.assertEqual(inh_coh["occurrences"], 5)
        self.assertEqual(inh_coh["readable_denominator"], 6)
        self.assertEqual(inh_coh["indeterminate_count"], 1)
        self.assertEqual(inh_coh["ratio"], "5/6")
        self.assertEqual(inh_coh["sum_of_type_occurrences"], 11)
        self.assertEqual(inh_coh["present_sittings"], ["SIT001", "SIT002", "SIT003", "SIT004", "SIT005"])
        self.assertEqual(inh_coh["absent_sittings"], ["SIT006"])
        self.assertEqual(inh_coh["indeterminate_sittings"], ["SIT007"])
        self.assertEqual(inh_coh["years"], [2020, 2021, 2022, 2023, 2024])
        self.assertEqual(inh_coh["subpart_appearances"], 12)
        self.assertTrue(inh_coh["is_recurring"])
        self.assertEqual(inh_coh["predicted_probability"], "unavailable")
        qt_ratios = {qt["family_id"]: qt["ratio"] for qt in inh_coh["question_types"]}
        self.assertEqual(
            qt_ratios,
            {
                "FAM-trace-override": "5/6",
                "FAM-compute-ctor": "4/6",
                "FAM-design-abstract": "2/6",
            },
        )
        # Untested course_map topic still appears with 0/6 instead of disappearing
        gen_coh = matrix["by_topic"]["TOP-generics"]["cohorts"][0]
        self.assertEqual(gen_coh["occurrences"], 0)
        self.assertEqual(gen_coh["readable_denominator"], 6)
        self.assertEqual(gen_coh["ratio"], "0/6")
        self.assertFalse(gen_coh["is_recurring"])

    def test_retains_formulations_variants_locators_redacts_held_and_reports_unattributed_unreadable(self) -> None:
        assessments = [
            {"canonical_assessment_id": "A1", "sitting_id": "S1", "year": 2021, "session": "regular", "type": "final", "instructor": "Prof. Ada", "course_edition": "2024", "statement_sources": ["exams/2021.pdf"]},
            {"canonical_assessment_id": "A2", "sitting_id": "S2", "year": 2022, "session": "regular", "type": "final", "instructor": "Prof. Ada", "course_edition": "2024", "statement_sources": ["exams/2022.pdf"]},
            {"canonical_assessment_id": "A3", "sitting_id": "S3", "year": 2023, "session": "regular", "type": "final", "instructor": "Prof. Ada", "course_edition": "2024", "statement_sources": ["exams/2023_partial.pdf"]},
        ]
        question_bank = [
            {
                "canonical_id": "Q1",
                "canonical_assessment_id": "A1",
                "sitting_id": "S1",
                "family_id": "FAM-trace-override",
                "topic_ids": ["TOP-inheritance"],
                "final_scope": "in_scope",
                "source_locator": "exams/2021.pdf",
                "pages": [1, 2],
                "subpart": "1a",
                "prompt": "Trace the printed output of dynamic dispatch when B overrides f().",
                "variant_id": "VAR-base",
                "constraints": ["single_inheritance"],
                "confidence": "high",
                "exposure_state": "unseen",
            },
            {
                "canonical_id": "Q2",
                "canonical_assessment_id": "A2",
                "sitting_id": "S2",
                "family_id": "FAM-trace-override",
                "topic_ids": ["TOP-inheritance"],
                "final_scope": "in_scope",
                "source_locator": "exams/2022.pdf",
                "pages": [2, 2],
                "subpart": "2",
                "prompt": "SECRET HELD PROMPT DO NOT LEAK",
                "variant_id": "VAR-super",
                "constraints": ["calls_super"],
                "confidence": "high",
                "exposure_state": "held",
            },
        ]
        span_dispositions = [
            {"source": "exams/2023_partial.pdf", "pages": [2, 2], "disposition": "unreadable"},
            {"source": "exams/corrupt_scan.pdf", "pages": [1, 3], "disposition": "unreadable"},
        ]
        families = [{"family_id": "FAM-trace-override", "label": "Trace overridden method calls", "topic_ids": ["TOP-inheritance"]}]
        matrix = synthesis.build_frequency_matrix(
            families,
            assessments,
            question_bank,
            span_dispositions=span_dispositions,
        )
        coh = matrix["by_family"]["FAM-trace-override"]["cohorts"][0]
        self.assertEqual(coh["ratio"], "2/2")
        self.assertEqual(coh["indeterminate_count"], 1)
        self.assertEqual(coh["source_locators"], ["exams/2021.pdf", "exams/2022.pdf"])
        self.assertEqual(len(coh["question_refs"]), 2)
        q1_ref = coh["question_refs"][0]
        self.assertEqual(q1_ref["canonical_id"], "Q1")
        self.assertEqual(q1_ref["year"], 2021)
        self.assertEqual(q1_ref["source_locator"], "exams/2021.pdf")
        self.assertEqual(q1_ref["pages"], [1, 2])
        self.assertEqual(q1_ref["subpart"], "1a")
        self.assertEqual(q1_ref["formulation"], "Trace the printed output of dynamic dispatch when B overrides f().")
        q2_ref = coh["question_refs"][1]
        self.assertIsNone(q2_ref["formulation"])
        self.assertTrue(q2_ref["redacted"])
        self.assertEqual(len(coh["formulations"]), 1)
        self.assertEqual(coh["formulations"][0]["canonical_id"], "Q1")
        self.assertNotIn("SECRET HELD PROMPT DO NOT LEAK", repr(matrix))
        var_map = {v["variant_id"]: v for v in coh["variant_details"]}
        self.assertEqual(var_map["VAR-base"]["sittings"], ["S1"])
        self.assertEqual(var_map["VAR-super"]["constraints"], ["calls_super"])
        self.assertEqual(len(coh["indeterminate_details"]), 1)
        self.assertEqual(coh["indeterminate_details"][0]["sitting_id"], "S3")
        self.assertEqual(coh["indeterminate_details"][0]["reason"], "unreadable_source")
        self.assertEqual(
            [u["source"] for u in matrix["unattributed_indeterminate_sources"]],
            ["exams/corrupt_scan.pdf"],
        )

    def test_empty_assessments_never_fabricates_ratio(self) -> None:
        families = [{"family_id": "FAM-trace-override", "label": "Trace overridden method calls", "topic_ids": ["TOP-inheritance"]}]
        matrix = synthesis.build_frequency_matrix(
            families,
            assessments=[],
            question_bank=[],
            span_dispositions=[{"source": "exams/unreadable.pdf", "pages": [1, 1], "disposition": "unreadable"}],
        )
        fam = matrix["by_family"]["FAM-trace-override"]
        topic = matrix["by_topic"]["TOP-inheritance"]
        self.assertEqual(fam["status"], "insufficient_evidence")
        self.assertEqual(fam["ratio"], "insufficient_evidence")
        self.assertEqual(fam["total_readable_sittings"], 0)
        self.assertEqual(topic["status"], "insufficient_evidence")
        self.assertEqual(topic["ratio"], "insufficient_evidence")
        self.assertEqual(matrix["unattributed_indeterminate_sources"][0]["source"], "exams/unreadable.pdf")

    def test_exam_guidance_exclusion_preserves_historical_recurrence_without_requiring_work(self) -> None:
        from scripts import evidence

        course_map = {
            "schema_version": "1.2.0",
            "topics": [
                {
                    "topic_id": "TOP-inheritance",
                    "title": "Inheritance",
                    "prerequisites": [],
                    "required_methods": ["method_overriding"],
                    "excluded": True,
                    "exclusion_source": "exam_guidance",
                    "exclusion_reason": "professor announced Inheritance excluded from 2026 final",
                }
            ],
            "exclusions": [],
            "td_tp_links": [],
        }
        batches = []
        for idx, year in enumerate((2021, 2022, 2023), start=1):
            batches.append({
                "schema_version": "1.2.0",
                "batch": {
                    "batch_id": f"B0{idx}",
                    "attempt_id": f"ATT0{idx}",
                    "source_versions": {f"exams/{year}.pdf": f"h{idx}"},
                    "assigned_spans": [{"source": f"exams/{year}.pdf", "pages": [1, 1]}],
                    "completed_spans": [{"source": f"exams/{year}.pdf", "pages": [1, 1], "disposition": "extracted"}],
                    "gaps": [],
                    "duplicates": [],
                    "uncertainty": [],
                    "elapsed_seconds": 1.0,
                    "return_location": f"mem://B0{idx}",
                },
                "assessments": [
                    {
                        "assessment_id": f"A{idx}",
                        "year": year,
                        "session": "regular",
                        "type": "final",
                        "duration_minutes": 120,
                        "instructor": "Prof. Ada",
                        "course_edition": "2024",
                        "total_marks": 20,
                        "statement_sources": [f"exams/{year}.pdf"],
                        "correction_sources": [],
                    }
                ],
                "exercises": [
                    {
                        "exercise_id": f"EX{idx}",
                        "assessment_id": f"A{idx}",
                        "parent_id": None,
                        "source_locator": {"source": f"exams/{year}.pdf", "pages": [1, 1]},
                        "description": "Inheritance overriding",
                        "printed_marks": 6,
                        "correction_marks": None,
                        "subparts": [f"SQ{idx}"],
                    }
                ],
                "subquestions": [
                    {
                        "subquestion_id": f"SQ{idx}",
                        "exercise_id": f"EX{idx}",
                        "source_locator": {"source": f"exams/{year}.pdf", "pages": [1, 1]},
                        "subpart": "1",
                        "prompt": f"Trace overridden method output in exam {year}.",
                        "action": "trace",
                        "technique": "method_overriding",
                        "constraints": [],
                        "printed_marks": 6,
                        "provisional_scope": "in_scope",
                        "confidence": "high",
                    }
                ],
                "grading": [],
                "answers": [],
                "relationships": [],
            })
        rec = evidence.reconcile_stage2(batches, course_map=course_map)
        for q in rec["question_bank"]:
            self.assertEqual(q["final_scope"], "excluded")
            self.assertTrue(q["excluded_by_guidance"])
            self.assertEqual(q["exclusion_source"], "exam_guidance")
            self.assertEqual(q["historical_topic_ids"], ["TOP-inheritance"])

        products = synthesis.synthesize_evidence(rec, course_map=course_map)
        fam_id = "FAM-trace-method-overriding"
        fam_coh = products["frequency_matrix"]["by_family"][fam_id]["cohorts"][0]
        self.assertEqual(fam_coh["ratio"], "3/3")
        self.assertTrue(products["frequency_matrix"]["by_family"][fam_id]["excluded_by_guidance"])
        top_coh = products["frequency_matrix"]["by_topic"]["TOP-inheritance"]["cohorts"][0]
        self.assertEqual(top_coh["ratio"], "3/3")
        self.assertTrue(products["frequency_matrix"]["by_topic"]["TOP-inheritance"]["excluded_by_guidance"])
        self.assertIn("2026 final", products["frequency_matrix"]["by_topic"]["TOP-inheritance"]["exclusion_reason"])
        # Excluded by guidance must never become required work or add to in-scope marks
        self.assertEqual(products["question_bank"]["marks_allocation"]["total_unique_marks"], 0)
        pri = next(p for p in products["topic_priorities"]["priorities"] if p["family_id"] == fam_id)
        self.assertEqual(pri["tier"], "omitted")
        self.assertFalse(pri["high_value"])
        self.assertEqual(pri["factors"]["recurrence"]["present_sittings"], 3)
        self.assertEqual(pri["factors"]["recurrence"]["readable_sittings"], 3)

    def test_issue_21_six_comparable_papers_overlapping_types_duplicates_and_unreadable(self) -> None:
        from scripts import evidence

        def _batch(
            bid: str,
            src_vers: dict[str, str],
            assigned: list[dict],
            completed: list[dict],
            assessments: list[dict],
            exercises: list[dict],
            subquestions: list[dict],
            relationships: list[dict] | None = None,
            gaps: list[dict] | None = None,
        ) -> dict:
            return {
                "schema_version": "1.2.0",
                "batch": {
                    "batch_id": bid,
                    "attempt_id": f"ATT-{bid}",
                    "source_versions": src_vers,
                    "assigned_spans": assigned,
                    "completed_spans": completed,
                    "gaps": gaps or [],
                    "duplicates": [],
                    "uncertainty": [],
                    "elapsed_seconds": 2.0,
                    "return_location": f"mem://{bid}",
                },
                "assessments": assessments,
                "exercises": exercises,
                "subquestions": subquestions,
                "grading": [],
                "answers": [],
                "relationships": relationships or [],
            }

        def _assess(aid: str, year: int | None, atype: str, stmt: list[str], corr: list[str] | None = None, **extra: object) -> dict:
            rec: dict = {
                "assessment_id": aid,
                "year": year,
                "session": "regular",
                "type": atype,
                "duration_minutes": 120,
                "instructor": "Prof. Ada",
                "course_edition": "2024",
                "total_marks": 20,
                "statement_sources": stmt,
                "correction_sources": corr or [],
            }
            rec.update(extra)
            return rec

        def _ex(eid: str, aid: str, src: str, pages: list[int], subparts: list[str], desc: str = "OOP exercise", **extra: object) -> dict:
            rec: dict = {
                "exercise_id": eid,
                "assessment_id": aid,
                "parent_id": None,
                "source_locator": {"source": src, "pages": pages},
                "description": desc,
                "printed_marks": None,
                "correction_marks": None,
                "subparts": subparts,
            }
            rec.update(extra)
            return rec

        def _sq(sqid: str, eid: str, src: str, page: int, subpart: str, prompt: str, action: str, tech: str, constraints: list[str] | None = None) -> dict:
            return {
                "subquestion_id": sqid,
                "exercise_id": eid,
                "source_locator": {"source": src, "pages": [page, page]},
                "subpart": subpart,
                "prompt": prompt,
                "action": action,
                "technique": tech,
                "constraints": constraints or [],
                "printed_marks": None,
                "provisional_scope": "in_scope",
                "confidence": "high",
            }

        course_map = {
            "schema_version": "1.2.0",
            "topics": [
                {
                    "topic_id": "TOP-inheritance",
                    "title": "Inheritance",
                    "prerequisites": [],
                    "required_methods": ["method_overriding", "constructor_order", "abstract_classes"],
                    "excluded": False,
                },
                {
                    "topic_id": "TOP-exceptions",
                    "title": "Exceptions",
                    "prerequisites": [],
                    "required_methods": ["exception_propagation"],
                    "excluded": False,
                },
            ],
            "exclusions": [],
            "td_tp_links": [],
        }

        batches = [
            # 2020 final: override (trace) + constructor_order
            _batch(
                "B01",
                {"exams/2020.pdf": "s1"},
                [{"source": "exams/2020.pdf", "pages": [1, 2]}],
                [{"source": "exams/2020.pdf", "pages": [1, 2], "disposition": "extracted"}],
                [_assess("A20", 2020, "final", ["exams/2020.pdf"])],
                [_ex("E20", "A20", "exams/2020.pdf", [1, 2], ["Q20A", "Q20B"])],
                [
                    _sq("Q20A", "E20", "exams/2020.pdf", 1, "1", "Trace the output when Dog overrides speak in Animal.", "trace", "method_overriding"),
                    _sq("Q20B", "E20", "exams/2020.pdf", 2, "2", "Determine constructor order for class Puppy extending Dog.", "determine", "constructor_order"),
                ],
                gaps=[{"kind": "missing_correction", "assessment_id": "A20", "reason": "correction not in batch"}],
            ),
            # Correction-only PDF for 2020 final (must NOT add a sitting)
            _batch(
                "B02",
                {"corr/2020_key.pdf": "s2"},
                [{"source": "corr/2020_key.pdf", "pages": [1, 1]}],
                [{"source": "corr/2020_key.pdf", "pages": [1, 1], "disposition": "extracted"}],
                [_assess("A20_CORR", 2020, "final", [], ["corr/2020_key.pdf"], fragment_kind="correction_only", detected_role="correction")],
                [],
                [],
                relationships=[{"relationship_id": "R_CORR20", "kind": "correction_pair", "from_id": "A20_CORR", "to_id": "exams/2020.pdf", "target_scope": "external", "evidence": "2020 official rubric"}],
            ),
            # 2021 final: override repeated in 1a & 1b + constructor_order + abstract_classes
            _batch(
                "B03",
                {"exams/2021.pdf": "s3"},
                [{"source": "exams/2021.pdf", "pages": [1, 3]}],
                [{"source": "exams/2021.pdf", "pages": [1, 3], "disposition": "extracted"}],
                [_assess("A21", 2021, "final", ["exams/2021.pdf"])],
                [_ex("E21", "A21", "exams/2021.pdf", [1, 3], ["Q21A", "Q21B", "Q21C", "Q21D"])],
                [
                    _sq("Q21A", "E21", "exams/2021.pdf", 1, "1a", "Trace overridden display call on Base pointer holding Derived.", "trace", "method_overriding"),
                    _sq("Q21B", "E21", "exams/2021.pdf", 1, "1b", "Trace overridden display call when Derived invokes super.", "trace", "method_overriding", ["calls_super"]),
                    _sq("Q21C", "E21", "exams/2021.pdf", 2, "2", "Determine constructor order with overloaded super call.", "determine", "constructor_order", ["super_overload"]),
                    _sq("Q21D", "E21", "exams/2021.pdf", 3, "3", "Design abstract class Shape with area contract.", "design", "abstract_classes"),
                ],
            ),
            # Exact byte duplicate of 2021 final (must collapse!)
            _batch(
                "B04",
                {"archive/2021_duplicate.pdf": "s3"},
                [{"source": "archive/2021_duplicate.pdf", "pages": [1, 3]}],
                [{"source": "archive/2021_duplicate.pdf", "pages": [1, 3], "disposition": "extracted"}],
                [_assess("A21_DUP", 2021, "final", ["archive/2021_duplicate.pdf"])],
                [_ex("E21D", "A21_DUP", "archive/2021_duplicate.pdf", [1, 3], ["Q21DA"])],
                [_sq("Q21DA", "E21D", "archive/2021_duplicate.pdf", 1, "1a", "Trace overridden display call on Base pointer holding Derived.", "trace", "method_overriding")],
            ),
            # 2022 final: override (synonymous verb "simulate") + constructor_order
            _batch(
                "B05",
                {"exams/2022.pdf": "s4"},
                [{"source": "exams/2022.pdf", "pages": [1, 2]}],
                [{"source": "exams/2022.pdf", "pages": [1, 2], "disposition": "extracted"}],
                [_assess("A22", 2022, "final", ["exams/2022.pdf"])],
                [_ex("E22", "A22", "exams/2022.pdf", [1, 2], ["Q22A", "Q22B"])],
                [
                    _sq("Q22A", "E22", "exams/2022.pdf", 1, "1", "Simulate dynamic dispatch when Circle overrides draw in Figure.", "simulate", "method_overriding", ["polymorphic_array"]),
                    _sq("Q22B", "E22", "exams/2022.pdf", 2, "2", "Determine constructor execution order in three-level hierarchy.", "determine", "constructor_order"),
                ],
            ),
            # OCR-noisy scan copy of 2022 final (same_sitting alias)
            _batch(
                "B06",
                {"scans/2022_phone.pdf": "s5"},
                [{"source": "scans/2022_phone.pdf", "pages": [1, 1]}],
                [{"source": "scans/2022_phone.pdf", "pages": [1, 1], "disposition": "extracted"}],
                [_assess("A22_SCAN", 2022, "final", ["scans/2022_phone.pdf"])],
                [_ex("E22S", "A22_SCAN", "scans/2022_phone.pdf", [1, 1], ["Q22SA"])],
                [_sq("Q22SA", "E22S", "scans/2022_phone.pdf", 1, "1", "Simulate dynamic dispatch when Circle overrides draw in Flgure.", "simulate", "method_overriding", ["polymorphic_array"])],
                relationships=[{"relationship_id": "R_SAME22", "kind": "same_sitting", "from_id": "A22_SCAN", "to_id": "exams/2022.pdf", "target_scope": "external", "evidence": "phone rescan of 2022 final"}],
            ),
            # 2023 final (page 1) + detached continuation (page 2) carrying distinct modality implement(method_overriding)
            _batch(
                "B07",
                {"exams/2023_p1.pdf": "s6"},
                [{"source": "exams/2023_p1.pdf", "pages": [1, 1]}],
                [{"source": "exams/2023_p1.pdf", "pages": [1, 1], "disposition": "extracted"}],
                [_assess("A23", 2023, "final", ["exams/2023_p1.pdf"])],
                [_ex("E23", "A23", "exams/2023_p1.pdf", [1, 1], ["Q23A", "Q23B"])],
                [
                    _sq("Q23A", "E23", "exams/2023_p1.pdf", 1, "1", "Trace the overridden compute method across Vehicle and Truck.", "trace", "method_overriding"),
                    _sq("Q23B", "E23", "exams/2023_p1.pdf", 1, "2", "Determine constructor order when instantiating Truck.", "determine", "constructor_order"),
                ],
                gaps=[{"kind": "missing_continuation", "assessment_id": "A23", "reason": "page 2 missing"}],
            ),
            _batch(
                "B08",
                {"misc/IMG_2023_p2.jpg": "s7"},
                [{"source": "misc/IMG_2023_p2.jpg", "pages": [1, 1]}],
                [{"source": "misc/IMG_2023_p2.jpg", "pages": [1, 1], "disposition": "extracted"}],
                [_assess("A23_CONT", 2023, "final", ["misc/IMG_2023_p2.jpg"], fragment_kind="continuation")],
                [_ex("E23C", "A23_CONT", "misc/IMG_2023_p2.jpg", [1, 1], ["Q23C"], continues_from="A23/E23")],
                [_sq("Q23C", "E23C", "misc/IMG_2023_p2.jpg", 1, "3", "Implement an overridden compute method inside ElectricTruck.", "implement", "method_overriding")],
                relationships=[{"relationship_id": "R_CONT23", "kind": "continuation_pair", "from_id": "A23_CONT", "to_id": "exams/2023_p1.pdf", "target_scope": "external", "evidence": "page 2 continues 2023 final"}],
            ),
            # 2024 final: override (simulate) + abstract_classes
            _batch(
                "B09",
                {"exams/2024.pdf": "s8"},
                [{"source": "exams/2024.pdf", "pages": [1, 2]}],
                [{"source": "exams/2024.pdf", "pages": [1, 2], "disposition": "extracted"}],
                [_assess("A24", 2024, "final", ["exams/2024.pdf"])],
                [_ex("E24", "A24", "exams/2024.pdf", [1, 2], ["Q24A", "Q24B"])],
                [
                    _sq("Q24A", "E24", "exams/2024.pdf", 1, "1", "Simulate overridden method resolution in Payment hierarchy.", "simulate", "method_overriding"),
                    _sq("Q24B", "E24", "exams/2024.pdf", 2, "2", "Design abstract class PaymentProcessor with abstract validate.", "design", "abstract_classes"),
                ],
            ),
            # 2025 final: readable, ONLY Exceptions (absent for Inheritance!)
            _batch(
                "B10",
                {"exams/2025.pdf": "s9"},
                [{"source": "exams/2025.pdf", "pages": [1, 1]}],
                [{"source": "exams/2025.pdf", "pages": [1, 1], "disposition": "extracted"}],
                [_assess("A25", 2025, "final", ["exams/2025.pdf"])],
                [_ex("E25", "A25", "exams/2025.pdf", [1, 1], ["Q25A"])],
                [_sq("Q25A", "E25", "exams/2025.pdf", 1, "1", "Trace checked exception propagation through nested catch blocks.", "trace", "exception_propagation")],
            ),
            # Extra unreadable 2019 final (indeterminate, outside denominator of 6)
            _batch(
                "B11",
                {"exams/2019_unreadable.pdf": "s10"},
                [{"source": "exams/2019_unreadable.pdf", "pages": [1, 2]}],
                [{"source": "exams/2019_unreadable.pdf", "pages": [1, 2], "disposition": "unreadable"}],
                [_assess("A19", 2019, "final", ["exams/2019_unreadable.pdf"])],
                [],
                [],
            ),
            # Unattributed unreadable scan (no assessment row at all)
            _batch(
                "B12",
                {"exams/corrupted_mystery.pdf": "s11"},
                [{"source": "exams/corrupted_mystery.pdf", "pages": [1, 1]}],
                [{"source": "exams/corrupted_mystery.pdf", "pages": [1, 1], "disposition": "unreadable"}],
                [],
                [],
                [],
            ),
            # Incompatible resit cohort (must NOT mix into 5/6 finals!)
            _batch(
                "B13",
                {"exams/2024_resit.pdf": "s12"},
                [{"source": "exams/2024_resit.pdf", "pages": [1, 1]}],
                [{"source": "exams/2024_resit.pdf", "pages": [1, 1], "disposition": "extracted"}],
                [_assess("A24R", 2024, "resit", ["exams/2024_resit.pdf"])],
                [_ex("E24R", "A24R", "exams/2024_resit.pdf", [1, 1], ["Q24RA"])],
                [_sq("Q24RA", "E24R", "exams/2024_resit.pdf", 1, "1", "Trace overridden fee method in resit paper.", "trace", "method_overriding")],
            ),
        ]

        inv = {
            "files": {
                "exams/2020.pdf": {"source_id": "S001", "locator": "exams/2020.pdf", "sha256": "a" * 64, "pages": 2, "role": "exam"},
                "corr/2020_key.pdf": {"source_id": "S002", "locator": "corr/2020_key.pdf", "sha256": "b" * 64, "pages": 1, "role": "correction"},
                "exams/2021.pdf": {"source_id": "S003", "locator": "exams/2021.pdf", "sha256": "c" * 64, "pages": 3, "role": "exam"},
                "archive/2021_duplicate.pdf": {"source_id": "S004", "locator": "archive/2021_duplicate.pdf", "sha256": "c" * 64, "pages": 3, "role": "exam"},
                "exams/2022.pdf": {"source_id": "S005", "locator": "exams/2022.pdf", "sha256": "d" * 64, "pages": 2, "role": "exam"},
                "scans/2022_phone.pdf": {"source_id": "S006", "locator": "scans/2022_phone.pdf", "sha256": "e" * 64, "pages": 1, "role": "exam"},
                "exams/2023_p1.pdf": {"source_id": "S007", "locator": "exams/2023_p1.pdf", "sha256": "f" * 64, "pages": 1, "role": "exam"},
                "misc/IMG_2023_p2.jpg": {"source_id": "S008", "locator": "misc/IMG_2023_p2.jpg", "sha256": "0" * 64, "pages": 1, "role": "exam"},
                "exams/2024.pdf": {"source_id": "S009", "locator": "exams/2024.pdf", "sha256": "1" * 64, "pages": 2, "role": "exam"},
                "exams/2025.pdf": {"source_id": "S010", "locator": "exams/2025.pdf", "sha256": "2" * 64, "pages": 1, "role": "exam"},
                "exams/2019_unreadable.pdf": {"source_id": "S011", "locator": "exams/2019_unreadable.pdf", "sha256": "3" * 64, "pages": 2, "role": "exam"},
                "exams/corrupted_mystery.pdf": {"source_id": "S012", "locator": "exams/corrupted_mystery.pdf", "sha256": "4" * 64, "pages": 1, "role": "exam"},
                "exams/2024_resit.pdf": {"source_id": "S013", "locator": "exams/2024_resit.pdf", "sha256": "5" * 64, "pages": 1, "role": "exam"},
            }
        }

        rec = evidence.reconcile_stage2(batches, inventory=inv, course_map=course_map)
        self.assertFalse(rec["planning_blocked"], rec["planning_blockers"])
        # 6 readable finals + 1 unreadable final + 1 resit = 8 distinct assessments (copies/corr/cont/same_sitting collapsed!)
        self.assertEqual(rec["coverage"]["assessments"]["distinct_assessments"], 8)

        products = synthesis.synthesize_evidence(rec, course_map=course_map)
        freq = products["frequency_matrix"]

        inh = freq["by_topic"]["TOP-inheritance"]
        finals_coh = next(c for c in inh["cohorts"] if c["assessment_type"] == "final")
        resit_coh = next(c for c in inh["cohorts"] if c["assessment_type"] == "resit")
        self.assertEqual(finals_coh["occurrences"], 5)
        self.assertEqual(finals_coh["readable_denominator"], 6)
        self.assertEqual(finals_coh["indeterminate_count"], 1)
        self.assertEqual(finals_coh["ratio"], "5/6")
        self.assertEqual(finals_coh["summary"], "5 of 6 readable finals, 1 additional paper indeterminate")
        self.assertEqual(finals_coh["sum_of_type_occurrences"], 12)
        self.assertEqual(finals_coh["years"], [2020, 2021, 2022, 2023, 2024])
        self.assertEqual(resit_coh["ratio"], "1/1")
        self.assertFalse(resit_coh["is_recurring"])

        plan = synthesis.build_study_plan(products, course_map=course_map)
        with tempfile.TemporaryDirectory() as tmp:
            outputs, _ = checklist.render_module_outputs(module_name="OOP", study_plan=plan, root=Path(tmp),
                                                      synthesis_products=products, output_language="english")
        for name, body in outputs.items():
            with self.subTest(name=name):
                self.assertIn("5/6 exams", body)
                self.assertIn("1/1 exams", body)
                self.assertIn("resit", body)
                self.assertNotIn("6/7 exams", body)
                self.assertNotIn("6 of 7 readable", body)

        qt_map = {qt["family_id"]: qt["ratio"] for qt in finals_coh["question_types"]}
        self.assertEqual(
            qt_map,
            {
                "FAM-trace-method-overriding": "5/6",
                "FAM-compute-constructor-order": "4/6",
                "FAM-design-abstract-classes": "2/6",
                "FAM-code-method-overriding": "1/6",
            },
        )
        # Verify auditable formulations, variants, locators, and indeterminate details on the recurring type
        ov_coh = next(c for c in freq["by_family"]["FAM-trace-method-overriding"]["cohorts"] if c["assessment_type"] == "final")
        self.assertEqual(ov_coh["subpart_appearances"], 6)
        self.assertEqual(ov_coh["years"], [2020, 2021, 2022, 2023, 2024])
        self.assertEqual(len(ov_coh["formulations"]), 6)
        self.assertIn("VAR-calls-super", ov_coh["variants"])
        self.assertIn("VAR-polymorphic-array", ov_coh["variants"])
        self.assertIn("exams/2023_p1.pdf", ov_coh["source_locators"])
        self.assertEqual(ov_coh["indeterminate_details"][0]["reason"], "unreadable_source")
        # Unattributed corrupted file surfaced separately without affecting denominator
        self.assertEqual(
            [u["source"] for u in freq["unattributed_indeterminate_sources"]],
            ["exams/corrupted_mystery.pdf"],
        )


class TestTdTpTransferMapping(unittest.TestCase):
    def test_d04_td_to_tp_to_exam_names_every_change_and_avoids_fabricating_unmatched(self) -> None:
        question_bank = [
            {
                "canonical_id": "Q1",
                "family_id": "FAM-sort-queue",
                "action": "sort",
                "technique": "insertion_sort",
                "input": "queue",
                "direction": "descending",
                "representation": "linked_queue",
                "final_scope": "in_scope",
                "td_tp_links": [
                    {
                        "td_id": "TD1-EX2",
                        "source_id": "S010",
                        "locator": "td/td1.md",
                        "span": {"start": 10, "end": 22},
                        "action": "sort",
                        "technique": "insertion_sort",
                        "input": "array",
                        "direction": "ascending",
                        "representation": "contiguous_array",
                    },
                    {
                        "tp_id": "TP1-STEP3",
                        "source_id": "S011",
                        "locator": "tp/tp1.md",
                        "span": {"start": 30, "end": 55},
                        "action": "implement",
                        "technique": "insertion_sort",
                        "input": "array",
                        "direction": "ascending",
                        "representation": "c_code",
                    },
                ],
            },
            {
                "canonical_id": "Q2",
                "family_id": "FAM-prove-bound",
                "action": "prove",
                "technique": "induction",
                "final_scope": "in_scope",
                "td_tp_links": [],
            },
        ]
        families = [
            {"family_id": "FAM-sort-queue", "label": "Sort a queue in descending order"},
            {"family_id": "FAM-prove-bound", "label": "Prove upper bound via induction"},
        ]
        explicit_bridges = [
            {
                "family_id": "FAM-sort-queue",
                "target_question_ids": ["Q1"],
                "source_kind": "td",
                "source_ref": "TD1-EX2",
                "locator": "td/td1.md",
                "relationship": "modified_repetition",
                "changes": [
                    {"dimension": "input", "from": "array", "to": "queue", "description": "queue handling replaces random-access array"},
                    {"dimension": "direction", "from": "ascending", "to": "descending", "description": "descending order replaces ascending order"},
                    {"dimension": "representation", "from": "contiguous_array", "to": "linked_queue", "description": "linked queue representation"},
                ],
                "evidence": "Direct transfer from TD1-EX2",
                "confidence": "high",
            },
            {
                "family_id": "FAM-sort-queue",
                "target_question_ids": ["Q1"],
                "source_kind": "tp",
                "source_ref": "TP1-STEP3",
                "locator": "tp/tp1.md",
                "relationship": "modified_repetition",
                "changes": [
                    {"dimension": "input", "from": "array", "to": "queue", "description": "queue input"},
                    {"dimension": "direction", "from": "ascending", "to": "descending", "description": "descending order"},
                    {"dimension": "representation", "from": "c_code", "to": "linked_queue", "description": "written linked queue trace instead of C array implementation"},
                ],
                "evidence": "TP1 implements array ascending sort in C; exam tests descending linked queue",
                "confidence": "high",
            },
        ]
        mapping = synthesis.build_td_tp_mapping(
            question_bank,
            families,
            explicit_bridges=explicit_bridges,
        )
        sort_bridges = [b for b in mapping["bridges"] if b["family_id"] == "FAM-sort-queue"]
        self.assertEqual(len(sort_bridges), 2)
        td_bridge = next(b for b in sort_bridges if b["source_kind"] == "td")
        self.assertEqual(
            {c["dimension"] for c in td_bridge["changes"]},
            {"input", "direction", "representation"},
        )
        tp_bridge = next(b for b in sort_bridges if b["source_kind"] == "tp")
        self.assertEqual(tp_bridge["source_ref"], "TP1-STEP3")
        self.assertIn("representation", {c["dimension"] for c in tp_bridge["changes"]})

        # Unmatched family never fabricates a TD/TP link
        self.assertEqual(len(mapping["unmatched"]), 1)
        self.assertEqual(mapping["unmatched"][0]["family_id"], "FAM-prove-bound")
        self.assertIn("no matching TD/TP", mapping["unmatched"][0]["reason"])


def _sample_reconciled() -> dict:
    return {
        "schema_version": "1.2.0",
        "stage": 2,
        "planning_blocked": False,
        "planning_blockers": [],
        "raw_returns": [{"batch": {"batch_id": "B01"}, "raw_blob": "should_not_appear_in_brief"}],
        "source_groups": {
            "S001": {
                "canonical_source_id": "S001",
                "canonical_locator": "exams/final_2024.pdf",
                "aliases": ["exams/final_2024_scan_copy.pdf"],
                "pages": 2,
                "original_role": "exam",
                "effective_role": "exam",
            }
        },
        "alias_map": {
            "sources": {"exams/final_2024_scan_copy.pdf": "exams/final_2024.pdf"},
            "assessments": {"B01::A1_copy": "A001"},
            "questions": {"B01::Q1_copy": "Q001"},
        },
        "assessments": [
            {
                "canonical_assessment_id": "A001",
                "sitting_id": "SIT001",
                "year": 2024,
                "session": "regular",
                "type": "final",
                "instructor": "Prof. North",
                "course_edition": "2024",
                "total_marks": 20,
                "statement_sources": ["exams/final_2024.pdf"],
                "correction_sources": ["exams/corr_2024.pdf"],
                "counted_as_sitting": True,
            },
            {
                "canonical_assessment_id": "A002",
                "sitting_id": "SIT002",
                "year": 2023,
                "session": "regular",
                "type": "final",
                "instructor": "Prof. North",
                "course_edition": "2024",
                "total_marks": 20,
                "statement_sources": ["exams/final_2023.pdf"],
                "correction_sources": [],
                "counted_as_sitting": True,
            },
        ],
        "exercises": [
            {
                "canonical_exercise_id": "E001",
                "canonical_assessment_id": "A001",
                "source_locator": "exams/final_2024.pdf",
                "description": "Sorting and invariant proof",
                "printed_marks": 8,
                "correction_marks": None,
                "mark_conflict": False,
            },
            {
                "canonical_exercise_id": "E002",
                "canonical_assessment_id": "A002",
                "source_locator": "exams/final_2023.pdf",
                "description": "Queue sort",
                "printed_marks": 6,
                "correction_marks": None,
                "mark_conflict": False,
            },
        ],
        "question_bank": [
            {
                "canonical_id": "Q001",
                "canonical_source_id": "S001",
                "canonical_assessment_id": "A001",
                "canonical_exercise_id": "E001",
                "sitting_id": "SIT001",
                "source_locator": "exams/final_2024.pdf",
                "pages": [1, 1],
                "prompt": "Sort a linked queue in descending order using insertion sort.",
                "action": "sort",
                "technique": "insertion_sort",
                "input": "queue",
                "direction": "descending",
                "constraints": ["descending", "linked queue"],
                "printed_marks": None,
                "correction_marks": None,
                "confidence": "high",
                "aliases": ["B01::Q1_copy"],
                "exposure_state": "unseen",
                "final_scope": "in_scope",
                "scope_reason": "matched TOP01",
                "topic_ids": ["TOP01"],
                "family_id": "FAM-sort-queue",
                "variant_id": "VAR-queue-desc",
                "prerequisites": [],
                "td_tp_links": [
                    {
                        "td_id": "TD1-EX2",
                        "source_id": "S010",
                        "locator": "td/td1.md",
                        "input": "array",
                        "direction": "ascending",
                    }
                ],
                "grading": [
                    {
                        "grading_id": "G1",
                        "target_id": "Q1",
                        "partial_credit": "Half marks for valid loop invariant even if boundary case fails",
                        "method_requirements": "Must use insertion sort; library sort disallowed",
                        "notation": "Use 0-based indexing",
                        "evidence_locator": "exams/corr_2024.pdf#p1",
                    }
                ],
                "answers": [
                    {
                        "answer_id": "ANS1",
                        "target_id": "Q1",
                        "audit_status": "disputed",
                        "summary": "Correction flips tie-breaking stability",
                        "locator": "exams/corr_2024.pdf#p1",
                    }
                ],
            },
            {
                "canonical_id": "Q002",
                "canonical_source_id": "S001",
                "canonical_assessment_id": "A001",
                "canonical_exercise_id": "E001",
                "sitting_id": "SIT001",
                "source_locator": "exams/final_2024.pdf",
                "pages": [1, 1],
                "prompt": "Prove termination of your sorting procedure.",
                "action": "prove",
                "technique": "loop_variant",
                "constraints": ["strictly decreasing variant"],
                "printed_marks": None,
                "correction_marks": None,
                "confidence": "high",
                "aliases": [],
                "exposure_state": "held",
                "final_scope": "in_scope",
                "scope_reason": "matched TOP02",
                "topic_ids": ["TOP02"],
                "family_id": "FAM-prove-termination",
                "variant_id": "VAR-base",
                "prerequisites": ["TOP01"],
                "td_tp_links": [],
                "grading": [],
                "answers": [
                    {
                        "answer_id": "ANS2",
                        "target_id": "Q2",
                        "audit_status": "verified_correct",
                        "summary": "SECRET_HELD_ANSWER_KEY_ALPHA",
                        "locator": "exams/corr_2024.pdf#p2",
                    }
                ],
            },
            {
                "canonical_id": "Q003",
                "canonical_source_id": "S002",
                "canonical_assessment_id": "A002",
                "canonical_exercise_id": "E002",
                "sitting_id": "SIT002",
                "source_locator": "exams/final_2023.pdf",
                "pages": [1, 1],
                "prompt": "Sort a queue in descending order.",
                "action": "sort",
                "technique": "insertion_sort",
                "input": "queue",
                "direction": "descending",
                "constraints": ["descending"],
                "printed_marks": 6,
                "correction_marks": None,
                "confidence": "high",
                "aliases": [],
                "exposure_state": "unseen",
                "final_scope": "in_scope",
                "scope_reason": "matched TOP01",
                "topic_ids": ["TOP01"],
                "family_id": "FAM-sort-queue",
                "variant_id": "VAR-queue-desc",
                "prerequisites": [],
                "td_tp_links": [],
                "grading": [],
                "answers": [],
            },
        ],
        "question_similarity_links": [],
        "mark_conflicts": [
            {
                "record_type": "exercise",
                "target_id": "E001",
                "statement_marks": 8,
                "correction_marks": 7,
                "status": "conflict",
            }
        ],
        "exclusions": [
            {
                "canonical_id": "Q999",
                "disposition": "excluded",
                "reason": "Legacy topic outside current syllabus",
            }
        ],
        "coverage": {"status": "complete", "span_dispositions": []},
    }


class TestSynthesizeSixProducts(unittest.TestCase):
    def test_writes_all_six_products_and_enforces_parent_writer_and_stage2_gate(self) -> None:
        import tempfile
        from pathlib import Path

        reconciled = _sample_reconciled()
        course_map = {
            "topics": [
                {"topic_id": "TOP01", "title": "Queue sorting", "prerequisites": [], "excluded": False},
                {"topic_id": "TOP02", "title": "Termination proofs", "prerequisites": ["TOP01"], "excluded": False},
            ],
            "terminology": [{"term": "stable sort", "definition": "preserves equal-key order", "locator": "course/ch1.md"}],
            "rubrics": [],
            "announcements": [{"text": "No library sort allowed on exam", "topic_ids": ["TOP01"]}],
        }
        family_overrides = {
            "FAM-sort-queue": {"label": "Sort a linked queue in descending order via insertion sort"},
            "FAM-prove-termination": {"label": "Prove termination using a decreasing loop variant"},
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Non-parent writer must be refused
            with self.assertRaises(subject_state.WriterOwnershipError):
                synthesis.synthesize_evidence(
                    reconciled,
                    course_map=course_map,
                    family_overrides=family_overrides,
                    root=root,
                    write=True,
                    owner_role="worker",
                )

            # Blocked Stage 2 input must be refused
            blocked = {
                **reconciled,
                "planning_blocked": True,
                "planning_blockers": [{"code": "unresolved_eligible_item", "message": "Q005 unresolved"}],
            }
            with self.assertRaises(evidence.ReconciliationBlockedError):
                synthesis.synthesize_evidence(
                    blocked,
                    course_map=course_map,
                    family_overrides=family_overrides,
                    root=root,
                    write=False,
                )

            # Vague override label must fail
            with self.assertRaises(synthesis.VaguePatternLabelError):
                synthesis.synthesize_evidence(
                    reconciled,
                    course_map=course_map,
                    family_overrides={"FAM-sort-queue": {"label": "Chapter 2"}},
                    root=root,
                    write=False,
                )

            products = synthesis.synthesize_evidence(
                reconciled,
                course_map=course_map,
                family_overrides=family_overrides,
                root=root,
                write=True,
                owner_role="parent",
            )
            self.assertEqual(
                set(products.keys()),
                {
                    "question_bank",
                    "exercise_patterns",
                    "frequency_matrix",
                    "td_tp_mapping",
                    "instructor_grading_notes",
                    "topic_priorities",
                },
            )
            synth_dir = root / ".exam-prep" / "synthesis"
            for key, fname in synthesis.SYNTHESIS_FILENAMES.items():
                path = synth_dir / fname
                self.assertTrue(path.is_file(), f"Missing synthesis product {fname}")
                self.assertIn(key, products)

            # Grading notes preserve rules, conventions, disputed answers, and mark conflicts
            gnotes = products["instructor_grading_notes"]
            self.assertEqual(len(gnotes["partial_credit_rules"]), 1)
            self.assertEqual(len(gnotes["method_rules"]), 2)  # grading rubric + announcement
            self.assertEqual(len(gnotes["notation_conventions"]), 2)  # grading notation + course terminology
            self.assertEqual(len(gnotes["disputed_answers"]), 1)
            self.assertEqual(gnotes["disputed_answers"][0]["canonical_id"], "Q001")
            self.assertEqual(len(gnotes["mark_conflicts"]), 1)

            # Shared marks preserved inside question_bank product
            qb = products["question_bank"]
            self.assertEqual(qb["marks_allocation"]["shared_pools"]["E001"]["shared_total"], 8)
            self.assertEqual(qb["duplicate_map"]["sources"]["exams/final_2024_scan_copy.pdf"], "exams/final_2024.pdf")


class TestPrioritiesAndTraceability(unittest.TestCase):
    def test_ranking_separates_priority_rank_from_execution_order(self) -> None:
        reconciled = _sample_reconciled()
        course_map = {
            "topics": [
                {"topic_id": "TOP01", "title": "Queue sorting", "prerequisites": [], "excluded": False},
                {"topic_id": "TOP02", "title": "Termination proofs", "prerequisites": ["TOP01"], "excluded": False},
            ],
        }
        products = synthesis.synthesize_evidence(
            reconciled,
            course_map=course_map,
            family_overrides={
                "FAM-sort-queue": {"label": "Sort a linked queue in descending order via insertion sort"},
                "FAM-prove-termination": {"label": "Prove termination using a decreasing loop variant"},
            },
        )
        tp = products["topic_priorities"]
        self.assertEqual(tp["weights_policy"], "reasoned_tiers_no_hardcoded_weights")
        self.assertEqual(tp["predicted_probability"], "unavailable")
        self.assertEqual(
            tp["execution_order"],
            ["FAM-sort-queue", "FAM-prove-termination"],
        )
        # No hardcoded numeric score fabricated
        for pri in tp["priorities"]:
            self.assertNotIn("weight", pri)
            self.assertNotIn("score", pri)
            self.assertTrue(pri["tier_reason"])

    def test_no_exam_mode_grounds_in_curriculum_and_passes_invariants(self) -> None:
        course_map = {
            "topics": [
                {
                    "topic_id": "TOP01",
                    "title": "Matrix multiplication",
                    "source_id": "S001",
                    "locator": "course/ch1.md",
                    "span": {"start": 1, "end": 20},
                    "prerequisites": [],
                    "required_methods": ["dimension_check"],
                    "emphasized": True,
                    "td_links": [{"td_id": "TD1-EX1", "source_id": "S002", "locator": "td/td1.md", "is_repetition": True}],
                    "tp_links": [{"tp_id": "TP1", "source_id": "S003", "locator": "tp/tp1.md", "deliverables": ["matrix.py"]}],
                    "excluded": False,
                }
            ],
            "learning_outcomes": [
                {"id": "LO1", "topic_id": "TOP01", "text": "Multiply compatible matrices", "source_id": "S001", "locator": "course/ch1.md"}
            ],
            "rubrics": [{"text": "Verify dimension mismatch handling", "source_id": "S003", "locator": "tp/tp1.md"}],
            "announcements": [{"text": "Focus on dimension checks", "topic_ids": ["TOP01"], "locator": "course/ch1.md"}],
            "tps": [
                {
                    "tp_id": "TP1",
                    "title": "Matrix product implementation",
                    "topic_ids": ["TOP01"],
                    "equipment": ["Python"],
                    "equipment_available": True,
                    "setup": ["open terminal"],
                    "procedure": ["implement multiply", "test mismatch"],
                    "expected_artifact": "matrix.py",
                    "success_criteria": ["tests pass"],
                    "failure_modes": ["dimension mismatch"],
                    "cleanup_min": 5,
                }
            ],
        }
        regime = {"regime": "course_td_tp", "is_no_exam": True}
        curr_pri = curriculum.derive_curriculum_priorities(course_map, regime)
        products = synthesis.synthesize_evidence(
            None,
            course_map=course_map,
            curriculum_priorities=curr_pri,
            regime=regime,
            family_overrides={"FAM-TOP01": {"label": "Implement matrix multiplication with dimension check"}},
        )
        tp = products["topic_priorities"]
        self.assertTrue(tp["is_no_exam"])
        self.assertEqual(tp["historical_measures"]["frequency"], "unavailable")
        self.assertEqual(tp["historical_measures"]["observed_marks"], "unavailable")
        self.assertIn("learning_outcomes", tp["evidence_used"])
        self.assertIn("emphasized_sections", tp["evidence_used"])
        self.assertIn("td_repetitions", tp["evidence_used"])
        self.assertIn("tp_deliverables", tp["evidence_used"])
        self.assertIn("supplied_rubrics", tp["evidence_used"])
        self.assertIn("announcements", tp["evidence_used"])
        inv_check = curriculum.validate_no_exam_invariants(synthesis=tp)
        self.assertTrue(inv_check["ok"], inv_check["violations"])

    def test_d14_traceability_blocks_uncovered_extras_only_incomplete_omission_and_dangling_ids(self) -> None:
        topic_priorities = {
            "priorities": [
                {
                    "family_id": "FAM-sort-queue",
                    "topic_ids": ["TOP01"],
                    "tier": "core",
                    "high_value": True,
                    "source_ids": ["Q001"],
                    "task_ids": [],
                    "completed_evidence": [],
                    "omission": None,
                    "is_combined": False,
                },
                {
                    "family_id": "FAM-combined",
                    "topic_ids": ["TOP01", "TOP02"],
                    "tier": "high",
                    "high_value": True,
                    "source_ids": ["Q004"],
                    "task_ids": [],
                    "completed_evidence": [],
                    "omission": None,
                    "is_combined": True,
                    "component_families": ["FAM-sort-queue", "FAM-draw-tree"],
                },
            ]
        }
        # 1. No task, no completed evidence, no omission -> blocked
        with self.assertRaises(synthesis.TraceabilityError):
            synthesis.validate_priority_traceability(topic_priorities, tasks=[], raise_on_error=True)

        # 2. Extras-only task does NOT satisfy core coverage
        extras_only = [
            {"id": "T09", "slot": "extra", "family_id": "FAM-sort-queue", "topic_ids": ["TOP01"]},
            {"id": "T10", "slot": "extra", "family_id": "FAM-combined", "topic_ids": ["TOP01", "TOP02"]},
        ]
        res_extra = synthesis.validate_priority_traceability(topic_priorities, tasks=extras_only)
        self.assertFalse(res_extra["ok"])
        self.assertTrue(any(v["code"] == "uncovered_core_priority" for v in res_extra["violations"]))

        # 3. Incomplete omission (missing cost and recovery_option) -> blocked
        res_bad_omit = synthesis.validate_priority_traceability(
            topic_priorities,
            tasks=[{"id": "T01", "window": "D1/W1", "family_id": "FAM-sort-queue"}],
            omissions={"FAM-combined": {"reason": "out of time"}},
        )
        self.assertFalse(res_bad_omit["ok"])
        self.assertTrue(any(v["code"] == "incomplete_omission" for v in res_bad_omit["violations"]))

        # 4. Dangling task ID and dangling omission family ID -> blocked
        tp_dangling = {
            "priorities": [
                {
                    **topic_priorities["priorities"][0],
                    "task_ids": ["T999"],
                }
            ]
        }
        res_dang = synthesis.validate_priority_traceability(
            tp_dangling,
            tasks=[{"id": "T01", "window": "D1/W1", "family_id": "FAM-sort-queue"}],
            omissions={"FAM-UNKNOWN": {"reason": "r", "cost": "c", "recovery_option": "o"}},
        )
        self.assertFalse(res_dang["ok"])
        codes = {v["code"] for v in res_dang["violations"]}
        self.assertIn("dangling_task_id", codes)
        self.assertIn("dangling_omission_id", codes)

        # 5. Core task + complete omission -> passes
        res_ok = synthesis.validate_priority_traceability(
            topic_priorities,
            tasks=[{"id": "T01", "window": "D1/W1", "family_id": "FAM-sort-queue"}],
            omissions={
                "FAM-combined": {
                    "reason": "60-minute budget exhausted before combined transfer",
                    "cost": "Reduced readiness for combined sorting+tree exam question",
                    "recovery_option": "Schedule extra 30-min combined drill if spare evening opens",
                }
            },
        )
        self.assertTrue(res_ok["ok"], res_ok["violations"])

        # 6. Completed evidence satisfies coverage too
        res_comp = synthesis.validate_priority_traceability(
            topic_priorities,
            tasks=[{"id": "T02", "window": "D1/W1", "family_id": "FAM-combined", "is_combined_practice": True}],
            completed_evidence={"FAM-sort-queue": ["COMP-T00"]},
        )
        self.assertTrue(res_comp["ok"], res_comp["violations"])

        # 7. Combined family scheduled without combined practice task or disclosure -> blocked
        res_comb_missing = synthesis.validate_priority_traceability(
            topic_priorities,
            tasks=[
                {"id": "T01", "window": "D1/W1", "family_id": "FAM-sort-queue"},
                {"id": "T02", "window": "D1/W1", "family_id": "FAM-combined", "is_combined_practice": False},
            ],
        )
        self.assertFalse(res_comb_missing["ok"])
        self.assertTrue(any(v["code"] == "missing_combined_transfer" for v in res_comb_missing["violations"]))


class TestExamPatternsBriefAndCli(unittest.TestCase):
    def test_render_exam_patterns_md_is_spoiler_free_and_registers_artifact(self) -> None:
        import tempfile
        from pathlib import Path

        reconciled = _sample_reconciled()
        course_map = {
            "topics": [
                {"topic_id": "TOP01", "title": "Queue sorting", "prerequisites": [], "excluded": False},
                {"topic_id": "TOP02", "title": "Termination proofs", "prerequisites": ["TOP01"], "excluded": False},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            products = synthesis.synthesize_evidence(
                reconciled,
                course_map=course_map,
                family_overrides={
                    "FAM-sort-queue": {"label": "Sort a linked queue in descending order via insertion sort"},
                    "FAM-prove-termination": {"label": "Prove termination using a decreasing loop variant"},
                },
                root=root,
                write=True,
            )
            md = synthesis.render_exam_patterns_md(
                products,
                root=root,
                held_ids={"Q002"},
                protected_snippets={"SECRET_HELD_ANSWER_KEY_ALPHA", "Prove termination of your sorting procedure."},
                write=True,
                register_artifact=True,
                revision=1,
            )
            self.assertIn("Sort a linked queue in descending order via insertion sort", md)
            self.assertNotIn("SECRET_HELD_ANSWER_KEY_ALPHA", md)
            self.assertNotIn("Prove termination of your sorting procedure.", md)
            self.assertNotIn("$", md)
            self.assertTrue((root / "EXAM_PATTERNS.md").is_file())

            reg = subject_state.ArtifactRegistry(root)
            entry = reg.get("EXAM_PATTERNS")
            self.assertIsNotNone(entry)
            assert entry is not None
            self.assertEqual(entry["kind"], "EXAM_PATTERNS.md")
            self.assertEqual(entry["locator"], "EXAM_PATTERNS.md")
            self.assertEqual(entry["exposure_rule"], "spoiler_free")
            self.assertEqual(entry["status"], "active")

            # Direct leak detection raises SpoilerLeakError
            with self.assertRaises(synthesis.SpoilerLeakError):
                synthesis.render_exam_patterns_md(
                    products,
                    protected_snippets={"Sort a linked queue in descending order"},
                    write=False,
                )

            # Non-parent writer cannot write EXAM_PATTERNS.md
            with self.assertRaises(subject_state.WriterOwnershipError):
                synthesis.render_exam_patterns_md(
                    products,
                    root=root,
                    write=True,
                    owner_role="worker",
                )

            # Protected locator leak raises SpoilerLeakError
            with self.assertRaises(synthesis.SpoilerLeakError):
                synthesis.render_exam_patterns_md(
                    products,
                    protected_locators={"td/td1.md"},
                    write=False,
                )

    def test_d02_full_synthesis_dedups_sitting_counts_and_keeps_combined_and_chapter_only_distinct(self) -> None:
        reconciled = _sample_reconciled()
        # Add a copy/duplicate assessment entry pointing to the same sitting_id SIT001
        reconciled["assessments"].append(
            {
                "canonical_assessment_id": "A001_DUP",
                "sitting_id": "SIT001",
                "year": 2024,
                "session": "regular",
                "type": "final",
                "instructor": "Prof. North",
                "course_edition": "2024",
                "total_marks": 20,
                "statement_sources": ["exams/final_2024_scan_copy.pdf"],
                "correction_sources": [],
                "counted_as_sitting": False,
            }
        )
        # Add a combined repetition question and a chapter-only unrelated question on SIT002
        reconciled["question_bank"].append(
            {
                "canonical_id": "Q004",
                "canonical_source_id": "S002",
                "canonical_assessment_id": "A002",
                "canonical_exercise_id": "E002",
                "sitting_id": "SIT002",
                "source_locator": "exams/final_2023.pdf",
                "pages": [2, 2],
                "prompt": "Sort a queue in descending order and prove termination.",
                "action": "sort",
                "technique": "insertion_sort_with_variant",
                "constraints": ["combined"],
                "printed_marks": None,
                "correction_marks": None,
                "confidence": "high",
                "aliases": [],
                "exposure_state": "unseen",
                "final_scope": "in_scope",
                "scope_reason": "matched TOP01 and TOP02",
                "topic_ids": ["TOP01", "TOP02"],
                "family_id": "FAM-sort-and-prove",
                "variant_id": "VAR-combined",
                "prerequisites": ["TOP01"],
                "td_tp_links": [],
                "grading": [],
                "answers": [],
            }
        )
        reconciled["question_bank"].append(
            {
                "canonical_id": "Q005",
                "canonical_source_id": "S002",
                "canonical_assessment_id": "A002",
                "canonical_exercise_id": "E002",
                "sitting_id": "SIT002",
                "source_locator": "exams/final_2023.pdf",
                "pages": [2, 2],
                "prompt": "Draw an expression tree from postfix tokens.",
                "action": "draw",
                "technique": "expression_tree",
                "constraints": [],
                "printed_marks": 4,
                "correction_marks": None,
                "confidence": "high",
                "aliases": [],
                "exposure_state": "unseen",
                "final_scope": "in_scope",
                "scope_reason": "matched TOP03",
                "topic_ids": ["TOP03"],
                "family_id": "FAM-draw-tree",
                "variant_id": "VAR-base",
                "prerequisites": [],
                "td_tp_links": [],
                "grading": [],
                "answers": [],
            }
        )
        products = synthesis.synthesize_evidence(
            reconciled,
            family_overrides={
                "FAM-sort-queue": {"label": "Sort a linked queue in descending order via insertion sort"},
                "FAM-prove-termination": {"label": "Prove termination using a decreasing loop variant"},
                "FAM-sort-and-prove": {
                    "label": "Sort a queue in descending order and prove termination",
                    "is_combined": True,
                },
                "FAM-draw-tree": {"label": "Draw an expression tree from postfix tokens"},
            },
            relationship_overrides=[
                {
                    "from_id": "Q003",
                    "to_id": "Q001",
                    "relationship": "modified_repetition",
                    "changes": [
                        {
                            "dimension": "constraint",
                            "from": "descending",
                            "to": "linked queue descending",
                            "description": "adds linked-queue constraint",
                        }
                    ],
                    "evidence": "2023 queue sort adapted to linked queue in 2024",
                    "confidence": "high",
                },
                {
                    "from_id": "Q001",
                    "to_id": "Q004",
                    "relationship": "combined_repetition",
                    "component_ids": ["Q001", "Q002"],
                    "component_families": ["FAM-sort-queue", "FAM-prove-termination"],
                    "combined_family_id": "FAM-sort-and-prove",
                    "evidence": "Combines queue sorting and termination proof",
                    "confidence": "high",
                },
                {
                    "from_id": "Q001",
                    "to_id": "Q005",
                    "relationship": "chapter_only_similarity",
                    "evidence": "Same chapter without sharing sorting skill",
                    "confidence": "high",
                },
            ],
        )
        freq_entry = products["frequency_matrix"]["by_family"]["FAM-sort-queue"]["cohorts"][0]
        # Duplicate A001_DUP collapsed; SIT001 and SIT002 counted once each -> 2/2, NOT 3/3!
        self.assertEqual(freq_entry["occurrences"], 2)
        self.assertEqual(freq_entry["readable_denominator"], 2)
        self.assertEqual(freq_entry["ratio"], "2/2")
        self.assertEqual(products["frequency_matrix"]["excluded_chapter_only_links"], 1)

        comb_fam = next(
            f for f in products["exercise_patterns"]["families"] if f["family_id"] == "FAM-sort-and-prove"
        )
        self.assertTrue(comb_fam["is_combined"])
        self.assertEqual(comb_fam["component_ids"], ["Q001", "Q002"])
        self.assertEqual(comb_fam["component_families"], ["FAM-sort-queue", "FAM-prove-termination"])

        # Chapter-only tree family has only 1 sitting (SIT002) and is not inflated by sorting
        tree_freq = products["frequency_matrix"]["by_family"]["FAM-draw-tree"]["cohorts"][0]
        self.assertEqual(tree_freq["occurrences"], 1)
        self.assertFalse(tree_freq["is_recurring"])

    def test_build_planner_brief_has_all_d09_sections_and_never_dumps_raw_archives(self) -> None:
        import json
        import tempfile
        from pathlib import Path

        reconciled = _sample_reconciled()
        course_map = {
            "topics": [
                {"topic_id": "TOP01", "title": "Queue sorting", "prerequisites": [], "excluded": False},
                {"topic_id": "TOP02", "title": "Termination proofs", "prerequisites": ["TOP01"], "excluded": False},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            products = synthesis.synthesize_evidence(
                reconciled,
                course_map=course_map,
                family_overrides={
                    "FAM-sort-queue": {"label": "Sort a linked queue in descending order via insertion sort"},
                    "FAM-prove-termination": {"label": "Prove termination using a decreasing loop variant"},
                },
                root=root,
                write=True,
            )
            brief = synthesis.build_planner_brief(
                products,
                profile={"subject": "Algorithms", "strategy": "A", "level": "beginner"},
                daily_budgets=[{"day_id": "D1", "net_minutes": 120}],
                approved_scope={"included": ["TOP01", "TOP02"], "excluded": ["Legacy graphs"]},
                exclusions=[{"item": "Legacy graphs", "reason": "Removed from syllabus"}],
                requested_outputs=["STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"],
                protected_ids=["Q002"],
                root=root,
                write=True,
            )
            required_keys = {
                "effective_profile",
                "budget_by_day",
                "approved_scope",
                "prerequisites",
                "ranked_families",
                "evidence_and_uncertainty",
                "representative_td_tp_locators",
                "grading_rules",
                "disputed_answers",
                "protected_ids",
                "deliberate_exclusions",
                "requested_outputs",
                "deeper_lookup_references",
            }
            self.assertTrue(required_keys.issubset(set(brief.keys())))
            self.assertEqual(brief["protected_ids"], ["Q002"])
            self.assertTrue(brief["deeper_lookup_references"])

            brief_json_path = root / synthesis.PLANNER_BRIEF_JSON_REL
            brief_md_path = root / synthesis.PLANNER_BRIEF_MD_REL
            self.assertTrue(brief_json_path.is_file())
            self.assertTrue(brief_md_path.is_file())

            raw_json = brief_json_path.read_text(encoding="utf-8")
            raw_md = brief_md_path.read_text(encoding="utf-8")
            for text in (raw_json, raw_md):
                self.assertNotIn("should_not_appear_in_brief", text)
                self.assertNotIn("SECRET_HELD_ANSWER_KEY_ALPHA", text)
                self.assertNotIn("Prove termination of your sorting procedure.", text)
            parsed = json.loads(raw_json)
            self.assertEqual(parsed["budget_by_day"], [{"day_id": "D1", "net_minutes": 120}])

    def test_cli_supports_root_and_enforces_parent_writer(self) -> None:
        import json
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        reconciled = _sample_reconciled()
        course_map = {
            "topics": [
                {"topic_id": "TOP01", "title": "Queue sorting", "prerequisites": [], "excluded": False},
                {"topic_id": "TOP02", "title": "Termination proofs", "prerequisites": ["TOP01"], "excluded": False},
            ],
        }
        family_overrides = {
            "FAM-sort-queue": {"label": "Sort a linked queue in descending order via insertion sort"},
            "FAM-prove-termination": {"label": "Prove termination using a decreasing loop variant"},
        }
        script = str(Path(__file__).resolve().parent.parent / "scripts" / "synthesis.py")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subject"
            subdir = root / "notes"
            subdir.mkdir(parents=True)
            rec_path = root / ".exam-prep" / "evidence" / "reconciled.json"
            cm_path = root / ".exam-prep" / "course-map.json"
            ov_path = root / "overrides.json"
            subject_state.atomic_write_json(rec_path, reconciled)
            subject_state.atomic_write_json(cm_path, course_map)
            subject_state.atomic_write_json(ov_path, family_overrides)

            # Non-parent CLI write must fail cleanly
            bad = subprocess.run(
                [sys.executable, script, "synthesize", "--root", str(root), "--family-overrides", str(ov_path), "--owner-role", "worker", "--json"],
                cwd=str(subdir),
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertNotEqual(bad.returncode, 0)

            # Valid synthesize from subdir using explicit --root
            ok = subprocess.run(
                [sys.executable, script, "synthesize", "--root", str(root), "--family-overrides", str(ov_path), "--json"],
                cwd=str(subdir),
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(ok.returncode, 0, ok.stderr + ok.stdout)
            payload = json.loads(ok.stdout)
            self.assertTrue(payload["ok"])
            self.assertTrue((root / ".exam-prep" / "synthesis" / "topic-priorities.json").is_file())

            # Patterns + Brief via CLI
            pat = subprocess.run(
                [sys.executable, script, "patterns", "--root", str(root), "--write", "--json"],
                cwd=str(subdir),
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(pat.returncode, 0, pat.stderr + pat.stdout)
            self.assertTrue((root / "EXAM_PATTERNS.md").is_file())

            br = subprocess.run(
                [sys.executable, script, "brief", "--root", str(root), "--write", "--json"],
                cwd=str(subdir),
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(br.returncode, 0, br.stderr + br.stdout)
            self.assertTrue((root / synthesis.PLANNER_BRIEF_JSON_REL).is_file())
            self.assertTrue((root / synthesis.PLANNER_BRIEF_MD_REL).is_file())

            # validate-traceability fails when core priorities are uncovered
            tr = subprocess.run(
                [sys.executable, script, "validate-traceability", "--root", str(root), "--json"],
                cwd=str(subdir),
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(tr.returncode, 1)
            tr_data = json.loads(tr.stdout)
            self.assertFalse(tr_data["ok"])


if __name__ == "__main__":
    unittest.main()
