"""Automated CI tests for evidence synthesis, denominators, TD/TP bridges, and traceability (B12, D02, D03, D04, D14)."""
from __future__ import annotations

import unittest

from scripts import curriculum, evidence, subject_state, synthesis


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
            {"canonical_assessment_id": "A3", "sitting_id": "S3", "year": 2024, "type": "quiz", "instructor": "Prof. North", "course_edition": "2024"},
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
