"""Observable tests for #22: prioritized 80/20 and Excellence plans from materials and exam guidance."""
from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from scripts import curriculum, evidence, intake, review_flow, subject_state, synthesis
from tests.publication_fixture import FIVE_AUDITS, READING_AUDIT
from tests.sim_host import FakeClock, SimulatedHost


def _make_six_paper_fixture() -> tuple[dict, dict]:
    """Build a realistic POO course_map + reconciled 6-paper exam fixture with prerequisites, variants, and gaps."""
    course_map = {
        "schema_version": "1.2.0",
        "topics": [
            {
                "topic_id": "TOP-CLASSES",
                "title": "Classes and Encapsulation",
                "source_id": "C01",
                "locator": "Course 01 - Classes.pdf",
                "span": "pp. 1-10",
                "pages": [1, 10],
                "prerequisites": [],
                "emphasized": True,
                "required_methods": ["accessors", "constructors"],
                "worked_examples": [
                    {"id": "WE-C1", "locator": "Course 01 - Classes.pdf", "span": "pp. 6-8", "pages": [6, 8]}
                ],
                "td_links": [
                    {
                        "td_id": "TD01-Ex1",
                        "source_id": "TD01",
                        "locator": "TD 01.pdf",
                        "span": "p. 1, exercise 1",
                        "pages": [1, 1],
                        "exercise": "exercise 1",
                        "methods": ["constructors"],
                        "is_repetition": False,
                    }
                ],
                "tp_links": [],
            },
            {
                "topic_id": "TOP-INHERIT",
                "title": "Inheritance",
                "source_id": "C03",
                "locator": "Course 03 - Inheritance.pdf",
                "span": "pp. 12-18",
                "pages": [12, 18],
                "prerequisites": ["TOP-CLASSES"],
                "emphasized": True,
                "required_methods": ["method overriding", "constructor chaining"],
                "worked_examples": [
                    {"id": "WE-C3", "locator": "Course 03 - Inheritance.pdf", "span": "pp. 14-16", "pages": [14, 16]}
                ],
                "td_links": [
                    {
                        "td_id": "TD04-Ex2",
                        "source_id": "TD04",
                        "locator": "TD 04.pdf",
                        "span": "p. 2, exercise 2",
                        "pages": [2, 2],
                        "exercise": "exercise 2",
                        "methods": ["method overriding"],
                        "is_repetition": True,
                    },
                    {
                        "td_id": "TD04-Ex3",
                        "source_id": "TD04",
                        "locator": "TD 04.pdf",
                        "span": "p. 3, exercise 3",
                        "pages": [3, 3],
                        "exercise": "exercise 3",
                        "methods": ["constructor chaining"],
                        "is_repetition": True,
                    },
                ],
                "tp_links": [
                    {
                        "tp_id": "TP02-Part1",
                        "source_id": "TP02",
                        "locator": "TP 02.pdf",
                        "span": "pp. 1-2, part 1",
                        "pages": [1, 2],
                        "exercise": "part 1",
                        "deliverables": ["Animal hierarchy"],
                    }
                ],
            },
            {
                "topic_id": "TOP-GENERICS",
                "title": "Generics and Collections",
                "source_id": "C05",
                "locator": "Course 05 - Generics.pdf",
                "span": "pp. 20-26",
                "pages": [20, 26],
                "prerequisites": ["TOP-INHERIT"],
                "emphasized": False,
                "required_methods": ["bounded wildcards"],
                "worked_examples": [],
                "td_links": [
                    {
                        "td_id": "TD06-Ex1",
                        "source_id": "TD06",
                        "locator": "TD 06.pdf",
                        "span": "p. 1, exercise 1",
                        "pages": [1, 1],
                        "exercise": "exercise 1",
                        "methods": ["bounded wildcards"],
                        "is_repetition": False,
                    }
                ],
                "tp_links": [],
            },
            {
                "topic_id": "TOP-SERIAL",
                "title": "Serialization",
                "source_id": "C06",
                "locator": "Course 06 - Serialization.pdf",
                "span": "pp. 1-6",
                "pages": [1, 6],
                "prerequisites": ["TOP-CLASSES"],
                "emphasized": False,
                "required_methods": ["ObjectOutputStream"],
                "worked_examples": [],
                "td_links": [],
                "tp_links": [],
            },
            {
                "topic_id": "TOP-EXCEPT",
                "title": "Custom Exceptions",
                "source_id": None,
                "locator": "",
                "span": "",
                "prerequisites": ["TOP-INHERIT"],
                "emphasized": False,
                "required_methods": ["checked exception"],
                "worked_examples": [],
                "td_links": [],
                "tp_links": [],
            },
        ],
        "learning_outcomes": [
            {"id": "LO1", "topic_id": "TOP-CLASSES", "source_id": "C01", "locator": "Course 01 - Classes.pdf", "span": "p. 1"},
            {"id": "LO2", "topic_id": "TOP-INHERIT", "source_id": "C03", "locator": "Course 03 - Inheritance.pdf", "span": "p. 12"},
        ],
        "announcements": [],
        "rubrics": [],
        "tps": [
            {
                "tp_id": "TP02-Part1",
                "title": "Inheritance Lab",
                "topic_ids": ["TOP-INHERIT"],
                "deliverables": ["Animal hierarchy"],
            }
        ],
        "theory_gaps": [],
        "uncertainty": [],
    }

    assessments = [
        {"canonical_assessment_id": f"EX-{y}", "sitting_id": f"EX-{y}", "year": y, "assessment_type": "final", "instructor": "Prof A", "syllabus_period": "2020-2026", "statement_sources": [f"exam_{y}.pdf"]}
        for y in (2020, 2021, 2022, 2023, 2024, 2025)
    ] + [
        {"canonical_assessment_id": "EX-2019-BAD", "sitting_id": "EX-2019-BAD", "year": 2019, "assessment_type": "final", "instructor": "Prof A", "syllabus_period": "2020-2026", "statement_sources": ["exam_2019_scan.pdf"], "readability": "indeterminate"},
    ]

    def _q(qid, aid, year, fam_id, label, topic_id, ex, subpart, pages, variant_id, constraints=None, prompt="Solve"):
        return {
            "canonical_id": qid,
            "canonical_assessment_id": aid,
            "sitting_id": aid,
            "year": year,
            "family_id": fam_id,
            "pattern_label": label,
            "action": label.split()[0].lower(),
            "topic_ids": [topic_id],
            "source_locator": f"exam_{year}.pdf",
            "exercise": ex,
            "subpart": subpart,
            "pages": pages,
            "variant_id": variant_id,
            "constraints": list(constraints or []),
            "prompt": prompt,
            "printed_marks": 4,
            "final_scope": "in_scope",
            "confidence": "high",
        }

    qbank = [
        # TOP-INHERIT: FAM-OVERRIDE in 5/6 exams (2021-2025) with 2 distinct variants (standard + dynamic dispatch edge)
        _q("Q21-1", "EX-2021", 2021, "FAM-OVERRIDE", "Trace method overriding", "TOP-INHERIT", "Exercise 2", "part 1", [2, 2], "VAR-STD", ["basic hierarchy"], "Trace overriding in 2-level hierarchy"),
        _q("Q22-1", "EX-2022", 2022, "FAM-OVERRIDE", "Trace method overriding", "TOP-INHERIT", "Exercise 1", "part 2", [1, 2], "VAR-STD", ["basic hierarchy"], "Trace overriding in 2-level hierarchy"),
        _q("Q23-1", "EX-2023", 2023, "FAM-OVERRIDE", "Trace method overriding", "TOP-INHERIT", "Exercise 2", "parts 1-2", [2, 2], "VAR-STD", ["basic hierarchy"], "Trace overriding with super call"),
        _q("Q24-1", "EX-2024", 2024, "FAM-OVERRIDE", "Trace method overriding", "TOP-INHERIT", "Exercise 2", "part 3", [3, 3], "VAR-HARD-DISPATCH", ["upcasting", "static vs dynamic binding"], "Trace dynamic binding with upcast array"),
        _q("Q25-1", "EX-2025", 2025, "FAM-OVERRIDE", "Trace method overriding", "TOP-INHERIT", "Exercise 1", "parts 2-3", [1, 2], "VAR-HARD-DISPATCH", ["upcasting", "static vs dynamic binding"], "Trace dynamic binding with shadowed field"),
        # TOP-INHERIT: FAM-CTOR in 4/6 exams (2021, 2022, 2024, 2025)
        _q("Q21-2", "EX-2021", 2021, "FAM-CTOR", "Trace constructor chaining", "TOP-INHERIT", "Exercise 2", "part 2", [2, 2], "VAR-CTOR-BASE", ["super()"], "Trace constructor order"),
        _q("Q22-2", "EX-2022", 2022, "FAM-CTOR", "Trace constructor chaining", "TOP-INHERIT", "Exercise 1", "part 3", [2, 2], "VAR-CTOR-BASE", ["super()"], "Trace constructor order"),
        _q("Q24-2", "EX-2024", 2024, "FAM-CTOR", "Trace constructor chaining", "TOP-INHERIT", "Exercise 2", "part 1", [2, 2], "VAR-CTOR-BASE", ["super()"], "Trace constructor order"),
        _q("Q25-2", "EX-2025", 2025, "FAM-CTOR", "Trace constructor chaining", "TOP-INHERIT", "Exercise 1", "part 1", [1, 1], "VAR-CTOR-MULTI", ["3-level hierarchy", "overloaded ctor"], "Trace 3-level overloaded constructors"),
        # TOP-SERIAL: FAM-SERIAL in 4/6 exams (historically frequent, but may be excluded by guidance!)
        _q("Q20-S", "EX-2020", 2020, "FAM-SERIAL", "Implement custom serialization", "TOP-SERIAL", "Exercise 3", "part 1", [3, 3], "VAR-SER", ["transient"], "Serialize object graph"),
        _q("Q21-S", "EX-2021", 2021, "FAM-SERIAL", "Implement custom serialization", "TOP-SERIAL", "Exercise 3", "part 1", [3, 3], "VAR-SER", ["transient"], "Serialize object graph"),
        _q("Q22-S", "EX-2022", 2022, "FAM-SERIAL", "Implement custom serialization", "TOP-SERIAL", "Exercise 3", "part 1", [3, 3], "VAR-SER", ["transient"], "Serialize object graph"),
        _q("Q23-S", "EX-2023", 2023, "FAM-SERIAL", "Implement custom serialization", "TOP-SERIAL", "Exercise 3", "part 1", [3, 3], "VAR-SER", ["transient"], "Serialize object graph"),
        # TOP-CLASSES: FAM-ENCAP in 2/6 exams (also prerequisite of TOP-INHERIT)
        _q("Q20-C", "EX-2020", 2020, "FAM-ENCAP", "Design encapsulated class", "TOP-CLASSES", "Exercise 1", "part 1", [1, 1], "VAR-ENCAP", ["invariants"], "Write class with invariants"),
        _q("Q23-C", "EX-2023", 2023, "FAM-ENCAP", "Design encapsulated class", "TOP-CLASSES", "Exercise 1", "part 1", [1, 1], "VAR-ENCAP", ["invariants"], "Write class with invariants"),
        # TOP-GENERICS: FAM-GEN in 1/6 exams (uncommon / rare, single observation)
        _q("Q25-G", "EX-2025", 2025, "FAM-GEN", "Implement bounded wildcard generics", "TOP-GENERICS", "Exercise 4", "part 1", [4, 4], "VAR-WILDCARD", ["PECS", "bounded wildcard"], "Write generic copy with wildcards"),
        # TOP-EXCEPT: FAM-EXC in 1/6 exams (uncommon, missing course reading & TD/TP -> tests gap flagging!)
        _q("Q24-E", "EX-2024", 2024, "FAM-EXC", "Design checked custom exception", "TOP-EXCEPT", "Exercise 4", "part 2", [4, 4], "VAR-EXC", ["checked exception"], "Create checked exception hierarchy"),
    ]

    reconciled = {
        "schema_version": "1.2.0",
        "assessments": assessments,
        "exercises": [],
        "question_bank": qbank,
        "alias_map": {"sources": {}, "assessments": {}, "questions": {}},
        "question_similarity_links": [],
        "mark_conflicts": [],
        "exclusions": [],
        "coverage": {"status": "complete", "span_dispositions": []},
        "planning_blocked": False,
        "planning_blockers": [],
    }
    return (course_map, reconciled)


