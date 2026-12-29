"""Offline CI and simulated-host tests for curriculum-first analysis (Ticket #4)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import curriculum, intake, inventory, queue_manager
from tests.sim_host import FakeClock, SimulatedHost

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "no-exam-curriculum"
REPO_ROOT = Path(__file__).resolve().parent.parent


class TestCurriculumRegimeClassification(unittest.TestCase):
    def _copy_fixture(self, dest: Path) -> Path:
        for item in sorted(FIXTURE_DIR.iterdir()):
            if item.is_file():
                shutil.copy2(item, dest / item.name)
        return dest

    def test_fixture_classifies_as_course_td_tp_without_exam_queue(self) -> None:
        # Scenario B01: 1 lecture, 1 TD, 1 TP, no past papers
        with tempfile.TemporaryDirectory() as tmp:
            root = self._copy_fixture(Path(tmp))
            inv = inventory.scan_inventory(root, write=True)
            self.assertEqual(len(inv["files"]), 3)

            result = curriculum.classify_evidence_regime(
                inv, {"no_previous_exams": True}
            )
            self.assertEqual(result["regime"], "course_td_tp")
            self.assertTrue(result["is_no_exam"])
            self.assertFalse(result["exam_queue_enabled"])
            self.assertEqual(result["exam_reader_dispatches_allowed"], 0)
            self.assertEqual(result["absence_kind"], "confirmed_absence")
            self.assertFalse(result["allow_recurrence_claim"])
            self.assertFalse(result["no_exam_requests_allowed"])
            self.assertEqual(result["counts"]["courses"], 1)
            self.assertEqual(result["counts"]["tds"], 1)
            self.assertEqual(result["counts"]["tps"], 1)
            self.assertEqual(result["counts"]["exams"], 0)
            self.assertEqual(result["counts"]["corrections"], 0)

    def test_partial_curriculum_mixes_b02(self) -> None:
        # Scenario B02: course_only, course_td, course_tp, td-only, tp-only
        cases = [
            (
                "course_only",
                {"lec.md": {"source_id": "S001", "role": "course", "status": "indexed"}},
                "course_only",
                False,
                "generated",
            ),
            (
                "course_td",
                {
                    "lec.md": {"source_id": "S001", "role": "course", "status": "indexed"},
                    "td1.md": {"source_id": "S002", "role": "td", "status": "indexed"},
                },
                "course_td",
                False,
                "generated",
            ),
            (
                "course_tp",
                {
                    "lec.md": {"source_id": "S001", "role": "course", "status": "indexed"},
                    "tp1.md": {"source_id": "S002", "role": "tp", "status": "indexed"},
                },
                "course_tp",
                False,
                None,
            ),
            (
                "td_only",
                {"td1.md": {"source_id": "S001", "role": "td", "status": "indexed"}},
                "td_or_tp_only",
                True,
                None,
            ),
            (
                "tp_only",
                {"tp1.md": {"source_id": "S001", "role": "tp", "status": "indexed"}},
                "td_or_tp_only",
                True,
                None,
            ),
        ]
        for name, files, expected_regime, expect_theory_gap, expected_q_label in cases:
            with self.subTest(mix=name):
                res = curriculum.classify_evidence_regime(
                    {"files": files}, {"no_previous_exams": True}
                )
                self.assertEqual(res["regime"], expected_regime)
                self.assertTrue(res["is_no_exam"])
                self.assertFalse(res["exam_queue_enabled"])
                self.assertEqual(res["exam_reader_dispatches_allowed"], 0)
                self.assertFalse(res["allow_recurrence_claim"])
                if expect_theory_gap:
                    self.assertTrue(res["theory_gaps"])
                    self.assertFalse(res["label_rules"]["claim_full_syllabus"])
                else:
                    self.assertEqual(res["theory_gaps"], [])
                if expected_regime == "course_tp":
                    self.assertTrue(res["label_rules"]["distinguish_written_from_practical"])
                if expected_q_label is not None:
                    self.assertEqual(res["label_rules"]["original_questions_label"], expected_q_label)

    def test_exams_only_and_corrections_only_b03(self) -> None:
        # Scenario B03: exams without course files, and detached corrections without statements
        exams_inv = {
            "files": {
                "exam-2023.pdf": {"source_id": "S001", "role": "exam", "status": "indexed", "year": 2023},
                "exam-2024.pdf": {"source_id": "S002", "role": "exam", "status": "indexed", "year": 2024},
            }
        }
        exams_res = curriculum.classify_evidence_regime(exams_inv)
        self.assertEqual(exams_res["regime"], "exams_only")
        self.assertFalse(exams_res["is_no_exam"])
        self.assertTrue(exams_res["exam_queue_enabled"])
        self.assertTrue(exams_res["allow_recurrence_claim"])
        self.assertEqual(exams_res["counts"]["eligible_sittings"], 2)
        self.assertTrue(exams_res["theory_gaps"])
        self.assertEqual(exams_res["scope_status"], "provisional_evidence_map")

        corr_inv = {
            "files": {
                "correction-final.pdf": {"source_id": "S001", "role": "correction", "status": "indexed"},
            }
        }
        corr_res = curriculum.classify_evidence_regime(corr_inv)
        self.assertEqual(corr_res["regime"], "corrections_only")
        self.assertFalse(corr_res["is_no_exam"])
        self.assertTrue(corr_res["exam_queue_enabled"])
        self.assertFalse(corr_res["allow_recurrence_claim"])
        self.assertTrue(corr_res["label_rules"]["inferred_prompts"])
        self.assertFalse(corr_res["label_rules"]["count_correction_as_assessment"])
        self.assertFalse(corr_res["label_rules"]["original_question_known"])

    def test_unusable_excluded_no_sources_and_conflicting_editions_b04(self) -> None:
        # Scenario B04: no usable files
        empty_res = curriculum.classify_evidence_regime(
            {"files": {}}, {"subject": "Linear Algebra", "study_minutes": 180, "goals": "pass"}
        )
        self.assertEqual(empty_res["regime"], "no_usable_sources")
        self.assertTrue(empty_res["is_no_exam"])
        self.assertFalse(empty_res["exam_queue_enabled"])
        self.assertEqual(empty_res["exam_reader_dispatches_allowed"], 0)
        self.assertTrue(empty_res["generic_schedule_allowed"])
        self.assertTrue(empty_res["label_rules"]["no_fabricated_evidence"])

        missing_res = curriculum.classify_evidence_regime({"files": {}}, {})
        self.assertEqual(missing_res["regime"], "no_usable_sources")
        self.assertFalse(missing_res["generic_schedule_allowed"])
        self.assertIn("subject", missing_res["missing_inputs"])
        self.assertIn("study_time", missing_res["missing_inputs"])

        # Only unreadable course file -> still no_usable_sources, no false coverage
        locked_course = {
            "files": {
                "lecture-locked.pdf": {"source_id": "S001", "role": "course", "status": "locked"},
            }
        }
        locked_course_res = curriculum.classify_evidence_regime(locked_course)
        self.assertEqual(locked_course_res["regime"], "no_usable_sources")
        self.assertEqual(len(locked_course_res["unusable_sources"]), 1)
        self.assertEqual(locked_course_res["unusable_sources"][0]["category"], "locked")

        # Papers exist but are unreadable or excluded -> papers_unusable_or_excluded
        unusable_papers_inv = {
            "files": {
                "lecture-01.md": {"source_id": "S001", "role": "course", "status": "indexed"},
                "td-01.md": {"source_id": "S002", "role": "td", "status": "indexed"},
                "exam-scan.pdf": {"source_id": "S003", "role": "exam", "status": "unreadable"},
                "exam-old.pdf": {"source_id": "S004", "role": "exam", "status": "indexed"},
            }
        }
        unusable_res = curriculum.classify_evidence_regime(
            unusable_papers_inv,
            {
                "excluded_sources": ["S004"],
                "excluded_reasons": {"S004": "old syllabus excluded by instructor"},
            },
        )
        self.assertEqual(unusable_res["regime"], "papers_unusable_or_excluded")
        self.assertTrue(unusable_res["is_no_exam"])
        self.assertFalse(unusable_res["exam_queue_enabled"])
        self.assertEqual(unusable_res["exam_reader_dispatches_allowed"], 0)
        self.assertEqual(unusable_res["curriculum_fallback"], "course_td")
        self.assertEqual(unusable_res["absence_kind"], "unavailable_evidence")
        self.assertEqual(len(unusable_res["unusable_papers"]), 2)
        reasons = {p["source_id"]: p["reason"] for p in unusable_res["unusable_papers"]}
        self.assertIn("unreadable", reasons["S003"])
        self.assertIn("old syllabus", reasons["S004"])

        # Conflicting course editions
        edition_inv = {
            "files": {
                "course-2023.md": {"source_id": "S001", "role": "course", "status": "indexed", "edition": "2023"},
                "course-2026.md": {"source_id": "S002", "role": "course", "status": "indexed", "edition": "2026"},
                "td-2023.md": {"source_id": "S003", "role": "td", "status": "indexed", "edition": "2023"},
            }
        }
        ed_res = curriculum.classify_evidence_regime(
            edition_inv,
            {"confirmed_edition": "2026"},
        )
        self.assertEqual(ed_res["regime"], "conflicting_editions")
        self.assertEqual(ed_res["edition_summary"]["confirmed_edition"], "2026")
        self.assertEqual(ed_res["edition_summary"]["current_sources"], ["S002"])
        self.assertEqual(sorted(ed_res["edition_summary"]["legacy_sources"]), ["S001", "S003"])

    def test_single_paper_with_second_scan_b05(self) -> None:
        # Scenario B05: 1 relevant exam and a second scan of the same sitting
        inv_byte_dup = {
            "files": {
                "exam-2025.pdf": {"source_id": "S001", "role": "exam", "status": "indexed", "year": 2025},
                "exam-2025-copy.pdf": {
                    "source_id": "S002",
                    "role": "exam",
                    "status": "indexed",
                    "duplicate_of": "exam-2025.pdf",
                },
            }
        }
        res_dup = curriculum.classify_evidence_regime(inv_byte_dup)
        self.assertEqual(res_dup["regime"], "single_paper")
        self.assertEqual(res_dup["counts"]["eligible_sittings"], 1)
        self.assertEqual(res_dup["counts"]["duplicate_files"], 1)
        self.assertFalse(res_dup["allow_recurrence_claim"])
        self.assertTrue(res_dup["preserve_only_teaching_example"])
        self.assertTrue(res_dup["exam_queue_enabled"])

        # Distinct bytes but declared as second scan of the same sitting
        inv_rescan = {
            "files": {
                "course-01.md": {"source_id": "S001", "role": "course", "status": "indexed"},
                "exam-2025-a.pdf": {"source_id": "S002", "role": "exam", "status": "indexed", "year": 2025, "marks": 20},
                "exam-2025-b.pdf": {"source_id": "S003", "role": "exam", "status": "indexed", "year": 2025, "marks": 20},
            }
        }
        res_scan = curriculum.classify_evidence_regime(
            inv_rescan,
            {"sitting_groups": {"S002": "SIT-2025", "S003": "SIT-2025"}},
        )
        self.assertEqual(res_scan["regime"], "single_paper")
        self.assertEqual(res_scan["counts"]["eligible_sittings"], 1)
        self.assertEqual(res_scan["eligible_sittings"][0]["sitting_id"], "SIT-2025")
        self.assertEqual(sorted(res_scan["eligible_sittings"][0]["member_source_ids"]), ["S002", "S003"])
        self.assertFalse(res_scan["allow_recurrence_claim"])
        self.assertTrue(res_scan["preserve_only_teaching_example"])
        self.assertTrue(any("single observation" in w.lower() for w in res_scan["warnings"]))

    def test_mixed_archive_with_two_sittings_and_curriculum(self) -> None:
        inv = {
            "files": {
                "lecture.md": {"source_id": "S001", "role": "course", "status": "indexed"},
                "exam-2024.pdf": {"source_id": "S002", "role": "exam", "status": "indexed", "year": 2024},
                "exam-2025.pdf": {"source_id": "S003", "role": "exam", "status": "indexed", "year": 2025},
            }
        }
        res = curriculum.classify_evidence_regime(inv)
        self.assertEqual(res["regime"], "mixed")
        self.assertFalse(res["is_no_exam"])
        self.assertTrue(res["exam_queue_enabled"])
        self.assertTrue(res["allow_recurrence_claim"])
        self.assertEqual(res["counts"]["eligible_sittings"], 2)


class TestBuildCourseMap(unittest.TestCase):
    def _copy_fixture(self, dest: Path) -> Path:
        for item in sorted(FIXTURE_DIR.iterdir()):
            if item.is_file():
                shutil.copy2(item, dest / item.name)
        return dest

    def test_builds_course_map_with_full_tp_schema_from_fixture_b01(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._copy_fixture(Path(tmp))
            cmap = curriculum.build_course_map(
                root,
                courses=["lecture-01-matrix-multiplication.md"],
                tds=["td-01-matrix-multiplication.md"],
                tps=["tp-01-matrix-multiplication.md"],
                exclusions=[{"target": "eigenvalues", "reason": "deferred to next unit"}],
                announcements=[{"text": "Focus on inner dimension match and mismatch diagnosis", "topic_ids": ["TOP01"], "emphasis": "high"}],
                write=True,
            )
            self.assertFalse(cmap["untrusted_content_executed"])
            self.assertTrue(cmap["prerequisite_validation"]["valid"])
            self.assertTrue((root / ".exam-prep" / "course-map.json").is_file())

            # Topics with section/line locators (never invented page numbers)
            by_id = {t["topic_id"]: t for t in cmap["topics"]}
            self.assertIn("TOP01", by_id)
            self.assertIn("TOP02", by_id)
            self.assertIn("TOP03", by_id)
            self.assertEqual(by_id["TOP01"]["prerequisites"], [])
            self.assertIn("TOP01", by_id["TOP02"]["prerequisites"])
            self.assertIn("TOP02", by_id["TOP03"]["prerequisites"])
            self.assertEqual(by_id["TOP01"]["span"]["kind"], "section")
            self.assertNotIn("page", by_id["TOP01"]["span"])
            self.assertTrue(by_id["TOP01"]["emphasized"])

            # Learning outcomes, terminology, worked vs unsolved, methods
            self.assertGreaterEqual(len(cmap["learning_outcomes"]), 4)
            terms = {item["term"].lower() for item in cmap["terminology"]}
            self.assertIn("inner dimension match", terms)
            self.assertIn("row-by-column dot product", terms)
            self.assertGreaterEqual(len(cmap["worked_examples"]), 1)
            self.assertGreaterEqual(len(cmap["unsolved_examples"]), 1)
            self.assertTrue(any("row-by-column dot product" in m.lower() for m in cmap["required_methods"]))

            # TD/TP links, exclusions, announcements, uncertainty, rubrics
            self.assertGreaterEqual(len(cmap["tds"]), 4)
            self.assertTrue(cmap["td_tp_links"])
            self.assertTrue(by_id["TOP02"]["td_links"])
            self.assertTrue(by_id["TOP02"]["tp_links"])
            excl_targets = [e["target"].lower() for e in cmap["exclusions"]]
            self.assertTrue(any("eigenvalues" in t for t in excl_targets))
            self.assertTrue(any("matrix inversion" in t for t in excl_targets))
            self.assertEqual(len(cmap["announcements"]), 1)
            self.assertTrue(cmap["uncertainty"])
            self.assertTrue(cmap["rubrics"])

            # Full TP schema
            self.assertEqual(len(cmap["tps"]), 1)
            tp = cmap["tps"][0]
            for field in curriculum.TP_REQUIRED_FIELDS:
                self.assertIn(field, tp, f"Missing TP field: {field}")
            self.assertTrue(tp["equipment"])
            self.assertTrue(tp["setup"])
            self.assertTrue(tp["procedure"])
            self.assertTrue(tp["expected_artifact"])
            self.assertTrue(tp["success_criteria"])
            self.assertTrue(tp["failure_modes"])
            self.assertTrue(tp["substitutes"])
            self.assertEqual(tp["cleanup_min"], 5)
            self.assertEqual(tp["preparation_min"], 10)

    def test_tp_unavailable_equipment_and_short_window_b08(self) -> None:
        # Scenario B08: equipment unavailable + short study window
        with tempfile.TemporaryDirectory() as tmp:
            root = self._copy_fixture(Path(tmp))
            cmap = curriculum.build_course_map(
                root,
                courses=["lecture-01-matrix-multiplication.md"],
                tds=[],
                tps=["tp-01-matrix-multiplication.md"],
                exclusions=[],
                announcements=[],
                declarations={"equipment_available": False, "study_minutes": 12},
            )
            tp = cmap["tps"][0]
            self.assertFalse(tp["equipment_available"])
            self.assertFalse(tp["hands_on_verified"])
            self.assertIn("paper-trace substitute", tp["active_substitute"]["label"].lower())
            self.assertTrue(tp["active_substitute"]["limitations"])
            self.assertTrue(tp["untested_practical_steps"])
            self.assertTrue(any("untested practical step" in s.lower() for s in tp["untested_practical_steps"]))
            self.assertEqual(tp["preparation_min"], 10)
            self.assertEqual(tp["cleanup_min"], 5)
            self.assertFalse(tp["window_feasible"])
            self.assertTrue(tp["budget_warning"])

    def test_td_only_flags_theory_gaps_and_rejects_bad_prereqs_and_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._copy_fixture(Path(tmp))
            td_only = curriculum.build_course_map(
                root,
                courses=[],
                tds=["td-01-matrix-multiplication.md"],
                tps=[],
                exclusions=[],
                announcements=[],
            )
            self.assertTrue(td_only["theory_gaps"])

            # Reject cyclic prerequisites in structured input
            cyclic_course = {
                "source_id": "S001",
                "locator": "lecture-01-matrix-multiplication.md",
                "topics": [
                    {"topic_id": "TOP01", "title": "A", "prerequisites": ["TOP02"]},
                    {"topic_id": "TOP02", "title": "B", "prerequisites": ["TOP01"]},
                ],
            }
            with self.assertRaises(ValueError):
                curriculum.build_course_map(root, [cyclic_course], [], [], [], [])

            # Reject path traversal outside root
            with self.assertRaises(ValueError):
                curriculum.build_course_map(root, ["../secret.md"], [], [], [], [])


class TestDeriveCurriculumPriorities(unittest.TestCase):
    def _copy_fixture(self, dest: Path) -> Path:
        for item in sorted(FIXTURE_DIR.iterdir()):
            if item.is_file():
                shutil.copy2(item, dest / item.name)
        return dest

    def test_ranks_skills_from_curriculum_evidence_with_unavailable_history_b01(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._copy_fixture(Path(tmp))
            inv = inventory.scan_inventory(root, write=True)
            regime = curriculum.classify_evidence_regime(inv, {"no_previous_exams": True})
            cmap = curriculum.build_course_map(
                root,
                courses=["lecture-01-matrix-multiplication.md"],
                tds=["td-01-matrix-multiplication.md"],
                tps=["tp-01-matrix-multiplication.md"],
                exclusions=[{"target": "eigenvalues", "reason": "excluded by syllabus"}],
                announcements=[{"text": "Dimension mismatch will be checked carefully", "topic_ids": ["TOP01"], "emphasis": "high"}],
            )
            # Add an explicitly excluded topic to verify it stays out of ranked priorities
            cmap["topics"].append({
                "topic_id": "TOP99",
                "title": "Eigenvalues",
                "source_id": "S001",
                "locator": "lecture-01-matrix-multiplication.md",
                "span": {"kind": "section", "start": 30, "end": 34},
                "prerequisites": [],
                "terminology": [],
                "worked_examples": [],
                "unsolved_examples": [],
                "required_methods": [],
                "emphasized": False,
                "emphasis_reasons": [],
                "td_links": [],
                "tp_links": [],
                "excluded": True,
                "exclusion_reason": "excluded by syllabus",
                "uncertainty": [],
                "edition": None,
            })

            result = curriculum.derive_curriculum_priorities(
                cmap,
                regime,
                profile={"level": "beginner", "exam_format": "mixed", "weak_topics": ["TOP02"]},
            )
            # Top-level historical measures must all be "unavailable" (never 0)
            hist = result["historical_measures"]
            for key in (
                "exam_frequency",
                "mark_distribution",
                "grade_distribution",
                "historical_rubric",
                "exam_years",
                "instructor_history",
            ):
                self.assertEqual(hist[key], "unavailable")

            # Evidence categories actually used are disclosed to the student
            used = set(result["evidence_used"])
            self.assertIn("learning_outcomes", used)
            self.assertIn("emphasized_sections", used)
            self.assertIn("td_repetitions", used)
            self.assertIn("tp_deliverables", used)
            self.assertIn("supplied_rubrics", used)
            self.assertIn("announcements", used)
            self.assertIn("curriculum", result["evidence_disclosure"].lower())
            self.assertIn("unavailable", result["evidence_disclosure"].lower())

            # Ranked items never include excluded TOP99 and never use 0 for historical measures
            ranked_ids = [item["topic_id"] for item in result["priorities"]]
            self.assertIn("TOP01", ranked_ids)
            self.assertIn("TOP02", ranked_ids)
            self.assertIn("TOP03", ranked_ids)
            self.assertNotIn("TOP99", ranked_ids)
            self.assertTrue(any(e["topic_id"] == "TOP99" for e in result["excluded_or_omitted"]))

            top02 = next(item for item in result["priorities"] if item["topic_id"] == "TOP02")
            self.assertIn(top02["tier"], {"core", "high"})
            self.assertEqual(top02["historical_measures"]["exam_frequency"], "unavailable")
            self.assertNotEqual(top02["historical_measures"]["exam_frequency"], 0)
            self.assertEqual(top02["curriculum_evidence"]["td_repetition_scope"], "curriculum_only")
            self.assertGreaterEqual(top02["curriculum_evidence"]["td_repetitions"], 2)
            self.assertTrue(top02["evidence_links"])

            # Practical gate derived from TP
            self.assertEqual(len(result["practical_gates"]), 1)
            gate = result["practical_gates"][0]
            self.assertEqual(gate["tp_id"], "TP01")
            self.assertTrue(gate["success_criteria"])
            self.assertEqual(gate["cleanup_min"], 5)

            # Sequence includes a labeled synthetic timed variation
            self.assertTrue(any(step.get("synthetic") and step.get("origin") == "generated" for step in result["recommended_sequence"]))

    def test_empty_course_map_and_zero_budget_never_divide_by_zero(self) -> None:
        empty_map = curriculum.build_course_map(Path(tempfile.gettempdir()), [], [], [], [], [])
        res = curriculum.derive_curriculum_priorities(
            empty_map,
            "no_usable_sources",
            profile={"study_minutes": 0},
        )
        self.assertEqual(res["priorities"], [])
        self.assertEqual(res["historical_measures"]["exam_frequency"], "unavailable")
        self.assertEqual(res["practical_gates"], [])


class TestValidateNoExamInvariants(unittest.TestCase):
    def _clean_synthesis(self) -> dict[str, object]:
        return {
            "regime": "course_td_tp",
            "historical_measures": {
                "exam_frequency": "unavailable",
                "mark_distribution": "unavailable",
                "grade_distribution": "unavailable",
                "historical_rubric": "unavailable",
                "exam_years": "unavailable",
                "instructor_history": "unavailable",
            },
            "priorities": [
                {
                    "topic_id": "TOP01",
                    "historical_measures": {
                        "exam_frequency": "unavailable",
                        "mark_distribution": "unavailable",
                        "grade_distribution": "unavailable",
                        "historical_rubric": "unavailable",
                        "exam_years": "unavailable",
                        "instructor_history": "unavailable",
                    },
                }
            ],
        }

    def test_valid_no_exam_run_allows_material_readers_and_rejects_solution_specialist(self) -> None:
        state = {
            "dispatches": [
                {"attempt_id": "att-course-1", "role": "course_reader"},
                {"attempt_id": "att-tdtp-1", "role": "td_tp_reader"},
                {"attempt_id": "att-plan-1", "role": "planner"},
                {"attempt_id": "att-rev-1", "role": "reviewer"},
            ]
        }
        queue_state = {
            "batches": [
                {"batch_id": "B01", "role": "course_reader", "retries": 0},
                {"batch_id": "B02", "role": "td_tp_reader", "retries": 0},
            ],
            "effective_cap": 2,
            "peak_concurrency": 2,
            "retry_limit": 0,
        }
        timers = [
            {"timer_id": "tm-course-1", "role": "course_reader", "idle_s": 180, "hard_s": 480},
            {"timer_id": "tm-tdtp-1", "role": "td_tp_reader", "idle_s": 180, "hard_s": 480},
        ]
        plan_text = (
            "No past exams were supplied for this subject.\n"
            "Historical exam frequency, grade distribution, and historical rubric are unavailable.\n"
            "Zero exam readers were dispatched. Never ask this student to supply past papers.\n"
            "Priorities are derived from lecture objectives, TD repetitions, and TP deliverables.\n"
        )
        res = curriculum.validate_no_exam_invariants(
            state, queue_state, timers, self._clean_synthesis(), plan_text
        )
        self.assertTrue(res["ok"], f"Unexpected violations: {res['violations']}")
        self.assertEqual(res["violations"], [])

        # Retired solution_specialist role must be rejected in state, queue, and timers.
        bad = curriculum.validate_no_exam_invariants(
            {"dispatches": [{"attempt_id": "att-sol-1", "role": "solution_specialist"}]},
            {"batches": [{"batch_id": "B01", "role": "solution_specialist"}]},
            [{"timer_id": "tm-sol-1", "role": "solution_specialist"}],
            self._clean_synthesis(),
            plan_text,
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(sum(1 for v in bad["violations"] if v["code"] == "retired_worker_role"), 3)

    def test_rejects_exam_dispatches_timers_and_absent_reader_refs(self) -> None:
        res_dispatch = curriculum.validate_no_exam_invariants(
            {"dispatches": [{"attempt_id": "a1", "role": "exam_reader"}]},
            {"batches": [{"batch_id": "b1", "role": "difficult_scan"}]},
            [{"timer_id": "t1", "role": "exam_reader"}],
            self._clean_synthesis(),
            "Waiting on exam_reader before finalizing priorities.",
        )
        self.assertFalse(res_dispatch["ok"])
        codes = {v["code"] for v in res_dispatch["violations"]}
        self.assertIn("exam_reader_dispatch", codes)
        self.assertIn("exam_reader_timer", codes)
        self.assertIn("absent_exam_reader_reference", codes)

        res_dep = curriculum.validate_no_exam_invariants(
            {},
            {"batches": [{"batch_id": "b-td", "role": "td_tp_reader", "depends_on_role": "exam_reader"}]},
            [],
            self._clean_synthesis(),
            "",
        )
        self.assertFalse(res_dep["ok"])
        self.assertIn("absent_exam_reader_reference", {v["code"] for v in res_dep["violations"]})

    def test_rejects_invented_history_zero_values_div_zero_and_past_paper_requests(self) -> None:
        bad_cases = [
            (
                "zero_frequency",
                {**self._clean_synthesis(), "historical_measures": {**self._clean_synthesis()["historical_measures"], "exam_frequency": 0}},
                "",
                "zero_historical_measure",
            ),
            (
                "invented_years",
                {**self._clean_synthesis(), "exam_years": [2023, 2024]},
                "",
                "invented_historical_data",
            ),
            (
                "invented_instructor",
                {**self._clean_synthesis(), "instructor_history": "Prof. Example"},
                "",
                "invented_historical_data",
            ),
            (
                "nan_artifact",
                {**self._clean_synthesis(), "ratio": float("nan")},
                "",
                "division_by_zero",
            ),
            (
                "plan_frequency",
                self._clean_synthesis(),
                "This topic appears in 3 of 5 past exams (60% of past exams).",
                "invented_historical_data",
            ),
            (
                "plan_year_and_instructor",
                self._clean_synthesis(),
                "Based on the 2024 final exam and past instructor: Dr. Alpha.",
                "invented_historical_data",
            ),
            (
                "plan_grade_distribution_and_rubric",
                self._clean_synthesis(),
                "Grade distribution: A: 20%, B: 50%. Historical rubric: 8 pts proof.",
                "invented_historical_data",
            ),
            (
                "plan_div_zero",
                self._clean_synthesis(),
                "Average frequency: 0/0 (ZeroDivisionError).",
                "division_by_zero",
            ),
            (
                "plan_followup_request",
                self._clean_synthesis(),
                "Please upload your past exams when available to refine this plan.",
                "past_paper_request",
            ),
        ]
        for label, synth, text, expected_code in bad_cases:
            with self.subTest(case=label):
                res = curriculum.validate_no_exam_invariants({}, {}, [], synth, text)
                self.assertFalse(res["ok"])
                self.assertIn(expected_code, {v["code"] for v in res["violations"]})

        with self.assertRaises(curriculum.NoExamInvariantError) as ctx:
            curriculum.validate_no_exam_invariants(
                {}, {}, [], {}, "Please send past papers later.", raise_on_error=True
            )
        self.assertTrue(ctx.exception.violations)

        # Line containing "never" elsewhere still catches a real past-paper request
        tricky = curriculum.validate_no_exam_invariants(
            {},
            {},
            [],
            self._clean_synthesis(),
            "We never guessed scores, so please upload your past exams to refine this plan.",
        )
        self.assertFalse(tricky["ok"])
        self.assertIn("past_paper_request", {v["code"] for v in tricky["violations"]})


class TestNoExamHostAndCLI(unittest.TestCase):
    def _copy_fixture(self, dest: Path) -> Path:
        for item in sorted(FIXTURE_DIR.iterdir()):
            if item.is_file():
                shutil.copy2(item, dest / item.name)
        return dest

    def _capabilities(self, *, concurrency_cap: int = 3) -> dict[str, object]:
        return {
            "concurrency_cap": concurrency_cap,
            "delivery_mode": "event_driven",
            "cancellation_mode": "supported",
            "session_inheritance": "guaranteed_with_effort",
            "main_agent": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
            "providers": [
                {
                    "provider": "alpha",
                    "model_id": "alpha-core",
                    "display_name": "Alpha Core",
                    "supported_efforts": ["low", "medium", "high"],
                    "vision": True,
                    "cost_tier": "medium",
                    "available": True,
                },
                {
                    "provider": "alpha",
                    "model_id": "alpha-deep",
                    "display_name": "Alpha Deep",
                    "supported_efforts": ["medium", "high"],
                    "vision": True,
                    "cost_tier": "high",
                    "available": True,
                },
            ],
        }

    def test_end_to_end_b01_no_exam_fixture_with_intake_and_sim_host(self) -> None:
        # Scenario B01 end-to-end with intake + simulated host
        with tempfile.TemporaryDirectory() as tmp:
            root = self._copy_fixture(Path(tmp))
            inv = inventory.scan_inventory(root, write=True)
            regime = curriculum.classify_evidence_regime(inv, {"no_previous_exams": True})
            self.assertEqual(regime["regime"], "course_td_tp")

            caps = self._capabilities(concurrency_cap=5)
            form = intake.build_intake_form(
                profile={"subject": "Linear Algebra", "no_previous_exams": True},
                inventory=inv,
                capabilities=caps,
            )
            keys = {q["key"] for q in form["questions"]}
            self.assertNotIn("role_exam_reader", keys)
            self.assertNotIn("role_difficult_scan", keys)
            self.assertNotIn("role_solution_specialist", keys)
            self.assertIn("role_assignments", keys)
            table_roles = {row["role"] for row in form["role_assignment_table"]}
            self.assertIn("course_reader", table_roles)
            self.assertIn("td_tp_reader", table_roles)
            self.assertNotIn("exam_reader", table_roles)
            self.assertNotIn("difficult_scan", table_roles)

            cmap = curriculum.build_course_map(
                root,
                courses=["lecture-01-matrix-multiplication.md"],
                tds=["td-01-matrix-multiplication.md"],
                tps=["tp-01-matrix-multiplication.md"],
                exclusions=[],
                announcements=[{"text": "Explain dimension mismatches clearly", "topic_ids": ["TOP01"], "emphasis": "high"}],
                write=True,
            )
            priorities = curriculum.derive_curriculum_priorities(
                cmap, regime, profile={"level": "beginner", "exam_format": "mixed"}
            )
            self.assertEqual(len(priorities["practical_gates"]), 1)

            clock = FakeClock()
            host = SimulatedHost(caps, clock=clock)
            host.spawn(
                "att-planner-1",
                role="planner",
                provider="alpha",
                model_id="alpha-core",
                effort="medium",
                batch_id="PLAN-1",
                idempotency_key="plan-1",
            )
            host.complete("att-planner-1", {"draft": "ok"}, delay=5.0)
            clock.advance(5.0)
            host.poll_events()

            host.spawn(
                "att-reviewer-1",
                role="reviewer",
                provider="alpha",
                model_id="alpha-deep",
                effort="high",
                batch_id="REV-1",
                idempotency_key="rev-1",
            )
            host.complete("att-reviewer-1", {"review": "clean"}, delay=3.0)
            clock.advance(3.0)
            host.poll_events()

            snap = host.snapshot()
            plan_text = (
                "No past exams were supplied. Priorities use lecture objectives, TD repetitions, and TP deliverables.\n"
                "Historical exam frequency is unavailable. Practical gate TP01 requires a dimension mismatch test.\n"
            )
            check = curriculum.validate_no_exam_invariants(
                {"dispatches": snap["dispatches"]},
                {"batches": [], "effective_cap": 5, "peak_concurrency": snap["peak_concurrency"]},
                [],
                priorities,
                plan_text,
            )
            self.assertTrue(check["ok"], f"Violations: {check['violations']}")
            self.assertEqual(snap["dispatch_count"], 2)

    def test_no_exam_material_workers_respect_cap_and_skip_exam_readers(self) -> None:
        # No-exam material readers run through queue_manager with worker limit 1 and zero exam dispatches
        with tempfile.TemporaryDirectory() as tmp:
            root = self._copy_fixture(Path(tmp))
            cmap = curriculum.build_course_map(
                root,
                courses=["lecture-01-matrix-multiplication.md"],
                tds=["td-01-matrix-multiplication.md"],
                tps=["tp-01-matrix-multiplication.md"],
                exclusions=[],
                announcements=[],
            )
            items = [
                {"id": "c1", "locator": "lecture-01-matrix-multiplication.md", "pages": 2, "content_class": "text", "role": "course"},
                {"id": "td1", "locator": "td-01-matrix-multiplication.md", "pages": 2, "content_class": "text", "role": "td"},
                {"id": "tp1", "locator": "tp-01-matrix-multiplication.md", "pages": 2, "content_class": "text", "role": "tp"},
                {"id": "ignored_ex", "locator": "exam-ignored.pdf", "pages": 2, "content_class": "text", "role": "exam"},
            ]
            batches = queue_manager.plan_batches(items, has_exams=False)
            self.assertEqual(sorted(b["role"] for b in batches), ["course_reader", "td_tp_reader", "td_tp_reader"])
            queue = queue_manager.DispatchQueue(root, batches=batches, student_limit=1, host_capacity=3, has_exams=False)
            self.assertEqual(queue.effective_cap, 1)

            clock = FakeClock()
            caps = self._capabilities(concurrency_cap=3)
            host = SimulatedHost(caps, clock=clock)
            timers: list[dict[str, object]] = []
            gaps: list[dict[str, str]] = []

            dispatched = queue.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"],
                    role=c["role"],
                    provider="alpha",
                    model_id="alpha-deep",
                    effort="high",
                    batch_id=c["batch_id"],
                    idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )
            self.assertEqual(len(dispatched), 1)
            timers.append({"timer_id": f"tm-{dispatched[0]['batch_id']}", "role": dispatched[0]["role"]})
            clock.advance(2.0)
            host.fail(dispatched[0]["attempt_id"], reason="simulated read failure", delay=0.0)
            for ev in host.poll_events():
                if ev.event_type == "failed":
                    queue.on_terminal_event(ev, now=clock.now)
                    gaps.append({"batch_id": dispatched[0]["batch_id"], "reason": "retry_limit_exhausted"})

            second = queue.dispatch_available(
                spawn_fn=lambda c: host.spawn(
                    c["attempt_id"],
                    role=c["role"],
                    provider="alpha",
                    model_id="alpha-deep",
                    effort="high",
                    batch_id=c["batch_id"],
                    idempotency_key=c["idempotency_key"],
                ),
                now=clock.now,
            )
            self.assertEqual(len(second), 1)
            timers.append({"timer_id": f"tm-{second[0]['batch_id']}", "role": second[0]["role"]})
            clock.advance(2.0)
            host.complete(second[0]["attempt_id"], result={"ok": True}, delay=0.0)
            for ev in host.poll_events():
                if ev.event_type == "completed":
                    queue.on_terminal_event(ev, now=clock.now)

            snap = host.snapshot()
            self.assertEqual(snap["peak_concurrency"], 1)
            self.assertEqual(len(gaps), 1)
            self.assertTrue({d["role"] for d in snap["dispatches"]}.issubset({"course_reader", "td_tp_reader"}))
            self.assertEqual(queue.report()["exam_worker_dispatches"], 0)

            synth = curriculum.derive_curriculum_priorities(cmap, "course_td_tp", {})
            check = curriculum.validate_no_exam_invariants(
                {"dispatches": snap["dispatches"]},
                {
                    "batches": list(queue.batches.values()),
                    "effective_cap": queue.effective_cap,
                    "peak_concurrency": snap["peak_concurrency"],
                    "retry_limit": 0,
                },
                timers,
                synth,
                "No-exam material run completed with 1 gap and zero exam readers.",
            )
            self.assertTrue(check["ok"], f"Violations: {check['violations']}")

    def test_cli_subcommands_root_resolution_and_safety(self) -> None:
        script = REPO_ROOT / "scripts" / "curriculum.py"
        with tempfile.TemporaryDirectory() as tmp:
            root = self._copy_fixture(Path(tmp))
            inventory.scan_inventory(root, write=True)
            sub = root / "subdir"
            sub.mkdir()

            # Classify from subdirectory with --root
            p_cls = subprocess.run(
                [sys.executable, str(script), "classify", "--root", str(root), "--json"],
                cwd=sub,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            cls_doc = json.loads(p_cls.stdout)
            self.assertTrue(cls_doc["ok"])
            self.assertEqual(cls_doc["regime"], "course_td_tp")

            # Map + write .exam-prep/course-map.json
            p_map = subprocess.run(
                [sys.executable, str(script), "map", "--root", str(root), "--json"],
                cwd=sub,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            map_doc = json.loads(p_map.stdout)
            self.assertTrue(map_doc["ok"])
            self.assertTrue((root / ".exam-prep" / "course-map.json").is_file())

            # Prioritize
            p_pri = subprocess.run(
                [sys.executable, str(script), "prioritize", "--root", str(root), "--json"],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            pri_doc = json.loads(p_pri.stdout)
            self.assertTrue(pri_doc["ok"])
            self.assertEqual(pri_doc["historical_measures"]["exam_frequency"], "unavailable")
            self.assertTrue((root / ".exam-prep" / "curriculum-priorities.json").is_file())

            # Reconcile CLI subcommand writes course-map.json from material chunks
            chunks_file = root / "chunks.json"
            chunks_file.write_text(
                json.dumps([
                    {
                        "chunk_id": "c1",
                        "attempt_id": "a1",
                        "topics": [{"topic_id": "TOP01", "title": "Matrices", "locator": "lecture-01-matrix-multiplication.md", "span": {"kind": "section", "start": 1, "end": 5}}],
                    }
                ]),
                encoding="utf-8",
            )
            p_rec = subprocess.run(
                [
                    sys.executable, str(script), "reconcile",
                    "--root", str(root),
                    "--chunks", str(chunks_file),
                    "--no-write",
                    "--json",
                ],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            rec_doc = json.loads(p_rec.stdout)
            self.assertTrue(rec_doc["ok"])
            self.assertEqual([t["topic_id"] for t in rec_doc["topics"]], ["TOP01"])

            # Validate CLI passes on generated priorities
            p_val = subprocess.run(
                [
                    sys.executable, str(script), "validate",
                    "--root", str(root),
                    "--synthesis", str(root / ".exam-prep" / "curriculum-priorities.json"),
                    "--json",
                ],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            val_doc = json.loads(p_val.stdout)
            self.assertTrue(val_doc["ok"])

            # Refuse unsafe root inside .exam-prep
            bad = subprocess.run(
                [sys.executable, str(script), "classify", "--root", str(root / ".exam-prep"), "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertNotEqual(bad.returncode, 0)
            bad_doc = json.loads(bad.stdout)
            self.assertFalse(bad_doc["ok"])


if __name__ == "__main__":
    unittest.main()
