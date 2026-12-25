"""Deterministic CI tests for scripts/schedule.py and v1.2.0 checklist scheduling (D07-D09, D14, D16, D18, D19, E05)."""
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


class TestAvailabilityWindows(unittest.TestCase):
    def test_d07_gross_to_net_single_deduction_and_break_splitting(self) -> None:
        from scripts import schedule

        # D07: 12 hours gross (720 min) in three equal 240-min blocks;
        # each block deducts 20 min break + 10 min buffer once -> 210 min net per block, 630 min total.
        raw_scalar = {
            "timezone": "UTC",
            "availability_mode": "gross",
            "days": [
                {
                    "day_id": "D1",
                    "windows": [
                        {
                            "window_id": "W1",
                            "start": "08:00",
                            "end": "12:00",
                            "gross_min": 240,
                            "break_min": 20,
                            "contingency_min": 10,
                        }
                    ],
                },
                {
                    "day_id": "D2",
                    "windows": [
                        {
                            "window_id": "W1",
                            "start": "08:00",
                            "end": "12:00",
                            "gross_min": 240,
                            "break_min": 20,
                            "contingency_min": 10,
                        }
                    ],
                },
                {
                    "day_id": "D3",
                    "windows": [
                        {
                            "window_id": "W1",
                            "start": "08:00",
                            "end": "12:00",
                            "gross_min": 240,
                            "break_min": 20,
                            "contingency_min": 10,
                        }
                    ],
                },
            ],
        }
        avail = schedule.normalize_availability(raw_scalar)
        self.assertEqual(avail["capacity_min"], 630)
        self.assertEqual(avail["gross_min"], 720)
        self.assertEqual(avail["deducted_min"], 90)
        self.assertFalse(avail["reference_only"])
        self.assertEqual([d["capacity_min"] for d in avail["days"]], [210, 210, 210])
        for d in avail["days"]:
            self.assertEqual(d["windows"][0]["net_min"], 210)
            self.assertEqual(d["windows"][0]["continuity"], "confirmed")
            self.assertEqual(d["windows"][0]["timezone"], "UTC")

        # Explicit break + contingency intervals split a gross block around them once.
        raw_split = {
            "timezone": "Europe/Paris",
            "availability_mode": "gross",
            "days": [
                {
                    "day_id": "D1",
                    "windows": [
                        {
                            "window_id": "W1",
                            "start": "09:00",
                            "end": "13:00",
                            "gross_min": 240,
                            "breaks": [{"start": "11:00", "end": "11:20", "label": "rest"}],
                            "contingency": {"start": "12:50", "end": "13:00"},
                        }
                    ],
                }
            ],
        }
        split_avail = schedule.normalize_availability(raw_split)
        self.assertEqual(split_avail["capacity_min"], 210)
        wins = split_avail["days"][0]["windows"]
        self.assertEqual(len(wins), 2)
        self.assertEqual((wins[0]["window_id"], wins[0]["start"], wins[0]["end"], wins[0]["net_min"]), ("W1a", "09:00", "11:00", 120))
        self.assertEqual((wins[1]["window_id"], wins[1]["start"], wins[1]["end"], wins[1]["net_min"]), ("W1b", "11:20", "12:50", 90))
        self.assertEqual(wins[0]["timezone"], "Europe/Paris")

        # Attempting to double-deduct breaks from an already-net window is rejected.
        raw_double = {
            "timezone": "UTC",
            "days": [
                {
                    "day_id": "D1",
                    "windows": [
                        {
                            "window_id": "W1",
                            "start": "09:00",
                            "end": "11:00",
                            "net_min": 120,
                            "availability_mode": "net",
                            "break_min": 15,
                        }
                    ],
                }
            ],
        }
        with self.assertRaises(schedule.ScheduleValidationError) as ctx:
            schedule.normalize_availability(raw_double)
        self.assertTrue(any(v["code"] == "double_deduction" for v in ctx.exception.violations))

    def test_d08_half_open_adjacent_vs_overlap_cutoff_clipping_and_total_only(self) -> None:
        from scripts import schedule

        # Adjacent half-open windows [09:00, 10:00) and [10:00, 11:00) are valid;
        # exam_cutoff clips [10:00, 11:00) to [10:00, 10:30) and drops [11:00, 12:00).
        avail = schedule.normalize_availability(
            {
                "timezone": "UTC",
                "exam_cutoff": "10:30",
                "days": [
                    {
                        "day_id": "D1",
                        "windows": [
                            {"window_id": "W1", "start": "09:00", "end": "10:00", "net_min": 60},
                            {"window_id": "W2", "start": "10:00", "end": "11:00", "net_min": 60},
                            {"window_id": "W3", "start": "11:00", "end": "12:00", "net_min": 60},
                        ],
                    },
                    {"day_id": "D2", "windows": []},  # explicit day off
                ],
            }
        )
        self.assertEqual(avail["capacity_min"], 90)
        self.assertEqual(avail["days"][0]["capacity_min"], 90)
        self.assertEqual([w["window_id"] for w in avail["days"][0]["windows"]], ["W1", "W2"])
        self.assertEqual(avail["days"][0]["windows"][1]["end"], "10:30")
        self.assertEqual(avail["days"][0]["windows"][1]["net_min"], 30)
        self.assertEqual(avail["days"][1]["windows"], [])
        self.assertEqual(avail["days"][1]["capacity_min"], 0)
        self.assertEqual(len(avail["clipped_windows"]), 2)

        # Overlapping windows are rejected.
        with self.assertRaises(schedule.ScheduleValidationError) as ctx_ov:
            schedule.normalize_availability(
                {
                    "timezone": "UTC",
                    "days": [
                        {
                            "day_id": "D1",
                            "windows": [
                                {"window_id": "W1", "start": "09:00", "end": "10:30", "net_min": 90},
                                {"window_id": "W2", "start": "10:00", "end": "11:00", "net_min": 60},
                            ],
                        }
                    ],
                }
            )
        self.assertTrue(any(v["code"] == "overlapping_windows" for v in ctx_ov.exception.violations))

        # Unpaired clock boundary and mismatched duration are rejected.
        with self.assertRaises(schedule.ScheduleValidationError) as ctx_unp:
            schedule.normalize_availability(
                {"timezone": "UTC", "days": [{"day_id": "D1", "windows": [{"window_id": "W1", "start": "09:00", "net_min": 60}]}]}
            )
        self.assertTrue(any(v["code"] == "unpaired_clock" for v in ctx_unp.exception.violations))

        with self.assertRaises(schedule.ScheduleValidationError) as ctx_dur:
            schedule.normalize_availability(
                {"timezone": "UTC", "days": [{"day_id": "D1", "windows": [{"window_id": "W1", "start": "09:00", "end": "10:00", "net_min": 45}]}]}
            )
        self.assertTrue(any(v["code"] == "clock_duration_mismatch" for v in ctx_dur.exception.violations))

        # Total-only undated budget marks continuity: "unconfirmed".
        undated = schedule.normalize_availability({"timezone": "UTC", "total_min": 180})
        self.assertEqual(undated["capacity_min"], 180)
        self.assertEqual(undated["days"][0]["day_id"], "B1")
        self.assertEqual(undated["days"][0]["windows"][0]["continuity"], "unconfirmed")
        self.assertTrue(undated["continuity_unconfirmed"])

        # ISO datetime exam_cutoff across days clips properly.
        iso_avail = schedule.normalize_availability(
            {
                "timezone": "UTC",
                "exam_cutoff": "2026-06-10T11:00:00Z",
                "days": [
                    {
                        "day_id": "D1",
                        "windows": [
                            {"window_id": "W1", "start": "2026-06-10T09:00:00Z", "end": "2026-06-10T12:00:00Z", "net_min": 180}
                        ],
                    },
                    {
                        "day_id": "D2",
                        "windows": [
                            {"window_id": "W1", "start": "2026-06-11T09:00:00Z", "end": "2026-06-11T10:00:00Z", "net_min": 60}
                        ],
                    },
                ],
            }
        )
        self.assertEqual(iso_avail["capacity_min"], 120)
        self.assertEqual(iso_avail["days"][0]["windows"][0]["net_min"], 120)
        self.assertEqual(iso_avail["days"][1]["windows"], [])

        # Zero-minute budget activates reference_only mode.
        zero = schedule.normalize_availability({"timezone": "UTC", "total_min": 0})
        self.assertEqual(zero["capacity_min"], 0)
        self.assertTrue(zero["reference_only"])


