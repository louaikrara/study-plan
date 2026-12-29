"""Automated CI and simulated-host tests for Stage 1/2 evidence validation (B06, B07, B11, D01)."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import evidence, subject_state
from tests.sim_host import FakeClock, SimulatedHost


def _make_stage1_payload(
    *,
    batch_id: str = "B01",
    attempt_id: str = "ATT01",
    source_versions: dict[str, str] | None = None,
    assigned_spans: list[dict] | None = None,
    completed_spans: list[dict] | None = None,
    assessments: list[dict] | None = None,
    exercises: list[dict] | None = None,
    subquestions: list[dict] | None = None,
    grading: list[dict] | None = None,
    answers: list[dict] | None = None,
    relationships: list[dict] | None = None,
    gaps: list[dict] | None = None,
    duplicates: list[dict] | None = None,
    uncertainty: list[str] | None = None,
    return_location: str = ".exam-prep/exams/raw/B01.json",
) -> dict:
    src_vers = source_versions if source_versions is not None else {"exams/final_2024.pdf": "sha256:aaa"}
    assigned = (
        assigned_spans
        if assigned_spans is not None
        else [{"source": "exams/final_2024.pdf", "pages": [1, 2]}]
    )
    completed = (
        completed_spans
        if completed_spans is not None
        else [{"source": "exams/final_2024.pdf", "pages": [1, 2], "disposition": "extracted"}]
    )
    return {
        "schema_version": "1.2.0",
        "batch": {
            "batch_id": batch_id,
            "attempt_id": attempt_id,
            "source_versions": src_vers,
            "assigned_spans": assigned,
            "completed_spans": completed,
            "gaps": gaps if gaps is not None else [],
            "duplicates": duplicates if duplicates is not None else [],
            "uncertainty": uncertainty if uncertainty is not None else [],
            "elapsed_seconds": 42.5,
            "return_location": return_location,
        },
        "assessments": assessments
        if assessments is not None
        else [
            {
                "assessment_id": "A1",
                "year": 2024,
                "session": "regular",
                "type": "final",
                "duration_minutes": 120,
                "instructor": "Prof. North",
                "course_edition": "2024",
                "total_marks": 20,
                "statement_sources": ["exams/final_2024.pdf"],
                "correction_sources": [],
            }
        ],
        "exercises": exercises
        if exercises is not None
        else [
            {
                "exercise_id": "EX1",
                "assessment_id": "A1",
                "parent_id": None,
                "source_locator": {"source": "exams/final_2024.pdf", "pages": [1, 1]},
                "description": "Matrix rank exercise",
                "context": "Let M be a 3x3 matrix.",
                "printed_marks": 6,
                "correction_marks": None,
                "subparts": ["SQ1"],
            }
        ],
        "subquestions": subquestions
        if subquestions is not None
        else [
            {
                "subquestion_id": "SQ1",
                "exercise_id": "EX1",
                "source_locator": {"source": "exams/final_2024.pdf", "pages": [1, 1]},
                "subpart": "a",
                "prompt": "Compute the rank of M using row reduction.",
                "action": "compute_rank",
                "technique": "gaussian_elimination",
                "constraints": ["show row operations"],
                "provisional_scope": "in_scope",
                "scope_reason": "core linear algebra syllabus",
                "confidence": "high",
            }
        ],
        "grading": grading
        if grading is not None
        else [
            {
                "grading_id": "G1",
                "target_id": "SQ1",
                "printed_marks": 6,
                "rubric_marks": None,
                "allocation_level": "subquestion",
                "method_requirements": ["row reduction"],
                "conventions": ["pivots circled"],
                "evidence_locations": [{"source": "exams/final_2024.pdf", "pages": [1, 1]}],
            }
        ],
        "answers": answers
        if answers is not None
        else [
            {
                "answer_id": "ANS1",
                "target_id": "SQ1",
                "official_present": False,
                "official_locator": None,
                "extracted_answer": None,
                "method": "reduce to echelon form",
                "generated_alternative": None,
                "audit_status": "no_official_solution",
                "derivation": None,
                "counterexample": None,
                "confidence": "medium",
                "verification_source": None,
            }
        ],
        "relationships": relationships
        if relationships is not None
        else [
            {
                "relationship_id": "R1",
                "kind": "correction_pair",
                "from_id": "A1",
                "to_id": "exams/corr_unknown.pdf",
                "target_scope": "external",
                "evidence": "references matching year 2024",
                "uncertainty": "low",
            }
        ],
    }


class TestStage1Validation(unittest.TestCase):
    def test_d01_accepts_full_stage1_return_without_course_map(self) -> None:
        payload = _make_stage1_payload()
        snapshot = copy.deepcopy(payload)
        res = evidence.validate_stage1_return(payload)
        self.assertTrue(res["valid"])
        self.assertEqual(res["status"], "accepted")
        self.assertEqual(res["repairs"], [])
        self.assertTrue(res["provisional"])
        self.assertEqual(len(res["accepted"]["assessments"]), 1)
        self.assertEqual(len(res["accepted"]["exercises"]), 1)
        self.assertEqual(len(res["accepted"]["subquestions"]), 1)
        self.assertEqual(len(res["accepted"]["grading"]), 1)
        self.assertEqual(len(res["accepted"]["answers"]), 1)
        self.assertEqual(len(res["accepted"]["relationships"]), 1)
        self.assertEqual(payload, snapshot)

    def test_d01_partial_repair_preserves_valid_records_and_chunks(self) -> None:
        valid_chunk = {
            "schema_version": "1.2.0",
            "chunk_id": "CH1",
            "attempt_id": "ATT01",
            "batch_id": "B01",
            "version": 1,
            "source_versions": {"exams/final_2024.pdf": "sha256:aaa"},
            "spans": [{"source": "exams/final_2024.pdf", "pages": [1, 1], "disposition": "extracted"}],
            "questions": [{"id": "SQ1", "prompt": "Compute rank."}],
            "coverage": {"span_count": 1, "question_count": 1},
        }
        bad_chunk = {
            "schema_version": "1.2.0",
            "chunk_id": "CH2",
            "attempt_id": "ATT01",
            "batch_id": "B01",
            "version": 1,
            "source_versions": {"exams/final_2024.pdf": "sha256:WRONG"},
            "spans": [{"source": "exams/final_2024.pdf", "pages": [2, 2], "disposition": "extracted"}],
            "questions": [{"id": "SQ2"}],
            "coverage": {"span_count": 1, "question_count": 1},
        }
        payload = _make_stage1_payload(
            exercises=[
                {
                    "exercise_id": "EX1",
                    "assessment_id": "A1",
                    "parent_id": None,
                    "source_locator": {"source": "exams/final_2024.pdf", "pages": [1, 1]},
                    "description": "Valid ex",
                    "context": "",
                    "printed_marks": 6,
                    "correction_marks": None,
                    "subparts": ["SQ1"],
                },
                {
                    # Missing local exercise_id + invalid page span + unknown assessment ref
                    "assessment_id": "A999",
                    "parent_id": None,
                    "source_locator": {"source": "exams/final_2024.pdf", "pages": [3, 1]},
                    "description": "Broken ex",
                    "context": "",
                    "printed_marks": True,  # bool type mismatch
                    "correction_marks": None,
                    "subparts": [],
                },
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ1",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/final_2024.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Compute rank.",
                    "action": "compute_rank",
                    "technique": "row_reduction",
                    "constraints": [],
                    "provisional_scope": "in_scope",
                    "scope_reason": "in syllabus",
                    "confidence": "high",
                },
                {
                    "subquestion_id": "SQ_BAD",
                    "exercise_id": "EX_MISSING",
                    "source_locator": {"source": "exams/final_2024.pdf", "pages": [2, 9]},
                    "subpart": "b",
                    "prompt": "Out of bounds span.",
                    "action": "prove",
                    "technique": "induction",
                    "constraints": "not_a_list",
                    "provisional_scope": "in_scope",
                    "scope_reason": "test",
                    "confidence": "low",
                },
            ],
        )
        payload["chunks"] = [valid_chunk, bad_chunk]

        res = evidence.validate_stage1_return(
            payload,
            assigned_sources={"exams/final_2024.pdf": {"pages": 2}},
            expected_source_versions={"exams/final_2024.pdf": "sha256:aaa"},
        )
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "partial_repair_required")
        # Valid records and chunks preserved
        self.assertEqual([e["exercise_id"] for e in res["accepted"]["exercises"]], ["EX1"])
        self.assertEqual([s["subquestion_id"] for s in res["accepted"]["subquestions"]], ["SQ1"])
        self.assertEqual(res["preserved_chunk_ids"], ["CH1"])
        self.assertEqual(res["rejected_chunk_ids"], ["CH2"])

        codes = {r["code"] for r in res["repairs"]}
        self.assertIn("missing_local_id", codes)
        self.assertIn("invalid_page_span", codes)
        self.assertIn("unknown_local_ref", codes)
        self.assertIn("type_mismatch", codes)
        self.assertIn("chunk_invalid", codes)

    def test_d01_unknown_marks_conflicts_undivided_and_mixed_scope(self) -> None:
        payload = _make_stage1_payload(
            assessments=[
                {
                    "assessment_id": "A1",
                    "year": None,
                    "session": "resit",
                    "type": "exam",
                    "duration_minutes": None,
                    "instructor": {"unknown": True, "reason": "not printed"},
                    "course_edition": "unknown",
                    "total_marks": None,
                    "statement_sources": ["exams/mixed.pdf"],
                    "correction_sources": ["exams/mixed_corr.pdf"],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX_UNDIV",
                    "assessment_id": "A1",
                    "parent_id": None,
                    "source_locator": {"source": "exams/mixed.pdf", "pages": [1, 1]},
                    "description": "Prove dimension theorem.",
                    "context": "Linear map T: V -> W.",
                    "printed_marks": 5,
                    "correction_marks": 4,
                    "subparts": [],
                },
                {
                    "exercise_id": "EX_ZERO_AND_NULL",
                    "assessment_id": "A1",
                    "parent_id": None,
                    "source_locator": {"source": "exams/mixed.pdf", "pages": [2, 2]},
                    "description": "Mixed scope exercise",
                    "context": "",
                    "printed_marks": None,
                    "correction_marks": None,
                    "subparts": ["SQ_IN", "SQ_OUT"],
                },
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ_IN",
                    "exercise_id": "EX_ZERO_AND_NULL",
                    "source_locator": {"source": "exams/mixed.pdf", "pages": [2, 2]},
                    "subpart": "a",
                    "prompt": "Compute kernel basis.",
                    "action": "compute_basis",
                    "technique": "nullspace",
                    "constraints": [],
                    "printed_marks": 0,  # explicit numeric 0 is valid
                    "provisional_scope": "in_scope",
                    "scope_reason": "chapter 2",
                    "confidence": "high",
                },
                {
                    "subquestion_id": "SQ_OUT",
                    "exercise_id": "EX_ZERO_AND_NULL",
                    "source_locator": {"source": "exams/mixed.pdf", "pages": [2, 2]},
                    "subpart": "b",
                    "prompt": "Compute Jordan normal form.",
                    "action": "decompose",
                    "technique": "jordan_form",
                    "constraints": [],
                    "printed_marks": None,  # unknown stays None
                    "provisional_scope": "excluded",
                    "scope_reason": "legacy topic dropped",
                    "confidence": "high",
                },
            ],
            grading=[
                {
                    "grading_id": "G_CONFLICT",
                    "target_id": "EX_UNDIV",
                    "printed_marks": 5,
                    "correction_marks": 4,
                    "rubric_marks": None,
                    "allocation_level": "exercise",
                    "method_requirements": [],
                    "conventions": [],
                    "evidence_locations": [{"source": "exams/mixed.pdf", "pages": [1, 1]}],
                },
                {
                    "grading_id": "G_STR_ZERO",
                    "target_id": "SQ_OUT",
                    "printed_marks": "0",  # stringified mark must fail type check
                    "rubric_marks": None,
                    "allocation_level": "subquestion",
                    "method_requirements": [],
                    "conventions": [],
                    "evidence_locations": [],
                },
            ],
            answers=[],
            relationships=[],
        )
        res = evidence.validate_stage1_return(payload)
        self.assertEqual(res["status"], "partial_repair_required")
        # Unknown marks remain None (never converted to 0)
        self.assertIsNone(res["accepted"]["assessments"][0]["total_marks"])
        ex_mixed = next(e for e in res["accepted"]["exercises"] if e["exercise_id"] == "EX_ZERO_AND_NULL")
        self.assertIsNone(ex_mixed["printed_marks"])
        sq_out = next(s for s in res["accepted"]["subquestions"] if s["subquestion_id"] == "SQ_OUT")
        self.assertIsNone(sq_out["printed_marks"])
        self.assertEqual(sq_out["provisional_scope"], "excluded")
        # Explicit numeric 0 stays 0
        sq_in = next(s for s in res["accepted"]["subquestions"] if s["subquestion_id"] == "SQ_IN")
        self.assertEqual(sq_in["printed_marks"], 0)
        self.assertIs(type(sq_in["printed_marks"]), int)
        self.assertEqual(sq_in["provisional_scope"], "in_scope")
        # Conflicting statement vs correction marks preserved separately
        ex_undiv = next(e for e in res["accepted"]["exercises"] if e["exercise_id"] == "EX_UNDIV")
        self.assertEqual(ex_undiv["printed_marks"], 5)
        self.assertEqual(ex_undiv["correction_marks"], 4)
        self.assertTrue(any(c["target_id"] == "EX_UNDIV" and c["statement_marks"] == 5 and c["correction_marks"] == 4 for c in res["mark_conflicts"]))
        # Undivided question emits a single question-level record
        undiv_sqs = [s for s in res["accepted"]["subquestions"] if s["exercise_id"] == "EX_UNDIV"]
        self.assertEqual(len(undiv_sqs), 1)
        self.assertEqual(undiv_sqs[0]["granularity"], "question_level")
        self.assertIsNone(undiv_sqs[0]["subpart"])
        self.assertEqual(undiv_sqs[0]["printed_marks"], 5)
        self.assertEqual(undiv_sqs[0]["correction_marks"], 4)
        # String "0" rejected as type_mismatch
        self.assertTrue(any(r["record_id"] == "G_STR_ZERO" and r["code"] == "type_mismatch" for r in res["repairs"]))


class TestBatchReceiptAndOwnership(unittest.TestCase):
    def test_d06_receipt_summarizes_coverage_and_never_exposes_reserved_answers(self) -> None:
        secret_answer = "SECRET_EIGENVALUE_LAMBDA_EQ_42"
        payload = _make_stage1_payload(
            batch_id="B07",
            attempt_id="ATT09",
            assigned_spans=[
                {"source": "exams/p1.pdf", "pages": [1, 2]},
                {"source": "exams/p2.pdf", "pages": [1, 2]},
            ],
            completed_spans=[
                {"source": "exams/p1.pdf", "pages": [1, 2], "disposition": "extracted"},
                {"source": "exams/p2.pdf", "pages": [1, 1], "disposition": "unreadable"},
            ],
            source_versions={"exams/p1.pdf": "v1", "exams/p2.pdf": "v1"},
            assessments=[
                {
                    "assessment_id": "A1",
                    "year": 2024,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 90,
                    "instructor": "Prof. North",
                    "course_edition": "2024",
                    "total_marks": 20,
                    "statement_sources": ["exams/p1.pdf", "exams/p2.pdf"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX1",
                    "assessment_id": "A1",
                    "parent_id": None,
                    "source_locator": {"source": "exams/p1.pdf", "pages": [1, 1]},
                    "description": "Eigenvalues",
                    "context": "",
                    "printed_marks": 8,
                    "correction_marks": 6,
                    "subparts": ["SQ1", "SQ2"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ1",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/p1.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Find eigenvalues.",
                    "action": "compute",
                    "technique": "characteristic_polynomial",
                    "constraints": [],
                    "provisional_scope": "in_scope",
                    "scope_reason": "core",
                    "confidence": "high",
                },
                {
                    "subquestion_id": "SQ2",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/p1.pdf", "pages": [2, 2]},
                    "subpart": "b",
                    "prompt": "Find eigenvector.",
                    "action": "compute",
                    "technique": "nullspace",
                    "constraints": [],
                    "provisional_scope": "unresolved",
                    "scope_reason": "needs course map",
                    "confidence": "medium",
                },
            ],
            answers=[
                {
                    "answer_id": "ANS1",
                    "target_id": "SQ1",
                    "official_present": True,
                    "official_locator": "exams/p1.pdf",
                    "extracted_answer": secret_answer,
                    "method": f"use det(A - lambda I) -> {secret_answer}",
                    "generated_alternative": None,
                    "audit_status": "verified_correct",
                    "derivation": f"step yields {secret_answer}",
                    "counterexample": None,
                    "confidence": "high",
                    "verification_source": "official_key",
                    "reserved": True,
                }
            ],
            gaps=[{"source": "exams/p2.pdf", "pages": [2, 2], "reason": "page missing"}],
            uncertainty=[f"disputed check mentioning {secret_answer}"],
            return_location=".exam-prep/exams/raw/B07.json",
        )
        stage1 = evidence.validate_stage1_return(payload)
        receipt = evidence.format_batch_receipt(stage1, reserved_ids={"SQ1"})
        lines = receipt.splitlines()
        self.assertLessEqual(len(lines), 8)
        self.assertIn("B07", receipt)
        self.assertIn("1/2", receipt)  # files covered fraction (p1 complete, p2 partial/unreadable)
        self.assertIn("2/4", receipt)  # pages extracted/covered (or accounted 3/4) — let's check readable pages 2/4
        self.assertIn("questions: 2", receipt)
        self.assertIn("patterns: 2", receipt)
        self.assertIn("audited_corrections: 1", receipt)
        self.assertIn(".exam-prep/exams/raw/B07.json", receipt)
        self.assertIn("unresolved:", receipt)
        self.assertIn("exception:", receipt)
        self.assertNotIn(secret_answer, receipt)

    def test_parent_sole_writer_enforced_for_persist_stage1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = _make_stage1_payload()
            stage1 = evidence.validate_stage1_return(payload)
            with self.assertRaises(subject_state.WriterOwnershipError):
                evidence.persist_stage1_return(root, stage1, owner_role="worker")
            written = evidence.persist_stage1_return(root, stage1, owner_role="parent")
            self.assertTrue(written.is_file())
            self.assertEqual(json.loads(written.read_text(encoding="utf-8"))["batch_id"], "B01")


class TestStage2DeduplicationAndAliases(unittest.TestCase):
    def test_b06_exact_byte_dupes_and_probable_scan_match_and_raw_preserved(self) -> None:
        b1 = _make_stage1_payload(
            batch_id="B01",
            attempt_id="ATT01",
            source_versions={"exams/final_2023.pdf": "sha1"},
            assigned_spans=[{"source": "exams/final_2023.pdf", "pages": [1, 2]}],
            completed_spans=[{"source": "exams/final_2023.pdf", "pages": [1, 2], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A1",
                    "year": 2023,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. North",
                    "course_edition": "2023",
                    "total_marks": 20,
                    "statement_sources": ["exams/final_2023.pdf"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX1",
                    "assessment_id": "A1",
                    "parent_id": None,
                    "source_locator": {"source": "exams/final_2023.pdf", "pages": [1, 1]},
                    "description": "Orthogonal projection onto subspace W",
                    "context": "W spanned by u1=(1,1,0) and u2=(0,1,1)",
                    "printed_marks": 8,
                    "correction_marks": None,
                    "subparts": ["SQ1"],
                },
                {
                    "exercise_id": "EX2",
                    "assessment_id": "A1",
                    "parent_id": None,
                    "source_locator": {"source": "exams/final_2023.pdf", "pages": [2, 2]},
                    "description": "Diagonalize symmetric matrix H",
                    "context": "H=[[2,1,0],[1,2,1],[0,1,2]]",
                    "printed_marks": 12,
                    "correction_marks": None,
                    "subparts": ["SQ2"],
                },
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ1",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/final_2023.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Compute orthogonal projection matrix onto subspace W spanned by u1=(1,1,0) and u2=(0,1,1).",
                    "action": "compute_projection",
                    "technique": "gram_schmidt_projection",
                    "constraints": [],
                    "printed_marks": 8,
                    "provisional_scope": "in_scope",
                    "scope_reason": "orthogonality",
                    "confidence": "high",
                },
                {
                    "subquestion_id": "SQ2",
                    "exercise_id": "EX2",
                    "source_locator": {"source": "exams/final_2023.pdf", "pages": [2, 2]},
                    "subpart": "a",
                    "prompt": "Find orthonormal eigenbasis to diagonalize symmetric matrix H.",
                    "action": "diagonalize",
                    "technique": "spectral_theorem",
                    "constraints": [],
                    "printed_marks": 12,
                    "provisional_scope": "in_scope",
                    "scope_reason": "eigenvalues",
                    "confidence": "high",
                },
            ],
            grading=[],
            answers=[],
            relationships=[],
        )
        # Exact byte duplicate of final_2023.pdf + different-byte rescan of same exam
        b2 = _make_stage1_payload(
            batch_id="B02",
            attempt_id="ATT02",
            source_versions={"archive/copy_99.pdf": "sha1", "scans/phone_07.pdf": "sha2"},
            assigned_spans=[
                {"source": "archive/copy_99.pdf", "pages": [1, 2]},
                {"source": "scans/phone_07.pdf", "pages": [1, 2]},
            ],
            completed_spans=[
                {"source": "archive/copy_99.pdf", "pages": [1, 2], "disposition": "extracted"},
                {"source": "scans/phone_07.pdf", "pages": [1, 2], "disposition": "extracted"},
            ],
            assessments=[
                {
                    "assessment_id": "A_DUP",
                    "year": 2023,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. North",
                    "course_edition": "2023",
                    "total_marks": 20,
                    "statement_sources": ["archive/copy_99.pdf"],
                    "correction_sources": [],
                },
                {
                    "assessment_id": "A_SCAN",
                    "year": 2023,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. North",
                    "course_edition": "2023",
                    "total_marks": 20,
                    "statement_sources": ["scans/phone_07.pdf"],
                    "correction_sources": [],
                },
            ],
            exercises=[
                {
                    "exercise_id": "EX_D1",
                    "assessment_id": "A_DUP",
                    "parent_id": None,
                    "source_locator": {"source": "archive/copy_99.pdf", "pages": [1, 1]},
                    "description": "Orthogonal projection onto subspace W",
                    "context": "W spanned by u1=(1,1,0) and u2=(0,1,1)",
                    "printed_marks": 8,
                    "correction_marks": None,
                    "subparts": ["SQ_D1"],
                },
                {
                    "exercise_id": "EX_S1",
                    "assessment_id": "A_SCAN",
                    "parent_id": None,
                    "source_locator": {"source": "scans/phone_07.pdf", "pages": [1, 1]},
                    "description": "Orthogonal projection onto subspace W",
                    "context": "W spanned by u1=(1,1,0) and u2=(0,1,1)",
                    "printed_marks": 8,
                    "correction_marks": None,
                    "subparts": ["SQ_S1"],
                },
                {
                    "exercise_id": "EX_S2",
                    "assessment_id": "A_SCAN",
                    "parent_id": None,
                    "source_locator": {"source": "scans/phone_07.pdf", "pages": [2, 2]},
                    "description": "Diagonalize symmetric matrix H",
                    "context": "H=[[2,1,0],[1,2,1],[0,1,2]]",
                    "printed_marks": 12,
                    "correction_marks": None,
                    "subparts": ["SQ_S2"],
                },
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ_D1",
                    "exercise_id": "EX_D1",
                    "source_locator": {"source": "archive/copy_99.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Compute orthogonal projection matrix onto subspace W spanned by u1=(1,1,0) and u2=(0,1,1).",
                    "action": "compute_projection",
                    "technique": "gram_schmidt_projection",
                    "constraints": [],
                    "printed_marks": 8,
                    "provisional_scope": "in_scope",
                    "scope_reason": "orthogonality",
                    "confidence": "high",
                },
                {
                    "subquestion_id": "SQ_S1",
                    "exercise_id": "EX_S1",
                    "source_locator": {"source": "scans/phone_07.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Compute orthogonal projection matrix onto subspace W spanned by u1=(1,1,0) and u2=(0,1,1).",
                    "action": "compute_projection",
                    "technique": "gram_schmidt_projection",
                    "constraints": [],
                    "printed_marks": 8,
                    "provisional_scope": "in_scope",
                    "scope_reason": "orthogonality",
                    "confidence": "medium",
                },
                {
                    "subquestion_id": "SQ_S2",
                    "exercise_id": "EX_S2",
                    "source_locator": {"source": "scans/phone_07.pdf", "pages": [2, 2]},
                    "subpart": "a",
                    "prompt": "Find orthonormal eigenbasis to diagonalize symmetric matrix H.",
                    "action": "diagonalize",
                    "technique": "spectral_theorem",
                    "constraints": [],
                    "printed_marks": 12,
                    "provisional_scope": "in_scope",
                    "scope_reason": "eigenvalues",
                    "confidence": "medium",
                },
            ],
            grading=[],
            answers=[],
            relationships=[
                {
                    "relationship_id": "REL_SIM",
                    "kind": "chapter_only_similarity",
                    "from_id": "SQ_S1",
                    "to_id": "SQ_S2",
                    "evidence": "same course chapter but different demand",
                    "uncertainty": "low",
                }
            ],
        )
        inv = {
            "files": {
                "exams/final_2023.pdf": {"source_id": "S001", "locator": "exams/final_2023.pdf", "sha256": "a" * 64, "pages": 2, "role": "exam"},
                "archive/copy_99.pdf": {"source_id": "S002", "locator": "archive/copy_99.pdf", "sha256": "a" * 64, "pages": 2, "role": "exam"},
                "scans/phone_07.pdf": {"source_id": "S003", "locator": "scans/phone_07.pdf", "sha256": "b" * 64, "pages": 2, "role": "exam"},
            }
        }
        b1_orig = copy.deepcopy(b1)
        b2_orig = copy.deepcopy(b2)
        rec = evidence.reconcile_stage2([b1, b2], inventory=inv)
        # Raw returns untouched
        self.assertEqual(b1, b1_orig)
        self.assertEqual(b2, b2_orig)
        self.assertEqual(rec["raw_returns"], [b1_orig, b2_orig])
        # Exact byte dup resolved first; both exact and scan alias retained
        src_aliases = rec["alias_map"]["sources"]
        self.assertEqual(src_aliases["archive/copy_99.pdf"], "exams/final_2023.pdf")
        self.assertEqual(src_aliases["scans/phone_07.pdf"], "exams/final_2023.pdf")
        self.assertTrue(any(p["kind"] == "exact_duplicate" and p["alias"] == "archive/copy_99.pdf" for p in rec["pairings"]))
        self.assertTrue(any(p["kind"] == "probable_scan_match" and p["alias"] == "scans/phone_07.pdf" and p["rationale"] for p in rec["pairings"]))
        # Only ONE distinct sitting and TWO distinct canonical subquestions!
        self.assertEqual(rec["coverage"]["assessments"]["distinct_assessments"], 1)
        self.assertEqual(rec["coverage"]["subquestions"]["distinct_subquestions"], 2)
        # Similarity link stays separate from alias_map!
        self.assertEqual(len(rec["question_similarity_links"]), 1)
        self.assertEqual(rec["question_similarity_links"][0]["kind"], "chapter_only_similarity")
        self.assertEqual(len(rec["question_bank"]), 2)

    def test_alias_map_flattens_chains_and_rejects_cycles_and_missing_canonical(self) -> None:
        flat = evidence.flatten_alias_map(
            {"A": "B", "B": "C"},
            valid_canonical_ids={"C", "D"},
        )
        self.assertEqual(flat, {"A": "C", "B": "C"})
        with self.assertRaises(evidence.AliasCycleError):
            evidence.flatten_alias_map({"A": "B", "B": "A"}, valid_canonical_ids={"A", "B"})
        with self.assertRaises(evidence.AliasCycleError):
            evidence.flatten_alias_map({"A": "A"}, valid_canonical_ids={"A"})
        with self.assertRaises(evidence.AliasCycleError):
            evidence.flatten_alias_map({"A": "MISSING"}, valid_canonical_ids={"C"})

    def test_b06_cross_batch_pairing_repairs_gaps_and_surfaces_ambiguous_matches(self) -> None:
        # Batch 1: 2023 Final statement with provisional gap for missing page 2 continuation and missing correction
        b1 = _make_stage1_payload(
            batch_id="B01",
            attempt_id="ATT01",
            source_versions={"exams/f_2023.pdf": "h1"},
            assigned_spans=[{"source": "exams/f_2023.pdf", "pages": [1, 1]}],
            completed_spans=[{"source": "exams/f_2023.pdf", "pages": [1, 1], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A_2023",
                    "year": 2023,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. North",
                    "course_edition": "2023",
                    "total_marks": 20,
                    "statement_sources": ["exams/f_2023.pdf"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX1",
                    "assessment_id": "A_2023",
                    "parent_id": None,
                    "source_locator": {"source": "exams/f_2023.pdf", "pages": [1, 1]},
                    "description": "Eigenvalues of tridiagonal matrix",
                    "context": "Matrix T_n of size 3",
                    "printed_marks": 10,
                    "correction_marks": None,
                    "subparts": ["SQ1"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ1",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/f_2023.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Compute characteristic polynomial of tridiagonal matrix T_n.",
                    "action": "compute_polynomial",
                    "technique": "characteristic_polynomial",
                    "constraints": [],
                    "printed_marks": 10,
                    "provisional_scope": "in_scope",
                    "scope_reason": "eigenvalues",
                    "confidence": "high",
                }
            ],
            grading=[],
            answers=[],
            relationships=[],
            gaps=[
                {"kind": "missing_continuation", "assessment_id": "A_2023", "reason": "page 2 missing"},
                {"kind": "missing_correction", "assessment_id": "A_2023", "reason": "correction not in batch"},
            ],
        )
        # Batch 2: Detached continuation in an unrelated filename
        b2 = _make_stage1_payload(
            batch_id="B02",
            attempt_id="ATT02",
            source_versions={"misc/IMG_4021.jpg": "h2"},
            assigned_spans=[{"source": "misc/IMG_4021.jpg", "pages": [1, 1]}],
            completed_spans=[{"source": "misc/IMG_4021.jpg", "pages": [1, 1], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A_CONT",
                    "year": 2023,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": None,
                    "instructor": None,
                    "course_edition": "2023",
                    "total_marks": None,
                    "statement_sources": ["misc/IMG_4021.jpg"],
                    "correction_sources": [],
                    "fragment_kind": "continuation",
                    "continues_prompt_hint": "tridiagonal matrix T_n",
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX2_CONT",
                    "assessment_id": "A_CONT",
                    "parent_id": None,
                    "source_locator": {"source": "misc/IMG_4021.jpg", "pages": [1, 1]},
                    "description": "Continuation of tridiagonal matrix eigenvalues",
                    "context": "Page 2 of 2023 regular final, matrix T_n",
                    "printed_marks": 10,
                    "correction_marks": None,
                    "subparts": ["SQ2"],
                    "continues_from": "A_2023/EX1",
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ2",
                    "exercise_id": "EX2_CONT",
                    "source_locator": {"source": "misc/IMG_4021.jpg", "pages": [1, 1]},
                    "subpart": "b",
                    "prompt": "Find eigenvectors of tridiagonal matrix T_n from part a.",
                    "action": "compute_eigenvectors",
                    "technique": "nullspace",
                    "constraints": [],
                    "printed_marks": 10,
                    "provisional_scope": "in_scope",
                    "scope_reason": "eigenvalues",
                    "confidence": "high",
                }
            ],
            grading=[],
            answers=[],
            relationships=[
                {
                    "relationship_id": "R_CONT",
                    "kind": "continuation_pair",
                    "from_id": "A_CONT",
                    "to_id": "exams/f_2023.pdf",
                    "target_scope": "external",
                    "evidence": "page 2 continues tridiagonal matrix T_n from 2023 final",
                    "uncertainty": "low",
                }
            ],
        )
        # Batch 3: Mislabeled file (inventory thinks it's "course") that is actually a correction-only fragment for 2023 final
        b3 = _make_stage1_payload(
            batch_id="B03",
            attempt_id="ATT03",
            source_versions={"notes/chapter_misc.pdf": "h3"},
            assigned_spans=[{"source": "notes/chapter_misc.pdf", "pages": [1, 1]}],
            completed_spans=[{"source": "notes/chapter_misc.pdf", "pages": [1, 1], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A_CORR",
                    "year": 2023,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": None,
                    "instructor": None,
                    "course_edition": "2023",
                    "total_marks": 20,
                    "statement_sources": [],
                    "correction_sources": ["notes/chapter_misc.pdf"],
                    "fragment_kind": "correction_only",
                    "detected_role": "correction",
                }
            ],
            exercises=[],
            subquestions=[],
            grading=[],
            answers=[],
            relationships=[
                {
                    "relationship_id": "R_CORR",
                    "kind": "correction_pair",
                    "from_id": "A_CORR",
                    "to_id": "exams/f_2023.pdf",
                    "target_scope": "external",
                    "evidence": "solution rubric for 2023 regular final tridiagonal matrix",
                    "uncertainty": "low",
                }
            ],
        )
        # Batch 4: 2024 regular final repeating the characteristic polynomial family genuinely on a second sitting
        b4 = _make_stage1_payload(
            batch_id="B04",
            attempt_id="ATT04",
            source_versions={"exams/f_2024.pdf": "h4"},
            assigned_spans=[{"source": "exams/f_2024.pdf", "pages": [1, 1]}],
            completed_spans=[{"source": "exams/f_2024.pdf", "pages": [1, 1], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A_2024",
                    "year": 2024,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. North",
                    "course_edition": "2024",
                    "total_marks": 20,
                    "statement_sources": ["exams/f_2024.pdf"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX_24",
                    "assessment_id": "A_2024",
                    "parent_id": None,
                    "source_locator": {"source": "exams/f_2024.pdf", "pages": [1, 1]},
                    "description": "Eigenvalues of symmetric matrix",
                    "context": "Matrix B of size 3",
                    "printed_marks": 10,
                    "correction_marks": None,
                    "subparts": ["SQ_24"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ_24",
                    "exercise_id": "EX_24",
                    "source_locator": {"source": "exams/f_2024.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Compute characteristic polynomial of symmetric matrix B.",
                    "action": "compute_polynomial",
                    "technique": "characteristic_polynomial",
                    "constraints": [],
                    "printed_marks": 10,
                    "provisional_scope": "in_scope",
                    "scope_reason": "eigenvalues",
                    "confidence": "high",
                }
            ],
            grading=[],
            answers=[],
            relationships=[],
        )
        # Batch 5: Ambiguous correction-only fragment matching BOTH 2023 and 2024 equally (must NOT count as extra sitting)
        b5 = _make_stage1_payload(
            batch_id="B05",
            attempt_id="ATT05",
            source_versions={"uploads/mystery_key.pdf": "h5"},
            assigned_spans=[{"source": "uploads/mystery_key.pdf", "pages": [1, 1]}],
            completed_spans=[{"source": "uploads/mystery_key.pdf", "pages": [1, 1], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A_AMB",
                    "year": None,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": None,
                    "instructor": "Prof. North",
                    "course_edition": "unknown",
                    "total_marks": 20,
                    "statement_sources": [],
                    "correction_sources": ["uploads/mystery_key.pdf"],
                    "fragment_kind": "correction_only",
                    "content_hint": "characteristic polynomial eigenvalues 20 marks",
                }
            ],
            exercises=[],
            subquestions=[],
            grading=[],
            answers=[],
            relationships=[],
        )
        # Batch 6: Retake copy of 2024 regular final (same sitting, must collapse)
        b6 = _make_stage1_payload(
            batch_id="B06",
            attempt_id="ATT06",
            source_versions={"archive/f_2024_retake_copy.pdf": "h6"},
            assigned_spans=[{"source": "archive/f_2024_retake_copy.pdf", "pages": [1, 1]}],
            completed_spans=[{"source": "archive/f_2024_retake_copy.pdf", "pages": [1, 1], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A_2024_COPY",
                    "year": 2024,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. North",
                    "course_edition": "2024",
                    "total_marks": 20,
                    "statement_sources": ["archive/f_2024_retake_copy.pdf"],
                    "correction_sources": [],
                    "is_retake_copy": True,
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX_24C",
                    "assessment_id": "A_2024_COPY",
                    "parent_id": None,
                    "source_locator": {"source": "archive/f_2024_retake_copy.pdf", "pages": [1, 1]},
                    "description": "Eigenvalues of symmetric matrix",
                    "context": "Matrix B of size 3",
                    "printed_marks": 10,
                    "correction_marks": None,
                    "subparts": ["SQ_24C"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ_24C",
                    "exercise_id": "EX_24C",
                    "source_locator": {"source": "archive/f_2024_retake_copy.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Compute characteristic polynomial of symmetric matrix B.",
                    "action": "compute_polynomial",
                    "technique": "characteristic_polynomial",
                    "constraints": [],
                    "printed_marks": 10,
                    "provisional_scope": "in_scope",
                    "scope_reason": "eigenvalues",
                    "confidence": "high",
                }
            ],
            grading=[],
            answers=[],
            relationships=[],
        )

        inv = {
            "files": {
                "exams/f_2023.pdf": {"source_id": "S001", "locator": "exams/f_2023.pdf", "sha256": "1" * 64, "pages": 1, "role": "exam"},
                "misc/IMG_4021.jpg": {"source_id": "S002", "locator": "misc/IMG_4021.jpg", "sha256": "2" * 64, "pages": 1, "role": "ambiguous"},
                "notes/chapter_misc.pdf": {"source_id": "S003", "locator": "notes/chapter_misc.pdf", "sha256": "3" * 64, "pages": 1, "role": "course"},
                "exams/f_2024.pdf": {"source_id": "S004", "locator": "exams/f_2024.pdf", "sha256": "4" * 64, "pages": 1, "role": "exam"},
                "uploads/mystery_key.pdf": {"source_id": "S005", "locator": "uploads/mystery_key.pdf", "sha256": "5" * 64, "pages": 1, "role": "correction"},
                "archive/f_2024_retake_copy.pdf": {"source_id": "S006", "locator": "archive/f_2024_retake_copy.pdf", "sha256": "6" * 64, "pages": 1, "role": "exam"},
            }
        }
        rec = evidence.reconcile_stage2([b1, b2, b3, b4, b5, b6], inventory=inv)

        # Distinct sittings: exactly 2 (2023 final and 2024 final)!
        self.assertEqual(rec["coverage"]["assessments"]["distinct_assessments"], 2)
        # Detached continuation paired with rationale and repaired gap
        self.assertTrue(any(p["kind"] == "continuation_pair" and p["source"] == "misc/IMG_4021.jpg" and p["rationale"] for p in rec["pairings"]))
        # Mislabeled file reclassified & paired as correction_pair with rationale
        self.assertTrue(any(p["kind"] == "correction_pair" and p["source"] == "notes/chapter_misc.pdf" and p["rationale"] for p in rec["pairings"]))
        s3 = next(g for g in rec["source_groups"].values() if g["canonical_locator"] == "notes/chapter_misc.pdf")
        self.assertEqual(s3["original_role"], "course")
        self.assertEqual(s3["effective_role"], "correction")
        self.assertTrue(any(p["kind"] == "mislabeled_file" and p["source"] == "notes/chapter_misc.pdf" for p in rec["pairings"]))
        # Both provisional gaps on B01 were repaired by cross-batch pairing
        self.assertEqual(len(rec["repaired_gaps"]), 2)
        self.assertEqual(rec["unresolved_gaps"], [])
        # Ambiguous correction fragment surfaced for review and NOT counted as extra sitting
        self.assertTrue(any(m["source"] == "uploads/mystery_key.pdf" and not m["counted_as_extra_sitting"] for m in rec["ambiguous_matches"]))
        # Genuine repetition of characteristic_polynomial across 2023 and 2024 counts once per sitting (2 sittings, NOT 3 from retake copy)
        cp_sittings = rec["recurrence_by_sitting"]["compute_polynomial:characteristic_polynomial"]
        self.assertEqual(len(cp_sittings), 2)
        self.assertEqual(len([q for q in rec["question_bank"] if q["technique"] == "characteristic_polynomial"]), 2)


class TestStage2ReclassificationCoverageAndHostB11(unittest.TestCase):
    def test_stage2_slices_are_reused_on_rescan(self):
        from scripts import inventory, updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "exams/final_2024.pdf"
            source.parent.mkdir()
            source.write_bytes(b"%PDF-1.4 test")
            inv = inventory.scan_inventory(root, write=True)
            rec = evidence.reconcile_stage2(
                [_make_stage1_payload()], course_map=self._sample_course_map(),
                inventory=inv, root=root, write=True)
            self.assertTrue(rec["evidence_slices"][0]["verified"])
            updates.rescan_and_plan(root)
            persisted = json.loads((root / evidence.RECONCILED_REL).read_text(encoding="utf-8"))
            self.assertEqual(persisted["evidence_slices"][0]["status"], "reused_verified")

    def test_evidence_slices_preserve_unverified_collision_and_scope_topics_by_pages(self):
        coverage = {
            "span_dispositions": [
                {"source": "a.pdf", "pages": [1, 2], "disposition": "gap", "verified": False},
                {"source": "a.pdf", "pages": [1, 2], "disposition": "extracted", "verified": True},
                {"source": "a.pdf", "pages": [3, 4], "disposition": "extracted", "verified": True},
            ]
        }
        question_bank = [
            {"source_locator": "a.pdf", "pages": [1, 2], "topic_ids": ["TOP01"]},
            {"source_locator": "a.pdf", "pages": [3, 4], "topic_ids": ["TOP02"]},
        ]
        slices = {s["slice_id"]: s for s in evidence._evidence_slices(coverage, {"a.pdf": "sha-a"}, question_bank)}
        self.assertFalse(slices["a.pdf#p1-2"]["verified"])
        self.assertEqual(slices["a.pdf#p1-2"]["topic_ids"], ["TOP01"])
        self.assertTrue(slices["a.pdf#p3-4"]["verified"])
        self.assertEqual(slices["a.pdf#p3-4"]["topic_ids"], ["TOP02"])

    def test_explicit_syllabus_period_and_assessment_type_survive_reconciliation(self):
        batch = _make_stage1_payload()
        assessment = batch["assessments"][0]
        assessment["assessment_type"] = assessment.pop("type")
        assessment["syllabus_period"] = "revised"
        result = evidence.reconcile_stage2([batch])["assessments"][0]
        self.assertEqual(result["type"], "final")
        self.assertEqual(result["syllabus_period"], "revised")

    def test_known_topic_ids_precede_shared_title_words_and_unknown_ids_fall_back(self):
        batch = _make_stage1_payload()
        course = {"topics": [{"topic_id": "A", "title": "Row reduction rank"},
                             {"topic_id": "B", "title": "Row reduction inverse"}]}
        for supplied, expected in [(["A"], ["A"]), (["unknown"], ["A", "B"])]:
            batch["subquestions"][0]["topic_ids"] = supplied
            record = evidence.reconcile_stage2([batch], course_map=course)
            self.assertEqual(record["question_bank"][0]["topic_ids"], expected)

    def test_undivided_question_keeps_explicit_historical_assignment_despite_shared_words(self):
        batch = _make_stage1_payload(subquestions=[])
        batch["exercises"][0].update(subparts=[], topic_ids=["B"])
        course = {"topics": [{"topic_id": "A", "title": "Matrix rank"},
                             {"topic_id": "B", "title": "Elimination", "excluded": True,
                              "exclusion_source": "exam_guidance"}]}
        question = evidence.reconcile_stage2([batch], course_map=course)["question_bank"][0]
        self.assertEqual(question["final_scope"], "excluded")
        self.assertEqual(question["historical_topic_ids"], ["B"])

    def _sample_course_map(self) -> dict:
        return {
            "schema_version": "1.2.0",
            "topics": [
                {
                    "topic_id": "TOP01",
                    "title": "Eigenvalues and Diagonalization",
                    "prerequisites": ["TOP00"],
                    "required_methods": ["characteristic_polynomial", "determinant_expansion"],
                    "supporting_techniques": [
                        {
                            "technique": "determinant_expansion",
                            "reason": "needed narrowly for 3x3 characteristic polynomials",
                            "parent_excluded_topic": "TOP03",
                        }
                    ],
                    "td_links": [
                        {
                            "td_id": "TD1-E2",
                            "source_id": "S010",
                            "locator": "td/td1.md",
                            "span": {"lines": [10, 25]},
                            "topic_id": "TOP01",
                            "methods": ["characteristic_polynomial"],
                            "kind": "td_link",
                        }
                    ],
                    "tp_links": [],
                    "excluded": False,
                    "exclusion_reason": None,
                },
                {
                    "topic_id": "TOP00",
                    "title": "Linear Systems and Row Reduction",
                    "prerequisites": [],
                    "required_methods": ["gaussian_elimination"],
                    "td_links": [],
                    "tp_links": [],
                    "excluded": False,
                    "exclusion_reason": None,
                },
                {
                    "topic_id": "TOP03",
                    "title": "Jordan Normal Form",
                    "prerequisites": ["TOP01"],
                    "required_methods": ["jordan_form"],
                    "td_links": [],
                    "tp_links": [],
                    "excluded": True,
                    "exclusion_reason": "dropped after 2024 syllabus revision",
                },
            ],
            "exclusions": [
                {
                    "target": "Jordan Normal Form",
                    "topic_id": "TOP03",
                    "keywords": ["jordan", "nilpotent"],
                    "reason": "dropped after 2024 syllabus revision",
                }
            ],
            "td_tp_links": [],
        }

    def test_b07_reclassifies_per_subpart_preserves_supporting_and_never_reassigns_marks(self) -> None:
        # Worker provisionally marked ALL three subparts in_scope before course_map arrived
        b1 = _make_stage1_payload(
            batch_id="B01",
            attempt_id="ATT01",
            source_versions={"exams/mixed_2023.pdf": "h1"},
            assigned_spans=[{"source": "exams/mixed_2023.pdf", "pages": [1, 3]}],
            completed_spans=[
                {"source": "exams/mixed_2023.pdf", "pages": [1, 2], "disposition": "extracted"},
                {"source": "exams/mixed_2023.pdf", "pages": [3, 3], "disposition": "unreadable"},
            ],
            assessments=[
                {
                    "assessment_id": "A1",
                    "year": 2023,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. Legacy",
                    "course_edition": "2022",
                    "total_marks": 20,
                    "statement_sources": ["exams/mixed_2023.pdf"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX1",
                    "assessment_id": "A1",
                    "parent_id": None,
                    "source_locator": {"source": "exams/mixed_2023.pdf", "pages": [1, 2]},
                    "description": "Mixed syllabus exercise",
                    "context": "",
                    "printed_marks": 20,
                    "correction_marks": None,
                    "subparts": ["SQ_IN", "SQ_EXCL", "SQ_SUPP"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ_IN",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/mixed_2023.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Find eigenvalues and diagonalize A.",
                    "action": "diagonalize",
                    "technique": "characteristic_polynomial",
                    "constraints": [],
                    "printed_marks": 8,
                    "provisional_scope": "in_scope",
                    "scope_reason": "worker guess",
                    "confidence": "high",
                },
                {
                    "subquestion_id": "SQ_EXCL",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/mixed_2023.pdf", "pages": [2, 2]},
                    "subpart": "b",
                    "prompt": "Compute the Jordan normal form of A.",
                    "action": "decompose",
                    "technique": "jordan_form",
                    "constraints": [],
                    "printed_marks": 9,
                    "provisional_scope": "in_scope",  # worker mistakenly marked in_scope!
                    "scope_reason": "worker did not have final course map",
                    "confidence": "high",
                },
                {
                    "subquestion_id": "SQ_SUPP",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/mixed_2023.pdf", "pages": [2, 2]},
                    "subpart": "c",
                    "prompt": "Compute the 3x3 determinant expansion needed for the characteristic polynomial.",
                    "action": "compute_determinant",
                    "technique": "determinant_expansion",
                    "constraints": [],
                    "printed_marks": 3,
                    "provisional_scope": "in_scope",
                    "scope_reason": "worker guess",
                    "confidence": "high",
                },
            ],
            grading=[],
            answers=[
                {
                    "answer_id": "ANS_IN",
                    "target_id": "SQ_IN",
                    "official_present": True,
                    "official_locator": "exams/mixed_2023.pdf",
                    "extracted_answer": "eigenvalues 1, 2",
                    "method": "det(A - lambda I)",
                    "audit_status": "verified_correct",
                    "confidence": "high",
                    "verification_source": "official_key",
                }
            ],
            relationships=[],
        )
        inv = {
            "files": {
                "exams/mixed_2023.pdf": {"source_id": "S001", "locator": "exams/mixed_2023.pdf", "sha256": "f" * 64, "pages": 3, "role": "exam"},
            }
        }
        rec = evidence.reconcile_stage2(
            [b1],
            inventory=inv,
            course_map=self._sample_course_map(),
            held_ids={"SQ_IN"},
            exposure_records={"SQ_SUPP": "unseen"},
        )
        by_tech = {q["technique"]: q for q in rec["question_bank"]}

        q_in = by_tech["characteristic_polynomial"]
        self.assertEqual(q_in["final_scope"], "in_scope")
        self.assertEqual(q_in["topic_ids"], ["TOP01"])
        self.assertEqual(q_in["prerequisites"], ["TOP00"])
        self.assertEqual(len(q_in["td_tp_links"]), 1)
        self.assertEqual(q_in["td_tp_links"][0]["td_id"], "TD1-E2")
        self.assertEqual(q_in["exposure_state"], "held")
        self.assertTrue(q_in["family_id"])
        self.assertTrue(q_in["variant_id"])
        self.assertEqual(q_in["printed_marks"], 8)  # never absorbs excluded 9 marks!

        q_excl = by_tech["jordan_form"]
        self.assertEqual(q_excl["final_scope"], "excluded")
        self.assertTrue(q_excl["excluded_by_course_map"])
        self.assertIn("2024 syllabus revision", q_excl["scope_reason"])
        self.assertEqual(q_excl["printed_marks"], 9)
        self.assertEqual(q_excl["mark_reassignment"], "none")
        self.assertTrue(any(e["canonical_id"] == q_excl["canonical_id"] and e["mark_reassignment"] == "none" for e in rec["exclusions"]))

        q_supp = by_tech["determinant_expansion"]
        self.assertEqual(q_supp["final_scope"], "supporting_technique")
        self.assertIn("narrowly", q_supp["scope_reason"])
        self.assertEqual(q_supp["exposure_state"], "unseen")
        self.assertTrue(any(e["canonical_id"] == q_supp["canonical_id"] and e["disposition"] == "supporting_technique" for e in rec["exclusions"]))

        # 3-unit coverage distinguishes accounted vs readable vs verified; partial because page 3 unreadable
        src_cov = rec["coverage"]["sources"]
        self.assertEqual(src_cov["total_pages"], 3)
        self.assertEqual(src_cov["accounted_pages"], 3)
        self.assertEqual(src_cov["readable_pages"], 2)
        self.assertEqual(src_cov["verified_pages"], 2)
        self.assertEqual(src_cov["unreadable_pages"], 1)
        self.assertEqual(rec["coverage"]["status"], "partial")
        self.assertFalse(rec["planning_blocked"])
        evidence.assert_planning_ready(rec)  # does not raise

    def test_b11_simulated_host_accepts_before_course_map_refills_and_blocks_planning_until_reconciled(self) -> None:
        clock = FakeClock(0.0)
        host = SimulatedHost(
            {
                "concurrency_cap": 2,
                "delivery_mode": "event_driven",
                "providers": [{"provider": "p", "model_id": "m", "supported_efforts": ["medium"], "available": True}],
            },
            clock=clock,
        )
        queue = ["B01", "B02", "B03"]
        accepted_stage1: list[dict] = []
        receipts: list[str] = []

        # Launch initial 2 workers while course_map is NOT ready yet
        active: dict[str, str] = {}
        for idx in range(2):
            bid = queue.pop(0)
            att = f"ATT{idx + 1:02d}"
            host.spawn(att, batch_id=bid, role="exam_reader", provider="p", model_id="m", effort="medium")
            active[att] = bid

        # Worker B01 finishes before course_map exists
        b1_att = next(k for k, v in active.items() if v == "B01")
        b1_payload = _make_stage1_payload(
            batch_id="B01",
            attempt_id=b1_att,
            source_versions={"exams/e1.pdf": "v1"},
            assigned_spans=[{"source": "exams/e1.pdf", "pages": [1, 1]}],
            completed_spans=[{"source": "exams/e1.pdf", "pages": [1, 1], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A1",
                    "year": 2024,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. North",
                    "course_edition": "2024",
                    "total_marks": 20,
                    "statement_sources": ["exams/e1.pdf"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX1",
                    "assessment_id": "A1",
                    "parent_id": None,
                    "source_locator": {"source": "exams/e1.pdf", "pages": [1, 1]},
                    "description": "Eigenvalues",
                    "context": "",
                    "printed_marks": 6,
                    "correction_marks": None,
                    "subparts": ["SQ1"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ1",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/e1.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Find eigenvalues using characteristic polynomial.",
                    "action": "diagonalize",
                    "technique": "characteristic_polynomial",
                    "constraints": [],
                    "printed_marks": 6,
                    "provisional_scope": "in_scope",
                    "scope_reason": "provisional",
                    "confidence": "high",
                }
            ],
            relationships=[],
        )
        host.complete(b1_att, result=b1_payload)
        events = host.poll_events()
        terminal = [e for e in events if e.event_type == "completed"]
        self.assertEqual(len(terminal), 1)

        # Stage 1 succeeds without course_map, receipt emitted, slot refilled immediately with B03!
        s1 = evidence.validate_stage1_return(terminal[0].payload["result"])
        self.assertTrue(s1["valid"])
        accepted_stage1.append(s1)
        receipts.append(evidence.format_batch_receipt(s1))
        del active[b1_att]
        nxt_bid = queue.pop(0)
        nxt_att = "ATT03"
        host.spawn(nxt_att, batch_id=nxt_bid, role="exam_reader", provider="p", model_id="m", effort="medium")
        active[nxt_att] = nxt_bid
        self.assertEqual(host.active_count, 2)

        # Before course_map arrives, Stage 2 blocks planning
        blocked_rec = evidence.reconcile_stage2(
            accepted_stage1,
            inventory={"files": {"exams/e1.pdf": {"source_id": "S001", "locator": "exams/e1.pdf", "sha256": "1" * 64, "pages": 1, "role": "exam"}}},
            course_map=None,
        )
        self.assertTrue(blocked_rec["planning_blocked"])
        with self.assertRaises(evidence.ReconciliationBlockedError):
            evidence.assert_planning_ready(blocked_rec)

        # Even with course_map, an eligible item left unresolved without disposition blocks planning
        unresolved_b = _make_stage1_payload(
            batch_id="B02",
            attempt_id="ATT_U",
            source_versions={"exams/e2.pdf": "v1"},
            assigned_spans=[{"source": "exams/e2.pdf", "pages": [1, 1]}],
            completed_spans=[{"source": "exams/e2.pdf", "pages": [1, 1], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A2",
                    "year": 2024,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. North",
                    "course_edition": "2024",
                    "total_marks": 20,
                    "statement_sources": ["exams/e2.pdf"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX2",
                    "assessment_id": "A2",
                    "parent_id": None,
                    "source_locator": {"source": "exams/e2.pdf", "pages": [1, 1]},
                    "description": "Mystery question",
                    "context": "",
                    "printed_marks": 5,
                    "correction_marks": None,
                    "subparts": ["SQ_MYSTERY"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ_MYSTERY",
                    "exercise_id": "EX2",
                    "source_locator": {"source": "exams/e2.pdf", "pages": [1, 1]},
                    "subpart": "a",
                    "prompt": "Compute an unmapped esoteric invariant zzz.",
                    "action": "compute",
                    "technique": "esoteric_unknown_method",
                    "constraints": [],
                    "printed_marks": 5,
                    "provisional_scope": "unresolved",
                    "scope_reason": "no matching course topic yet",
                    "confidence": "low",
                }
            ],
            grading=[],
            answers=[],
            relationships=[],
        )
        still_blocked = evidence.reconcile_stage2(
            [unresolved_b],
            inventory={"files": {"exams/e2.pdf": {"source_id": "S002", "locator": "exams/e2.pdf", "sha256": "2" * 64, "pages": 1, "role": "exam"}}},
            course_map=self._sample_course_map(),
        )
        self.assertTrue(still_blocked["planning_blocked"])
        self.assertTrue(any(b["code"] == "unresolved_eligible_item" for b in still_blocked["planning_blockers"]))

        # Once course_map reconciles the valid batch cleanly with verified coverage, planning succeeds and status is complete!
        ready_rec = evidence.reconcile_stage2(
            accepted_stage1,
            inventory={"files": {"exams/e1.pdf": {"source_id": "S001", "locator": "exams/e1.pdf", "sha256": "1" * 64, "pages": 1, "role": "exam"}}},
            course_map=self._sample_course_map(),
            exposure_records={"B01::SQ1": "unseen"},
        )
        self.assertFalse(ready_rec["planning_blocked"])
        evidence.assert_planning_ready(ready_rec)
        self.assertEqual(ready_rec["coverage"]["status"], "complete")

    def test_cli_end_to_end_and_parent_sole_writer_on_reconcile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            b1_path = root / "b1.json"
            inv_path = root / "inv.json"
            cm_path = root / "cm.json"
            b1_payload = _make_stage1_payload(
                batch_id="B01",
                attempt_id="ATT01",
                source_versions={"exams/e1.pdf": "v1"},
                assigned_spans=[{"source": "exams/e1.pdf", "pages": [1, 1]}],
                completed_spans=[{"source": "exams/e1.pdf", "pages": [1, 1], "disposition": "extracted"}],
                assessments=[
                    {
                        "assessment_id": "A1",
                        "year": 2024,
                        "session": "regular",
                        "type": "final",
                        "duration_minutes": 120,
                        "instructor": "Prof. North",
                        "course_edition": "2024",
                        "total_marks": 20,
                        "statement_sources": ["exams/e1.pdf"],
                        "correction_sources": [],
                    }
                ],
                exercises=[
                    {
                        "exercise_id": "EX1",
                        "assessment_id": "A1",
                        "parent_id": None,
                        "source_locator": {"source": "exams/e1.pdf", "pages": [1, 1]},
                        "description": "Eigenvalues",
                        "context": "",
                        "printed_marks": 6,
                        "correction_marks": None,
                        "subparts": ["SQ1"],
                    }
                ],
                subquestions=[
                    {
                        "subquestion_id": "SQ1",
                        "exercise_id": "EX1",
                        "source_locator": {"source": "exams/e1.pdf", "pages": [1, 1]},
                        "subpart": "a",
                        "prompt": "Find eigenvalues using characteristic polynomial.",
                        "action": "diagonalize",
                        "technique": "characteristic_polynomial",
                        "constraints": [],
                        "printed_marks": 6,
                        "provisional_scope": "in_scope",
                        "scope_reason": "core",
                        "confidence": "high",
                    }
                ],
                relationships=[],
            )
            inv = {"files": {"exams/e1.pdf": {"source_id": "S001", "locator": "exams/e1.pdf", "sha256": "1" * 64, "pages": 1, "role": "exam"}}}
            b1_path.write_text(json.dumps(b1_payload), encoding="utf-8")
            inv_path.write_text(json.dumps(inv), encoding="utf-8")
            cm_path.write_text(json.dumps(self._sample_course_map()), encoding="utf-8")

            with self.assertRaises(subject_state.WriterOwnershipError):
                evidence.reconcile_stage2([b1_payload], inventory=inv, course_map=self._sample_course_map(), root=root, write=True, owner_role="worker")

            proc_v = subprocess.run(
                [sys.executable, "scripts/evidence.py", "validate-stage1", "--input", str(b1_path), "--json"],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            self.assertTrue(json.loads(proc_v.stdout)["valid"])

            proc_r = subprocess.run(
                [sys.executable, "scripts/evidence.py", "receipt", "--input", str(b1_path)],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            self.assertIn("Batch B01", proc_r.stdout)

            proc_rec = subprocess.run(
                [
                    sys.executable, "scripts/evidence.py", "reconcile",
                    "--root", str(root),
                    "--inputs", str(b1_path),
                    "--inventory", str(inv_path),
                    "--course-map", str(cm_path),
                    "--write", "--json",
                ],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            rec_out = json.loads(proc_rec.stdout)
            self.assertFalse(rec_out["planning_blocked"])
            self.assertTrue((root / ".exam-prep" / "evidence" / "reconciled.json").is_file())
            self.assertTrue((root / ".exam-prep" / "evidence" / "raw" / "B01.json").is_file())

            proc_cr = subprocess.run(
                [sys.executable, "scripts/evidence.py", "check-ready", "--root", str(root), "--json"],
                capture_output=True, text=True, encoding="utf-8", check=True,
            )
            self.assertTrue(json.loads(proc_cr.stdout)["ready"])

    def test_exposure_precedence_across_aliases_and_non_paginated_coverage(self) -> None:
        b1 = _make_stage1_payload(
            batch_id="B01",
            attempt_id="ATT01",
            source_versions={"exams/note1.md": "v1"},
            assigned_spans=[{"source": "exams/note1.md"}],
            completed_spans=[{"source": "exams/note1.md", "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A1",
                    "year": 2024,
                    "session": "regular",
                    "type": "quiz",
                    "duration_minutes": 30,
                    "instructor": "Prof. North",
                    "course_edition": "2024",
                    "total_marks": 10,
                    "statement_sources": ["exams/note1.md"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX1",
                    "assessment_id": "A1",
                    "parent_id": None,
                    "source_locator": "exams/note1.md",
                    "description": "Eigenvalues quiz",
                    "context": "",
                    "printed_marks": 10,
                    "correction_marks": None,
                    "subparts": ["SQ1"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ1",
                    "exercise_id": "EX1",
                    "source_locator": "exams/note1.md",
                    "subpart": "a",
                    "prompt": "Find eigenvalues using characteristic polynomial.",
                    "action": "diagonalize",
                    "technique": "characteristic_polynomial",
                    "constraints": [],
                    "printed_marks": 10,
                    "provisional_scope": "in_scope",
                    "scope_reason": "core",
                    "confidence": "high",
                }
            ],
            grading=[],
            answers=[],
            relationships=[],
        )
        b2 = copy.deepcopy(b1)
        b2["batch"]["batch_id"] = "B02"
        b2["batch"]["attempt_id"] = "ATT02"
        b2["subquestions"][0]["subquestion_id"] = "SQ_ALIAS"
        b2["exercises"][0]["subparts"] = ["SQ_ALIAS"]
        b2["batch"]["source_versions"] = {"exams/note2.md": "v1"}
        b2["batch"]["assigned_spans"] = [{"source": "exams/note2.md"}]
        b2["batch"]["completed_spans"] = [{"source": "exams/note2.md", "disposition": "extracted"}]
        b2["assessments"][0]["statement_sources"] = ["exams/note2.md"]
        b2["exercises"][0]["source_locator"] = "exams/note2.md"
        b2["subquestions"][0]["source_locator"] = "exams/note2.md"

        rec = evidence.reconcile_stage2(
            [b1, b2],
            source_contents={"exams/note1.md": "same quiz text", "exams/note2.md": "same quiz text"},
            course_map=self._sample_course_map(),
            exposure_records={"B01::SQ1": "unseen", "B02::SQ_ALIAS": "attempted"},
        )
        self.assertEqual(rec["question_bank"][0]["exposure_state"], "attempted")
        self.assertEqual(rec["coverage"]["sources"]["accounted_files"], 1)
        self.assertEqual(rec["coverage"]["sources"]["readable_files"], 1)
        self.assertEqual(rec["coverage"]["sources"]["verified_files"], 1)
        self.assertEqual(rec["coverage"]["sources"]["unaccounted_files"], 0)
        self.assertEqual(rec["coverage"]["status"], "complete")

    def test_reconciles_same_sitting_and_alias_relationships_guards_conflicts_and_groups_skills(self) -> None:
        course_map = {
            "schema_version": "1.2.0",
            "topics": [
                {
                    "topic_id": "TOP-inheritance",
                    "title": "Inheritance",
                    "prerequisites": [],
                    "required_methods": ["method_overriding", "constructor_order"],
                    "excluded": False,
                }
            ],
            "exclusions": [],
            "td_tp_links": [],
        }
        b1 = _make_stage1_payload(
            batch_id="B01",
            attempt_id="ATT01",
            source_versions={"exams/2023_a.pdf": "h1"},
            assigned_spans=[{"source": "exams/2023_a.pdf", "pages": [1, 2]}],
            completed_spans=[{"source": "exams/2023_a.pdf", "pages": [1, 2], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A_2023",
                    "year": 2023,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. Ada",
                    "course_edition": "2024",
                    "total_marks": 20,
                    "statement_sources": ["exams/2023_a.pdf"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX1",
                    "assessment_id": "A_2023",
                    "parent_id": None,
                    "source_locator": {"source": "exams/2023_a.pdf", "pages": [1, 2]},
                    "description": "Dynamic dispatch and constructors",
                    "context": "",
                    "printed_marks": 10,
                    "correction_marks": None,
                    "subparts": ["SQ1A", "SQ1B", "SQ1C"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ1A",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/2023_a.pdf", "pages": [1, 1]},
                    "subpart": "1a",
                    "prompt": "Trace the printed output when subclass Dog overrides speak in Animal.",
                    "action": "trace",
                    "technique": "method_overriding",
                    "constraints": [],
                    "printed_marks": 4,
                    "provisional_scope": "in_scope",
                    "confidence": "high",
                },
                {
                    "subquestion_id": "SQ1B",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/2023_a.pdf", "pages": [1, 1]},
                    "subpart": "1b",
                    "prompt": "Trace the printed output when subclass Cat overrides speak with super.",
                    "action": "trace",
                    "technique": "method_overriding",
                    "constraints": ["calls_super"],
                    "printed_marks": 3,
                    "provisional_scope": "in_scope",
                    "confidence": "high",
                },
                {
                    "subquestion_id": "SQ1C",
                    "exercise_id": "EX1",
                    "source_locator": {"source": "exams/2023_a.pdf", "pages": [2, 2]},
                    "subpart": "2",
                    "prompt": "Determine the constructor execution order when instantiating Puppy.",
                    "action": "determine",
                    "technique": "constructor_order",
                    "constraints": [],
                    "printed_marks": 3,
                    "provisional_scope": "in_scope",
                    "confidence": "high",
                },
            ],
            grading=[],
            answers=[],
            relationships=[],
        )
        # Alternate French/OCR copy of the exact same 2023 sitting linked via same_sitting relationship,
        # with an OCR-noisy duplicate of subpart 1a that must collapse into SQ1A.
        b2 = _make_stage1_payload(
            batch_id="B02",
            attempt_id="ATT02",
            source_versions={"scans/alt_2023_copy.pdf": "h2"},
            assigned_spans=[{"source": "scans/alt_2023_copy.pdf", "pages": [1, 1]}],
            completed_spans=[{"source": "scans/alt_2023_copy.pdf", "pages": [1, 1], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A_2023_ALT",
                    "year": 2023,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. Ada",
                    "course_edition": "2024",
                    "total_marks": 20,
                    "statement_sources": ["scans/alt_2023_copy.pdf"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX_ALT",
                    "assessment_id": "A_2023_ALT",
                    "parent_id": None,
                    "source_locator": {"source": "scans/alt_2023_copy.pdf", "pages": [1, 1]},
                    "description": "Alternate scan",
                    "context": "",
                    "printed_marks": 4,
                    "correction_marks": None,
                    "subparts": ["SQ_OCR"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ_OCR",
                    "exercise_id": "EX_ALT",
                    "source_locator": {"source": "scans/alt_2023_copy.pdf", "pages": [1, 1]},
                    "subpart": "1a",
                    "prompt": "Trace the printed output when subclass Dog overrides speak in Animai.",
                    "action": "simulate",
                    "technique": "method_overriding",
                    "constraints": [],
                    "printed_marks": 4,
                    "provisional_scope": "in_scope",
                    "confidence": "medium",
                }
            ],
            grading=[],
            answers=[],
            relationships=[
                {
                    "relationship_id": "R_SAME",
                    "kind": "same_sitting",
                    "from_id": "A_2023_ALT",
                    "to_id": "exams/2023_a.pdf",
                    "target_scope": "external",
                    "evidence": "same exam cover sheet, different scan",
                }
            ],
        )
        # 2024 sitting uses synonymous verb "simulate" for method_overriding -> same skill family as "trace"!
        # Also has "implement" on method_overriding -> distinct skill family within the same topic!
        # Also emits a modified_repetition relationship preserving changes.
        b3 = _make_stage1_payload(
            batch_id="B03",
            attempt_id="ATT03",
            source_versions={"exams/2024.pdf": "h3"},
            assigned_spans=[{"source": "exams/2024.pdf", "pages": [1, 1]}],
            completed_spans=[{"source": "exams/2024.pdf", "pages": [1, 1], "disposition": "extracted"}],
            assessments=[
                {
                    "assessment_id": "A_2024",
                    "year": 2024,
                    "session": "regular",
                    "type": "final",
                    "duration_minutes": 120,
                    "instructor": "Prof. Ada",
                    "course_edition": "2024",
                    "total_marks": 20,
                    "statement_sources": ["exams/2024.pdf"],
                    "correction_sources": [],
                }
            ],
            exercises=[
                {
                    "exercise_id": "EX_24",
                    "assessment_id": "A_2024",
                    "parent_id": None,
                    "source_locator": {"source": "exams/2024.pdf", "pages": [1, 1]},
                    "description": "Polymorphism 2024",
                    "context": "",
                    "printed_marks": 10,
                    "correction_marks": None,
                    "subparts": ["SQ_SIM", "SQ_IMPL"],
                }
            ],
            subquestions=[
                {
                    "subquestion_id": "SQ_SIM",
                    "exercise_id": "EX_24",
                    "source_locator": {"source": "exams/2024.pdf", "pages": [1, 1]},
                    "subpart": "1",
                    "prompt": "Simulate dynamic dispatch when Shape overrides area in Circle.",
                    "action": "simulate",
                    "technique": "method_overriding",
                    "constraints": ["abstract_base"],
                    "printed_marks": 5,
                    "provisional_scope": "in_scope",
                    "confidence": "high",
                },
                {
                    "subquestion_id": "SQ_IMPL",
                    "exercise_id": "EX_24",
                    "source_locator": {"source": "exams/2024.pdf", "pages": [1, 1]},
                    "subpart": "2",
                    "prompt": "Implement an overridden area method in Triangle.",
                    "action": "implement",
                    "technique": "method_overriding",
                    "constraints": [],
                    "printed_marks": 5,
                    "provisional_scope": "in_scope",
                    "confidence": "high",
                },
            ],
            grading=[],
            answers=[],
            relationships=[
                {
                    "relationship_id": "R_MOD",
                    "kind": "modified_repetition",
                    "from_id": "SQ_SIM",
                    "to_id": "B01::SQ1A",
                    "target_scope": "external",
                    "changes": [
                        {
                            "dimension": "constraint",
                            "from": "concrete base",
                            "to": "abstract base",
                            "description": "base class changed to abstract",
                        }
                    ],
                    "evidence": "same override tracing skill with abstract base",
                    "confidence": "high",
                },
                {
                    "relationship_id": "R_BAD_CONFLICT",
                    "kind": "same_sitting",
                    "from_id": "A_2024",
                    "to_id": "exams/2023_a.pdf",
                    "target_scope": "external",
                    "evidence": "erroneous duplicate claim across different years",
                },
            ],
        )
        inv = {
            "files": {
                "exams/2023_a.pdf": {"source_id": "S001", "locator": "exams/2023_a.pdf", "sha256": "1" * 64, "pages": 2, "role": "exam"},
                "scans/alt_2023_copy.pdf": {"source_id": "S002", "locator": "scans/alt_2023_copy.pdf", "sha256": "2" * 64, "pages": 1, "role": "exam"},
                "exams/2024.pdf": {"source_id": "S003", "locator": "exams/2024.pdf", "sha256": "3" * 64, "pages": 1, "role": "exam"},
            }
        }
        rec = evidence.reconcile_stage2([b1, b2, b3], inventory=inv, course_map=course_map)

        # 2023 alt merged via same_sitting, while conflicting 2024->2023 claim refused & flagged
        self.assertEqual(rec["coverage"]["assessments"]["distinct_assessments"], 2)
        self.assertTrue(any(p["kind"] == "same_sitting" and p["source"] == "scans/alt_2023_copy.pdf" for p in rec["pairings"]))
        self.assertTrue(any(m["kind"] == "conflicting_same_sitting" for m in rec["ambiguous_matches"]))
        # OCR duplicate collapsed (SQ_OCR -> SQ1A), while repeated subparts 1a & 1b stayed distinct (5 total)
        self.assertEqual(rec["coverage"]["subquestions"]["distinct_subquestions"], 5)
        self.assertIn("B02::SQ_OCR", rec["alias_map"]["questions"])

        # Skill grouping: "trace" and "simulate" share one family_id; "implement" and "constructor_order" stay distinct
        by_raw = {q["raw_refs"][0]: q for q in rec["question_bank"]}
        self.assertEqual(by_raw["B01::SQ1A"]["family_id"], by_raw["B03::SQ_SIM"]["family_id"])
        self.assertEqual(by_raw["B01::SQ1A"]["family_id"], by_raw["B01::SQ1B"]["family_id"])
        self.assertNotEqual(by_raw["B01::SQ1A"]["family_id"], by_raw["B03::SQ_IMPL"]["family_id"])
        self.assertNotEqual(by_raw["B01::SQ1A"]["family_id"], by_raw["B01::SQ1C"]["family_id"])
        # Similarity link preserved changes & confidence
        mod_link = rec["question_similarity_links"][0]
        self.assertEqual(mod_link["kind"], "modified_repetition")
        self.assertEqual(mod_link["changes"][0]["dimension"], "constraint")
        self.assertEqual(mod_link["confidence"], "high")


if __name__ == "__main__":
    unittest.main()