class TestGuidanceAndPriorityRanking(unittest.TestCase):
    def test_practical_format_excludes_written_bridges_and_selects_coding(self):
        course, evidence = _make_six_paper_fixture()
        topic = course["topics"][1]
        for link in topic["td_links"]:
            link["exam_format"] = "written"
        topic["tp_links"][0]["exam_format"] = "practical"
        for question in evidence["question_bank"]:
            if question["family_id"] == "FAM-CTOR":
                question["action"] = "implement"
                question["prompt"] = "Implement a hierarchy"
        products = synthesis.synthesize_evidence(evidence, course_map=course)
        for strategy in ("80/20", "Excellence"):
            plan = synthesis.build_study_plan(products, course_map=course, strategy=strategy,
                profile={"scope_topics": ["TOP-INHERIT"], "exam_format": "practical"})
            tasks = plan["tasks"] + plan["optional_tasks"]
            self.assertEqual({t["source_kind"] for t in tasks if t["kind"] == "td_tp"}, {"tp"})
            self.assertEqual({t["family_id"] for t in tasks if t["kind"] == "exam_practice"}, {"FAM-CTOR"})

    def test_scope_and_format_limit_practice_but_keep_prerequisite_readings(self):
        course, evidence = _make_six_paper_fixture()
        for q in evidence["question_bank"]:
            q["format"] = "MCQ" if q["family_id"] == "FAM-CTOR" else "written"
        products = synthesis.synthesize_evidence(evidence, course_map=course)
        history = copy.deepcopy(products["frequency_matrix"])
        for strategy in ("80/20", "Excellence"):
            plan = synthesis.build_study_plan(products, course_map=course, strategy=strategy,
                exam_guidance={"scope_topics": ["Inheritance"], "exam_format": "MCQ only"})
            tasks = plan["tasks"] + plan["optional_tasks"]
            self.assertEqual([t["topic_id"] for t in tasks if t["kind"] == "read"],
                             ["TOP-CLASSES", "TOP-INHERIT"])
            self.assertEqual({t["family_id"] for t in tasks if t["kind"] == "exam_practice"}, {"FAM-CTOR"})
            self.assertEqual({t["topic_id"] for t in tasks if t["kind"] != "read"}, {"TOP-INHERIT"})
            self.assertEqual(products["frequency_matrix"], history)

    def test_inline_subparts_keep_separate_ids_on_rebuild(self):
        course, evidence = _make_six_paper_fixture()
        links = course["topics"][0]["td_links"]
        links[:] = [dict(links[0], exercise=part) for part in ("1(a)", "1(b)")]
        products = synthesis.synthesize_evidence(evidence, course_map=course)
        first = synthesis.build_study_plan(products, course_map=course, strategy="Excellence")
        links.reverse()
        second = synthesis.build_study_plan(products, course_map=course, strategy="Excellence", previous_plan=first)
        def ids(plan):
            return {t["exercise"]: t["id"] for t in plan["tasks"] if t.get("source_id") == "TD01"}
        self.assertEqual(set(ids(first)), {"1(a)", "1(b)"})
        self.assertEqual(ids(first), ids(second))

    def test_excellence_keeps_distinct_td_subparts_on_reorder(self):
        course, evidence = _make_six_paper_fixture()
        links = course["topics"][0]["td_links"]
        links[:] = [dict(links[0], subpart=part) for part in ("a", "b", "a")]
        products = synthesis.synthesize_evidence(evidence, course_map=course)
        first = synthesis.build_study_plan(products, course_map=course, strategy="Excellence")
        links.reverse()
        links.insert(0, links.pop(1))
        second = synthesis.build_study_plan(products, course_map=course, strategy="Excellence", previous_plan=first)
        def ids(plan):
            return {t["subpart"]: t["id"] for t in plan["tasks"] if t.get("exercise") == "exercise 1"
                    and t["topic_id"] == "TOP-CLASSES" and t["kind"] == "td_tp"}
        self.assertEqual(set(ids(first)), {"a", "b"})
        self.assertEqual(ids(first), ids(second))

    def test_multi_topic_question_appears_once_across_rebuilds(self):
        course, evidence = _make_six_paper_fixture()
        for q in evidence["question_bank"]:
            if q["family_id"] == "FAM-OVERRIDE":
                q["topic_ids"].append("TOP-CLASSES")
        products = synthesis.synthesize_evidence(evidence, course_map=course)
        previous = None
        for _ in range(3):
            plan = synthesis.build_study_plan(products, course_map=course, previous_plan=previous)
            tasks = plan["tasks"] + plan["optional_tasks"]
            ids = [t["question_id"] for t in tasks if t["kind"] == "exam_practice"]
            self.assertEqual(len(ids), len(set(ids)))
            if previous:
                self.assertEqual(plan["task_id_map"], previous["task_id_map"])
            previous = plan

    def test_guidance_exclusions_and_emphasis_change_priorities_without_mutating_historical_counts(self) -> None:
        course_map, reconciled = _make_six_paper_fixture()

        baseline = synthesis.synthesize_evidence(
            reconciled,
            course_map=course_map,
        )
        baseline_freq = copy.deepcopy(baseline["frequency_matrix"])

        guidance = {
            "professor_messages": "Focus on Generics and Collections; Serialization is excluded this year.",
            "emphasized_topics": ["TOP-GENERICS"],
            "excluded_topics": ["TOP-SERIAL"],
            "exam_format": "written",
        }
        guided = synthesis.synthesize_evidence(
            reconciled,
            course_map=course_map,
            exam_guidance=guidance,
        )

        # Historical counts in frequency_matrix (both by_topic and by_family) MUST remain identical!
        self.assertEqual(
            guided["frequency_matrix"]["by_topic"]["TOP-SERIAL"]["total_present_sittings"],
            baseline_freq["by_topic"]["TOP-SERIAL"]["total_present_sittings"],
        )
        self.assertEqual(
            guided["frequency_matrix"]["by_family"]["FAM-SERIAL"]["total_present_sittings"],
            4,
        )
        self.assertEqual(
            guided["frequency_matrix"]["by_family"]["FAM-GEN"]["total_present_sittings"],
            1,
        )
        self.assertEqual(
            guided["frequency_matrix"]["by_topic"]["TOP-INHERIT"]["total_present_sittings"],
            5,
        )

        # Guidance changes priority selection: TOP-SERIAL becomes omitted/excluded, TOP-GENERICS promoted to core.
        pri_by_fid = {p["family_id"]: p for p in guided["topic_priorities"]["priorities"]}
        self.assertEqual(pri_by_fid["FAM-SERIAL"]["tier"], "omitted")
        self.assertTrue(pri_by_fid["FAM-SERIAL"]["omission"]["excluded_by_guidance"])
        self.assertEqual(pri_by_fid["FAM-GEN"]["tier"], "core")
        self.assertTrue(pri_by_fid["FAM-GEN"]["guidance_emphasized"])


