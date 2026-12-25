"""Automated tests for mock isolation, solution depth/visibility, answer_refs, and academic audits (D05, D06, D10, D11, D17, D22)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import mock_isolation


class TestExposureAndSpanIsolation(unittest.TestCase):
    """Scenarios D10 and D17: canonical source, alias, and page-span isolation."""

    def _base_inventory(self) -> dict:
        return {
            "exams/paper-2025.pdf": {
                "status": "indexed",
                "file_type": "pdf",
                "pages": 4,
            },
            "exams/paper-2025-rescan.pdf": {
                "status": "indexed",
                "file_type": "pdf",
                "pages": 4,
                "duplicate_of": "exams/paper-2025.pdf",
            },
            "exams/crop-q2.png": {
                "status": "indexed",
                "file_type": "image",
                "pages": 1,
            },
            "exams/mixed-exam.md": {
                "status": "indexed",
                "file_type": "markdown",
            },
            "exams/key-2025.txt": {
                "status": "indexed",
                "file_type": "text",
            },
            "exams/key-2025-alias.pdf": {
                "status": "indexed",
                "file_type": "pdf",
                "pages": 2,
            },
            "notes/chapter-1.md": {
                "status": "indexed",
                "file_type": "markdown",
            },
        }

    def _base_holds(self) -> list[dict]:
        return [
            {
                "qid": "ex2025-q2",
                "mock_id": "M01",
                "aliases": ["exam-2025-photo-q2"],
                "sources": [
                    {"file": "exams/paper-2025.pdf", "pages": [3, 3], "role": "statement"},
                    {"file": "exams/crop-q2.png", "role": "alias"},
                    {"file": "exams/mixed-exam.md", "role": "statement"},
                    {"file": "exams/key-2025.txt", "role": "key"},
                    {"file": "exams/key-2025-alias.pdf", "pages": [2, 2], "role": "key_alias"},
                ],
                "statement_snippets": ["Compute the Jordan normal form of B7"],
                "answer_snippets": ["det(B7 - tI) = (t - 4)^2"],
            }
        ]

    def test_disjoint_pdf_span_allowed_even_without_qid(self) -> None:
        idx = mock_isolation.build_hold_index(
            holds=self._base_holds(),
            inventory_files=self._base_inventory(),
            profile={"held": ["ex2025-q2"], "aliases": {"exam-2025-photo-q2": "ex2025-q2"}},
        )
        res = mock_isolation.check_ref_exposure(
            {"file": "exams/paper-2025.pdf", "pages": [1, 2]},
            hold_index=idx,
            task_kind="practice",
            task_id="T02",
        )
        self.assertTrue(res["ok"], res["violations"])

        # Key PDF disjoint page 1 while held key is on page 2
        res_key = mock_isolation.check_ref_exposure(
            {"file": "exams/key-2025-alias.pdf", "pages": [1, 1]},
            hold_index=idx,
            task_kind="practice",
            task_id="T03",
        )
        self.assertTrue(res_key["ok"], res_key["violations"])

    def test_overlapping_same_page_and_no_qid_pdf_refs_rejected(self) -> None:
        idx = mock_isolation.build_hold_index(
            holds=self._base_holds(),
            inventory_files=self._base_inventory(),
        )
        # Overlapping range [2, 3] with no qid
        r1 = mock_isolation.check_ref_exposure(
            {"file": "exams/paper-2025.pdf", "pages": [2, 3]},
            hold_index=idx,
            task_kind="practice",
            task_id="T02",
        )
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["violations"][0]["code"], "held_span_overlap")

        # Different question on the same page [3, 3]
        r2 = mock_isolation.check_ref_exposure(
            {"file": "exams/paper-2025.pdf", "pages": [3, 3], "qid": "ex2025-q1", "part": "Q1"},
            hold_index=idx,
            task_kind="practice",
            task_id="T02",
        )
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["violations"][0]["code"], "held_span_overlap")

        # Unpaged PDF task ref exposes [1, total_pages]
        r3 = mock_isolation.check_ref_exposure(
            {"file": "exams/paper-2025.pdf"},
            hold_index=idx,
            task_kind="practice",
            task_id="T02",
        )
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["violations"][0]["code"], "unpaged_held_ref")

        # Duplicate rescan inherits canonical file's held span [3, 3]
        r4 = mock_isolation.check_ref_exposure(
            {"file": "exams/paper-2025-rescan.pdf", "pages": [3, 4]},
            hold_index=idx,
            task_kind="practice",
            task_id="T02",
        )
        self.assertFalse(r4["ok"])
        self.assertEqual(r4["violations"][0]["code"], "held_span_overlap")

        # Disjoint span on duplicate rescan is allowed
        r5 = mock_isolation.check_ref_exposure(
            {"file": "exams/paper-2025-rescan.pdf", "pages": [1, 2]},
            hold_index=idx,
            task_kind="practice",
            task_id="T02",
        )
        self.assertTrue(r5["ok"], r5["violations"])

    def test_non_paginated_files_and_aliases_rejected(self) -> None:
        idx = mock_isolation.build_hold_index(
            holds=self._base_holds(),
            inventory_files=self._base_inventory(),
        )
        for bad_ref in (
            {"file": "exams/mixed-exam.md", "part": "Question 1", "qid": "ex2025-q1"},
            {"file": "exams/crop-q2.png"},
            {"file": "exams/key-2025.txt"},
            {"file": "exams/key-2025-alias.pdf", "pages": [2, 2]},
            {"file": "notes/chapter-1.md", "qid": "exam-2025-photo-q2", "part": "Q2"},
        ):
            res = mock_isolation.check_ref_exposure(
                bad_ref,
                hold_index=idx,
                task_kind="practice",
                task_id="T02",
            )
            self.assertFalse(res["ok"], f"Expected rejection for {bad_ref}")

    def test_strict_whole_file_mode_rejects_disjoint_pdf_span(self) -> None:
        idx = mock_isolation.build_hold_index(
            holds=self._base_holds(),
            inventory_files=self._base_inventory(),
            strict_whole_file=True,
        )
        res = mock_isolation.check_ref_exposure(
            {"file": "exams/paper-2025.pdf", "pages": [1, 2]},
            hold_index=idx,
            task_kind="practice",
            task_id="T02",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["violations"][0]["code"], "whole_file_held_isolation")

    def test_student_facing_documents_reject_bare_links_marking_and_snippets(self) -> None:
        idx = mock_isolation.build_hold_index(
            holds=self._base_holds(),
            inventory_files=self._base_inventory(),
        )
        docs = {
            "STUDY_PLAN.md": (
                "# Plan\n\n"
                "Review [paper](exams/paper-2025.pdf) before starting.\n"
                "Also check [key](exams/key-2025-alias.pdf) and [guide](STUDY_MARKING_M01.md).\n"
            ),
            "EXAM_PATTERNS.md": (
                "# Patterns\n\n"
                "Example: Compute the Jordan normal form of B7.\n"
            ),
            "STUDY_SOLUTIONS.md": (
                "# Solutions\n\n"
                "For M01: det(B7 - tI) = (t - 4)^2.\n"
                "See [alt](STUDY_MARKING_M01.md).\n"
            ),
            "STUDY_HANDOFF.md": (
                "# Handoff\n\n"
                "Protected answer: det(B7 - tI) = (t - 4)^2.\n"
                "Held crop: [crop](exams/crop-q2.png).\n"
            ),
        }
        report = mock_isolation.check_documents_exposure(docs, hold_index=idx)
        self.assertFalse(report["ok"])
        by_doc = {v["document"] for v in report["violations"]}
        self.assertEqual(
            by_doc,
            {"STUDY_PLAN.md", "EXAM_PATTERNS.md", "STUDY_SOLUTIONS.md", "STUDY_HANDOFF.md"},
        )
        codes = {v["code"] for v in report["violations"]}
        self.assertIn("bare_held_link", codes)
        self.assertIn("marking_guide_forbidden_in_doc", codes)
        self.assertIn("protected_snippet_leak", codes)

    def test_document_percent_encoded_bracket_link_to_held_file_detected(self) -> None:
        inv = {
            "exams/paper [2025].pdf": {"status": "indexed", "file_type": "pdf", "pages": 3}
        }
        holds = [
            {
                "qid": "ex-b-q1",
                "sources": [{"file": "exams/paper [2025].pdf", "pages": [2, 2], "role": "statement"}],
            }
        ]
        idx = mock_isolation.build_hold_index(holds=holds, inventory_files=inv)
        res = mock_isolation.check_documents_exposure(
            {"STUDY_PLAN.md": "See [paper (2025)](exams/paper%20%5B2025%5D.pdf).\n"},
            hold_index=idx,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["violations"][0]["code"], "bare_held_link")

    def test_file_alias_cycle_rejected(self) -> None:
        inv = {
            "a.pdf": {"status": "indexed", "file_type": "pdf", "pages": 2, "duplicate_of": "b.pdf"},
            "b.pdf": {"status": "indexed", "file_type": "pdf", "pages": 2, "duplicate_of": "a.pdf"},
        }
        with self.assertRaises(mock_isolation.MockIsolationError):
            mock_isolation.build_hold_index(holds=[], inventory_files=inv)


class TestMockMetadataValidation(unittest.TestCase):
    """Scenarios D10 and D11: mock provenance, unseen separation, disclosures, rubric totals, relabeling."""

    def test_all_five_paper_types_valid_with_separate_unseen_flag(self) -> None:
        for ptype in (
            "authentic_historical",
            "adapted_historical",
            "composite",
            "newly_generated",
            "difficult_synthetic",
        ):
            meta = {
                "mock_id": "M01",
                "paper_type": ptype,
                "unseen": True,
                "source_provenance": ["notes/course.md"],
                "target_duration_min": 90,
                "actual_duration_min": 90,
                "difficulty": "standard",
                "syllabus_fit": "Chapters 1-3 in scope",
                "modifications": ["Adapted notation"] if ptype in {"adapted_historical", "composite"} else [],
                "representativeness": "Synthetic practice paper; not historical evidence." if ptype != "authentic_historical" else "Direct historical paper.",
                "rubric": {
                    "official": ptype == "authentic_historical",
                    "constructed": ptype != "authentic_historical",
                    "total_marks": 20,
                    "items": [{"id": "Q1", "marks": 8}, {"id": "Q2", "marks": 12}],
                },
                "question_ids": ["m01-q1", "m01-q2"],
            }
            res = mock_isolation.validate_mock_metadata(meta)
            self.assertTrue(res["ok"], f"{ptype}: {res['violations']}")
            self.assertEqual(res["paper_type"], ptype)
            self.assertTrue(res["unseen"])
            self.assertEqual(res["effective_kind"], "mock")

    def test_adapted_duration_and_difficulty_require_disclosures(self) -> None:
        meta = {
            "mock_id": "M02",
            "paper_type": "adapted_historical",
            "unseen": True,
            "source_provenance": ["exams/paper-2023.pdf"],
            "target_duration_min": 90,
            "actual_duration_min": 120,
            "target_difficulty": "standard",
            "difficulty": "difficult",
            "syllabus_fit": "Excluded Ch 4 replaced with Ch 2 transfer question",
            "modifications": [],
            "representativeness": "",
            "disclosures": [],
            "rubric": {
                "official": False,
                "constructed": True,
                "total_marks": 20,
                "items": [{"id": "Q1", "marks": 10}, {"id": "Q2", "marks": 10}],
            },
            "question_ids": ["m02-q1"],
        }
        res = mock_isolation.validate_mock_metadata(meta)
        self.assertFalse(res["ok"])
        codes = {v["code"] for v in res["violations"]}
        self.assertIn("missing_duration_disclosure", codes)
        self.assertIn("missing_difficulty_disclosure", codes)
        self.assertIn("missing_modifications", codes)
        self.assertIn("missing_representativeness", codes)

        # Providing explicit disclosures clears those errors
        meta["modifications"] = ["Extended from 90 to 120 minutes; Ch 4 replaced"]
        meta["representativeness"] = "Extra 30 minutes limits direct comparison to timed 90-minute sittings."
        meta["disclosures"] = [
            "Duration adjusted: 90 min target vs 120 min actual (+30 min).",
            "Difficulty adjusted: standard target vs difficult actual.",
            "Syllabus adjustment: excluded Ch 4 replaced with Ch 2.",
        ]
        res2 = mock_isolation.validate_mock_metadata(meta)
        self.assertTrue(res2["ok"], res2["violations"])

    def test_synthetic_cannot_claim_official_marks_or_historical_frequency_and_rubric_sum_checked(self) -> None:
        meta = {
            "mock_id": "M03",
            "paper_type": "difficult_synthetic",
            "unseen": True,
            "source_provenance": ["notes/course.md"],
            "counts_toward_historical_frequency": True,
            "target_duration_min": 60,
            "actual_duration_min": 60,
            "difficulty": "extremely_difficult",
            "syllabus_fit": "Full current syllabus",
            "representativeness": "Deliberately harder original variation; no historical frequency claim.",
            "rubric": {
                "official": True,
                "constructed": True,
                "total_marks": 20,
                "items": [{"id": "Q1", "marks": 7}, {"id": "Q2", "marks": 10}],
            },
            "question_ids": ["m03-q1"],
        }
        res = mock_isolation.validate_mock_metadata(meta)
        self.assertFalse(res["ok"])
        codes = {v["code"] for v in res["violations"]}
        self.assertIn("synthetic_historical_frequency", codes)
        self.assertIn("synthetic_official_marks", codes)
        self.assertIn("rubric_total_mismatch", codes)

    def test_exposed_or_non_separable_relabels_to_timed_practice(self) -> None:
        meta = {
            "mock_id": "M04",
            "paper_type": "authentic_historical",
            "unseen": True,
            "separable": True,
            "source_provenance": ["exams/paper-2024.pdf"],
            "target_duration_min": 60,
            "actual_duration_min": 60,
            "difficulty": "standard",
            "syllabus_fit": "Ch 1-2",
            "representativeness": "Historical paper.",
            "question_ids": ["exam-2024-photo-q1"],
        }
        res = mock_isolation.validate_mock_metadata(
            meta,
            exposed_qids={"ex2024-q1"},
            aliases={"exam-2024-photo-q1": "ex2024-q1"},
            claimed_kind="mock",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["effective_kind"], "timed_practice")
        self.assertFalse(res["unseen"])
        self.assertIn("exposed_question", res["relabel_reasons"])

        # Non-separable paper also relabels to timed_practice
        meta2 = dict(meta, mock_id="M05", separable=False, unseen=False, question_ids=["ex2024-q9"])
        res2 = mock_isolation.validate_mock_metadata(meta2, claimed_kind="timed_practice")
        self.assertTrue(res2["ok"], res2["violations"])
        self.assertEqual(res2["effective_kind"], "timed_practice")
        self.assertFalse(res2["unseen"])
        self.assertIn("non_separable", res2["relabel_reasons"])

    def test_mock_and_marking_docs_must_stay_separate_and_clean(self) -> None:
        res = mock_isolation.validate_mock_and_marking_docs(
            mock_id="M01",
            mock_text="# Mock M01\n\nSolve Q1. Q1 answer: 42.\nSee [guide](STUDY_MARKING_M01.md).\n",
            marking_text="# Marking Guide M01\n\nQ1 answer: 42.\n",
            answer_snippets=["Q1 answer: 42"],
        )
        self.assertFalse(res["ok"])
        codes = {v["code"] for v in res["violations"]}
        self.assertIn("mock_links_marking_guide", codes)
        self.assertIn("mock_contains_answer", codes)

        ok_res = mock_isolation.validate_mock_and_marking_docs(
            mock_id="M01",
            mock_text="# Mock M01\n\nClosed-book 60 min.\nSolve Q1.\n",
            marking_text="# Marking Guide M01\n\nQ1 answer: 42.\n",
            answer_snippets=["Q1 answer: 42"],
        )
        self.assertTrue(ok_res["ok"], ok_res["violations"])


class TestSolutionDepthAndVisibility(unittest.TestCase):
    """Scenario D06: independent solution depth x answer visibility and STUDY_SOLUTIONS.md rendering."""

    def _sample_entries(self) -> list[dict]:
        return [
            {
                "task_id": "T01",
                "qid": "td1-q1",
                "title": "TD 1 Exercise 1 — Row reduction",
                "provenance": "generated",
                "verification_status": "awaiting_verification",
                "issue_category": "generated_awaiting_verification",
                "hints": ["Start by normalizing row 1.", "Eliminate below the pivot."],
                "reasoning": "Row operations preserve the solution set.",
                "worked_steps": ["R2 <- R2 - 2*R1", "R3 <- R3 + R1"],
                "final_answer": "x = 2, y = -1",
                "check_summary": "Substitute x = 2, y = -1 back into both equations.",
                "common_errors": ["Sign error when subtracting negative pivots."],
                "rubric": ["1 pt pivot setup", "1 pt back-substitution"],
            },
            {
                "task_id": "T02",
                "qid": "td1-q2",
                "title": "TD 1 Exercise 2 — Basis check",
                "provenance": "instructor_correction",
                "verification_status": "verified",
                "issue_category": "verified_correct",
                "verification_source": "specialist-agent-run-2",
                "independent": True,
                "hints": ["Check linear independence via determinant."],
                "reasoning": "Nonzero determinant implies full rank.",
                "worked_steps": ["det(A) = 1*(4 - 1) = 3"],
                "final_answer": "Yes, forms a basis",
                "check_summary": "det(A) != 0",
                "common_errors": ["Claiming span without checking dimension."],
                "rubric": ["1 pt determinant", "1 pt conclusion"],
            },
        ]

    def test_all_twelve_depth_visibility_combinations_independent_of_model_setup(self) -> None:
        for model_setup in ("economy", "balanced", "maximum_quality", "manual"):
            for depth in ("economy", "balanced", "maximum"):
                for vis in ("none", "hints", "hints_answers", "full"):
                    cfg = mock_isolation.validate_solution_config(
                        depth, vis, model_setup=model_setup
                    )
                    self.assertTrue(cfg["ok"])
                    self.assertEqual(cfg["solution_depth"], depth)
                    self.assertEqual(cfg["answer_visibility"], vis)
                    self.assertEqual(cfg["model_setup"], model_setup)
                    self.assertEqual(cfg["emit_solutions_file"], vis != "none")

        bad = mock_isolation.validate_solution_config("extreme", "hints")
        self.assertFalse(bad["ok"])
        bad2 = mock_isolation.validate_solution_config("balanced", "partial")
        self.assertFalse(bad2["ok"])

    def test_visibility_modes_render_progressively_and_never_label_generated_official(self) -> None:
        entries = self._sample_entries()

        # None omits STUDY_SOLUTIONS.md cleanly
        self.assertIsNone(
            mock_isolation.render_study_solutions_md(
                entries, solution_depth="maximum", answer_visibility="none"
            )
        )

        # Hints stops before final answers and worked steps
        hints_md = mock_isolation.render_study_solutions_md(
            entries, solution_depth="economy", answer_visibility="hints"
        )
        assert hints_md is not None
        self.assertIn("Start by normalizing row 1.", hints_md)
        self.assertNotIn("x = 2, y = -1", hints_md)
        self.assertNotIn("R2 <- R2 - 2*R1", hints_md)
        self.assertNotIn("Yes, forms a basis", hints_md)
        self.assertIn("Generated (not official)", hints_md)
        self.assertIn("Unverified", hints_md)

        # Hints + answers includes final answer & check without full worked steps
        ha_md = mock_isolation.render_study_solutions_md(
            entries, solution_depth="balanced", answer_visibility="hints_answers"
        )
        assert ha_md is not None
        self.assertIn("Start by normalizing row 1.", ha_md)
        self.assertIn("x = 2, y = -1", ha_md)
        self.assertIn("Substitute x = 2, y = -1", ha_md)
        self.assertNotIn("R2 <- R2 - 2*R1", ha_md)
        self.assertNotIn("det(A) = 1*(4 - 1) = 3", ha_md)

        # Full includes worked steps, reasoning, common errors, rubric
        full_md = mock_isolation.render_study_solutions_md(
            entries, solution_depth="maximum", answer_visibility="full"
        )
        assert full_md is not None
        self.assertIn("R2 <- R2 - 2*R1", full_md)
        self.assertIn("x = 2, y = -1", full_md)
        self.assertIn("Sign error when subtracting negative pivots.", full_md)
        self.assertIn("1 pt pivot setup", full_md)
        self.assertIn("Generated (not official)", full_md)
        self.assertNotIn("Official solution", full_md)

    def test_generated_entry_claiming_official_is_rejected(self) -> None:
        bad_entry = dict(self._sample_entries()[0], official=True)
        with self.assertRaises(mock_isolation.MockIsolationError):
            mock_isolation.render_study_solutions_md(
                [bad_entry], solution_depth="balanced", answer_visibility="full"
            )

    def test_browser_self_check_and_disputed_answers_explicitly_labeled(self) -> None:
        entry = {
            "task_id": "T03",
            "qid": "td2-q1",
            "title": "TD 2 Ex 1",
            "provenance": "instructor_correction",
            "verification_status": "disputed",
            "issue_category": "mathematical_error",
            "independent": False,
            "verification_source": "same_chat",
            "hints": ["Check sign."],
            "final_answer": "Disputed: -3 vs +3",
            "disagreement": "Correction states +3; self-check derived -3.",
        }
        md = mock_isolation.render_study_solutions_md(
            [entry], solution_depth="balanced", answer_visibility="hints_answers"
        )
        assert md is not None
        self.assertIn("Self-check (not independently audited)", md)
        self.assertIn("Disputed", md)
        self.assertIn("Correction states +3; self-check derived -3.", md)

    def test_protected_mock_answers_forbidden_even_at_maximum_depth_full_visibility(self) -> None:
        entries = self._sample_entries()
        mock_entry = {
            "task_id": "T04",
            "qid": "exam-2025-photo-q2",
            "title": "Mock M01 Q2",
            "provenance": "official",
            "verification_status": "verified",
            "issue_category": "verified_correct",
            "final_answer": "secret eigenvalue 7",
        }
        with self.assertRaises(mock_isolation.MockIsolationError) as ctx:
            mock_isolation.render_study_solutions_md(
                entries + [mock_entry],
                solution_depth="maximum",
                answer_visibility="full",
                held_ids={"ex2025-q2"},
                aliases={"exam-2025-photo-q2": "ex2025-q2"},
            )
        self.assertEqual(ctx.exception.violations[0]["code"], "protected_mock_in_solutions")

        # Also reject snippet leak of a protected mock answer inside an ordinary entry
        leaky_entry = dict(entries[0], final_answer="Notice secret eigenvalue 7 appears here.")
        with self.assertRaises(mock_isolation.MockIsolationError) as ctx2:
            mock_isolation.render_study_solutions_md(
                [leaky_entry],
                solution_depth="maximum",
                answer_visibility="full",
                protected_snippets=["secret eigenvalue 7"],
            )
        self.assertEqual(ctx2.exception.violations[0]["code"], "protected_snippet_leak")

    def test_depth_coverage_rules_balanced_and_maximum(self) -> None:
        in_scope_items = [
            {"qid": "q1", "kind": "correction", "core": True, "audited": False},
            {"qid": "q2", "kind": "unsolved", "core": True, "solved": False},
            {"qid": "q3", "kind": "unsolved", "core": False, "solved": False},
        ]
        # Economy allows un-audited/unsolved when flagged
        eco = mock_isolation.validate_solutions_coverage(in_scope_items, solution_depth="economy")
        self.assertTrue(eco["ok"], eco["violations"])

        # Balanced requires core/gate corrections audited and core unsolved solved (non-core q3 optional)
        bal = mock_isolation.validate_solutions_coverage(in_scope_items, solution_depth="balanced")
        self.assertFalse(bal["ok"])
        bal_qids = {v["qid"] for v in bal["violations"]}
        self.assertEqual(bal_qids, {"q1", "q2"})

        # Maximum requires ALL in-scope items unless listed in exceptions
        mx = mock_isolation.validate_solutions_coverage(
            in_scope_items,
            solution_depth="maximum",
            exceptions=[{"qid": "q3", "reason": "budget_limited"}],
        )
        self.assertFalse(mx["ok"])
        self.assertEqual({v["qid"] for v in mx["violations"]}, {"q1", "q2"})


class TestAcademicAuditValidation(unittest.TestCase):
    """Scenario D05: separate provenance/verification/issue_category, all 9 D10 categories, conventions, disputed verification."""

    def test_all_nine_issue_categories_and_separate_fields(self) -> None:
        expected = {
            "verified_correct",
            "instructor_convention",
            "mathematical_error",
            "logical_error",
            "ambiguous_statement",
            "incomplete_correction",
            "unreadable",
            "no_official_solution",
            "generated_awaiting_verification",
        }
        self.assertEqual(set(mock_isolation.ISSUE_CATEGORIES), expected)

        for cat in expected:
            finding: dict = {
                "provenance": "generated" if cat == "generated_awaiting_verification" else "instructor_correction",
                "verification_status": (
                    "awaiting_verification"
                    if cat == "generated_awaiting_verification"
                    else "verified"
                    if cat in {"verified_correct", "instructor_convention"}
                    else "unverified"
                ),
                "issue_category": cat,
                "locator": "exams/corr-2024.pdf p. 2 Q1",
            }
            if cat in {"mathematical_error", "logical_error"}:
                finding.update(
                    {
                        "original_claim": "det(2A) = 2 det(A) for 3x3 A",
                        "derivation_or_counterexample": "For A = I_3, det(2I_3) = 8 != 2.",
                        "corrected_response": "det(2A) = 2^3 det(A) = 8 det(A)",
                        "confidence": "high",
                        "reviewer_disposition": "accepted",
                    }
                )
            res = mock_isolation.validate_audit_finding(finding)
            self.assertTrue(res["ok"], f"{cat}: {res['violations']}")

        # Missing separate field fails
        missing_sep = mock_isolation.validate_audit_finding({"issue_category": "verified_correct"})
        self.assertFalse(missing_sep["ok"])
        codes = {v["code"] for v in missing_sep["violations"]}
        self.assertIn("missing_provenance", codes)
        self.assertIn("missing_verification_status", codes)

    def test_instructor_convention_preserved_and_never_treated_as_error(self) -> None:
        bad = mock_isolation.validate_audit_finding(
            {
                "provenance": "instructor_correction",
                "verification_status": "verified",
                "issue_category": "instructor_convention",
                "locator": "notes/ch1.md §2",
                "is_error": True,
                "preserve_convention": False,
            }
        )
        self.assertFalse(bad["ok"])
        codes = {v["code"] for v in bad["violations"]}
        self.assertIn("convention_treated_as_error", codes)
        self.assertIn("convention_not_preserved", codes)

    def test_math_and_logic_errors_require_locator_claim_evidence_fix_confidence_disposition(self) -> None:
        incomplete = mock_isolation.validate_audit_finding(
            {
                "provenance": "instructor_correction",
                "verification_status": "disputed",
                "issue_category": "mathematical_error",
                "original_claim": "2 + 2 = 5",
            }
        )
        self.assertFalse(incomplete["ok"])
        codes = {v["code"] for v in incomplete["violations"]}
        self.assertIn("missing_error_locator", codes)
        self.assertIn("missing_error_evidence", codes)
        self.assertIn("missing_corrected_response", codes)
        self.assertIn("missing_error_confidence", codes)
        self.assertIn("missing_reviewer_disposition", codes)

    def test_consequential_disputed_answer_requires_independent_verification_before_publication(self) -> None:
        # Faulty worker correction attempting self-verification -> rejected
        self_verified = {
            "provenance": "instructor_correction",
            "verification_status": "disputed",
            "issue_category": "logical_error",
            "locator": "exams/corr-2024.pdf p. 3 Q2",
            "original_claim": "A implies B, so B implies A",
            "derivation_or_counterexample": "Counterexample: x = -2 gives x^2 = 4 but x != 2.",
            "corrected_response": "Converse does not follow without an extra hypothesis.",
            "confidence": "high",
            "reviewer_disposition": "accepted",
            "consequential": True,
            "publish": True,
            "authoritative": True,
            "author_context": "worker-1",
            "independent_verification": {
                "verified": True,
                "independent": True,
                "verifier_context": "worker-1",
            },
        }
        r1 = mock_isolation.validate_audit_finding(self_verified)
        self.assertFalse(r1["ok"])
        self.assertIn("disputed_unverified_independent", {v["code"] for v in r1["violations"]})

        # Same-chat browser self-check also cannot satisfy independent verification
        same_chat = dict(
            self_verified,
            independent_verification={"verified": True, "independent": False, "verifier_context": "same_chat"},
        )
        r2 = mock_isolation.validate_audit_finding(same_chat)
        self.assertFalse(r2["ok"])
        self.assertIn("disputed_unverified_independent", {v["code"] for v in r2["violations"]})

        # Distinct independent verifier context succeeds
        verified = dict(
            self_verified,
            independent_verification={
                "verified": True,
                "independent": True,
                "verifier_context": "specialist-verifier-2",
            },
        )
        r3 = mock_isolation.validate_audit_finding(verified)
        self.assertTrue(r3["ok"], r3["violations"])

        # Non-authoritative explicitly flagged disputed publication is allowed (exposes disagreement honestly)
        flagged = dict(self_verified, authoritative=False, independent_verification=None)
        r4 = mock_isolation.validate_audit_finding(flagged)
        self.assertTrue(r4["ok"], r4["violations"])

    def test_correction_audit_supports_multiple_findings_per_correction(self) -> None:
        corr = {
            "qid": "ex2024-q2",
            "findings": [
                {
                    "provenance": "instructor_correction",
                    "verification_status": "verified",
                    "issue_category": "instructor_convention",
                    "locator": "exams/corr-2024.pdf p. 2",
                    "preserve_convention": True,
                },
                {
                    "provenance": "instructor_correction",
                    "verification_status": "verified",
                    "issue_category": "incomplete_correction",
                    "locator": "exams/corr-2024.pdf p. 2 part b",
                },
                {
                    "provenance": "generated",
                    "verification_status": "verified",
                    "issue_category": "generated_awaiting_verification",
                    "locator": "generated:ex2024-q2-b",
                },
            ],
        }
        res = mock_isolation.validate_correction_audit(corr)
        self.assertFalse(res["ok"])
        self.assertIn("awaiting_cannot_be_verified", {v["code"] for v in res["violations"]})


class TestAnswerRefsAndCLI(unittest.TestCase):
    """Scenarios D10, D17, D22: answer_refs registry/exposure rules and CLI --root."""

    def _setup_subject(self, tmp: Path) -> tuple[Path, dict, mock_isolation.subject_state.ArtifactRegistry]:
        root = tmp / "subject"
        (root / "notes").mkdir(parents=True)
        (root / "notes" / "td1-key.md").write_text("# TD 1 Key\n", encoding="utf-8")
        (root / "STUDY_SOLUTIONS.md").write_text("# Solutions\n", encoding="utf-8")
        (root / "STUDY_MOCK_M01.md").write_text("# Mock M01\n", encoding="utf-8")
        (root / "STUDY_MARKING_M01.md").write_text("# Marking M01\n", encoding="utf-8")
        (root / "STUDY_SOLUTIONS_OLD.md").write_text("# Retired\n", encoding="utf-8")

        inv_files = {
            "notes/td1-key.md": {"status": "indexed", "file_type": "markdown"},
        }
        sm = mock_isolation.subject_state.StateManifest(root)
        sm.init(subject_name="Test Subject")
        mock_isolation.subject_state.atomic_write_json(
            root / ".exam-prep" / "inventory.json",
            {"schema_version": "1.2.0", "files": inv_files, "delta": {"added": [], "removed": [], "changed": [], "renamed": []}},
        )

        reg = mock_isolation.subject_state.ArtifactRegistry(root)
        reg.register(
            artifact_id="solutions-v2",
            kind="STUDY_SOLUTIONS.md",
            revision=2,
            locator="STUDY_SOLUTIONS.md",
            status="staged",
        )
        reg.register(
            artifact_id="mock-m01",
            kind="STUDY_MOCK_M01.md",
            revision=2,
            locator="STUDY_MOCK_M01.md",
            linked_mock_id="M01",
            status="active",
        )
        reg.register(
            artifact_id="marking-m01",
            kind="STUDY_MARKING_M01.md",
            revision=2,
            locator="STUDY_MARKING_M01.md",
            linked_mock_id="M01",
            status="staged",
        )
        reg.register(
            artifact_id="solutions-old",
            kind="STUDY_SOLUTIONS.md",
            revision=1,
            locator="STUDY_SOLUTIONS_OLD.md",
            status="retired",
        )
        return root, inv_files, reg

    def test_answer_refs_resolve_inventory_active_and_staged_candidate_revision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, inv_files, reg = self._setup_subject(Path(tmp))
            idx = mock_isolation.build_hold_index(
                holds=[{"qid": "m01-q1", "mock_id": "M01", "sources": [{"file": "STUDY_MOCK_M01.md"}]}],
                inventory_files=inv_files,
            )

            # Inventory source key OK on practice
            r_inv = mock_isolation.validate_answer_refs(
                [{"file": "notes/td1-key.md", "part": "Ex 1"}],
                task_kind="practice",
                task_id="T01",
                root=root,
                inventory_files=inv_files,
                artifact_registry=reg,
                hold_index=idx,
                candidate_revision=2,
                answer_visibility="full",
            )
            self.assertTrue(r_inv["ok"], r_inv["violations"])

            # Staged candidate revision artifact OK on practice
            r_staged = mock_isolation.validate_answer_refs(
                [{"file": "STUDY_SOLUTIONS.md", "part": "T01", "artifact_id": "solutions-v2"}],
                task_kind="practice",
                task_id="T01",
                root=root,
                inventory_files=inv_files,
                artifact_registry=reg,
                hold_index=idx,
                candidate_revision=2,
                answer_visibility="hints",
            )
            self.assertTrue(r_staged["ok"], r_staged["violations"])

            # Staged artifact from WRONG revision rejected
            r_stale = mock_isolation.validate_answer_refs(
                [{"file": "STUDY_SOLUTIONS.md", "part": "T01", "artifact_id": "solutions-v2"}],
                task_kind="practice",
                task_id="T01",
                root=root,
                inventory_files=inv_files,
                artifact_registry=reg,
                hold_index=idx,
                candidate_revision=3,
                answer_visibility="hints",
            )
            self.assertFalse(r_stale["ok"])
            self.assertEqual(r_stale["violations"][0]["code"], "stale_staged_artifact")

            # Retired artifact rejected
            r_ret = mock_isolation.validate_answer_refs(
                [{"file": "STUDY_SOLUTIONS_OLD.md", "artifact_id": "solutions-old"}],
                task_kind="practice",
                task_id="T01",
                root=root,
                inventory_files=inv_files,
                artifact_registry=reg,
                hold_index=idx,
                candidate_revision=2,
                answer_visibility="full",
            )
            self.assertFalse(r_ret["ok"])
            self.assertEqual(r_ret["violations"][0]["code"], "retired_artifact_ref")

            # Ambiguous ref present in BOTH inventory and artifact registry rejected
            amb_inv = dict(inv_files)
            amb_inv["STUDY_SOLUTIONS.md"] = {"status": "indexed", "file_type": "markdown"}
            r_amb = mock_isolation.validate_answer_refs(
                [{"file": "STUDY_SOLUTIONS.md"}],
                task_kind="practice",
                task_id="T01",
                root=root,
                inventory_files=amb_inv,
                artifact_registry=reg,
                hold_index=idx,
                candidate_revision=2,
                answer_visibility="full",
            )
            self.assertFalse(r_amb["ok"])
            self.assertEqual(r_amb["violations"][0]["code"], "ambiguous_answer_ref")

            # Path outside subject root rejected
            r_esc = mock_isolation.validate_answer_refs(
                [{"file": "../outside.md"}],
                task_kind="practice",
                task_id="T01",
                root=root,
                inventory_files=inv_files,
                artifact_registry=reg,
                hold_index=idx,
                candidate_revision=2,
                answer_visibility="full",
            )
            self.assertFalse(r_esc["ok"])
            self.assertEqual(r_esc["violations"][0]["code"], "invalid_answer_ref_path")

    def test_answer_refs_forbidden_on_mock_and_marking_only_after_mock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, inv_files, reg = self._setup_subject(Path(tmp))
            idx = mock_isolation.build_hold_index(
                holds=[{"qid": "m01-q1", "mock_id": "M01", "sources": [{"file": "STUDY_MOCK_M01.md"}]}],
                inventory_files=inv_files,
            )

            # Strictly forbidden on mock task
            r_mock = mock_isolation.validate_answer_refs(
                [{"file": "STUDY_SOLUTIONS.md", "part": "M01"}],
                task_kind="mock",
                task_id="T03",
                root=root,
                inventory_files=inv_files,
                artifact_registry=reg,
                hold_index=idx,
                candidate_revision=2,
            )
            self.assertFalse(r_mock["ok"])
            self.assertEqual(r_mock["violations"][0]["code"], "answer_refs_forbidden_on_mock")

            # Marking guide forbidden before mock released
            r_early = mock_isolation.validate_answer_refs(
                [{"file": "STUDY_MARKING_M01.md", "part": "Q1"}],
                task_kind="correction",
                task_id="T04",
                root=root,
                inventory_files=inv_files,
                artifact_registry=reg,
                hold_index=idx,
                released_mocks=set(),
                released_qids=set(),
                candidate_revision=2,
            )
            self.assertFalse(r_early["ok"])
            self.assertEqual(r_early["violations"][0]["code"], "marking_guide_before_mock")

            # Marking guide forbidden on practice even after mock released
            r_prac = mock_isolation.validate_answer_refs(
                [{"file": "STUDY_MARKING_M01.md", "part": "Q1"}],
                task_kind="practice",
                task_id="T05",
                root=root,
                inventory_files=inv_files,
                artifact_registry=reg,
                hold_index=idx,
                released_mocks={"M01"},
                released_qids={"m01-q1"},
                candidate_revision=2,
            )
            self.assertFalse(r_prac["ok"])
            self.assertEqual(r_prac["violations"][0]["code"], "marking_guide_unauthorized_kind")

            # Marking guide ALLOWED on later correction AND retry (even in answer_visibility='none'!)
            for kind in ("correction", "retry"):
                r_ok = mock_isolation.validate_answer_refs(
                    [{"file": "STUDY_MARKING_M01.md", "part": "Q1"}],
                    task_kind=kind,
                    task_id="T04",
                    root=root,
                    inventory_files=inv_files,
                    artifact_registry=reg,
                    hold_index=idx,
                    released_mocks={"M01"},
                    released_qids={"m01-q1"},
                    candidate_revision=2,
                    answer_visibility="none",
                )
                self.assertTrue(r_ok["ok"], f"{kind}: {r_ok['violations']}")

            # STUDY_SOLUTIONS.md rejected when answer_visibility == 'none'
            r_none = mock_isolation.validate_answer_refs(
                [{"file": "STUDY_SOLUTIONS.md", "part": "T01"}],
                task_kind="practice",
                task_id="T01",
                root=root,
                inventory_files=inv_files,
                artifact_registry=reg,
                hold_index=idx,
                candidate_revision=2,
                answer_visibility="none",
            )
            self.assertFalse(r_none["ok"])
            self.assertEqual(r_none["violations"][0]["code"], "solutions_disabled_ref")

    def test_cli_subcommands_support_explicit_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, _, _ = self._setup_subject(Path(tmp))
            # Write mock JSON and audit JSON outside cwd
            mock_json = Path(tmp) / "mock.json"
            mock_json.write_text(
                json.dumps(
                    {
                        "mock_id": "M01",
                        "paper_type": "newly_generated",
                        "unseen": True,
                        "source_provenance": ["notes/course.md"],
                        "target_duration_min": 45,
                        "actual_duration_min": 45,
                        "difficulty": "standard",
                        "syllabus_fit": "Ch 1",
                        "representativeness": "Original synthetic drill; not historical.",
                        "rubric": {"official": False, "constructed": True, "total_marks": 10, "items": [{"id": "Q1", "marks": 10}]},
                        "question_ids": ["m01-q1"],
                    }
                ),
                encoding="utf-8",
            )
            r1 = subprocess.run(
                [sys.executable, str(SCRIPTS / "mock_isolation.py"), "validate-mock", "--root", str(root), "--mock", str(mock_json)],
                cwd=tmp,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
            self.assertTrue(json.loads(r1.stdout)["ok"])

            audit_json = Path(tmp) / "audit.json"
            audit_json.write_text(
                json.dumps(
                    {
                        "qid": "td1-q1",
                        "findings": [
                            {
                                "provenance": "instructor_correction",
                                "verification_status": "verified",
                                "issue_category": "instructor_convention",
                                "locator": "notes/td1.md §1",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            r2 = subprocess.run(
                [sys.executable, str(SCRIPTS / "mock_isolation.py"), "validate-audit", "--root", str(root), "--audit", str(audit_json)],
                cwd=tmp,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertTrue(json.loads(r2.stdout)["ok"])

            r3 = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "mock_isolation.py"),
                    "validate-solutions",
                    "--root",
                    str(root),
                    "--depth",
                    "maximum",
                    "--visibility",
                    "none",
                ],
                cwd=tmp,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            self.assertFalse(json.loads(r3.stdout)["emit_solutions_file"])

            r4 = subprocess.run(
                [sys.executable, str(SCRIPTS / "mock_isolation.py"), "check-exposure", "--root", str(root)],
                cwd=tmp,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)
            self.assertTrue(json.loads(r4.stdout)["ok"])


class TestChecklistIntegrationD22(unittest.TestCase):
    """End-to-end checklist.py v1.2.0 wiring: answer_refs, staged artifacts, span isolation, and D22 mock/solution rules."""

    def _run_py(self, script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script), *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def _create_v12_mock_subject(
        self,
        base: Path,
        *,
        answer_visibility: str = "full",
        include_solutions_file: bool = True,
        mock_answer_refs: list[dict] | None = None,
        extra_pdf_ref: dict | None = None,
    ) -> Path:
        from scripts import schedule

        root = base / "no-exam-mock"
        (root / "notes").mkdir(parents=True)
        (root / "exams").mkdir(parents=True)
        (root / "notes" / "course.md").write_text("# Course\n\nVectors and linear maps.\n", encoding="utf-8")
        (root / "notes" / "tp1.md").write_text("# TP 1\n\nImplement matmul.\n", encoding="utf-8")
        # Synthetic 3-page PDF using minimal valid PDF bytes so inventory.py detects 3 pages (fallback check)
        pdf_path = root / "exams" / "sheet.pdf"
        pdf_path.write_bytes(
            b"%PDF-1.4\n"
            b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
            b"2 0 obj<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 >>endobj\n"
            b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>endobj\n"
            b"4 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>endobj\n"
            b"5 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>endobj\n"
            b"trailer<< /Root 1 0 R >>\n%%EOF\n"
        )
        # Generated deliverables registered in ArtifactRegistry (kept out of inventory.json)
        (root / "STUDY_MOCK_M01.md").write_text("# Mock M01\n\nTimed closed-book problem.\n", encoding="utf-8")
        (root / "STUDY_MARKING_M01.md").write_text("# Marking Guide M01\n\nRubric and secret-mock-key-99.\n", encoding="utf-8")
        if include_solutions_file:
            (root / "STUDY_SOLUTIONS.md").write_text("# Solutions\n\n## T01\n\nHint: check dimensions first.\n", encoding="utf-8")

        ep = root / ".exam-prep"
        ep.mkdir()
        profile = {
            "schema_version": "1.2.0",
            "strategy": "A",
            "execution": "autonomous",
            "timezone": "UTC",
            "solution_depth": "balanced",
            "answer_visibility": answer_visibility,
            "windows": [
                {"day_id": "D1", "window_id": "W1", "net_min": 120, "timezone": "UTC", "continuity": "confirmed"}
            ],
            "diagnostic": False,
            "topics": ["vectors", "tp"],
            "excluded": [],
            "completed": [],
            "held": ["m01-q1"],
            "aliases": {"m01-alias-q1": "m01-q1"},
            "holds": [
                {
                    "qid": "m01-q1",
                    "mock_id": "M01",
                    "sources": [
                        {"file": "STUDY_MOCK_M01.md", "role": "statement"},
                        {"file": "STUDY_MARKING_M01.md", "role": "key"},
                        {"file": "exams/sheet.pdf", "pages": [3, 3], "role": "statement"},
                    ],
                    "answer_snippets": ["secret-mock-key-99"],
                }
            ],
            "mocks": [
                {
                    "mock_id": "M01",
                    "paper_type": "newly_generated",
                    "unseen": True,
                    "source_provenance": ["notes/course.md", "notes/tp1.md"],
                    "target_duration_min": 30,
                    "actual_duration_min": 30,
                    "difficulty": "standard",
                    "syllabus_fit": "Vectors and TP1",
                    "representativeness": "Original synthetic timed drill; not historical.",
                    "rubric": {"official": False, "constructed": True, "total_marks": 10, "items": [{"id": "Q1", "marks": 10}]},
                    "question_ids": ["m01-q1"],
                    "answer_snippets": ["secret-mock-key-99"],
                }
            ],
        }
        mock_isolation.subject_state.atomic_write_json(ep / "student-profile.json", profile)

        inv = self._run_py(SCRIPTS / "inventory.py", "--root", str(root), cwd=base)
        self.assertEqual(inv.returncode, 0, inv.stderr)
        inv_doc = json.loads((ep / "inventory.json").read_text(encoding="utf-8"))
        # Confirm generated mock/marking/solutions stay out of source inventory
        for gen in ("STUDY_MOCK_M01.md", "STUDY_MARKING_M01.md", "STUDY_SOLUTIONS.md"):
            self.assertNotIn(gen, inv_doc["files"])
        # On CI runners without pdfinfo, inventory.py marks PDFs "needs page count".
        # Populate the known 3-page span of the synthetic sheet.pdf so checklist tests
        # exercise mock-isolation span checks deterministically regardless of pdfinfo.
        pdf_entry = inv_doc["files"].get("exams/sheet.pdf")
        if isinstance(pdf_entry, dict) and pdf_entry.get("status") != "indexed":
            pdf_entry["status"] = "indexed"
            pdf_entry["pages"] = 3
            pdf_entry["spans"] = [{"kind": "page", "start": 1, "end": 3}]
            mock_isolation.subject_state.atomic_write_json(ep / "inventory.json", inv_doc)

        reg = mock_isolation.subject_state.ArtifactRegistry(root)
        reg.register(artifact_id="mock-m01", kind="STUDY_MOCK_M01.md", revision=2, locator="STUDY_MOCK_M01.md", status="staged")
        reg.register(artifact_id="marking-m01", kind="STUDY_MARKING_M01.md", revision=2, locator="STUDY_MARKING_M01.md", status="staged")
        if include_solutions_file:
            reg.register(artifact_id="solutions-v2", kind="STUDY_SOLUTIONS.md", revision=2, locator="STUDY_SOLUTIONS.md", status="staged")

        t1_refs = [{"file": "notes/course.md", "part": "Sec 1"}]
        if extra_pdf_ref is not None:
            t1_refs.append(extra_pdf_ref)
        t1_answer_refs = (
            [{"file": "STUDY_SOLUTIONS.md", "part": "T01", "artifact_id": "solutions-v2"}]
            if include_solutions_file
            else []
        )
        t2_task: dict = {
            "id": "T02",
            "day": "D1",
            "window": "W1",
            "start": 25,
            "end": 55,
            "min": 30,
            "kind": "mock",
            "mock_id": "M01",
            "topics": ["vectors"],
            "needs": [],
            "action": "Attempt synthetic mock M01 closed-book.",
            "refs": [{"file": "STUDY_MOCK_M01.md", "part": "Q1", "qid": "m01-q1"}],
            "done": "Full written attempt completed within 30 min.",
            "pacing": "Spend 25 min solving and 5 min checking.",
        }
        if mock_answer_refs is not None:
            t2_task["answer_refs"] = mock_answer_refs

        tasks_doc = {
            "title": "No-Exam Mock Plan",
            "revision": 2,
            "tasks": [
                {
                    "id": "T01",
                    "day": "D1",
                    "window": "W1",
                    "start": 0,
                    "end": 25,
                    "min": 25,
                    "kind": "practice",
                    "topics": ["tp"],
                    "needs": [],
                    "action": "Practice matrix multiplication dimensions.",
                    "refs": t1_refs,
                    "answer_refs": t1_answer_refs,
                    "done": "All test shapes match.",
                    "stuck": "After 5 min, trace a 2x3 times 3x1 example.",
                },
                t2_task,
                {
                    "id": "T03",
                    "day": "D1",
                    "window": "W1",
                    "start": 55,
                    "end": 70,
                    "min": 15,
                    "kind": "correction",
                    "topics": ["vectors"],
                    "needs": ["T02"],
                    "action": "Score mock M01 using the separate marking guide.",
                    "refs": [{"file": "STUDY_MOCK_M01.md", "part": "Q1", "qid": "m01-q1"}],
                    "answer_refs": [{"file": "STUDY_MARKING_M01.md", "part": "Q1", "artifact_id": "marking-m01"}],
                    "done": "Score and lost-mark causes logged.",
                },
                {
                    "id": "T04",
                    "day": "D1",
                    "window": "W1",
                    "start": 70,
                    "end": 85,
                    "min": 15,
                    "kind": "retry",
                    "topics": ["vectors"],
                    "needs": ["T03"],
                    "action": "Blank-page retry of missed M01 step.",
                    "refs": [{"file": "STUDY_MOCK_M01.md", "part": "Q1", "qid": "m01-q1"}],
                    "answer_refs": [{"file": "STUDY_MARKING_M01.md", "part": "Q1", "artifact_id": "marking-m01"}],
                    "done": "Retry solved cleanly without hints.",
                    "stuck": "After 3 min, re-check your error note.",
                },
            ],
        }
        mock_isolation.subject_state.atomic_write_json(ep / "tasks.json", tasks_doc)
        avail = schedule.availability_from_profile(profile)
        idx_text = schedule.format_schedule_index(avail, tasks_doc["tasks"])
        (root / "STUDY_PLAN.md").write_text(f"# Plan\n\n## Schedule Index\n\n{idx_text}\n", encoding="utf-8")
        return root

    def test_checklist_renders_answer_refs_subbullet_and_accepts_disjoint_pdf_and_staged_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = self._create_v12_mock_subject(
                base,
                extra_pdf_ref={"file": "exams/sheet.pdf", "pages": [1, 2]},
            )
            res = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=base)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            report = json.loads(res.stdout)
            self.assertTrue(report["ok"])
            self.assertTrue(report.get("isolation_checked"))

            md_text = (root / "STUDY_CHECKLIST.md").read_text(encoding="utf-8")
            txt_text = (root / "STUDY_CHECKLIST_MOBILE.txt").read_text(encoding="utf-8")
            self.assertIn("  - Answers — [STUDY_SOLUTIONS.md](STUDY_SOLUTIONS.md) T01", md_text)
            self.assertIn("  - Answers — [STUDY_MARKING_M01.md](STUDY_MARKING_M01.md) Q1", md_text)
            self.assertIn("Answers — STUDY_SOLUTIONS.md T01", txt_text)
            self.assertIn("Answers — STUDY_MARKING_M01.md Q1", txt_text)

    def test_checklist_rejects_mock_answer_refs_and_overlapping_pdf_and_solutions_leaks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1. Mock task with answer_refs rejected
            r_mock_root = self._create_v12_mock_subject(
                base / "c1",
                mock_answer_refs=[{"file": "STUDY_MARKING_M01.md", "part": "Q1"}],
            )
            r1 = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(r_mock_root), cwd=base)
            self.assertNotEqual(r1.returncode, 0)
            self.assertIn("mock task must never carry answer_refs", r1.stdout)

            # 2. Overlapping PDF page ref with no qid rejected
            r_pdf_root = self._create_v12_mock_subject(
                base / "c2",
                extra_pdf_ref={"file": "exams/sheet.pdf", "pages": [2, 3]},
            )
            r2 = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(r_pdf_root), cwd=base)
            self.assertNotEqual(r2.returncode, 0)
            self.assertIn("overlaps held span", r2.stdout)

            # 3. Protected mock answer leaked into STUDY_SOLUTIONS.md rejected
            r_sol_root = self._create_v12_mock_subject(base / "c3")
            (r_sol_root / "STUDY_SOLUTIONS.md").write_text(
                "# Solutions\n\nLeaked secret-mock-key-99.\n", encoding="utf-8"
            )
            r3 = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(r_sol_root), cwd=base)
            self.assertNotEqual(r3.returncode, 0)
            self.assertIn("leaks protected answer text", r3.stdout)

            # 4. STUDY_SOLUTIONS.md present when answer_visibility == "none" rejected
            r_none_root = self._create_v12_mock_subject(
                base / "c4",
                answer_visibility="none",
                include_solutions_file=True,
            )
            r4 = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(r_none_root), cwd=base)
            self.assertNotEqual(r4.returncode, 0)
            self.assertIn("STUDY_SOLUTIONS.md", r4.stdout)

            # 5. Disabling answers cleanly (no STUDY_SOLUTIONS.md, no ordinary answer_refs) still allows post-mock marking guide
            r_ok_none = self._create_v12_mock_subject(
                base / "c5",
                answer_visibility="none",
                include_solutions_file=False,
            )
            r5 = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(r_ok_none), cwd=base)
            self.assertEqual(r5.returncode, 0, r5.stdout + r5.stderr)

            # 6. Bare held link in STUDY_PLAN.md rejected
            r_plan_root = self._create_v12_mock_subject(base / "c6")
            plan_p = r_plan_root / "STUDY_PLAN.md"
            plan_p.write_text(
                plan_p.read_text(encoding="utf-8") + "\nSee [sheet](exams/sheet.pdf).\n",
                encoding="utf-8",
            )
            r6 = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(r_plan_root), cwd=base)
            self.assertNotEqual(r6.returncode, 0)
            self.assertIn("held source", r6.stdout)

            # 7. Exposed mock matched by qid (even without task mock_id) rejected and must relabel as timed_practice
            r_exp_root = self._create_v12_mock_subject(base / "c7")
            prof_p = r_exp_root / ".exam-prep" / "student-profile.json"
            prof_d = json.loads(prof_p.read_text(encoding="utf-8"))
            prof_d["exposed_qids"] = ["m01-alias-q1"]
            prof_p.write_text(json.dumps(prof_d, indent=2), encoding="utf-8")
            tasks_p = r_exp_root / ".exam-prep" / "tasks.json"
            tasks_d = json.loads(tasks_p.read_text(encoding="utf-8"))
            tasks_d["tasks"][1].pop("mock_id", None)
            tasks_p.write_text(json.dumps(tasks_d, indent=2), encoding="utf-8")
            r7 = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(r_exp_root), cwd=base)
            self.assertNotEqual(r7.returncode, 0)
            self.assertIn("timed_practice", r7.stdout)


if __name__ == "__main__":
    unittest.main()