class TestScheduleIndex(unittest.TestCase):
    def _sample_avail(self) -> dict:
        from scripts import schedule

        return schedule.normalize_availability(
            {
                "timezone": "UTC",
                "days": [
                    {
                        "day_id": "D1",
                        "windows": [
                            {"window_id": "W1", "start": "09:00", "end": "10:00", "net_min": 60}
                        ],
                    }
                ],
            }
        )

    def _sample_tasks(self) -> list[dict]:
        return [
            {"id": "T01", "day": "D1", "window": "W1", "start": 0, "end": 25, "min": 25, "kind": "learn"},
            {"id": "T02", "day": "D1", "window": "W1", "start": 25, "end": 55, "min": 30, "kind": "practice"},
            {"id": "T09", "day": "extra", "min": 15, "kind": "retry"},
        ]

    def test_canonical_en_dash_render_and_dual_dash_parse_localized_prose(self) -> None:
        from scripts import schedule

        avail = self._sample_avail()
        tasks = self._sample_tasks()
        rendered = schedule.format_schedule_index(avail, tasks)
        expected = "\n".join(
            [
                "- T01 | D1/W1 | 0\u201325 | 25 min",
                "- T02 | D1/W1 | 25\u201355 | 30 min",
                "- T09 | extra | 15 min",
                "- D1 | 55/60 min",
                "- +15 min",
            ]
        )
        self.assertEqual(rendered, expected)

        # Localized French prose around canonical en-dash index validates identically.
        fr_plan = f"# Plan d'étude\n\nRépartition quotidienne :\n\n{rendered}\n"
        res_en = schedule.validate_schedule_index(fr_plan, avail, tasks)
        self.assertTrue(res_en["ok"])

        # ASCII hyphen '-' is also accepted when parsing.
        ascii_plan = fr_plan.replace("\u2013", "-")
        res_ascii = schedule.validate_schedule_index(ascii_plan, avail, tasks)
        self.assertTrue(res_ascii["ok"])

    def test_d16_e05_index_rejects_mismatches_even_when_daily_totals_agree(self) -> None:
        from scripts import schedule

        avail = self._sample_avail()
        tasks = self._sample_tasks()

        # D16: Swap 5 minutes between T01 and T02 so day total stays 55/60 min.
        swapped = "\n".join(
            [
                "- T01 | D1/W1 | 0\u201320 | 20 min",
                "- T02 | D1/W1 | 20\u201355 | 35 min",
                "- T09 | extra | 15 min",
                "- D1 | 55/60 min",
                "- +15 min",
            ]
        )
        res_swap = schedule.validate_schedule_index(swapped, avail, tasks)
        self.assertFalse(res_swap["ok"])
        self.assertTrue(any(v["code"] in {"index_offset_mismatch", "index_duration_mismatch"} for v in res_swap["violations"]))

        # E05: Change one index duration without changing day summary (or internal end-start mismatch).
        dur_drift = "\n".join(
            [
                "- T01 | D1/W1 | 0\u201325 | 20 min",
                "- T02 | D1/W1 | 25\u201355 | 35 min",
                "- T09 | extra | 15 min",
                "- D1 | 55/60 min",
                "- +15 min",
            ]
        )
        res_drift = schedule.validate_schedule_index(dur_drift, avail, tasks)
        self.assertFalse(res_drift["ok"])
        self.assertTrue(any(v["code"] == "index_duration_span_mismatch" for v in res_drift["violations"]))

        # Reordered tasks rejected.
        reordered = "\n".join(
            [
                "- T02 | D1/W1 | 25\u201355 | 30 min",
                "- T01 | D1/W1 | 0\u201325 | 25 min",
                "- T09 | extra | 15 min",
                "- D1 | 55/60 min",
                "- +15 min",
            ]
        )
        res_ord = schedule.validate_schedule_index(reordered, avail, tasks)
        self.assertFalse(res_ord["ok"])
        self.assertTrue(any(v["code"] == "index_order_mismatch" for v in res_ord["violations"]))

        # Duplicate task ID rejected.
        dup = "\n".join(
            [
                "- T01 | D1/W1 | 0\u201325 | 25 min",
                "- T01 | D1/W1 | 0\u201325 | 25 min",
                "- T02 | D1/W1 | 25\u201355 | 30 min",
                "- T09 | extra | 15 min",
                "- D1 | 55/60 min",
                "- +15 min",
            ]
        )
        res_dup = schedule.validate_schedule_index(dup, avail, tasks)
        self.assertFalse(res_dup["ok"])
        self.assertTrue(any(v["code"] == "index_duplicate_id" for v in res_dup["violations"]))

        # Window mismatch rejected.
        bad_win = "\n".join(
            [
                "- T01 | D1/W2 | 0\u201325 | 25 min",
                "- T02 | D1/W1 | 25\u201355 | 30 min",
                "- T09 | extra | 15 min",
                "- D1 | 55/60 min",
                "- +15 min",
            ]
        )
        res_win = schedule.validate_schedule_index(bad_win, avail, tasks)
        self.assertFalse(res_win["ok"])
        self.assertTrue(any(v["code"] == "index_window_mismatch" for v in res_win["violations"]))


