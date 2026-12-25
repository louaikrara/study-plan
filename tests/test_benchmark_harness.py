"""Automated CI and Host regression tests for the 67-file benchmark harness (#16, C04)."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from scripts import queue_manager as qm

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "regression-67-file"
ARCHIVE_MANIFEST = FIXTURE_DIR / "archive_manifest.json"
GROUND_TRUTH = FIXTURE_DIR / "ground_truth.json"
CURRICULUM_DIR = FIXTURE_DIR / "curriculum"


class TestRegressionFixtureAndGroundTruth(unittest.TestCase):
    """CI verification of the synthetic 67-file / 96-page archive and ground truth."""

    def test_archive_has_exact_67_files_96_pages_and_required_archetypes(self) -> None:
        manifest = json.loads(ARCHIVE_MANIFEST.read_text(encoding="utf-8"))
        items = manifest["items"]
        self.assertEqual(len(items), 67)
        self.assertEqual(sum(int(it["pages"]) for it in items), 96)

        # Zero real student data flag and no absolute local paths.
        self.assertTrue(manifest.get("synthetic_only"))
        locators = [it["locator"] for it in items]
        self.assertEqual(len(locators), len(set(locators)), "Archive locators must be unique")
        for loc in locators:
            self.assertFalse(loc.startswith("/"))
            self.assertNotIn("..", loc)

        tags = {t for it in items for t in it.get("tags", [])}
        for required_tag in (
            "compilation_14p",
            "repeated_photo",
            "detached_statement",
            "detached_correction",
            "detached_continuation",
            "uncertain_match",
            "dense_handwriting",
            "ambiguous_marks",
            "planted_math_error",
            "unreadable",
            "cover_sheet",
            "hidden_mock",
            "excluded_legacy",
        ):
            self.assertIn(required_tag, tags, f"Missing required archetype tag: {required_tag}")

        # 14-page compilation present.
        comps = [it for it in items if "compilation_14p" in it.get("tags", [])]
        self.assertEqual(len(comps), 1)
        self.assertEqual(comps[0]["pages"], 14)

        # Separate no-exam curriculum exists with course + TD + TP and zero exam files.
        curr_files = sorted(p.name for p in CURRICULUM_DIR.iterdir() if p.is_file())
        self.assertEqual(len(curr_files), 3)
        self.assertTrue(any("lecture" in n for n in curr_files))
        self.assertTrue(any("td" in n for n in curr_files))
        self.assertTrue(any("tp" in n for n in curr_files))
        self.assertFalse(any("exam" in n or "correction" in n for n in curr_files))

    def test_ground_truth_ledger_covers_all_96_spans_and_categories(self) -> None:
        manifest = json.loads(ARCHIVE_MANIFEST.read_text(encoding="utf-8"))
        truth = json.loads(GROUND_TRUTH.read_text(encoding="utf-8"))
        self.assertEqual(truth["totals"], {"files": 67, "pages": 96})

        expected_pairs = {
            (it["locator"], p)
            for it in manifest["items"]
            for p in range(1, int(it["pages"]) + 1)
        }
        ledger_pairs = {(s["source"], int(s["page"])) for s in truth["span_dispositions"]}
        self.assertEqual(len(ledger_pairs), 96)
        self.assertEqual(ledger_pairs, expected_pairs)

        for key in (
            "valid_matches",
            "uncertain_matches",
            "exercise_families",
            "grading_and_math_issues",
            "hidden_mock_questions",
            "known_exclusions",
            "planted_defects",
        ):
            self.assertIn(key, truth)
            self.assertTrue(truth[key], f"Ground truth section {key!r} must be non-empty")

        # All non-exception batches respect 12-unit / 5-file ceilings (C04).
        batches = qm.plan_batches(manifest["items"])
        self.assertTrue(all(b["units"] <= 12.0 and b["file_count"] <= 5 for b in batches))
        planned_pages = sum(int(it["pages"]) for b in batches for it in b["items"])
        self.assertEqual(planned_pages, 96)

        # 5-page dense correction (17.5 units) must split into 3p + 2p.
        dense_corr_batches = [
            b for b in batches
            if any("dense_corr_5p" in it["locator"] for it in b["items"])
        ]
        self.assertEqual(len(dense_corr_batches), 2)
        self.assertEqual(sorted(b["units"] for b in dense_corr_batches), [7.0, 10.5])


class TestBaselineAndRollingComparison(unittest.TestCase):
    """Host tests for v1.1.0 three-group baseline vs v1.2.0 five-slot rolling queue."""

    def test_v120_rolling_vs_v110_three_group_cold_and_warm_separated(self) -> None:
        from tools import benchmark_harness as bh

        report = bh.run_benchmark(
            variants=["v110_three_group_baseline", "v120_rolling_5"],
            repeats=3,
            seed=42,
        )
        self.assertEqual(report["fixture"]["files"], 67)
        self.assertEqual(report["fixture"]["pages"], 96)
        self.assertTrue(report["simulation_only"])
        self.assertIsNone(report["baseline_comparison"]["live_latency_claim"])

        for variant in ("v110_three_group_baseline", "v120_rolling_5"):
            vdata = report["variants"][variant]
            # Cold and warm must be reported separately, never merged.
            self.assertIn("cold", vdata)
            self.assertIn("warm", vdata)
            for phase in ("cold", "warm"):
                pdata = vdata[phase]
                self.assertEqual(pdata["sample_count"], 3)
                for metric in (
                    "wall_time_s",
                    "queue_wait_s",
                    "model_startup_s",
                ):
                    stat = pdata[metric]
                    self.assertEqual(stat["sample_count"], 3)
                    self.assertIn("median", stat)
                    self.assertEqual(len(stat["range"]), 2)
                    self.assertLessEqual(stat["range"][0], stat["median"])
                    self.assertLessEqual(stat["median"], stat["range"][1])
                self.assertEqual(pdata["coverage"]["files_covered"], 67)
                self.assertEqual(pdata["coverage"]["pages_disposed"], 96)
                self.assertGreater(pdata["coverage"]["subparts_total"], 0)
                self.assertEqual(pdata["coverage"]["subparts_covered"], pdata["coverage"]["subparts_total"])
                self.assertTrue(pdata["all_timers_closed"])
                self.assertGreater(pdata["accepted_checkpoints"]["median"], 0)
                # Tokens and cost stay honestly unavailable when not supplied by provider.
                self.assertIsNone(pdata["tokens"])
                self.assertIsNone(pdata["cost"])

        # v1.1.0 baseline is strictly a benchmark-only 3-group wave fixture.
        v110 = report["variants"]["v110_three_group_baseline"]["cold"]
        self.assertEqual(v110["execution_mode"], "simulated_v110_three_group")
        self.assertEqual(v110["group_count"], 3)
        self.assertTrue(v110["benchmark_only_baseline"])

        # v1.2.0 rolling uses event-driven 5-slot queue with peak concurrency 5.
        v120 = report["variants"]["v120_rolling_5"]["cold"]
        self.assertEqual(v120["execution_mode"], "event_driven")
        self.assertEqual(v120["peak_concurrency"]["range"][1], 5)
        self.assertTrue(v120["all_non_exception_batches_compliant"])
        self.assertTrue(v120["run_integrity_ok"])
        # Cold timers recorded cold_start=True; warm timers recorded cold_start=False.
        self.assertTrue(report["variants"]["v120_rolling_5"]["cold"]["cold_start_verified"])
        self.assertTrue(report["variants"]["v120_rolling_5"]["warm"]["warm_calibration_verified"])
        # With simulated workload, 5-slot rolling finishes no later than 3-group wave barrier.
        self.assertLessEqual(
            v120["wall_time_s"]["median"],
            v110["wall_time_s"]["median"],
        )

    def test_baseline_and_rolling_have_identical_per_batch_timing_inputs(self) -> None:
        from tools import benchmark_harness as bh

        manifest, _ = bh.load_fixture()
        items = manifest["items"]
        batches = qm.plan_batches(items)
        # Verify _batch_timing keyed by (seed, batch_id) is independent of call order.
        fwd = {b["batch_id"]: bh._batch_timing(b, phase="cold", seed=42) for b in batches}
        rev = {b["batch_id"]: bh._batch_timing(b, phase="cold", seed=42) for b in reversed(batches)}
        self.assertEqual(fwd, rev)

        # Verify actual runs of v110 baseline and v120 rolling receive identical per-batch inputs.
        v110_run = bh._run_v110_three_group_once(items, phase="cold", seed=42)
        v120_run = bh._run_v120_rolling_once(items, phase="cold", seed=42, concurrency_cap=5, mode="standard")
        self.assertEqual(len(v110_run["per_batch_timing"]), len(batches))
        self.assertEqual(v110_run["per_batch_timing"], v120_run["per_batch_timing"])

    def test_all_required_variants_enforce_runtime_invariants(self) -> None:
        from tools import benchmark_harness as bh

        variants = [
            "v120_one_worker",
            "v120_delayed_worker",
            "v120_retry",
            "v120_duplicate",
            "v120_interruption",
        ]
        report = bh.run_benchmark(variants=variants, repeats=2, seed=7)

        for variant in variants:
            for phase in ("cold", "warm"):
                cov = report["variants"][variant][phase]["coverage"]
                self.assertEqual(cov["files_covered"], 67, f"{variant}/{phase} dropped files")
                self.assertEqual(cov["pages_disposed"], 96, f"{variant}/{phase} dropped pages")

        one = report["variants"]["v120_one_worker"]["cold"]
        self.assertEqual(one["peak_concurrency"]["range"], [1.0, 1.0])
        self.assertEqual(one["coverage"]["files_covered"], 67)
        self.assertEqual(one["coverage"]["pages_disposed"], 96)

        delayed = report["variants"]["v120_delayed_worker"]["cold"]
        self.assertEqual(delayed["peak_concurrency"]["range"][1], 5.0)
        self.assertEqual(delayed["coverage"]["files_covered"], 67)
        self.assertEqual(delayed["coverage"]["pages_disposed"], 96)
        self.assertGreater(delayed["batch_duration_distribution_s"]["max"], delayed["batch_duration_distribution_s"]["p90"])

        retry = report["variants"]["v120_retry"]["cold"]
        self.assertEqual(retry["retry_work"]["retry_attempts"]["median"], 1.0)
        self.assertEqual(retry["retry_work"]["retry_units"]["median"], 6.0)
        self.assertEqual(retry["coverage"]["files_covered"], 67)
        self.assertEqual(retry["coverage"]["pages_disposed"], 96)
        self.assertEqual(retry["accepted_checkpoints"]["median"], 37.0)
        self.assertEqual(retry["batch_duration_distribution_s"]["count"], 37 * 2)  # 36 orig + 1 replacement per repeat
        self.assertTrue(retry["retry_routed_via_queue"])
        self.assertFalse(retry["duplicate_batch_dispatched"])
        self.assertTrue(retry["all_timers_closed"])
        self.assertTrue(retry["run_integrity_ok"])

        dup = report["variants"]["v120_duplicate"]["cold"]
        self.assertEqual(dup["coverage"]["files_covered"], 67)
        self.assertEqual(dup["coverage"]["pages_disposed"], 96)
        self.assertGreaterEqual(dup["duplicate_events_ignored"]["median"], 2.0)

        intr = report["variants"]["v120_interruption"]["cold"]
        self.assertTrue(intr["interruption_recovered"])
        self.assertTrue(intr["unconfirmed_quarantine_exercised"])
        self.assertTrue(intr["late_return_handled_once"])
        self.assertFalse(intr["archived_late_return_counted"])
        self.assertTrue(intr["interruption_redispatched_via_queue"])
        self.assertTrue(intr["interruption_sole_acceptance"])
        self.assertTrue(intr["all_timers_closed"])
        self.assertTrue(intr["run_integrity_ok"])
        self.assertEqual(intr["coverage"]["files_covered"], 67)
        self.assertEqual(intr["coverage"]["pages_disposed"], 96)

    def test_ground_truth_accuracy_planted_defects_and_no_exam_control(self) -> None:
        from tools import benchmark_harness as bh

        report = bh.run_benchmark(
            variants=["v120_rolling_5"],
            repeats=1,
            seed=42,
            include_quality_suite=True,
        )
        gt = report["ground_truth_evaluation"]
        self.assertEqual(gt["categories"]["span_dispositions"]["matched"], 96)
        self.assertEqual(gt["categories"]["span_dispositions"]["missed"], 0)
        self.assertEqual(gt["categories"]["cross_batch_matches"]["matched"], 3)
        self.assertEqual(gt["categories"]["cross_batch_matches"]["missed"], 0)
        self.assertEqual(gt["categories"]["uncertain_matches"]["matched"], 1)
        self.assertEqual(gt["categories"]["uncertain_matches"]["missed"], 0)
        self.assertEqual(gt["categories"]["exercise_families"]["matched"], 3)
        self.assertEqual(gt["categories"]["exercise_families"]["missed"], 0)
        self.assertEqual(gt["categories"]["exclusions"]["matched"], 2)
        self.assertEqual(gt["categories"]["exclusions"]["missed"], 0)
        self.assertEqual(gt["categories"]["hidden_mocks"]["matched"], 1)
        self.assertEqual(gt["categories"]["hidden_mocks"]["missed"], 0)

        # Family details report actual numerators, denominators, and exact indeterminate ID sets from synthesis.
        fam_details = gt["family_details"]
        self.assertEqual(fam_details["FAM_QUEUE_SORT"]["numerator"], 3)
        self.assertEqual(fam_details["FAM_QUEUE_SORT"]["readable_denominator"], 5)
        self.assertEqual(fam_details["FAM_QUEUE_SORT"]["indeterminate_count"], 2)
        self.assertEqual(fam_details["FAM_QUEUE_SORT"]["indeterminate_sittings"], ["A_UNC_A", "A_UNREAD"])
        self.assertTrue(fam_details["FAM_QUEUE_SORT"]["indeterminate_ids_exact_match"])
        self.assertEqual(fam_details["FAM_BFS_TRACE"]["numerator"], 3)
        self.assertEqual(fam_details["FAM_BFS_TRACE"]["readable_denominator"], 5)
        self.assertEqual(fam_details["FAM_BFS_TRACE"]["indeterminate_count"], 2)
        self.assertEqual(fam_details["FAM_BFS_TRACE"]["indeterminate_sittings"], ["A_UNC_A", "A_UNREAD"])
        self.assertTrue(fam_details["FAM_BFS_TRACE"]["indeterminate_ids_exact_match"])
        self.assertEqual(fam_details["FAM_BFS_PROOF"]["numerator"], 2)
        self.assertEqual(fam_details["FAM_BFS_PROOF"]["readable_denominator"], 5)
        self.assertEqual(fam_details["FAM_BFS_PROOF"]["indeterminate_count"], 2)
        self.assertEqual(fam_details["FAM_BFS_PROOF"]["indeterminate_sittings"], ["A_UNC_A", "A_UNREAD"])
        self.assertTrue(fam_details["FAM_BFS_PROOF"]["indeterminate_ids_exact_match"])

        # Planted math/logic errors detected, instructor convention preserved, shared marks NOT doubled.
        self.assertEqual(gt["detected_planted_errors"]["math_errors_detected"], 1)
        self.assertEqual(gt["detected_planted_errors"]["logic_errors_detected"], 1)
        self.assertEqual(gt["detected_planted_errors"]["conventions_preserved"], 1)
        self.assertTrue(gt["grading_accuracy"]["shared_marks_preserved"])
        self.assertEqual(gt["grading_accuracy"]["shared_exercise_total"], 8.0)

        # All 10 planted deterministic defects rejected with EXACT expected rejection codes.
        defects = report["planted_defects_check"]
        self.assertEqual(defects["total"], 10)
        self.assertEqual(defects["rejected"], 10)
        self.assertTrue(defects["all_rejected"], defects)
        for d in defects["details"]:
            self.assertEqual(d["actual_code"], d["expected_code"], f"Defect {d['id']} code mismatch")

        # No-exam control launches zero exam readers and zero exam timers.
        ctrl = report["no_exam_control"]
        self.assertEqual(ctrl["regime"], "course_td_tp")
        self.assertEqual(ctrl["exam_reader_dispatches"], 0)
        self.assertEqual(ctrl["exam_reader_timers"], 0)
        self.assertTrue(ctrl["invariants_ok"], ctrl)

    def test_no_truth_lookup_and_mutation_tests_prove_independent_scoring(self) -> None:
        import copy
        from tools import benchmark_harness as bh

        # Verify truth_lookup is removed from worker runner helpers.
        self.assertFalse(hasattr(bh, "_disposition_for_page"))
        manifest, truth = bh.load_fixture()
        obs = bh._run_v120_rolling_once(manifest["items"], phase="cold", seed=42, concurrency_cap=5, mode="standard")
        self.assertTrue(obs["all_timers_closed"])
        self.assertTrue(obs["run_integrity_ok"])
        self.assertGreater(obs["subparts_covered"], 0)
        self.assertEqual(obs["subparts_covered"], obs["subparts_total"])
        s1_returns = obs["stage1_returns"]
        self.assertGreater(len(s1_returns), 0)

        # 1. Mutate a worker return to misclassify cover sheet -> span & exclusion scoring must catch it.
        mut_cov = copy.deepcopy(s1_returns)
        for ret in mut_cov:
            if any(sp["source"] == "exams/front_cover.pdf" for sp in ret["batch"]["completed_spans"]):
                for sp in ret["batch"]["completed_spans"]:
                    if sp["source"] == "exams/front_cover.pdf":
                        sp["disposition"] = "extracted"
                for sq in ret.get("subquestions", []):
                    sq["provisional_scope"] = "in_scope"
        res_cov = bh.run_quality_suite(manifest, truth, stage1_returns=mut_cov)
        self.assertGreaterEqual(res_cov["ground_truth_evaluation"]["categories"]["span_dispositions"]["missed"], 1)
        self.assertGreaterEqual(res_cov["ground_truth_evaluation"]["categories"]["exclusions"]["missed"], 1)

        # 2. Mutate a worker return to drop held mock key snippet -> hidden mock scoring must catch it.
        mut_mock = copy.deepcopy(s1_returns)
        for ret in mut_mock:
            for ans in ret.get("answers", []):
                if ans.get("mock_id") == "M01":
                    ans.pop("answer_snippets", None)
        res_mock = bh.run_quality_suite(manifest, truth, stage1_returns=mut_mock)
        self.assertGreaterEqual(res_mock["ground_truth_evaluation"]["categories"]["hidden_mocks"]["missed"], 1)

        # 3. Mutate a worker return to drop counterexample on math error -> error detection must drop.
        mut_err = copy.deepcopy(s1_returns)
        for ret in mut_err:
            for ans in ret.get("answers", []):
                audit = ans.get("audit")
                if isinstance(audit, dict) and audit.get("issue_category") == "mathematical_error":
                    audit.pop("counterexample", None)
        res_err = bh.run_quality_suite(manifest, truth, stage1_returns=mut_err)
        self.assertEqual(res_err["ground_truth_evaluation"]["detected_planted_errors"]["math_errors_detected"], 0)

        # 4. Mutate EX_SHARED_8 subquestions to double-count marks -> grading accuracy must fail.
        mut_marks = copy.deepcopy(s1_returns)
        for ret in mut_marks:
            for sq in ret.get("subquestions", []):
                if sq.get("exercise_id") == "EX_SHARED_8":
                    sq["printed_marks"] = 8.0
        res_marks = bh.run_quality_suite(manifest, truth, stage1_returns=mut_marks)
        self.assertFalse(res_marks["ground_truth_evaluation"]["grading_accuracy"]["shared_marks_preserved"])

        # 5. Mutate ground truth expected rejection code -> exact code assertion must fail.
        mut_truth = copy.deepcopy(truth)
        mut_truth["planted_defects"][0]["expected_code"] = "wrong_expected_code"
        res_def = bh.run_quality_suite(manifest, mut_truth, stage1_returns=s1_returns)
        self.assertFalse(res_def["planted_defects_check"]["all_rejected"])
        self.assertEqual(res_def["planted_defects_check"]["rejected"], 9)

        # 6. Mutate a family hit out of worker outputs -> family numerator check must catch it.
        mut_fam = copy.deepcopy(s1_returns)
        for ret in mut_fam:
            for sq in ret.get("subquestions", []):
                if sq.get("family_hint") == "FAM_QUEUE_SORT":
                    sq["family_hint"] = "FAM_UNRELATED"
                    break
            else:
                continue
            break
        res_fam = bh.run_quality_suite(manifest, truth, stage1_returns=mut_fam)
        self.assertGreaterEqual(res_fam["ground_truth_evaluation"]["categories"]["exercise_families"]["missed"], 1)

    def test_same_count_wrong_indeterminate_id_fails_family_match(self) -> None:
        import copy
        from tools import benchmark_harness as bh

        manifest, truth = bh.load_fixture()
        obs = bh._run_v120_rolling_once(manifest["items"], phase="cold", seed=42, concurrency_cap=5, mode="standard")
        s1_returns = obs["stage1_returns"]

        # Same count (2) but wrong expected indeterminate ID (A_UNC_B instead of canonical A_UNC_A).
        mut_truth = copy.deepcopy(truth)
        for fam in mut_truth["exercise_families"]:
            if fam["family_id"] == "FAM_BFS_TRACE":
                fam["indeterminate_assessments"] = ["A_UNREAD", "A_UNC_B"]
        res_truth = bh.run_quality_suite(manifest, mut_truth, stage1_returns=s1_returns)
        fam_gt = res_truth["ground_truth_evaluation"]["family_details"]["FAM_BFS_TRACE"]
        self.assertEqual(fam_gt["indeterminate_count"], 2)
        self.assertEqual(fam_gt["indeterminate_sittings"], ["A_UNC_A", "A_UNREAD"])
        self.assertFalse(fam_gt["indeterminate_ids_exact_match"])
        self.assertFalse(fam_gt["matched"])
        self.assertEqual(res_truth["ground_truth_evaluation"]["categories"]["exercise_families"]["matched"], 2)
        self.assertEqual(res_truth["ground_truth_evaluation"]["categories"]["exercise_families"]["missed"], 1)

        # Same count (2) but wrong observed canonical ID from worker output.
        mut_s1 = copy.deepcopy(s1_returns)
        for ret in mut_s1:
            for a in ret.get("assessments", []):
                if a.get("assessment_id") == "A_UNC_A":
                    a["assessment_id"] = "A_WRONG_UNC"
            for ex in ret.get("exercises", []):
                if ex.get("assessment_id") == "A_UNC_A":
                    ex["assessment_id"] = "A_WRONG_UNC"
        res_obs = bh.run_quality_suite(manifest, truth, stage1_returns=mut_s1)
        fam_obs = res_obs["ground_truth_evaluation"]["family_details"]["FAM_BFS_TRACE"]
        self.assertEqual(fam_obs["indeterminate_count"], 2)
        self.assertEqual(fam_obs["indeterminate_sittings"], ["A_UNREAD", "A_WRONG_UNC"])
        self.assertFalse(fam_obs["indeterminate_ids_exact_match"])
        self.assertFalse(fam_obs["matched"])
        self.assertEqual(res_obs["ground_truth_evaluation"]["categories"]["exercise_families"]["matched"], 0)
        self.assertEqual(res_obs["ground_truth_evaluation"]["categories"]["exercise_families"]["missed"], 3)

    def test_uncertain_scan_signal_controls_readability_without_filename_special_case(self) -> None:
        import copy
        from tools import benchmark_harness as bh

        manifest, truth = bh.load_fixture()

        # 1. Rename exams/fuzzy_a.jpg while keeping uncertain_scan=True and truth unchanged.
        renamed_manifest = copy.deepcopy(manifest)
        renamed_loc = "exams/renamed_uncertain_scan.jpg"
        for it in renamed_manifest["items"]:
            if it["locator"] == "exams/fuzzy_a.jpg":
                it["locator"] = renamed_loc
                break
        obs_renamed = bh._run_v120_rolling_once(
            renamed_manifest["items"], phase="cold", seed=42, concurrency_cap=5, mode="standard",
        )
        emitted_renamed = [
            u
            for ret in obs_renamed["stage1_returns"]
            for u in ret["batch"]["uncertainty"]
            if isinstance(u, dict) and u.get("source") == renamed_loc and u.get("kind") == "uncertain_scan"
        ]
        self.assertEqual(len(emitted_renamed), 1)
        res_renamed = bh.run_quality_suite(
            renamed_manifest, truth, stage1_returns=obs_renamed["stage1_returns"],
        )
        for fid in ("FAM_QUEUE_SORT", "FAM_BFS_TRACE", "FAM_BFS_PROOF"):
            fd = res_renamed["ground_truth_evaluation"]["family_details"][fid]
            self.assertEqual(fd["indeterminate_sittings"], ["A_UNC_A", "A_UNREAD"])
            self.assertEqual(fd["indeterminate_count"], 2)
            self.assertEqual(fd["readable_denominator"], 5)
            self.assertTrue(fd["indeterminate_ids_exact_match"])
            self.assertTrue(fd["matched"])

        # 2. Keep exams/fuzzy_a.jpg filename, clear uncertain_scan=False, truth unchanged.
        clear_manifest = copy.deepcopy(manifest)
        for it in clear_manifest["items"]:
            if it["locator"] == "exams/fuzzy_a.jpg":
                it["uncertain_scan"] = False
                break
        obs_clear = bh._run_v120_rolling_once(
            clear_manifest["items"], phase="cold", seed=42, concurrency_cap=5, mode="standard",
        )
        emitted_clear = [
            u
            for ret in obs_clear["stage1_returns"]
            for u in ret["batch"]["uncertainty"]
            if isinstance(u, dict) and u.get("source") == "exams/fuzzy_a.jpg" and u.get("kind") == "uncertain_scan"
        ]
        self.assertEqual(emitted_clear, [])
        res_clear = bh.run_quality_suite(
            clear_manifest, truth, stage1_returns=obs_clear["stage1_returns"],
        )
        for fid in ("FAM_QUEUE_SORT", "FAM_BFS_TRACE", "FAM_BFS_PROOF"):
            fd = res_clear["ground_truth_evaluation"]["family_details"][fid]
            self.assertEqual(fd["indeterminate_sittings"], ["A_UNREAD"])
            self.assertEqual(fd["indeterminate_count"], 1)
            self.assertEqual(fd["readable_denominator"], 6)
            self.assertFalse(fd["indeterminate_ids_exact_match"])
            self.assertFalse(fd["matched"])
        self.assertEqual(
            res_clear["ground_truth_evaluation"]["categories"]["exercise_families"]["missed"],
            3,
        )

    def test_cli_reproducible_json_and_markdown_output(self) -> None:
        import subprocess
        import sys

        script = str(ROOT / "tools" / "benchmark_harness.py")
        cmd = [
            sys.executable, script,
            "--variants", "v110_three_group_baseline,v120_rolling_5",
            "--repeats", "2",
            "--seed", "99",
            "--format", "json",
        ]
        r1 = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True, timeout=120)
        r2 = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True, timeout=120)
        self.assertEqual(r1.stdout, r2.stdout, "Same seed/repeats must produce identical JSON output")
        parsed = json.loads(r1.stdout)
        self.assertEqual(parsed["fixture"], {"files": 67, "pages": 96})
        self.assertTrue(parsed["planted_defects_check"]["all_rejected"])
        self.assertTrue(parsed["no_exam_control"]["invariants_ok"])

        md_res = subprocess.run(
            [
                sys.executable, script,
                "--variants", "v110_three_group_baseline,v120_rolling_5,v120_retry",
                "--repeats", "2",
                "--seed", "99",
                "--format", "markdown",
            ],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True, timeout=120,
        )
        self.assertIn("cold", md_res.stdout.lower())
        self.assertIn("warm", md_res.stdout.lower())
        self.assertIn("simulation only", md_res.stdout.lower())
        self.assertIn("unavailable", md_res.stdout.lower())
        self.assertIn("subpart", md_res.stdout.lower())
        self.assertIn("duration", md_res.stdout.lower())
        self.assertIn("retry units", md_res.stdout.lower())
        self.assertIn("p90", md_res.stdout.lower())
        self.assertIn("[", md_res.stdout)


if __name__ == "__main__":
    unittest.main()