class TestStudyPlanStrategies(unittest.TestCase):
    def test_progressive_two_section_plan_ignores_retired_strategy_and_groups_followups(self) -> None:
        course_map, reconciled = _make_six_paper_fixture()
        guidance = {
            "professor_messages": "Serialization is excluded this year.",
            "excluded_topics": ["TOP-SERIAL"],
            "exam_format": "written",
        }
        synth = synthesis.synthesize_evidence(
            reconciled,
            course_map=course_map,
            exam_guidance=guidance,
        )

        plan_default = synthesis.build_study_plan(
            synth,
            course_map=course_map,
            exam_guidance=guidance,
        )
        plan_80_20 = synthesis.build_study_plan(
            synth,
            strategy="80/20",
            course_map=course_map,
            exam_guidance=guidance,
        )
        plan_exc = synthesis.build_study_plan(
            synth,
            strategy="Excellence",
            course_map=course_map,
            exam_guidance=guidance,
        )

        # 1. Retired strategy values are ignored; every call emits the identical progressive plan
        self.assertEqual(plan_default, plan_80_20)
        self.assertEqual(plan_default, plan_exc)
        plan = plan_default
        self.assertNotIn("strategy", plan)
        self.assertEqual(plan["plan_model"], "progressive")
        self.assertFalse(plan["requires_time_budget"])
        for retired_key in ("budget_by_day", "daily_totals", "availability_windows", "mocks", "reserved_questions", "solutions", "diagnostics"):
            self.assertNotIn(retired_key, plan)
        for task in plan["tasks"] + plan["optional_tasks"]:
            self.assertNotIn(task["kind"], {"diagnostic", "mock", "solution", "marking_guide", "reserved_mock"})
            self.assertNotIn("duration_min", task)
            self.assertNotIn("day", task)
            self.assertNotIn("window", task)

        # 2. Exclusions respected without changing historical counts
        self.assertIn("TOP-SERIAL", [e["topic_id"] for e in plan["excluded"]])
        self.assertNotIn("TOP-SERIAL", [t["topic_id"] for t in plan["core_topics"] + plan["optional_topics"]])
        self.assertEqual(synth["frequency_matrix"]["by_topic"]["TOP-SERIAL"]["total_present_sittings"], 4)

        # 3. Prerequisite placed immediately before dependent work in Essential (80/20)
        core_ids = [t["topic_id"] for t in plan["core_topics"]]
        self.assertIn("TOP-CLASSES", core_ids)
        self.assertIn("TOP-INHERIT", core_ids)
        self.assertEqual(core_ids.index("TOP-CLASSES") + 1, core_ids.index("TOP-INHERIT"))

        # 4. Continuous numbering 1..N across both sections
        all_blocks = plan["core_topics"] + plan["optional_topics"]
        self.assertEqual([b["order"] for b in all_blocks], list(range(1, len(all_blocks) + 1)))

        # 5. Section 2 contains grouped follow-ups for Section 1 topics plus remaining in-scope topics,
        #    with ZERO ungrouped orphan tail tasks and NO repeated prerequisites/readings on follow-ups.
        opt_block_task_ids = [
            t["id"] for blk in plan["optional_topics"] for t in blk["tasks"]
        ]
        self.assertEqual([t["id"] for t in plan["optional_tasks"]], opt_block_task_ids)

        inherit_followup = next(
            b for b in plan["optional_topics"] if b["topic_id"] == "TOP-INHERIT"
        )
        self.assertTrue(inherit_followup["is_followup"])
        self.assertEqual(inherit_followup["title"], "Inheritance")
        self.assertEqual(inherit_followup["prerequisites"], [])
        self.assertNotIn("read", {t["kind"] for t in inherit_followup["tasks"]})
        for t in inherit_followup["tasks"]:
            self.assertFalse(t["title"].startswith("Optional "))

        opt_ids = [t["topic_id"] for t in plan["optional_topics"]]
        self.assertNotIn("TOP-GENERICS", core_ids)
        self.assertNotIn("TOP-EXCEPT", core_ids)
        self.assertIn("TOP-GENERICS", opt_ids)
        self.assertIn("TOP-EXCEPT", opt_ids)

        # Essential picks 1 representative variant for FAM-OVERRIDE; Road to Excellence follow-up holds harder variant
        core_override_variants = {
            t["variant_id"]
            for t in plan["tasks"]
            if t["kind"] == "exam_practice" and t["family_id"] == "FAM-OVERRIDE"
        }
        self.assertEqual(core_override_variants, {"VAR-STD"})
        followup_override_variants = {
            t["variant_id"]
            for t in inherit_followup["tasks"]
            if t["kind"] == "exam_practice" and t["family_id"] == "FAM-OVERRIDE"
        }
        self.assertEqual(followup_override_variants, {"VAR-HARD-DISPATCH"})
        followup_ctor_variants = {
            t["variant_id"]
            for t in inherit_followup["tasks"]
            if t["kind"] == "exam_practice" and t["family_id"] == "FAM-CTOR"
        }
        self.assertEqual(followup_ctor_variants, {"VAR-CTOR-MULTI"})

        # 6. Precise readings, introductory TD/TP, representative past questions retain page/exercise/subpart evidence
        inherit_topic = next(t for t in plan["core_topics"] if t["topic_id"] == "TOP-INHERIT")
        kinds_in_order = [task["kind"] for task in inherit_topic["tasks"]]
        self.assertEqual(kinds_in_order[0], "read")
        self.assertIn("td_tp", kinds_in_order)
        self.assertIn("exam_practice", kinds_in_order)
        self.assertLess(kinds_in_order.index("read"), kinds_in_order.index("td_tp"))
        self.assertLess(kinds_in_order.index("td_tp"), kinds_in_order.index("exam_practice"))

        read_task = inherit_topic["tasks"][0]
        self.assertEqual(read_task["source_locator"], "Course 03 - Inheritance.pdf")
        self.assertEqual(read_task["pages"], [12, 18])
        self.assertEqual(read_task["span"], "pp. 12-18")

        td_task = next(t for t in inherit_topic["tasks"] if t["kind"] == "td_tp")
        self.assertTrue(td_task["source_locator"])
        self.assertTrue(td_task["exercise"])
        self.assertTrue(td_task["pages"] or td_task["span"])

        exam_task = next(t for t in inherit_topic["tasks"] if t["kind"] == "exam_practice")
        self.assertTrue(exam_task["source_locator"])
        self.assertTrue(exam_task["pages"])
        self.assertTrue(exam_task["exercise"])
        self.assertTrue(exam_task["subpart"])
        self.assertIsNotNone(exam_task["year"])

        # 7. Gaps are explicitly flagged (missing reading & TD/TP on TOP-EXCEPT + indeterminate 2019 paper)
        gap_kinds = {g["kind"] for g in plan["gaps"]}
        self.assertIn("missing_reading_evidence", gap_kinds)
        self.assertIn("missing_td_tp_practice", gap_kinds)
        self.assertIn("indeterminate_exam_evidence", gap_kinds)

    def test_legacy_excellence_previous_plan_resplits_preserving_task_ids(self) -> None:
        course_map, reconciled = _make_six_paper_fixture()
        synth = synthesis.synthesize_evidence(reconciled, course_map=course_map)
        progressive = synthesis.build_study_plan(synth, course_map=course_map)
        # Simulate a legacy v2.0.0 Excellence plan where all tasks sat in core_topics
        legacy_exc = copy.deepcopy(progressive)
        legacy_exc["strategy"] = "Excellence"
        legacy_exc["tasks"] = progressive["tasks"] + progressive["optional_tasks"]
        legacy_exc["optional_tasks"] = []
        legacy_exc["optional_topics"] = []

        rebuilt = synthesis.build_study_plan(synth, course_map=course_map, previous_plan=legacy_exc)
        self.assertNotIn("strategy", rebuilt)
        self.assertTrue(rebuilt["core_topics"])
        self.assertTrue(rebuilt["optional_topics"])
        self.assertEqual(rebuilt["task_id_map"], legacy_exc["task_id_map"])
        old_ids = {t["task_key"]: t["id"] for t in legacy_exc["tasks"]}
        new_ids = {t["task_key"]: t["id"] for t in rebuilt["tasks"] + rebuilt["optional_tasks"]}
        self.assertEqual(new_ids, old_ids)

    def test_narrow_scope_fits_in_essential_leaving_section_2_empty(self) -> None:
        course_map, _ = _make_six_paper_fixture()
        course_map["topics"] = [course_map["topics"][0]]
        regime = {"regime": "course_td_tp", "is_no_exam": True}
        curr_pri = curriculum.derive_curriculum_priorities(course_map, regime, profile={})
        synth = synthesis.synthesize_evidence(
            None, course_map=course_map, curriculum_priorities=curr_pri, regime=regime
        )
        plan = synthesis.build_study_plan(synth, course_map=course_map)
        self.assertEqual([b["topic_id"] for b in plan["core_topics"]], ["TOP-CLASSES"])
        self.assertEqual(plan["optional_topics"], [])
        self.assertEqual(plan["optional_tasks"], [])

    def test_changed_guidance_re_ranks_and_updates_selection_without_changing_counts(self) -> None:
        course_map, reconciled = _make_six_paper_fixture()

        guidance_v1 = {
            "professor_messages": "Exclude Serialization.",
            "excluded_topics": ["TOP-SERIAL"],
        }
        synth_v1 = synthesis.synthesize_evidence(reconciled, course_map=course_map, exam_guidance=guidance_v1)
        plan_v1 = synthesis.build_study_plan(synth_v1, strategy="80/20", course_map=course_map, exam_guidance=guidance_v1)

        guidance_v2 = {
            "professor_messages": "Generics will be a major focus; Serialization is back in scope.",
            "emphasized_topics": ["TOP-GENERICS"],
            "excluded_topics": [],
        }
        synth_v2 = synthesis.synthesize_evidence(reconciled, course_map=course_map, exam_guidance=guidance_v2)
        plan_v2 = synthesis.build_study_plan(synth_v2, strategy="80/20", course_map=course_map, exam_guidance=guidance_v2)

        # In v1: TOP-GENERICS is optional, TOP-SERIAL is excluded.
        self.assertNotIn("TOP-GENERICS", [t["topic_id"] for t in plan_v1["core_topics"]])
        self.assertIn("TOP-GENERICS", [t["topic_id"] for t in plan_v1["optional_topics"]])
        self.assertIn("TOP-SERIAL", [e["topic_id"] for e in plan_v1["excluded"]])

        # In v2: TOP-GENERICS is promoted into core (with prerequisites TOP-CLASSES -> TOP-INHERIT -> TOP-GENERICS),
        # and TOP-SERIAL returns to core because it appeared in 4/6 exams.
        core_v2 = [t["topic_id"] for t in plan_v2["core_topics"]]
        self.assertIn("TOP-GENERICS", core_v2)
        self.assertIn("TOP-SERIAL", core_v2)
        self.assertLess(core_v2.index("TOP-CLASSES"), core_v2.index("TOP-INHERIT"))
        self.assertLess(core_v2.index("TOP-INHERIT"), core_v2.index("TOP-GENERICS"))

        # Historical counts are identical across both guidance versions!
        self.assertEqual(
            synth_v1["frequency_matrix"]["by_topic"]["TOP-GENERICS"]["total_present_sittings"],
            synth_v2["frequency_matrix"]["by_topic"]["TOP-GENERICS"]["total_present_sittings"],
        )
        self.assertEqual(
            synth_v1["frequency_matrix"]["by_topic"]["TOP-SERIAL"]["total_present_sittings"],
            synth_v2["frequency_matrix"]["by_topic"]["TOP-SERIAL"]["total_present_sittings"],
        )

    def test_no_exam_curriculum_emphasis_route_for_80_20_and_excellence(self) -> None:
        course_map, _ = _make_six_paper_fixture()
        regime = {"regime": "course_td_tp", "is_no_exam": True}
        curr_pri = curriculum.derive_curriculum_priorities(
            course_map,
            regime,
            profile={"weak_topics": ["TOP-INHERIT"], "exam_format": "written"},
        )
        synth_no_exam = synthesis.synthesize_evidence(
            None,
            course_map=course_map,
            curriculum_priorities=curr_pri,
            regime=regime,
            exam_guidance={"excluded_topics": ["TOP-SERIAL"], "exam_format": "written"},
        )

        plan_80 = synthesis.build_study_plan(
            synth_no_exam,
            strategy="80/20",
            course_map=course_map,
            exam_guidance={"excluded_topics": ["TOP-SERIAL"], "exam_format": "written"},
        )
        plan_exc = synthesis.build_study_plan(
            synth_no_exam,
            strategy="Excellence",
            course_map=course_map,
            exam_guidance={"excluded_topics": ["TOP-SERIAL"], "exam_format": "written"},
        )

        self.assertTrue(plan_80["is_no_exam"])
        self.assertTrue(plan_exc["is_no_exam"])
        # No invented recurrence or exam_practice tasks
        for plan in (plan_80, plan_exc):
            for topic in plan["core_topics"] + plan["optional_topics"]:
                self.assertEqual(topic["recurrence"], "unavailable")
                self.assertEqual(topic["question_types"], [])
                for task in topic["tasks"]:
                    self.assertNotEqual(task["kind"], "exam_practice")
            self.assertIn("no_past_exams", {g["kind"] for g in plan["gaps"]})

        # Prerequisites still immediately precede dependent work in no-exam mode
        core_80 = [t["topic_id"] for t in plan_80["core_topics"]]
        self.assertIn("TOP-INHERIT", core_80)
        self.assertIn("TOP-CLASSES", core_80)
        self.assertEqual(core_80.index("TOP-CLASSES") + 1, core_80.index("TOP-INHERIT"))

        # Progressive no-exam plan matches regardless of retired strategy and numbers continuously
        self.assertEqual(plan_80, plan_exc)
        self.assertTrue(len(plan_80["optional_topics"]) >= 1)
        all_blocks = plan_80["core_topics"] + plan_80["optional_topics"]
        self.assertEqual([b["order"] for b in all_blocks], list(range(1, len(all_blocks) + 1)))
        opt_ids = [t["topic_id"] for t in plan_80["optional_topics"]]
        self.assertIn("TOP-GENERICS", opt_ids)
        self.assertNotIn("TOP-SERIAL", core_80 + opt_ids)

    def test_unreadable_papers_only_flags_missing_denominator_without_fabricating_ratio(self) -> None:
        course_map, reconciled = _make_six_paper_fixture()
        # Only indeterminate papers exist (0 readable sittings)
        unreadable_only = copy.deepcopy(reconciled)
        unreadable_only["assessments"] = [
            {
                "canonical_assessment_id": "EX-SCAN-1",
                "sitting_id": "EX-SCAN-1",
                "year": 2024,
                "assessment_type": "final",
                "instructor": "Prof A",
                "syllabus_period": "2020-2026",
                "statement_sources": ["scan_2024.pdf"],
                "readability": "indeterminate",
            }
        ]
        unreadable_only["question_bank"] = []
        synth = synthesis.synthesize_evidence(unreadable_only, course_map=course_map)
        plan = synthesis.build_study_plan(synth, strategy="80/20", course_map=course_map)
        gap_kinds = {g["kind"] for g in plan["gaps"]}
        self.assertIn("indeterminate_exam_evidence", gap_kinds)
        self.assertIn("missing_exam_denominator", gap_kinds)
        inherit = next(t for t in plan["core_topics"] + plan["optional_topics"] if t["topic_id"] == "TOP-INHERIT")
        self.assertEqual(inherit["recurrence"]["ratio"], "insufficient_evidence")

    def test_zero_prior_knowledge_orders_prereqs_and_bridging_in_both_sections(self) -> None:
        course_map, reconciled = _make_six_paper_fixture()
        # Add a multi-hop prerequisite chain strictly inside Road to Excellence
        course_map["topics"].extend([
            {
                "topic_id": "TOP-BASICS-OPT",
                "title": "Lambda Basics",
                "source_id": "C07",
                "locator": "Course 07 - Lambdas.pdf",
                "span": "pp. 1-4",
                "pages": [1, 4],
                "prerequisites": [],
                "emphasized": False,
                "bridging_exercises": [
                    {
                        "source_id": "TD07",
                        "locator": "TD 07.pdf",
                        "pages": [1, 1],
                        "exercise": "Warm-up 1",
                        "title": "Convert anonymous class to lambda",
                    }
                ],
                "td_links": [],
                "tp_links": [],
            },
            {
                "topic_id": "TOP-STREAMS-OPT",
                "title": "Stream Pipelines",
                "source_id": "C08",
                "locator": "Course 08 - Streams.pdf",
                "span": "pp. 5-10",
                "pages": [5, 10],
                "prerequisites": ["TOP-BASICS-OPT"],
                "emphasized": False,
                "td_links": [],
                "tp_links": [],
            },
        ])
        reconciled["question_bank"].append({
            "canonical_id": "Q25-STR",
            "canonical_assessment_id": "EX-2025",
            "sitting_id": "EX-2025",
            "year": 2025,
            "family_id": "FAM-STREAMS",
            "pattern_label": "Trace stream pipeline",
            "action": "trace",
            "topic_ids": ["TOP-STREAMS-OPT"],
            "source_locator": "exam_2025.pdf",
            "exercise": "Exercise 5",
            "subpart": "part 1",
            "pages": [5, 5],
            "variant_id": "VAR-STREAM",
            "constraints": [],
            "prompt": "Trace filter/map/collect",
            "printed_marks": 3,
            "final_scope": "in_scope",
            "confidence": "high",
        })
        # Also attach a bridging exercise on TOP-CLASSES (Section 1 prerequisite)
        course_map["topics"][0]["bridging_exercises"] = [
            {
                "source_id": "TD01",
                "locator": "TD 01.pdf",
                "pages": [1, 1],
                "exercise": "Warm-up 0",
                "title": "Identify class fields and constructor",
            }
        ]
        synth = synthesis.synthesize_evidence(reconciled, course_map=course_map)
        plan = synthesis.build_study_plan(synth, course_map=course_map)

        core_ids = [t["topic_id"] for t in plan["core_topics"]]
        opt_ids = [t["topic_id"] for t in plan["optional_topics"]]
        self.assertEqual(core_ids.index("TOP-CLASSES") + 1, core_ids.index("TOP-INHERIT"))
        self.assertIn("TOP-BASICS-OPT", opt_ids)
        self.assertIn("TOP-STREAMS-OPT", opt_ids)
        self.assertEqual(opt_ids.index("TOP-BASICS-OPT") + 1, opt_ids.index("TOP-STREAMS-OPT"))

        classes_blk = next(t for t in plan["core_topics"] if t["topic_id"] == "TOP-CLASSES")
        self.assertEqual([t["kind"] for t in classes_blk["tasks"][:3]], ["read", "bridging", "td_tp"])
        self.assertTrue(classes_blk["tasks"][1]["is_bridging"])
        self.assertTrue(classes_blk["tasks"][1]["is_foundation"])

        basics_blk = next(t for t in plan["optional_topics"] if t["topic_id"] == "TOP-BASICS-OPT")
        self.assertEqual([t["kind"] for t in basics_blk["tasks"]], ["read", "bridging"])

    def test_mastered_topics_skips_unchecked_intro_keeps_checked_and_exam_practice_and_recurrence(self) -> None:
        course_map, reconciled = _make_six_paper_fixture()
        course_map["topics"][0]["bridging_exercises"] = [
            {
                "source_id": "TD01",
                "locator": "TD 01.pdf",
                "pages": [1, 1],
                "exercise": "Warm-up 0",
                "title": "Identify class fields and constructor",
            }
        ]
        course_map["topics"][0]["td_links"][0]["is_foundation"] = True
        synth = synthesis.synthesize_evidence(reconciled, course_map=course_map)
        freq_before = copy.deepcopy(synth["frequency_matrix"])

        first_plan = synthesis.build_study_plan(synth, course_map=course_map)
        classes_first = next(t for t in first_plan["core_topics"] if t["topic_id"] == "TOP-CLASSES")
        read_id = next(t["id"] for t in classes_first["tasks"] if t["kind"] == "read")
        bridge_id = next(t["id"] for t in classes_first["tasks"] if t["kind"] == "bridging")
        intro_td_id = next(t["id"] for t in classes_first["tasks"] if t["kind"] == "td_tp")
        classes_exam_id = next(t["id"] for t in classes_first["tasks"] if t["kind"] == "exam_practice")

        # 1. Declare mastered_topics (by title!) when none of TOP-CLASSES intro tasks are checked
        profile_mastered = {
            "mastered_topics": ["Classes and Encapsulation"],
            "exclusions": [],
        }
        rebuilt = synthesis.build_study_plan(
            synth,
            course_map=course_map,
            profile=profile_mastered,
            previous_plan=first_plan,
        )
        all_rebuilt_ids = {t["id"] for t in rebuilt["tasks"] + rebuilt["optional_tasks"]}
        self.assertNotIn(read_id, all_rebuilt_ids)
        self.assertNotIn(bridge_id, all_rebuilt_ids)
        self.assertNotIn(intro_td_id, all_rebuilt_ids)
        # Dependent exam practice (both TOP-CLASSES's own exam question and TOP-INHERIT) remains intact!
        self.assertIn(classes_exam_id, all_rebuilt_ids)
        self.assertIn("TOP-INHERIT", [t["topic_id"] for t in rebuilt["core_topics"]])
        # Mastered topic is NOT moved to excluded, and historical recurrence is untouched
        self.assertNotIn("TOP-CLASSES", [e["topic_id"] for e in rebuilt["excluded"]])
        self.assertEqual(synth["frequency_matrix"], freq_before)
        # No spurious missing_reading_evidence gap for mastered topic
        self.assertNotIn(
            ("missing_reading_evidence", "TOP-CLASSES"),
            {(g["kind"], g["target"]) for g in rebuilt["gaps"]},
        )

        # 2. If the reading task was ALREADY checked, preserve it while still skipping unchecked bridging/intro
        rebuilt_checked = synthesis.build_study_plan(
            synth,
            course_map=course_map,
            profile=profile_mastered,
            previous_plan=first_plan,
            completed_ids={read_id},
        )
        checked_tasks = {t["id"]: t for t in rebuilt_checked["tasks"] + rebuilt_checked["optional_tasks"]}
        self.assertIn(read_id, checked_tasks)
        self.assertTrue(checked_tasks[read_id].get("checked"))
        self.assertNotIn(bridge_id, checked_tasks)
        self.assertNotIn(intro_td_id, checked_tasks)
        self.assertIn(classes_exam_id, checked_tasks)

        # 3. A pure prerequisite mastered topic with zero remaining tasks is omitted cleanly
        course_map["topics"].append({
            "topic_id": "TOP-PURE-PRE",
            "title": "Object Syntax Primer",
            "source_id": "C00",
            "locator": "Course 00 - Primer.pdf",
            "pages": [1, 2],
            "prerequisites": [],
            "td_links": [],
            "tp_links": [],
        })
        course_map["topics"][1]["prerequisites"].append("TOP-PURE-PRE")
        synth2 = synthesis.synthesize_evidence(reconciled, course_map=course_map)
        rebuilt_pure = synthesis.build_study_plan(
            synth2,
            course_map=course_map,
            profile={"mastered_topics": ["TOP-PURE-PRE"]},
            previous_plan=first_plan,
        )
        self.assertNotIn("TOP-PURE-PRE", [t["topic_id"] for t in rebuilt_pure["core_topics"] + rebuilt_pure["optional_topics"]])
        self.assertIn("TOP-PURE-PRE", rebuilt_pure["skipped_mastered_topics"])
        self.assertIn("TOP-INHERIT", [t["topic_id"] for t in rebuilt_pure["core_topics"]])