class TestDependenciesAndChains(unittest.TestCase):
    def test_d09_separate_needs_soft_needs_two_parent_and_cycle(self) -> None:
        from scripts import schedule

        # Vocabulary task with no hard needs following an unrelated sorting exercise is independent.
        # Two-parent task waits for both T01 and T02; soft_needs does not block an independent branch.
        ok_tasks = [
            {"id": "T01", "day": "D1", "kind": "learn", "topics": ["sorting"], "needs": [], "soft_needs": []},
            {"id": "T02", "day": "D1", "kind": "learn", "topics": ["vocab"], "needs": [], "soft_needs": ["T01"]},
            {"id": "T03", "day": "D1", "kind": "practice", "topics": ["sorting", "vocab"], "needs": ["T01", "T02"]},
        ]
        res = schedule.validate_dependencies(ok_tasks)
        self.assertTrue(res["ok"], res["violations"])

        # Cycle rejected explicitly.
        cyclic = [
            {"id": "T01", "day": "D1", "kind": "learn", "topics": ["a"], "needs": ["T02"]},
            {"id": "T02", "day": "D1", "kind": "practice", "topics": ["a"], "needs": ["T01"]},
        ]
        res_cyc = schedule.validate_dependencies(cyclic)
        self.assertFalse(res_cyc["ok"])
        self.assertTrue(any(v["code"] == "dependency_cycle" for v in res_cyc["violations"]))

        # Missing dependency rejected.
        missing = [
            {"id": "T01", "day": "D1", "kind": "practice", "topics": ["a"], "needs": ["T99"]},
        ]
        res_miss = schedule.validate_dependencies(missing)
        self.assertFalse(res_miss["ok"])
        self.assertTrue(any(v["code"] == "missing_dependency" for v in res_miss["violations"]))

        # Core task cannot have an optional/extra task as hard prerequisite.
        opt_prereq = [
            {"id": "T01", "day": "D1", "kind": "practice", "topics": ["a"], "needs": ["T09"]},
            {"id": "T09", "day": "extra", "kind": "learn", "topics": ["a"], "needs": []},
        ]
        res_opt = schedule.validate_dependencies(opt_prereq)
        self.assertFalse(res_opt["ok"])
        self.assertTrue(any(v["code"] == "optional_hard_prereq" for v in res_opt["violations"]))

    def test_d18_prereq_topics_mastered_completed_and_archived_records(self) -> None:
        from scripts import schedule

        profile = {
            "completed": ["T00"],
            "mastered_topics": ["basics"],
            "completed_topics": ["vectors"],
            "completed_records": [
                {"id": "T00", "topics": ["matrices"], "kind": "learn"},
                {"id": "T00b", "topics": ["eigenvalues"], "kind": "practice"},
            ],
        }
        tasks_ok = [
            {
                "id": "T01",
                "day": "D1",
                "kind": "practice",
                "topics": ["matrices"],
                "needs": ["T00"],
                "prereq_topics": ["basics", "vectors", "matrices"],
            },
            {
                "id": "T02",
                "day": "D1",
                "kind": "learn",
                "topics": ["graphs"],
                "needs": [],
                "prereq_topics": [],
            },
            {
                "id": "T03",
                "day": "D1",
                "kind": "practice",
                "topics": ["graphs"],
                "needs": [],
                "prereq_topics": ["graphs"],
            },
        ]
        res = schedule.validate_dependencies(tasks_ok, profile=profile)
        self.assertTrue(res["ok"], res["violations"])

        # Archived practice task (not kind=learn) does NOT satisfy prereq_topics.
        tasks_bad = [
            {
                "id": "T01",
                "day": "D1",
                "kind": "practice",
                "topics": ["spectral"],
                "needs": [],
                "prereq_topics": ["eigenvalues"],
            }
        ]
        res_bad = schedule.validate_dependencies(tasks_bad, profile=profile)
        self.assertFalse(res_bad["ok"])
        self.assertTrue(any(v["code"] == "unsatisfied_prereq_topic" for v in res_bad["violations"]))

    def test_d18_suspicious_chain_flagged_unless_supported_or_justified(self) -> None:
        from scripts import schedule

        chain_tasks = [
            {"id": "T01", "day": "D1", "kind": "learn", "topics": ["sorting"], "needs": []},
            {"id": "T02", "day": "D1", "kind": "practice", "topics": ["vocab"], "needs": ["T01"]},
            {"id": "T03", "day": "D1", "kind": "practice", "topics": ["matrices"], "needs": ["T02"]},
        ]

        # Unsupported 3-task cross-topic single-predecessor chain fails.
        res_flag = schedule.validate_dependencies(chain_tasks, course_map={"topics": []})
        self.assertFalse(res_flag["ok"])
        self.assertTrue(any(v["code"] == "suspicious_chain" for v in res_flag["violations"]))
        self.assertEqual(len(res_flag["suspicious_chains"]), 1)

        # Supported by course_map prerequisite edges passes.
        cmap = {
            "topics": [
                {"topic_id": "sorting", "prerequisites": []},
                {"topic_id": "vocab", "prerequisites": ["sorting"]},
                {"topic_id": "matrices", "prerequisites": ["vocab"]},
            ]
        }
        res_map = schedule.validate_dependencies(chain_tasks, course_map=cmap)
        self.assertTrue(res_map["ok"], res_map["violations"])

        # Justified chain passes and is recorded.
        justified = [
            dict(chain_tasks[0]),
            dict(chain_tasks[1], chain_justification="Uses sorting terms defined in T01"),
            dict(chain_tasks[2], chain_justification="Applies vocab indexing from T02"),
        ]
        res_just = schedule.validate_dependencies(justified, course_map={"topics": []})
        self.assertTrue(res_just["ok"], res_just["violations"])
        self.assertEqual(len(res_just["justified_chains"]), 1)

        # Making cross-topic links soft_needs removes the suspicious chain.
        soft = [
            {"id": "T01", "day": "D1", "kind": "learn", "topics": ["sorting"], "needs": []},
            {"id": "T02", "day": "D1", "kind": "practice", "topics": ["vocab"], "needs": [], "soft_needs": ["T01"]},
            {"id": "T03", "day": "D1", "kind": "practice", "topics": ["matrices"], "needs": [], "soft_needs": ["T02"]},
        ]
        res_soft = schedule.validate_dependencies(soft, course_map={"topics": []})
        self.assertTrue(res_soft["ok"], res_soft["violations"])


class TestFullScheduleValidation(unittest.TestCase):
    def test_d08_cross_window_mock_overlap_order_cutoff_and_unconfirmed_continuity(self) -> None:
        from scripts import schedule

        two_60 = schedule.normalize_availability(
            {
                "timezone": "UTC",
                "days": [
                    {
                        "day_id": "D1",
                        "windows": [
                            {"window_id": "W1", "start": "09:00", "end": "10:00", "net_min": 60},
                            {"window_id": "W2", "start": "11:00", "end": "12:00", "net_min": 60},
                        ],
                    }
                ],
            }
        )

        # 90-min mock cannot fit in a 60-min window even though daily capacity is 120 min.
        bad_mock = {
            "tasks": [
                {
                    "id": "T01",
                    "day": "D1",
                    "window": "W1",
                    "start": 0,
                    "end": 90,
                    "min": 90,
                    "kind": "mock",
                    "topics": ["vectors"],
                    "needs": [],
                    "pacing": "Spend 45 min on part A and 45 min on part B.",
                }
            ]
        }
        res_cross = schedule.validate_schedule(two_60, bad_mock)
        self.assertFalse(res_cross["ok"])
        self.assertTrue(any(v["code"] == "window_overflow" for v in res_cross["violations"]))

        # Shorter labeled timed practice fits in W1 with feedback in W2.
        ok_practice = {
            "tasks": [
                {
                    "id": "T01",
                    "day": "D1",
                    "window": "W1",
                    "start": 0,
                    "end": 45,
                    "min": 45,
                    "kind": "practice",
                    "topics": ["vectors"],
                    "needs": [],
                    "stuck": "After 5 min, check Ex 1.1 then retry on a blank sheet.",
                },
                {
                    "id": "T02",
                    "day": "D1",
                    "window": "W2",
                    "start": 0,
                    "end": 15,
                    "min": 15,
                    "kind": "review",
                    "topics": ["vectors"],
                    "needs": ["T01"],
                },
            ]
        }
        plan_ok = schedule.format_schedule_index(two_60, ok_practice["tasks"])
        res_ok = schedule.validate_schedule(two_60, ok_practice, plan_text=plan_ok)
        self.assertTrue(res_ok["ok"], res_ok["violations"])

        # Overlapping task offsets in W1 rejected.
        overlap_tasks = {
            "tasks": [
                {
                    "id": "T01",
                    "day": "D1",
                    "window": "W1",
                    "start": 0,
                    "end": 35,
                    "min": 35,
                    "kind": "learn",
                    "topics": ["vectors"],
                    "needs": [],
                    "stuck": "After 4 min, review the definition and continue.",
                },
                {
                    "id": "T02",
                    "day": "D1",
                    "window": "W1",
                    "start": 30,
                    "end": 55,
                    "min": 25,
                    "kind": "practice",
                    "topics": ["vectors"],
                    "needs": [],
                    "stuck": "After 5 min, check Ex 1.1 and retry.",
                },
            ]
        }
        res_ov = schedule.validate_schedule(two_60, overlap_tasks)
        self.assertFalse(res_ov["ok"])
        self.assertTrue(any(v["code"] == "task_overlap" for v in res_ov["violations"]))

        # Out-of-order windows rejected.
        ooo_tasks = {
            "tasks": [
                {
                    "id": "T01",
                    "day": "D1",
                    "window": "W2",
                    "start": 0,
                    "end": 20,
                    "min": 20,
                    "kind": "review",
                    "topics": ["vectors"],
                    "needs": [],
                },
                {
                    "id": "T02",
                    "day": "D1",
                    "window": "W1",
                    "start": 0,
                    "end": 20,
                    "min": 20,
                    "kind": "review",
                    "topics": ["vectors"],
                    "needs": [],
                },
            ]
        }
        res_ooo = schedule.validate_schedule(two_60, ooo_tasks)
        self.assertFalse(res_ooo["ok"])
        self.assertTrue(any(v["code"] == "tasks_out_of_order" for v in res_ooo["violations"]))

        # Authentic mock rejected in unconfirmed-continuity window; timed practice allowed.
        undated = schedule.normalize_availability({"timezone": "UTC", "total_min": 120})
        mock_in_undated = {
            "tasks": [
                {
                    "id": "T01",
                    "day": "B1",
                    "window": "W1",
                    "start": 0,
                    "end": 60,
                    "min": 60,
                    "kind": "mock",
                    "topics": ["vectors"],
                    "needs": [],
                    "pacing": "30 min per section, no peeking.",
                }
            ]
        }
        res_und = schedule.validate_schedule(undated, mock_in_undated)
        self.assertFalse(res_und["ok"])
        self.assertTrue(any(v["code"] == "mock_unconfirmed_continuity" for v in res_und["violations"]))

        practice_in_undated = {
            "tasks": [
                {
                    "id": "T01",
                    "day": "B1",
                    "window": "W1",
                    "start": 0,
                    "end": 45,
                    "min": 45,
                    "kind": "practice",
                    "topics": ["vectors"],
                    "needs": [],
                    "stuck": "After 5 min, read the worked example then retry.",
                }
            ]
        }
        res_up = schedule.validate_schedule(undated, practice_in_undated)
        self.assertTrue(res_up["ok"], res_up["violations"])

        # Task extending past exam_cutoff on an unclipped pre-built window dict is rejected.
        unclipped = {
            "timezone": "UTC",
            "exam_cutoff": "10:30",
            "days": [
                {
                    "day_id": "D1",
                    "timezone": "UTC",
                    "capacity_min": 120,
                    "windows": [
                        {
                            "day_id": "D1",
                            "window_id": "W1",
                            "start": "09:00",
                            "end": "11:00",
                            "net_min": 120,
                            "timezone": "UTC",
                            "continuity": "confirmed",
                            "exam_cutoff": "10:30",
                        }
                    ],
                }
            ],
        }
        post_cutoff = {
            "tasks": [
                {
                    "id": "T01",
                    "day": "D1",
                    "window": "W1",
                    "start": 60,
                    "end": 100,
                    "min": 40,
                    "kind": "review",
                    "topics": ["vectors"],
                    "needs": [],
                }
            ]
        }
        res_cut = schedule.validate_schedule(unclipped, post_cutoff)
        self.assertFalse(res_cut["ok"])
        self.assertTrue(any(v["code"] == "task_after_cutoff" for v in res_cut["violations"]))

    def test_d19_zero_minute_reference_mode(self) -> None:
        from scripts import schedule

        zero = schedule.normalize_availability({"timezone": "UTC", "total_min": 0})
        self.assertTrue(zero["reference_only"])

        # Empty tasks pass.
        empty_plan = schedule.format_schedule_index(zero, [])
        res_empty = schedule.validate_schedule(zero, {"tasks": []}, plan_text=empty_plan)
        self.assertTrue(res_empty["ok"], res_empty["violations"])
        self.assertTrue(res_empty["reference_only"])

        # Optional-only tasks pass.
        opt_only = {
            "tasks": [
                {
                    "id": "T09",
                    "day": "extra",
                    "min": 15,
                    "kind": "review",
                    "topics": ["vectors"],
                    "needs": [],
                }
            ]
        }
        opt_plan = schedule.format_schedule_index(zero, opt_only["tasks"])
        res_opt = schedule.validate_schedule(zero, opt_only, plan_text=opt_plan)
        self.assertTrue(res_opt["ok"], res_opt["violations"])

        # Scheduled core task rejected in zero-minute mode.
        core_in_zero = {
            "tasks": [
                {
                    "id": "T01",
                    "day": "B1",
                    "window": "W1",
                    "start": 0,
                    "end": 20,
                    "min": 20,
                    "kind": "review",
                    "topics": ["vectors"],
                    "needs": [],
                }
            ]
        }
        res_core = schedule.validate_schedule(zero, core_in_zero)
        self.assertFalse(res_core["ok"])
        self.assertTrue(any(v["code"] == "zero_capacity_core_task" for v in res_core["violations"]))

        # Held mock rejected even if marked extra in zero-minute mode.
        mock_in_zero = {
            "tasks": [
                {
                    "id": "T09",
                    "day": "extra",
                    "min": 30,
                    "kind": "mock",
                    "topics": ["vectors"],
                    "needs": [],
                    "pacing": "15 min per problem.",
                }
            ]
        }
        res_mock = schedule.validate_schedule(zero, mock_in_zero)
        self.assertFalse(res_mock["ok"])
        self.assertTrue(any(v["code"] == "zero_capacity_mock" for v in res_mock["violations"]))

    def test_d14_priority_coverage_rejects_uncovered_and_extra_only(self) -> None:
        from scripts import schedule

        avail = schedule.normalize_availability(
            {"timezone": "UTC", "days": [{"day_id": "D1", "windows": [{"window_id": "W1", "net_min": 60}]}]}
        )
        priorities = {
            "priorities": [
                {"family_id": "FAM01", "tier": "core", "high_value": True, "topic_ids": ["vectors"]},
                {"family_id": "FAM02", "tier": "high", "high_value": True, "topic_ids": ["matrices"]},
                {"family_id": "FAM03", "tier": "core", "high_value": True, "topic_ids": ["eigenvalues"]},
            ]
        }
        # FAM01 covered by core task, FAM02 only in extra (must FAIL), FAM03 omitted with complete reason/cost/recovery.
        tasks_doc = {
            "tasks": [
                {
                    "id": "T01",
                    "day": "D1",
                    "window": "W1",
                    "start": 0,
                    "end": 30,
                    "min": 30,
                    "kind": "practice",
                    "family_id": "FAM01",
                    "topics": ["vectors"],
                    "needs": [],
                    "stuck": "After 5 min, check Ex 1.1 worked solution then retry.",
                },
                {
                    "id": "T09",
                    "day": "extra",
                    "min": 20,
                    "kind": "retry",
                    "family_id": "FAM02",
                    "topics": ["matrices"],
                    "needs": [],
                    "stuck": "After 4 min, revisit row reduction notes then retry.",
                },
            ],
            "omissions": {
                "FAM03": {
                    "reason": "Insufficient net time on D1",
                    "cost": "Misses 1 low-frequency variation",
                    "recovery_option": "Use a 25-min spare block if freed",
                }
            },
        }
        res_fail = schedule.validate_schedule(avail, tasks_doc, topic_priorities=priorities)
        self.assertFalse(res_fail["ok"])
        self.assertTrue(any(v["code"] == "uncovered_core_priority" and v.get("family_id") == "FAM02" for v in res_fail["violations"]))

        # Covering FAM02 via completed_evidence passes.
        res_ok = schedule.validate_schedule(
            avail,
            tasks_doc,
            topic_priorities=priorities,
            completed_evidence={"FAM02": ["T00"]},
        )
        self.assertTrue(res_ok["ok"], res_ok["violations"])

    def test_d18_practical_demanding_stuck_and_mock_pacing_rules(self) -> None:
        from scripts import schedule

        avail = schedule.normalize_availability(
            {"timezone": "UTC", "days": [{"day_id": "D1", "windows": [{"window_id": "W1", "net_min": 120}]}]}
        )

        # practical without stuck fails; demanding review without stuck fails;
        # mock without pacing fails; mock with stuck fails; non-time-boxed stuck fails.
        bad_tasks = [
            {"id": "T01", "day": "D1", "window": "W1", "start": 0, "end": 20, "min": 20, "kind": "practical", "topics": ["tp"], "needs": []},
            {"id": "T02", "day": "D1", "window": "W1", "start": 20, "end": 40, "min": 20, "kind": "review", "demanding": True, "topics": ["tp"], "needs": []},
            {"id": "T03", "day": "D1", "window": "W1", "start": 40, "end": 70, "min": 30, "kind": "mock", "topics": ["tp"], "needs": [], "stuck": "After 5 min, check hint."},
            {"id": "T04", "day": "D1", "window": "W1", "start": 70, "end": 90, "min": 20, "kind": "learn", "topics": ["tp"], "needs": [], "stuck": "Re-read your notes carefully."},
        ]
        res_bad = schedule.validate_schedule(avail, {"tasks": bad_tasks})
        self.assertFalse(res_bad["ok"])
        codes_by_task = {(v.get("task_id"), v["code"]) for v in res_bad["violations"]}
        self.assertIn(("T01", "missing_stuck_recovery"), codes_by_task)
        self.assertIn(("T02", "missing_stuck_recovery"), codes_by_task)
        self.assertIn(("T03", "missing_mock_pacing"), codes_by_task)
        self.assertIn(("T03", "mock_stuck_forbidden"), codes_by_task)
        self.assertIn(("T04", "stuck_not_timeboxed"), codes_by_task)

        # Valid practical, demanding review with time-boxed stuck, routine review without stuck, and mock with time_rule.
        good_tasks = [
            {
                "id": "T01",
                "day": "D1",
                "window": "W1",
                "start": 0,
                "end": 25,
                "min": 25,
                "kind": "practical",
                "topics": ["tp"],
                "needs": [],
                "stuck": "After 5 min, isolate the failing test case and compare expected output.",
            },
            {
                "id": "T02",
                "day": "D1",
                "window": "W1",
                "start": 25,
                "end": 45,
                "min": 20,
                "kind": "review",
                "demanding": True,
                "topics": ["tp"],
                "needs": [],
                "stuck": "After 4 minutes, summarize the invariant on a blank line.",
            },
            {
                "id": "T03",
                "day": "D1",
                "window": "W1",
                "start": 45,
                "end": 55,
                "min": 10,
                "kind": "review",
                "topics": ["tp"],
                "needs": [],
            },
            {
                "id": "T04",
                "day": "D1",
                "window": "W1",
                "start": 55,
                "end": 85,
                "min": 30,
                "kind": "mock",
                "topics": ["tp"],
                "needs": [],
                "time_rule": "15 min Q1, 15 min Q2; move on when the timer ends.",
            },
        ]
        res_good = schedule.validate_schedule(avail, {"tasks": good_tasks})
        self.assertTrue(res_good["ok"], res_good["violations"])