class TestBudgetFreePlanningAndReviewFlow(unittest.TestCase):
    def _caps(self) -> dict:
        return {
            "main_agent": {
                "provider": "alpha",
                "model_id": "alpha-core",
                "display_name": "Alpha Core",
                "effort": "medium",
                "observed_effort": "medium",
            },
            "session_inheritance": "guaranteed_with_effort",
            "concurrency_cap": 5,
            "delivery_mode": "event_driven",
            "cancellation_mode": "supported",
            "callbacks_enabled": True,
            "shared_storage": True,
            "strict_spending_cap_enforced": True,
            "providers": [
                {
                    "provider": "alpha",
                    "model_id": "alpha-core",
                    "display_name": "Alpha Core",
                    "supported_efforts": ["low", "medium", "high"],
                    "vision": True,
                    "available": True,
                }
            ],
        }

    def test_end_to_end_budget_free_planner_review_adjudication_gates_and_failed_final_check(self) -> None:
        course_map, reconciled = _make_six_paper_fixture()
        guidance = {
            "professor_messages": "Exclude Serialization; written exam.",
            "excluded_topics": ["TOP-SERIAL"],
            "exam_format": "written",
        }
        synth = synthesis.synthesize_evidence(reconciled, course_map=course_map, exam_guidance=guidance)
        study_plan = synthesis.build_study_plan(synth, strategy="80/20", course_map=course_map, exam_guidance=guidance)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "POO"
            root.mkdir()

            # 1. Build simplified budget-free planner brief (no daily_budgets, no protected_ids, no mocks/solutions/diagnostics)
            brief = synthesis.build_planner_brief(
                synth,
                profile={"module_name": "POO", "strategy": "80/20", "execution": "interactive"},
                exam_guidance=guidance,
                study_plan=study_plan,
                root=root,
                write=True,
            )
            self.assertEqual(brief["planning_mode"], "simplified")
            self.assertNotIn("strategy", brief)
            self.assertNotIn("strategy", brief["study_plan_summary"])
            self.assertEqual(brief["study_plan_summary"]["plan_model"], "progressive")
            self.assertIn("TOP-INHERIT", brief["topic_recurrence"])
            self.assertEqual(brief["requested_outputs"], ["POO plan.md", "POO plan mobile.txt", "POO exam patterns.md"])
            self.assertEqual(brief["retired_features_dropped"], ["scheduling", "time_budgets", "diagnostics", "solutions", "mocks", "reserved_questions"])
            self.assertNotIn("budget_by_day", brief)
            self.assertNotIn("protected_ids", brief)

            # 2. Fresh matching planner dispatch succeeds; parent-authored draft rejected
            host = SimulatedHost(self._caps(), clock=FakeClock())
            dispatch = review_flow.prepare_planner_dispatch(
                root,
                brief=brief,
                capabilities=host.discover_capabilities(),
                revision=1,
                write=True,
            )
            self.assertTrue(dispatch["ok"])
            self.assertTrue(dispatch["fresh_context"])
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=host.discover_capabilities(),
                    author_role="parent",
                )

            # 3. Interactive gates block reviewer bundle until draft gate is approved
            intake.init_approval_gates(root, execution="interactive", revision=1)
            for stage in ("intake", "course_map", "evidence_synthesis"):
                intake.approve_gate(root, stage, revision=1)

            # Budget-free draft (NO daily_totals!)
            budget_free_draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "status": "complete",
                "study_plan": study_plan,
                "omissions": [
                    {"family_id": "FAM-SERIAL", "reason": "excluded by exam guidance", "cost": "out of scope", "recovery_option": "none"}
                ],
                "tradeoffs": ["Placed TOP-CLASSES immediately before TOP-INHERIT; moved 1/6 topics to optional work."],
                "self_evaluation": "SHOULD_BE_STRIPPED_SECRET",
            }

            with self.assertRaises(review_flow.GateBlockedError):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=budget_free_draft,
                    student_requirements={"strategy": "80/20", "exam_guidance": guidance},
                    course_map=course_map,
                    evidence_products=synth,
                    raw_subparts=reconciled["question_bank"],
                    revision=1,
                    planner_context_id=dispatch["context_id"],
                    simplified_planning=True,
                )

            intake.approve_gate(root, "draft", revision=1)

            # Retired features (e.g. mock, diagnostic task, daily_totals) are rejected in simplified planning!
            with self.assertRaises(review_flow.ReviewerBundleError):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=budget_free_draft,
                    student_requirements={"strategy": "80/20"},
                    course_map=course_map,
                    evidence_products=synth,
                    raw_subparts=reconciled["question_bank"],
                    mock={"id": "M01"},
                    revision=1,
                    planner_context_id=dispatch["context_id"],
                    simplified_planning=True,
                )

            bad_diag_draft = copy.deepcopy(budget_free_draft)
            bad_diag_draft["study_plan"]["tasks"].append({"id": "T99", "kind": "diagnostic", "title": "Baseline diagnostic"})
            with self.assertRaises(review_flow.ReviewerBundleError):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=bad_diag_draft,
                    student_requirements={"strategy": "80/20"},
                    course_map=course_map,
                    evidence_products=synth,
                    raw_subparts=reconciled["question_bank"],
                    revision=1,
                    planner_context_id=dispatch["context_id"],
                    simplified_planning=True,
                )

            for retired in ({"daily_totals": {"D1": 60}},
                            {"optional_topics": [{"tasks": [{"id": "T99", "kind": "mock"}]}]}):
                with self.subTest(retired=retired), self.assertRaises(review_flow.ReviewerBundleError):
                    review_flow.prepare_reviewer_bundle(
                        root, draft={**budget_free_draft, "study_plan": {**study_plan, **retired}},
                        student_requirements={"strategy": "80/20"}, course_map=course_map,
                        evidence_products=synth, raw_subparts=reconciled["question_bank"],
                        revision=1, planner_context_id=dispatch["context_id"], simplified_planning=True,
                    )

            # Valid budget-free reviewer bundle succeeds and strips planner self-evaluation
            from tests.publication_fixture import FIVE_AUDITS, seed_minimal_planning_artifacts
            for task in study_plan.get("tasks", []) + study_plan.get("optional_tasks", []):
                if task.get("kind") == "read":
                    just = task.setdefault("justification", {})
                    if not just.get("without_it"):
                        just["without_it"] = f"Without the worked example in {task.get('title')}, students cannot complete the paired exercise."
                        just.pop("requires_resolution", None)
                        study_plan.setdefault("reading_justifications", {})[task["id"]] = just
            seed_minimal_planning_artifacts(root, study_plan, course_map=course_map)
            bundle = review_flow.prepare_reviewer_bundle(
                root,
                draft=budget_free_draft,
                student_requirements={"strategy": "80/20", "exam_guidance": guidance},
                course_map=course_map,
                evidence_products=synth,
                raw_subparts=reconciled["question_bank"],
                revision=1,
                planner_context_id=dispatch["context_id"],
                simplified_planning=True,
                write=True,
            )
            self.assertTrue(bundle["fresh_context"])
            self.assertNotIn("SHOULD_BE_STRIPPED_SECRET", str(bundle))
            self.assertNotIn("mock_leakage", bundle["review_instructions"]["challenge_areas"])
            self.assertNotIn("workload_feasibility", bundle["review_instructions"]["challenge_areas"])

            # 4. Budget-free review findings (no time_cut required!) & parent adjudication (no time_tradeoff or daily_totals!)
            review_out = {
                "audits": FIVE_AUDITS,
                "reading_minimality_audit": READING_AUDIT,
                "findings": [
                    {
                        "id": "R1",
                        "impact": "high",
                        "location": "TOP-INHERIT/FAM-OVERRIDE",
                        "evidence": "exam_2025.pdf p. 1-2 tests dynamic dispatch with shadowed field.",
                        "smallest_fix": "Keep dynamic dispatch variant in optional tasks and cite pp. 1-2.",
                    }
                ],
                "checked_evidence": [
                    {"target": "TOP-INHERIT", "ref": "exam_2025.pdf#p1-2", "check": "verified 5/6 topic union and subpart refs"},
                    {"target": "TOP-SERIAL", "ref": "exam_2023.pdf#p3", "check": "confirmed excluded by guidance while keeping 4/6 count"},
                ],
            }
            val = review_flow.validate_reviewer_output(review_out, budget_free=True)
            self.assertTrue(val["ok"], val["errors"])

            adj = review_flow.record_adjudication(
                root,
                review_output=review_out,
                decisions=[
                    {
                        "finding_id": "R1",
                        "disposition": "accept",
                        "reason": "Dynamic dispatch variant belongs in optional work with exact page range.",
                        "evidence": "exam_2025.pdf#p1-2",
                        "material": True,
                    }
                ],
                draft=budget_free_draft,
                revision=1,
                budget_free=True,
                write=True,
            )
            self.assertTrue(adj["requires_rereview"])
            self.assertEqual(adj["next_action"], "independent_rereview")
            self.assertEqual(adj["target_revision"], 2)

            # 5. Final-check policy: failed/timed-out triggered check records unverified_final_check without silent downgrade
            route = review_flow.decide_final_check_route(
                "automatic",
                risk_signals={"major_revision": True},
                draft_review_completed=True,
                root=root,
                revision=2,
                write=True,
            )
            self.assertTrue(route["run_final_checker"])
            failed = review_flow.record_final_check_outcome(
                root,
                route_decision=route,
                outcome="timed_out",
                failure_reason="Final checker exceeded timeout",
                revision=2,
            )
            self.assertEqual(failed["status"], "unverified_final_check")
            self.assertFalse(failed["overall_success"])
            self.assertFalse(failed["downgraded_to_scripts_only"])
            self.assertTrue(failed["retry_offered"])

    def test_integrated_intake_to_material_reconciliation_to_plan_and_major_rewrite_flow(self) -> None:
        from tests.test_intake import make_base_capabilities

        caps = make_base_capabilities()
        inventory = {
            "files": {
                "Course 01 - Classes.pdf": {"source_id": "C01", "locator": "Course 01 - Classes.pdf", "role": "course", "file_type": "pdf", "status": "indexed"},
                "Course 03 - Inheritance.pdf": {"source_id": "C03", "locator": "Course 03 - Inheritance.pdf", "role": "course", "file_type": "pdf", "status": "indexed"},
                "TD 04.pdf": {"source_id": "TD04", "locator": "TD 04.pdf", "role": "td", "file_type": "pdf", "status": "indexed"},
                "exam_2023.pdf": {"source_id": "EX23", "locator": "exam_2023.pdf", "role": "exam", "file_type": "pdf", "status": "indexed"},
                "exam_2025.pdf": {"source_id": "EX25", "locator": "exam_2025.pdf", "role": "exam", "file_type": "pdf", "status": "indexed"},
            }
        }
        course_map, reconciled = _make_six_paper_fixture()
        for topic in course_map["topics"]:
            if topic.get("locator") and not topic.get("justification"):
                topic["justification"] = {
                    "without_it": f"Without the definitions and worked example in {topic['title']}, students cannot complete the paired exercises."
                }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "POO"
            root.mkdir()
            # #19 Intake
            form = intake.build_intake_form({}, inventory, caps, root=root, persist=True)
            reply = (
                "accept suggestions, "
                "execution autonomous, "
                "language English, "
                "professor messages: Focus on Inheritance, "
                "exclusions: Serialization"
            )
            parsed = intake.parse_intake_reply(form, reply, {}, caps)
            validated = intake.validate_model_and_consent(
                {**parsed["answers"], "roles": parsed["role_selections"]},
                caps,
                parsed["grants"],
                consent=parsed["consent"],
                has_courses=form["has_courses"],
                has_td_tp=form["has_td_tp"],
                has_exams=bool(parsed["has_exams"]),
                needs_visual_escalation=form["needs_visual_escalation"],
                role_fallbacks=parsed["fallbacks"],
            )
            self.assertTrue(validated["ok"], validated["blockers"])
            eff = validated["effective_settings"]

            # #21 Synthesis + #22 Study Plan directly from #19 effective_settings
            synth = synthesis.synthesize_evidence(reconciled, course_map=course_map, profile=eff)
            plan = synthesis.build_study_plan(synth, course_map=course_map, profile=eff, root=root, write=True)
            self.assertNotIn("strategy", plan)
            self.assertEqual(plan["plan_model"], "progressive")
            self.assertIn("TOP-SERIAL", [e["topic_id"] for e in plan["excluded"]])
            self.assertTrue((root / ".exam-prep" / "planning" / "study-plan.json").is_file())

            # Major rewrite adjudication routes back to fresh matching planner
            intake.init_approval_gates(root, execution="autonomous", revision=1)
            maj_audits = copy.deepcopy(FIVE_AUDITS)
            maj_audits["progression"]["status"] = "fail"
            maj_audits["progression"]["evidence"] = "Missing prerequisite ordering in draft for TOP-INHERIT."
            maj_audits["progression"]["checks"]["prerequisites_before_dependents"]["status"] = "fail"
            maj_audits["progression"]["checks"]["prerequisites_before_dependents"]["evidence"] = (
                "TOP-INHERIT appears before prerequisite TOP-CLASSES in the draft."
            )
            review_out = {
                "audits": maj_audits,
                "reading_minimality_audit": READING_AUDIT,
                "findings": [
                    {
                        "id": "R-MAJ",
                        "impact": "critical",
                        "location": "TOP-INHERIT",
                        "evidence": "Missing prerequisite ordering in draft.",
                        "smallest_fix": "Rebuild topic order with TOP-CLASSES before TOP-INHERIT.",
                    }
                ],
                "checked_evidence": [{"target": "TOP-INHERIT", "ref": "Course 03 - Inheritance.pdf#p12", "check": "verified prerequisite chain"}],
            }
            adj = review_flow.record_adjudication(
                root,
                review_output=review_out,
                decisions=[
                    {
                        "finding_id": "R-MAJ",
                        "disposition": "accept",
                        "reason": "Prerequisite ordering must be rebuilt cleanly.",
                        "evidence": "Course 03 - Inheritance.pdf#p12",
                        "major_rewrite": True,
                    }
                ],
                revision=1,
                budget_free=True,
                write=True,
            )
            self.assertEqual(adj["next_action"], "return_to_matching_planner")
            self.assertEqual(adj["target_role"], "fresh_planner")

            # Missing independent draft review blocks verification under all policies (including scripts_only)
            blocked_route = review_flow.decide_final_check_route("scripts_only", draft_review_completed=False)
            self.assertFalse(blocked_route["ok"])
            self.assertEqual(blocked_route["status"], "blocked_missing_draft_review")
            blocked_out = review_flow.record_final_check_outcome(
                root,
                route_decision=blocked_route,
                outcome="passed",
                revision=2,
            )
            self.assertFalse(blocked_out["overall_success"])
            self.assertEqual(blocked_out["status"], "blocked_missing_draft_review")


if __name__ == "__main__":
    unittest.main()