class TestChecklistV12Integration(unittest.TestCase):
    def _run_py(self, script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script), *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def _create_v12_subject(self, base: Path, *, capacity_spec: dict | None = None) -> Path:
        root = base / "algo prep"
        (root / "notes").mkdir(parents=True)
        (root / "notes" / "course.md").write_text("# Course\n", encoding="utf-8")
        (root / "notes" / "tp1.md").write_text("# TP 1\n", encoding="utf-8")
        (root / "exams").mkdir(parents=True)
        (root / "exams" / "mock-q1.md").write_text("# Q1\n", encoding="utf-8")
        ep = root / ".exam-prep"
        ep.mkdir()
        profile = {
            "schema_version": "1.2.0",
            "strategy": "B",
            "execution": "autonomous",
            "timezone": "UTC",
            "diagnostic": False,
            "topics": ["vectors", "matrices", "tp"],
            "excluded": [],
            "completed": [],
            "held": ["ex-q1"],
            "aliases": {},
        }
        if capacity_spec is None:
            profile["availability_mode"] = "gross"
            profile["days"] = [
                {
                    "day_id": "D1",
                    "windows": [
                        {
                            "window_id": "W1",
                            "start": "08:00",
                            "end": "12:00",
                            "gross_min": 240,
                            "break_min": 20,
                            "contingency_min": 10,
                        }
                    ],
                },
                {
                    "day_id": "D2",
                    "windows": [
                        {
                            "window_id": "W1",
                            "start": "08:00",
                            "end": "12:00",
                            "gross_min": 240,
                            "break_min": 20,
                            "contingency_min": 10,
                        }
                    ],
                },
                {
                    "day_id": "D3",
                    "windows": [
                        {
                            "window_id": "W1",
                            "start": "08:00",
                            "end": "12:00",
                            "gross_min": 240,
                            "break_min": 20,
                            "contingency_min": 10,
                        }
                    ],
                },
            ]
        else:
            profile.update(capacity_spec)
        (ep / "student-profile.json").write_text(json.dumps(profile, indent=2), encoding="utf-8")
        inv = self._run_py(SCRIPTS / "inventory.py", "--root", str(root), cwd=base)
        self.assertEqual(inv.returncode, 0, inv.stderr)
        return root

    def test_v12_checklist_d07_e05_and_root_flag(self) -> None:
        from scripts import schedule

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = self._create_v12_subject(base)
            ep = root / ".exam-prep"
            tasks_doc = {
                "title": "v1.2.0 Study Plan",
                "tasks": [
                    {
                        "id": "T01",
                        "day": "D1",
                        "window": "W1",
                        "start": 0,
                        "end": 30,
                        "min": 30,
                        "kind": "learn",
                        "topics": ["vectors"],
                        "needs": [],
                        "family_id": "FAM01",
                        "action": "Study vector span definition and solve Ex 1.",
                        "refs": [{"file": "notes/course.md", "part": "Sec 1"}],
                        "done": "Write span definition from memory.",
                        "stuck": "After 5 min, trace the 2D example first.",
                    },
                    {
                        "id": "T02",
                        "day": "D2",
                        "window": "W1",
                        "start": 0,
                        "end": 35,
                        "min": 35,
                        "kind": "practical",
                        "topics": ["tp"],
                        "needs": [],
                        "soft_needs": ["T01"],
                        "family_id": "FAM02",
                        "action": "Implement matrix multiply helper and test dimension mismatch.",
                        "refs": [{"file": "notes/tp1.md", "part": "Step 1"}],
                        "done": "Unit test catches mismatched shapes.",
                        "stuck": "After 6 min, check the 2x3 by 3x2 index loop on paper.",
                    },
                    {
                        "id": "T03",
                        "day": "D3",
                        "window": "W1",
                        "start": 0,
                        "end": 45,
                        "min": 45,
                        "kind": "mock",
                        "topics": ["matrices"],
                        "needs": [],
                        "family_id": "FAM03",
                        "action": "Attempt held mock Q1 under closed-book timing.",
                        "refs": [{"file": "exams/mock-q1.md", "part": "Q1", "qid": "ex-q1"}],
                        "done": "Complete written attempt within 45 minutes.",
                        "pacing": "Spend 10 min planning, 30 min writing, 5 min checking.",
                    },
                    {
                        "id": "T04",
                        "day": "D3",
                        "window": "W1",
                        "start": 45,
                        "end": 65,
                        "min": 20,
                        "kind": "correction",
                        "topics": ["matrices"],
                        "needs": ["T03"],
                        "action": "Mark mock Q1 and log errors.",
                        "refs": [{"file": "exams/mock-q1.md", "part": "Q1", "qid": "ex-q1"}],
                        "done": "Every lost mark has a cause logged.",
                    },
                    {
                        "id": "T05",
                        "day": "D3",
                        "window": "W1",
                        "start": 65,
                        "end": 85,
                        "min": 20,
                        "kind": "retry",
                        "topics": ["matrices"],
                        "needs": ["T04"],
                        "action": "Blank-page retry of missed mock Q1 step.",
                        "refs": [{"file": "exams/mock-q1.md", "part": "Q1", "qid": "ex-q1"}],
                        "done": "Retry solved without hints.",
                        "stuck": "After 4 min, re-read your error log note and restart.",
                    },
                    {
                        "id": "T09",
                        "day": "extra",
                        "min": 15,
                        "kind": "review",
                        "topics": ["vectors"],
                        "needs": [],
                        "action": "Flash-recall vector basis rules.",
                        "refs": [{"file": "notes/course.md", "part": "Sec 2"}],
                        "done": "State all three basis criteria aloud.",
                    },
                ],
            }
            (ep / "tasks.json").write_text(json.dumps(tasks_doc, indent=2), encoding="utf-8")
            (ep / "synthesis").mkdir()
            (ep / "synthesis" / "topic-priorities.json").write_text(
                json.dumps(
                    {
                        "priorities": [
                            {"family_id": "FAM01", "tier": "core", "high_value": True, "topic_ids": ["vectors"]},
                            {"family_id": "FAM02", "tier": "core", "high_value": True, "topic_ids": ["tp"]},
                            {"family_id": "FAM03", "tier": "high", "high_value": True, "topic_ids": ["matrices"]},
                        ]
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            profile = json.loads((ep / "student-profile.json").read_text(encoding="utf-8"))
            avail = schedule.availability_from_profile(profile)
            idx_text = schedule.format_schedule_index(avail, tasks_doc["tasks"])
            plan_path = root / "STUDY_PLAN.md"
            plan_path.write_text(f"# Plan\n\n## Schedule Index\n\n{idx_text}\n", encoding="utf-8")

            # Run checklist.py build from an unrelated directory via --root.
            build = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=base)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            report = json.loads(build.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["capacity"], 630)
            self.assertEqual(report["minutes"], 150)
            self.assertEqual(report["optional"], 15)
            good_md = (root / "STUDY_CHECKLIST.md").read_text(encoding="utf-8")
            self.assertIn("Pacing", good_md)
            self.assertNotIn("If stuck — Spend 10 min", good_md)

            # schedule.py CLI validate passes with --root.
            cli_val = self._run_py(SCRIPTS / "schedule.py", "validate", "--root", str(root), cwd=base)
            self.assertEqual(cli_val.returncode, 0, cli_val.stdout + cli_val.stderr)

            # E05: tamper with index duration without changing day summary -> fails and preserves last good output.
            bad_plan = plan_path.read_text(encoding="utf-8").replace(
                "- T01 | D1/W1 | 0\u201330 | 30 min",
                "- T01 | D1/W1 | 0\u201330 | 25 min",
            )
            plan_path.write_text(bad_plan, encoding="utf-8")
            fail_build = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=base)
            self.assertNotEqual(fail_build.returncode, 0)
            self.assertEqual((root / "STUDY_CHECKLIST.md").read_text(encoding="utf-8"), good_md)

            # E05 (separate run): restore plan, break a page reference -> fails and preserves last good output.
            plan_path.write_text(f"# Plan\n\n## Schedule Index\n\n{idx_text}\n", encoding="utf-8")
            bad_tasks = json.loads((ep / "tasks.json").read_text(encoding="utf-8"))
            bad_tasks["tasks"][0]["refs"][0]["pages"] = [1, 99]
            (ep / "tasks.json").write_text(json.dumps(bad_tasks, indent=2), encoding="utf-8")
            fail_page = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=base)
            self.assertNotEqual(fail_page.returncode, 0)
            self.assertIn("invalid pages", fail_page.stdout)
            self.assertEqual((root / "STUDY_CHECKLIST.md").read_text(encoding="utf-8"), good_md)

            # Window boundaries formatter includes declared timezone.
            bounds = schedule.format_window_boundaries(avail)
            self.assertIn("D1/W1 | 08:00\u201311:30 | 210 min | UTC", bounds)

    def test_v12_checklist_zero_minute_reference_mode(self) -> None:
        from scripts import schedule

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = self._create_v12_subject(base, capacity_spec={"total_min": 0})
            ep = root / ".exam-prep"
            # Update profile held=[] because zero capacity allows no scheduled holds.
            profile = json.loads((ep / "student-profile.json").read_text(encoding="utf-8"))
            profile["held"] = []
            (ep / "student-profile.json").write_text(json.dumps(profile, indent=2), encoding="utf-8")
            (ep / "tasks.json").write_text(json.dumps({"title": "Reference Plan", "tasks": []}, indent=2), encoding="utf-8")
            avail = schedule.availability_from_profile(profile)
            idx_text = schedule.format_schedule_index(avail, [])
            (root / "STUDY_PLAN.md").write_text(f"# Reference\n\n{idx_text}\n", encoding="utf-8")

            build = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(root), cwd=base)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            report = json.loads(build.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["count"], 0)
            self.assertEqual(report["capacity"], 0)
            self.assertTrue(report["reference_only"])
            self.assertIn("0 feasible minutes", (root / "STUDY_CHECKLIST.md").read_text(encoding="utf-8"))

            # Unsafe root inside .exam-prep fails before writing.
            unsafe = self._run_py(SCRIPTS / "checklist.py", "build", "--root", str(ep), cwd=base)
            self.assertNotEqual(unsafe.returncode, 0)


if __name__ == "__main__":
    unittest.main()
