"""Tests for incremental updates, retirement, handoff, renders, and run reporting (E02, E04, E16, D22)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _write_subject(root: Path) -> Path:
    state = root / ".exam-prep"
    state.mkdir(parents=True, exist_ok=True)
    (root / "course-lecture.md").write_text("# Lecture\nMatrices.\n", encoding="utf-8")
    (state / "course-map.json").write_text(
        json.dumps({"topics": [{"id": "TOP01", "title": "Matrices"}], "schema_version": "1.2.0"}) + "\n",
        encoding="utf-8",
    )
    (state / "student-profile.json").write_text(
        json.dumps({
            "subject": "Linear Algebra",
            "topics": ["TOP01"],
            "excluded": [],
            "held": [],
            "completed": ["T01"],
            "answer_visibility": "hints",
            "days": {"D1": 120},
        }) + "\n",
        encoding="utf-8",
    )
    (state / "tasks.json").write_text(
        json.dumps({
            "title": "Linear Algebra",
            "revision": 1,
            "tasks": [{
                "id": "T01", "day": "D1", "min": 25, "kind": "learn", "topics": ["TOP01"],
                "needs": [], "action": "Learn matrices.", "checked": True,
                "refs": [{"file": "course-lecture.md", "part": "Lecture", "qid": "lec-q1"}],
                "done": "Can multiply.", "stuck": "Re-read example.",
            }],
        }) + "\n",
        encoding="utf-8",
    )
    return state


def _scan(root: Path) -> dict:
    from scripts import inventory
    return inventory.scan_inventory(root, write=True)


class TestClassifyUpdate(unittest.TestCase):
    def test_material_change_kinds_require_fresh_draft_review_and_final_check(self) -> None:
        from scripts import updates

        for kind in (
            "scope", "priority_order", "held_set", "answer_content", "core_membership",
            "instructional_method", "core_task_duration", "deadline_reduction_dropping_core",
            "generate_solutions", "edit_solutions", "source_added", "source_changed",
            "source_removed", "first_past_paper",
        ):
            res = updates.classify_update([kind])
            self.assertEqual(res["classification"], "material", kind)
            self.assertTrue(res["requires_new_draft"], kind)
            self.assertTrue(res["requires_independent_reviewer"], kind)
            self.assertTrue(res["requires_final_check_policy"], kind)
            self.assertTrue(res["reasons"], kind)

    def test_lightweight_change_kinds_skip_new_draft(self) -> None:
        from scripts import updates

        for kind in (
            "checkbox_sync", "rename", "window_move", "layout_refresh", "disable_solutions",
            "progress_only", "formatting_only",
        ):
            res = updates.classify_update([kind])
            self.assertEqual(res["classification"], "lightweight", kind)
            self.assertFalse(res["requires_new_draft"], kind)
            self.assertFalse(res["requires_independent_reviewer"], kind)

    def test_no_changes_is_no_change_and_material_escalation_beats_lightweight(self) -> None:
        from scripts import updates

        self.assertEqual(updates.classify_update([])["classification"], "no_change")
        # A lightweight move that alters coverage escalates to material (D15).
        res = updates.classify_update(["window_move"], effects={"coverage_changed": True})
        self.assertEqual(res["classification"], "material")
        self.assertIn("coverage", " ".join(res["reasons"]))
        mixed = updates.classify_update(["layout_refresh", "scope"])
        self.assertEqual(mixed["classification"], "material")


class TestIncrementalPlanE02(unittest.TestCase):
    def test_identical_rerun_validates_without_new_agent_work(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            _write_subject(root)
            first = _scan(root)
            second = _scan(root)
            self.assertTrue(second["unchanged"])
            plan = updates.build_update_plan(first, second)
            self.assertEqual(plan["classification"], "no_change")
            self.assertEqual(plan["required_roles"], [])
            self.assertEqual(plan["sources_to_extract"], [])
            applied = updates.apply_update_plan(root, plan)
            self.assertEqual(applied["status"], "validated_no_new_agent_work")

    def test_rename_reuses_source_identity_without_reextraction_and_relinks_tasks(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            _write_subject(root)
            first = _scan(root)
            sid = first["files"]["course-lecture.md"]["source_id"]
            (root / "course-lecture.md").rename(root / "lecture-renamed.md")
            second = _scan(root)
            self.assertEqual(second["delta"]["renamed"][0]["source_id"], sid)
            plan = updates.build_update_plan(first, second)
            self.assertEqual(plan["classification"], "lightweight")
            self.assertEqual(plan["sources_to_extract"], [])
            self.assertEqual(plan["required_roles"], [])
            self.assertEqual(plan["relinks"][0]["source_id"], sid)
            applied = updates.apply_update_plan(root, plan)
            self.assertEqual(applied["relinked_tasks"], ["T01"])
            tasks = json.loads((root / ".exam-prep" / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual(tasks["tasks"][0]["refs"][0]["file"], "lecture-renamed.md")
            self.assertTrue(tasks["tasks"][0]["checked"])

    def test_added_changed_removed_refresh_only_dependent_spans_and_retire_stale_claims(self) -> None:
        from scripts import updates

        files_prev = {
            "a.md": {"source_id": "S001", "sha256": "a" * 64, "spans": [{"kind": "line", "start": 1, "end": 2}], "role": "course", "status": "indexed"},
            "b.md": {"source_id": "S002", "sha256": "b" * 64, "spans": [{"kind": "line", "start": 1, "end": 2}], "role": "course", "status": "indexed"},
            "c.md": {"source_id": "S003", "sha256": "c" * 64, "spans": [{"kind": "line", "start": 1, "end": 2}], "role": "exam", "status": "indexed"},
        }
        files_curr = {
            "a.md": {"source_id": "S001", "sha256": "a" * 64, "spans": [{"kind": "line", "start": 1, "end": 2}], "role": "course", "status": "indexed"},
            "b.md": {"source_id": "S002", "sha256": "d" * 64, "spans": [{"kind": "line", "start": 1, "end": 5}], "role": "course", "status": "indexed"},
            "d.md": {"source_id": "S004", "sha256": "e" * 64, "spans": [{"kind": "line", "start": 1, "end": 3}], "role": "correction", "status": "indexed"},
        }
        delta = {"added": ["d.md"], "removed": ["c.md"], "changed": ["b.md"], "renamed": []}
        plan = updates.build_update_plan(
            {"files": files_prev}, {"files": files_curr}, delta=delta,
        )
        self.assertEqual(plan["classification"], "material")
        self.assertEqual({s["locator"] for s in plan["sources_to_extract"]}, {"b.md", "d.md"})
        self.assertEqual(plan["retire_claims_for"], ["c.md"])
        self.assertIn("S003", plan["retired_source_ids"])

    def test_e02_first_past_paper_transitions_preserving_course_map_and_completed(self) -> None:
        from scripts import curriculum, updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            state = _write_subject(root)
            course_map_bytes = (state / "course-map.json").read_bytes()
            first = _scan(root)
            prev_regime = curriculum.classify_evidence_regime(first)
            self.assertTrue(prev_regime["is_no_exam"])
            (root / "exam-2025.md").write_text("# Exam 2025\nQ1 matrices.\n", encoding="utf-8")
            second = _scan(root)
            curr_regime = curriculum.classify_evidence_regime(second)
            self.assertFalse(curr_regime["is_no_exam"])
            plan = updates.build_update_plan(first, second, completed_task_ids=["T01"])
            self.assertEqual(plan["evidence_transition"]["from_regime"], prev_regime["regime"])
            self.assertEqual(plan["evidence_transition"]["to_regime"], curr_regime["regime"])
            self.assertEqual(plan["completed_tasks_preserved"], ["T01"])
            self.assertIn("exam-2025.md", {s["locator"] for s in plan["sources_to_extract"]})
            applied = updates.apply_update_plan(root, plan)
            self.assertEqual((state / "course-map.json").read_bytes(), course_map_bytes)
            self.assertTrue(applied["course_map_preserved"])
            profile = json.loads((state / "student-profile.json").read_text(encoding="utf-8"))
            self.assertEqual(profile["completed"], ["T01"])
            tasks = json.loads((state / "tasks.json").read_text(encoding="utf-8"))
            self.assertTrue(tasks["tasks"][0]["checked"])


def _host_caps() -> dict:
    return {
        "main_agent": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
        "session_inheritance": "guaranteed_with_effort",
        "concurrency_cap": 5,
        "delivery_mode": "event_driven",
        "cancellation_mode": "supported",
        "callbacks_enabled": True,
        "shared_storage": True,
        "strict_spending_cap_enforced": True,
        "providers": [
            {"provider": "alpha", "model_id": "alpha-core", "supported_efforts": ["low", "medium", "high"], "vision": True, "available": True},
            {"provider": "beta", "model_id": "beta-review", "supported_efforts": ["medium", "high"], "vision": True, "available": True},
        ],
    }


ROLE_MODELS = {
    "fresh_matching_planner": {"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
    "independent_reviewer": {"provider": "beta", "model_id": "beta-review", "effort": "high"},
    "final_checker": {"provider": "beta", "model_id": "beta-review", "effort": "high"},
}


def _init_gated_state(root: Path) -> None:
    from scripts import subject_state

    manifest = subject_state.StateManifest(root, owner_role="parent")
    manifest.init(subject_name="Linear Algebra", phase="checklists")
    state = manifest.load()
    state["execution"] = "interactive"
    state["gate_revision"] = 1
    state["approvals"] = {
        "adjudicated_plan": {"revision": 1, "status": "approved"},
        "checklists": {"revision": 1, "status": "approved"},
    }
    manifest.save(state)


class TestMaterialLightweightHostE16(unittest.TestCase):
    def test_e16_layout_only_skips_reasoning_calls_and_keeps_approvals(self) -> None:
        from scripts import subject_state, updates
        from tests.sim_host import FakeClock, SimulatedHost

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            _write_subject(root)
            _init_gated_state(root)
            host = SimulatedHost(_host_caps(), clock=FakeClock())
            plan = updates.build_update_plan({}, {}, changes=["layout_refresh"])
            applied = updates.apply_update_plan(root, plan)
            self.assertEqual(applied["classification"], "lightweight")
            dispatched = updates.dispatch_required_roles(host, applied, ROLE_MODELS)
            self.assertEqual(dispatched, [])
            self.assertEqual(host.dispatches, [])
            state = subject_state.StateManifest(root).load()
            self.assertEqual(state["approvals"]["adjudicated_plan"]["status"], "approved")
            self.assertEqual(state["gate_revision"], 1)

    def test_e16_deadline_squeeze_dropping_core_reopens_and_dispatches_fresh_roles(self) -> None:
        from scripts import subject_state, updates
        from tests.sim_host import FakeClock, SimulatedHost

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            _write_subject(root)
            _init_gated_state(root)
            host = SimulatedHost(_host_caps(), clock=FakeClock())
            plan = updates.build_update_plan({}, {}, changes=["deadline_reduction_dropping_core"])
            applied = updates.apply_update_plan(root, plan, final_check_policy="automatic")
            self.assertEqual(applied["classification"], "material")
            self.assertEqual(applied["approvals_reopened"], ["adjudicated_plan", "checklists"])
            state = subject_state.StateManifest(root).load()
            self.assertEqual(state["gate_revision"], 2)
            self.assertEqual(applied["final_check_route"]["revision"], 2)
            self.assertEqual(state["approvals"]["adjudicated_plan"]["status"], "pending")
            self.assertEqual(state["approvals"]["adjudicated_plan"]["revision"], 2)
            self.assertEqual(state["approvals"]["checklists"]["status"], "invalidated")
            dispatched = updates.dispatch_required_roles(host, applied, ROLE_MODELS)
            self.assertEqual(
                [d["role"] for d in dispatched],
                ["fresh_matching_planner", "independent_reviewer", "final_checker"],
            )
            self.assertEqual(host.dispatches[0]["model_id"], "alpha-core")
            self.assertTrue(applied["final_check_route"]["run_final_checker"])

    def test_material_under_scripts_only_policy_still_reviews_without_extra_checker(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            _write_subject(root)
            _init_gated_state(root)
            plan = updates.build_update_plan({}, {}, changes=["scope"])
            applied = updates.apply_update_plan(root, plan, final_check_policy="scripts_only")
            self.assertEqual(applied["required_roles"], ["fresh_matching_planner", "independent_reviewer"])
            self.assertEqual(applied["final_check_route"]["route"], "scripts_only")
            self.assertFalse(applied["final_check_route"]["run_final_checker"])


class TestSolutionRetirementD22(unittest.TestCase):
    def _solutions_subject(self, root: Path, *, owned: bool) -> None:
        from scripts import subject_state

        _write_subject(root)
        (root / "STUDY_SOLUTIONS.md").write_text("# Solutions\nMy worked hint.\n", encoding="utf-8")
        (root / "keep-me.txt").write_text("student notes\n", encoding="utf-8")
        if owned:
            subject_state.ArtifactRegistry(root).register(
                artifact_id="A-SOL", kind="STUDY_SOLUTIONS.md", revision=1,
                locator="STUDY_SOLUTIONS.md", exposure_rule="post_attempt",
            )
        tasks = json.loads((root / ".exam-prep" / "tasks.json").read_text(encoding="utf-8"))
        tasks["tasks"] = [
            {"id": "T01", "day": "D1", "min": 25, "kind": "practice", "topics": ["TOP01"], "needs": [],
             "action": "Practise.", "refs": [{"file": "course-lecture.md", "part": "Lecture", "qid": "q1"}],
             "answer_refs": [{"file": "STUDY_SOLUTIONS.md", "part": "T01"}], "done": "Done.", "stuck": "Hint."},
            {"id": "T02", "day": "D1", "min": 15, "kind": "correction", "topics": ["TOP01"], "needs": [],
             "action": "Correct.", "refs": [{"file": "course-lecture.md", "part": "Lecture", "qid": "q1"}],
             "answer_refs": [{"file": "STUDY_MARKING_M01.md", "part": "Q1"}], "done": "Done.", "stuck": "Hint."},
        ]
        (root / ".exam-prep" / "tasks.json").write_text(json.dumps(tasks) + "\n", encoding="utf-8")

    def test_d22_disable_solutions_retires_file_and_answer_refs_but_keeps_marking_refs(self) -> None:
        from scripts import subject_state, updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            self._solutions_subject(root, owned=True)
            res = updates.disable_solutions(root)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["classification"], "lightweight")
            self.assertFalse(res["required_roles"])
            self.assertFalse((root / "STUDY_SOLUTIONS.md").exists())
            archived = root / res["archived_locator"]
            self.assertTrue(archived.is_file())
            self.assertIn("My worked hint.", archived.read_text(encoding="utf-8"))
            self.assertEqual(subject_state.ArtifactRegistry(root).get("A-SOL")["status"], "retired")
            self.assertEqual((root / "keep-me.txt").read_text(encoding="utf-8"), "student notes\n")
            tasks = json.loads((root / ".exam-prep" / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual(tasks["tasks"][0]["answer_refs"], [])
            self.assertEqual(tasks["tasks"][1]["answer_refs"][0]["file"], "STUDY_MARKING_M01.md")
            self.assertEqual(res["stripped_answer_refs"], ["T01"])
            # Rescan does not resurrect the retired file as a source.
            inv = _scan(root)
            self.assertNotIn("STUDY_SOLUTIONS.md", inv["files"])

    def test_disable_solutions_updates_profile_answer_visibility_to_none(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            self._solutions_subject(root, owned=True)
            profile_path = root / ".exam-prep" / "student-profile.json"
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            profile["answer_visibility"] = "hints_and_answers"
            profile_path.write_text(json.dumps(profile) + "\n", encoding="utf-8")

            res = updates.disable_solutions(root)
            self.assertTrue(res["ok"], res)
            updated = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["answer_visibility"], "none")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj-unowned"
            root.mkdir()
            self._solutions_subject(root, owned=False)
            profile_path = root / ".exam-prep" / "student-profile.json"
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            profile["answer_visibility"] = "hints_and_answers"
            profile_path.write_text(json.dumps(profile) + "\n", encoding="utf-8")

            res = updates.disable_solutions(root)
            self.assertFalse(res["ok"])
            unchanged = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(unchanged["answer_visibility"], "hints_and_answers")

    def test_d22_never_deletes_unowned_student_file(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            self._solutions_subject(root, owned=False)
            res = updates.disable_solutions(root)
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "not_owned_never_deleted")
            self.assertTrue((root / "STUDY_SOLUTIONS.md").is_file())
            tasks = json.loads((root / ".exam-prep" / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual(len(tasks["tasks"][0]["answer_refs"]), 1)

    def test_d22_refuses_retirement_of_symlinked_targets_without_side_effects(self) -> None:
        import os
        from scripts import subject_state, updates

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside.md"
            outside.write_text("student secret\n", encoding="utf-8")

            # Valid symlink at STUDY_SOLUTIONS.md
            root = base / "subj-valid"
            root.mkdir()
            self._solutions_subject(root, owned=True)
            sol = root / "STUDY_SOLUTIONS.md"
            sol.unlink()
            os.symlink(outside, sol)
            res = updates.disable_solutions(root)
            self.assertFalse(res["ok"], res)
            self.assertEqual(res["code"], "unsafe_symlink")
            self.assertTrue(sol.is_symlink())
            self.assertEqual(outside.read_text(encoding="utf-8"), "student secret\n")
            self.assertFalse((root / ".exam-prep" / "archive").exists())
            self.assertEqual(subject_state.ArtifactRegistry(root).get("A-SOL")["status"], "active")
            tasks = json.loads((root / ".exam-prep" / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual(len(tasks["tasks"][0]["answer_refs"]), 1)

            # Broken symlink at STUDY_SOLUTIONS.md
            broken_root = base / "subj-broken"
            broken_root.mkdir()
            self._solutions_subject(broken_root, owned=True)
            broken_sol = broken_root / "STUDY_SOLUTIONS.md"
            broken_sol.unlink()
            os.symlink(base / "does-not-exist.md", broken_sol)
            res_broken = updates.disable_solutions(broken_root)
            self.assertFalse(res_broken["ok"], res_broken)
            self.assertEqual(res_broken["code"], "unsafe_symlink")
            self.assertTrue(broken_sol.is_symlink())
            self.assertEqual(subject_state.ArtifactRegistry(broken_root).get("A-SOL")["status"], "active")
            tasks_broken = json.loads((broken_root / ".exam-prep" / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual(len(tasks_broken["tasks"][0]["answer_refs"]), 1)

            # Symlinked parent directory for an owned artifact
            dir_root = base / "subj-parent"
            dir_root.mkdir()
            _write_subject(dir_root)
            outside_dir = base / "outside-dir"
            outside_dir.mkdir()
            outside_target = outside_dir / "STUDY_SOLUTIONS.md"
            outside_target.write_text("do not touch\n", encoding="utf-8")
            os.symlink(outside_dir, dir_root / "linked")
            subject_state.ArtifactRegistry(dir_root).register(
                artifact_id="A-LINKED", kind="STUDY_SOLUTIONS.md", revision=1,
                locator="linked/STUDY_SOLUTIONS.md", exposure_rule="post_attempt",
            )
            res_parent = updates.retire_owned_artifact(dir_root, artifact_id="A-LINKED", reason="test")
            self.assertFalse(res_parent["ok"], res_parent)
            self.assertEqual(res_parent["code"], "unsafe_symlink")
            self.assertTrue((dir_root / "linked").is_symlink())
            self.assertEqual(outside_target.read_text(encoding="utf-8"), "do not touch\n")
            self.assertFalse((dir_root / ".exam-prep" / "archive").exists())
            self.assertEqual(subject_state.ArtifactRegistry(dir_root).get("A-LINKED")["status"], "active")

    def test_d22_mock_answer_refs_entry_is_rejected(self) -> None:
        from scripts import mock_isolation

        res = mock_isolation.validate_answer_refs(
            [{"file": "STUDY_SOLUTIONS.md"}], task_kind="mock", task_id="T09",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["violations"][0]["code"], "answer_refs_forbidden_on_mock")


class TestCompactHandoff(unittest.TestCase):
    def test_handoff_is_compact_self_contained_and_free_of_secrets_and_raw_reports(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            state = _write_subject(root)
            _init_gated_state(root)
            profile = json.loads((state / "student-profile.json").read_text(encoding="utf-8"))
            profile["held"] = ["Q-HELD-1"]
            profile["weak_topics"] = ["TOP01"]
            profile["strategy"] = "strict_8020"
            (state / "student-profile.json").write_text(json.dumps(profile) + "\n", encoding="utf-8")

            res = updates.build_handoff(
                root,
                next_action="Attempt T02 timed drill.",
                gaps=["Unreadable scan page 4 of exam-2024."] + [f"gap-{i}" for i in range(60)],
                approved_settings={"strategy": "strict_8020", "api_token": "sk-live-secret-value"},
                pending_decisions=["Approve revised priorities?"],
                priorities=["TOP01 matrices (high)"],
                correction_issues=["Verified: sign error in 2024 key Q2, official convention preserved."],
                changes=["Added first past paper exam-2025."],
                lookup_references=[".exam-prep/course-map.json", ".exam-prep/synthesis/topic-priorities.json"],
                private_reasoning="chain-of-thought dump that must never persist",
                raw_worker_report="FULL WORKER REPORT BODY with every subpart",
            )
            self.assertTrue(res["ok"], res)
            text = res["text"]
            on_disk = (root / ".exam-prep" / "HANDOFF.md").read_text(encoding="utf-8")
            self.assertEqual(text, on_disk)
            for token in (
                "Linear Algebra", "95", "Attempt T02 timed drill.",
                "strict_8020", "Approve revised priorities?",
                "TOP01 matrices (high)", "sign error in 2024 key Q2",
                "Added first past paper exam-2025.", ".exam-prep/course-map.json",
                "Q-HELD-1", "TOP01", "T01",
            ):
                self.assertIn(token, text)
            for forbidden in (
                "sk-live-secret-value", "chain-of-thought dump",
                "FULL WORKER REPORT BODY", "api_token",
            ):
                self.assertNotIn(forbidden, text)
            # Compact: long lists are truncated with a visible remainder marker.
            self.assertIn("more", text)
            self.assertLess(len(text.splitlines()), 120)

    def test_handoff_remaining_time_unavailable_when_unknown(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            (root / ".exam-prep").mkdir()
            res = updates.build_handoff(root, next_action="Supply course material.")
            self.assertIn("unavailable", res["text"])
            self.assertIn("Supply course material.", res["text"])


class TestDisposableRendersE04(unittest.TestCase):
    def _renders_subject(self, root: Path) -> Path:
        _write_subject(root)
        renders = root / ".exam-prep" / "renders"
        renders.mkdir(parents=True, exist_ok=True)
        (renders / "unrelated-user-file.txt").write_text("mine\n", encoding="utf-8")
        (root / "my-notes.txt").write_text("student notes\n", encoding="utf-8")
        return renders

    def test_e04_cleanup_removes_only_manifest_owned_renders_after_validation(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            renders = self._renders_subject(root)
            reg = updates.register_disposable_render(
                root, render_id="page-001", filename="page-001.png", content=b"sensitive-pixels",
            )
            self.assertTrue(reg["ok"], reg)
            render_path = root / reg["locator"]
            self.assertTrue(render_path.is_file())
            # Before validation, cleanup is refused.
            early = updates.cleanup_disposable_renders(root, validated=False)
            self.assertFalse(early["ok"])
            self.assertTrue(render_path.is_file())
            # Simulated interruption: a fresh call still cleans from the on-disk manifest.
            res = updates.cleanup_disposable_renders(root, retention="remove", validated=True)
            self.assertTrue(res["ok"], res)
            self.assertFalse(render_path.exists())
            self.assertEqual(res["removed"], ["page-001"])
            self.assertTrue((renders / "unrelated-user-file.txt").is_file())
            self.assertEqual((root / "my-notes.txt").read_text(encoding="utf-8"), "student notes\n")

    def test_e04_reregistering_render_id_with_new_filename_does_not_orphan_old_file(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            self._renders_subject(root)
            first = updates.register_disposable_render(
                root, render_id="page-001", filename="page-old.png", content=b"old-pixels",
            )
            old_path = root / first["locator"]
            self.assertTrue(old_path.is_file())
            second = updates.register_disposable_render(
                root, render_id="page-001", filename="page-new.png", content=b"new-pixels",
            )
            self.assertTrue(second["ok"], second)
            self.assertFalse(old_path.exists())
            self.assertEqual((root / second["locator"]).read_bytes(), b"new-pixels")
            manifest = json.loads(
                (root / ".exam-prep" / "renders" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["renders"]["page-001"]["locator"], second["locator"])

    def test_e04_repeat_cleanup_does_not_report_already_cleaned_as_retained(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            self._renders_subject(root)
            updates.register_disposable_render(
                root, render_id="page-001", filename="page-001.png", content=b"pixels",
            )
            first = updates.cleanup_disposable_renders(root, retention="remove", validated=True)
            self.assertTrue(first["ok"], first)
            self.assertEqual(first["removed"], ["page-001"])
            self.assertEqual(first["retained"], [])
            second = updates.cleanup_disposable_renders(root, retention="remove", validated=True)
            self.assertTrue(second["ok"], second)
            self.assertEqual(second["removed"], [])
            self.assertEqual(second["retained"], [])
            self.assertEqual(second["already_cleaned"], ["page-001"])

    def test_e04_keep_retention_preserves_renders_for_debugging(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            self._renders_subject(root)
            reg = updates.register_disposable_render(
                root, render_id="page-002", filename="page-002.png", content=b"pixels",
            )
            res = updates.cleanup_disposable_renders(root, retention="keep", validated=True)
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["retained_for_debugging"])
            self.assertTrue((root / reg["locator"]).is_file())

    def test_e04_tampered_manifest_cannot_delete_outside_renders_dir(self) -> None:
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            self._renders_subject(root)
            reg = updates.register_disposable_render(
                root, render_id="evil", filename="evil.png", content=b"x",
            )
            manifest_path = root / ".exam-prep" / "renders" / "manifest.json"
            doc = json.loads(manifest_path.read_text(encoding="utf-8"))
            doc["renders"]["evil"]["locator"] = "my-notes.txt"
            manifest_path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
            res = updates.cleanup_disposable_renders(root, retention="remove", validated=True)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["removed"], [])
            self.assertTrue((root / "my-notes.txt").is_file())
            self.assertIn("unsafe_locator", {s["reason"] for s in res["skipped"]})

    def test_e04_cleanup_rejects_symlinked_and_traversal_entries_before_resolving(self) -> None:
        import os
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside_dir = base / "outside-dir"
            outside_dir.mkdir()
            outside_file = outside_dir / "secret.txt"
            outside_file.write_text("outside secret\n", encoding="utf-8")

            root = base / "subj"
            root.mkdir()
            renders = self._renders_subject(root)
            in_root_target = renders / "unrelated-user-file.txt"
            valid_reg = updates.register_disposable_render(
                root, render_id="valid-01", filename="ok.png", content=b"ok-bytes",
            )
            self.assertTrue(valid_reg["ok"], valid_reg)

            # Destination symlink pointing to an unrelated file inside renders/
            dest_in = renders / "dest-in"
            dest_in.mkdir()
            dest_in_link = dest_in / "alias.png"
            os.symlink(in_root_target, dest_in_link)

            # Destination symlink pointing outside the subject root
            dest_out = renders / "dest-out"
            dest_out.mkdir()
            dest_out_link = dest_out / "alias.png"
            os.symlink(outside_file, dest_out_link)

            # Dangling destination symlink pointing inside and outside
            dest_dangling = renders / "dest-dangling"
            dest_dangling.mkdir()
            dangling_in = dest_dangling / "in.png"
            dangling_out = dest_dangling / "out.png"
            os.symlink(renders / "never-existed.png", dangling_in)
            os.symlink(outside_dir / "never-existed.png", dangling_out)

            # Parent directory symlink pointing to renders/ (in-root target) and outside dir
            parent_in_link = renders / "parent-in"
            os.symlink(renders, parent_in_link)
            parent_out_link = renders / "parent-out"
            os.symlink(outside_dir, parent_out_link)
            parent_dangling_link = renders / "parent-dangling"
            os.symlink(outside_dir / "missing-dir", parent_dangling_link)

            manifest_path = renders / "manifest.json"
            doc = json.loads(manifest_path.read_text(encoding="utf-8"))
            unsafe_entries = {
                "dest-in": ".exam-prep/renders/dest-in/alias.png",
                "dest-out": ".exam-prep/renders/dest-out/alias.png",
                "dangling-in": ".exam-prep/renders/dest-dangling/in.png",
                "dangling-out": ".exam-prep/renders/dest-dangling/out.png",
                "parent-in": ".exam-prep/renders/parent-in/unrelated-user-file.txt",
                "parent-out": ".exam-prep/renders/parent-out/secret.txt",
                "parent-dangling": ".exam-prep/renders/parent-dangling/file.png",
                "dotdot": ".exam-prep/renders/dest-in/../unrelated-user-file.txt",
            }
            for rid, loc in unsafe_entries.items():
                doc["renders"][rid] = {"locator": loc, "status": "disposable"}
            manifest_path.write_text(json.dumps(doc) + "\n", encoding="utf-8")

            res = updates.cleanup_disposable_renders(root, retention="remove", validated=True)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["removed"], ["valid-01"])
            self.assertFalse((root / valid_reg["locator"]).exists())
            self.assertEqual(sorted(res["retained"]), sorted(unsafe_entries.keys()))
            skipped = {s["render_id"]: s["reason"] for s in res["skipped"]}
            for rid in unsafe_entries:
                self.assertEqual(skipped.get(rid), "unsafe_locator", f"{rid}: {skipped}")

            # Every unrelated target and symlink must remain untouched.
            self.assertEqual(in_root_target.read_text(encoding="utf-8"), "mine\n")
            self.assertEqual(outside_file.read_text(encoding="utf-8"), "outside secret\n")
            self.assertEqual((root / "my-notes.txt").read_text(encoding="utf-8"), "student notes\n")
            for link in (
                dest_in_link, dest_out_link, dangling_in, dangling_out,
                parent_in_link, parent_out_link, parent_dangling_link,
            ):
                self.assertTrue(link.is_symlink(), f"Expected symlink preserved: {link}")

            # Manifest entries for skipped unsafe items must not be marked cleaned.
            after_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
            for rid in unsafe_entries:
                self.assertEqual(after_doc["renders"][rid]["status"], "disposable", rid)

    def test_e04_cleanup_rejects_state_render_root_and_manifest_symlinks(self) -> None:
        import os
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside_dir = base / "outside-renders"
            outside_dir.mkdir()
            outside_file = outside_dir / "real.png"
            outside_file.write_text("keep\n", encoding="utf-8")
            outside_manifest = outside_dir / "manifest.json"
            outside_manifest.write_text(
                json.dumps({
                    "schema_version": "1.2.0",
                    "renders": {
                        "trap": {"locator": ".exam-prep/renders/trap/real.png", "status": "disposable"},
                    },
                }) + "\n",
                encoding="utf-8",
            )

            cases = [
                ("manifest-in", "manifest", "inside"),
                ("manifest-out", "manifest", "outside"),
                ("manifest-dangling", "manifest", "dangling"),
                ("renders-in", "renders", "inside"),
                ("renders-out", "renders", "outside"),
                ("renders-dangling", "renders", "dangling"),
                ("state-in", "state", "inside"),
                ("state-out", "state", "outside"),
                ("state-dangling", "state", "dangling"),
            ]
            for label, component, mode in cases:
                with self.subTest(case=label):
                    root = base / label
                    root.mkdir()
                    (root / "my-notes.txt").write_text("student notes\n", encoding="utf-8")
                    if component == "state":
                        link = root / ".exam-prep"
                        if mode == "inside":
                            target = root / "in-state"
                            (target / "renders" / "trap").mkdir(parents=True)
                            (target / "renders" / "trap" / "real.png").write_text("keep\n", encoding="utf-8")
                            (target / "renders" / "manifest.json").write_text(
                                outside_manifest.read_text(encoding="utf-8"), encoding="utf-8",
                            )
                            os.symlink(target, link)
                        elif mode == "outside":
                            ext_state = base / f"{label}-ext"
                            (ext_state / "renders" / "trap").mkdir(parents=True)
                            (ext_state / "renders" / "trap" / "real.png").write_text("keep\n", encoding="utf-8")
                            (ext_state / "renders" / "manifest.json").write_text(
                                outside_manifest.read_text(encoding="utf-8"), encoding="utf-8",
                            )
                            os.symlink(ext_state, link)
                        else:
                            os.symlink(base / f"{label}-missing", link)
                    elif component == "renders":
                        state = root / ".exam-prep"
                        state.mkdir()
                        link = state / "renders"
                        if mode == "inside":
                            target = root / "in-renders"
                            (target / "trap").mkdir(parents=True)
                            (target / "trap" / "real.png").write_text("keep\n", encoding="utf-8")
                            (target / "manifest.json").write_text(
                                outside_manifest.read_text(encoding="utf-8"), encoding="utf-8",
                            )
                            os.symlink(target, link)
                        elif mode == "outside":
                            ext_renders = base / f"{label}-ext"
                            (ext_renders / "trap").mkdir(parents=True)
                            (ext_renders / "trap" / "real.png").write_text("keep\n", encoding="utf-8")
                            (ext_renders / "manifest.json").write_text(
                                outside_manifest.read_text(encoding="utf-8"), encoding="utf-8",
                            )
                            os.symlink(ext_renders, link)
                        else:
                            os.symlink(base / f"{label}-missing", link)
                    else:
                        renders = root / ".exam-prep" / "renders"
                        (renders / "trap").mkdir(parents=True)
                        (renders / "trap" / "real.png").write_text("keep\n", encoding="utf-8")
                        link = renders / "manifest.json"
                        if mode == "inside":
                            in_manifest = root / "in-manifest.json"
                            in_manifest.write_text(
                                outside_manifest.read_text(encoding="utf-8"), encoding="utf-8",
                            )
                            os.symlink(in_manifest, link)
                        elif mode == "outside":
                            os.symlink(outside_manifest, link)
                        else:
                            os.symlink(base / f"{label}-missing.json", link)

                    manifest_before = link.read_bytes() if (component == "manifest" and mode != "dangling") else None
                    res = updates.cleanup_disposable_renders(root, retention="remove", validated=True)
                    self.assertFalse(res["ok"], res)
                    self.assertEqual(res["code"], "unsafe_symlink", res)
                    self.assertEqual(res["removed"], [])
                    self.assertTrue(link.is_symlink())
                    if manifest_before is not None:
                        self.assertEqual(link.read_bytes(), manifest_before)
                    if component == "manifest":
                        self.assertEqual((renders / "trap" / "real.png").read_text(encoding="utf-8"), "keep\n")
                    elif component == "renders" and mode != "dangling":
                        self.assertEqual((link / "trap" / "real.png").read_text(encoding="utf-8"), "keep\n")
                    elif component == "state" and mode != "dangling":
                        self.assertEqual((link / "renders" / "trap" / "real.png").read_text(encoding="utf-8"), "keep\n")
                    self.assertEqual((root / "my-notes.txt").read_text(encoding="utf-8"), "student notes\n")

    def test_e04_register_rejects_state_render_root_parent_dest_and_manifest_symlinks(self) -> None:
        import os
        import stat
        import subprocess
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside_dir = base / "outside"
            outside_dir.mkdir()
            outside_dir.chmod(0o755)
            outside_mode = stat.S_IMODE(outside_dir.stat().st_mode)
            outside_file = outside_dir / "secret.png"
            outside_file.write_bytes(b"original-outside")
            outside_manifest = outside_dir / "manifest.json"
            outside_manifest.write_text('{"schema_version": "1.2.0", "renders": {}}\n', encoding="utf-8")

            cases = [
                ("dest-in", "dest", "inside"),
                ("dest-out", "dest", "outside"),
                ("dest-dangling-in", "dest", "dangling_in"),
                ("dest-dangling-out", "dest", "dangling_out"),
                ("parent-in", "parent", "inside"),
                ("parent-out", "parent", "outside"),
                ("parent-dangling-out", "parent", "dangling_out"),
                ("renders-in", "renders", "inside"),
                ("renders-out", "renders", "outside"),
                ("renders-dangling-out", "renders", "dangling_out"),
                ("state-in", "state", "inside"),
                ("state-out", "state", "outside"),
                ("state-dangling-out", "state", "dangling_out"),
                ("manifest-in", "manifest", "inside"),
                ("manifest-out", "manifest", "outside"),
                ("manifest-dangling-out", "manifest", "dangling_out"),
            ]
            for label, component, mode in cases:
                with self.subTest(case=label):
                    root = base / label
                    root.mkdir()
                    (root / "my-notes.txt").write_text("student notes\n", encoding="utf-8")
                    missing_file = base / f"{label}-should-not-exist.png"
                    missing_dir = base / f"{label}-should-not-exist-dir"
                    in_dir = root / "in-dir"
                    in_file = root / "in-target.png"
                    if component == "state":
                        link = root / ".exam-prep"
                        if mode == "inside":
                            in_dir.mkdir()
                            in_dir.chmod(0o755)
                            os.symlink(in_dir, link)
                        elif mode == "outside":
                            os.symlink(outside_dir, link)
                        else:
                            os.symlink(missing_dir, link)
                    elif component == "renders":
                        (root / ".exam-prep").mkdir()
                        link = root / ".exam-prep" / "renders"
                        if mode == "inside":
                            in_dir.mkdir()
                            in_dir.chmod(0o755)
                            os.symlink(in_dir, link)
                        elif mode == "outside":
                            os.symlink(outside_dir, link)
                        else:
                            os.symlink(missing_dir, link)
                    elif component == "parent":
                        renders = root / ".exam-prep" / "renders"
                        renders.mkdir(parents=True)
                        link = renders / "page-001"
                        if mode == "inside":
                            in_dir.mkdir()
                            in_dir.chmod(0o755)
                            os.symlink(in_dir, link)
                        elif mode == "outside":
                            os.symlink(outside_dir, link)
                        else:
                            os.symlink(missing_dir, link)
                    elif component == "manifest":
                        renders = root / ".exam-prep" / "renders"
                        renders.mkdir(parents=True)
                        link = renders / "manifest.json"
                        if mode == "inside":
                            in_file.write_text('{"schema_version": "1.2.0", "renders": {}}\n', encoding="utf-8")
                            os.symlink(in_file, link)
                        elif mode == "outside":
                            os.symlink(outside_manifest, link)
                        else:
                            os.symlink(missing_file, link)
                    else:
                        parent = root / ".exam-prep" / "renders" / "page-001"
                        parent.mkdir(parents=True)
                        link = parent / "page-001.png"
                        if mode == "inside":
                            in_file.write_bytes(b"original-inside")
                            os.symlink(in_file, link)
                        elif mode == "outside":
                            os.symlink(outside_file, link)
                        elif mode == "dangling_in":
                            missing_file = root / f"{label}-missing-in.png"
                            os.symlink(missing_file, link)
                        else:
                            os.symlink(missing_file, link)

                    in_dir_mode = stat.S_IMODE(in_dir.stat().st_mode) if in_dir.exists() else None
                    manifest_path_case = root / ".exam-prep" / "renders" / "manifest.json"
                    manifest_before_case = (
                        manifest_path_case.read_bytes()
                        if component != "manifest" and manifest_path_case.exists()
                        else None
                    )
                    res = updates.register_disposable_render(
                        root, render_id="page-001", filename="page-001.png", content=b"overwrite!",
                    )
                    self.assertFalse(res["ok"], res)
                    self.assertEqual(res["code"], "unsafe_symlink", res)
                    self.assertTrue(link.is_symlink())
                    self.assertFalse(missing_file.exists())
                    self.assertFalse(missing_dir.exists())
                    self.assertEqual(outside_file.read_bytes(), b"original-outside")
                    self.assertEqual(
                        outside_manifest.read_text(encoding="utf-8"),
                        '{"schema_version": "1.2.0", "renders": {}}\n',
                    )
                    self.assertEqual(stat.S_IMODE(outside_dir.stat().st_mode), outside_mode)
                    if in_dir_mode is not None:
                        self.assertEqual(stat.S_IMODE(in_dir.stat().st_mode), in_dir_mode)
                    if component == "dest" and mode == "inside":
                        self.assertEqual(in_file.read_bytes(), b"original-inside")
                    if component == "manifest" and mode == "inside":
                        self.assertEqual(
                            in_file.read_text(encoding="utf-8"),
                            '{"schema_version": "1.2.0", "renders": {}}\n',
                        )
                    if component != "manifest":
                        if manifest_before_case is None:
                            self.assertFalse(
                                manifest_path_case.exists(),
                                f"manifest should not be created on rejected case {label}",
                            )
                        else:
                            self.assertEqual(manifest_path_case.read_bytes(), manifest_before_case)
                    self.assertEqual((root / "my-notes.txt").read_text(encoding="utf-8"), "student notes\n")

            # Re-registering when old_locator points to a symlink leaves symlink and in-root target intact.
            re_root = base / "reregister"
            re_root.mkdir()
            re_renders = self._renders_subject(re_root)
            victim = re_renders / "unrelated-user-file.txt"
            old_dir = re_renders / "page-001"
            old_dir.mkdir()
            old_link = old_dir / "old.png"
            os.symlink(victim, old_link)
            manifest_path = re_renders / "manifest.json"
            manifest_path.write_text(
                json.dumps({
                    "schema_version": "1.2.0",
                    "renders": {
                        "page-001": {"locator": ".exam-prep/renders/page-001/old.png", "status": "disposable"},
                    },
                }) + "\n",
                encoding="utf-8",
            )
            re_res = updates.register_disposable_render(
                re_root, render_id="page-001", filename="new.png", content=b"new-bytes",
            )
            self.assertTrue(re_res["ok"], re_res)
            self.assertTrue(old_link.is_symlink())
            self.assertEqual(victim.read_text(encoding="utf-8"), "mine\n")
            self.assertEqual((re_root / re_res["locator"]).read_bytes(), b"new-bytes")

            # CLI exits non-zero when refusing a symlinked destination.
            src = base / "page-001.png"
            src.write_bytes(b"cli-bytes")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "updates.py"),
                 "register-render", "--root", str(base / "dest-out"),
                 "--id", "page-001", "--file", str(src)],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertNotEqual(proc.returncode, 0, proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["code"], "unsafe_symlink")
            self.assertEqual(outside_file.read_bytes(), b"original-outside")

    def test_e04_register_rejects_reserved_backslash_and_invalid_filenames_without_writes(self) -> None:
        from scripts import updates

        invalid_names = [
            "manifest.json",
            "manifest.json ",
            "page-001.png ",
            "page-001.png\n",
            "",
            "   ",
            ".",
            "..",
            "a\x00b.png",
            r"a\b.png",
            r"..\evil.png",
            r"C:\tmp\page-001.png",
            "C:page-001.png",
            "sub/page-001.png",
            "sub/manifest.json",
            "/tmp/page-001.png",
            "../evil.png",
            "page-001.png/",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # Fresh subject: no .exam-prep/renders directory or manifest created on rejection.
            fresh = base / "fresh"
            fresh.mkdir()
            for bad in invalid_names:
                with self.subTest(phase="fresh", filename=bad):
                    with self.assertRaises(ValueError):
                        updates.register_disposable_render(
                            fresh, render_id="page-001", filename=bad, content=b"bad",
                        )
                    self.assertFalse((fresh / ".exam-prep").exists())

            # Existing render + manifest: invalid re-registration leaves both untouched.
            existing = base / "existing"
            existing.mkdir()
            self._renders_subject(existing)
            good = updates.register_disposable_render(
                existing, render_id="page-001", filename="page-001.png", content=b"keep-me",
            )
            self.assertTrue(good["ok"], good)
            manifest_path = existing / ".exam-prep" / "renders" / "manifest.json"
            manifest_before = manifest_path.read_bytes()
            good_path = existing / good["locator"]
            for bad in invalid_names:
                with self.subTest(phase="reregister", filename=bad):
                    with self.assertRaises(ValueError):
                        updates.register_disposable_render(
                            existing, render_id="page-001", filename=bad, content=b"overwrite",
                        )
                    self.assertEqual(good_path.read_bytes(), b"keep-me")
                    self.assertEqual(manifest_path.read_bytes(), manifest_before)

    def test_e04_register_preserves_valid_filenames_and_cli_rejects_bad_filenames(self) -> None:
        import os
        import subprocess
        from scripts import updates

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "subj"
            root.mkdir()
            self._renders_subject(root)

            # Valid filenames (including Unicode, brackets, spaces, dots) register and clean up.
            valid_cases = [
                ("u1", "examen-été [1].png"),
                ("u2", "page 1.png"),
                ("u3", "a.b.c.png"),
                ("u4", ".hidden.png"),
            ]
            for rid, fname in valid_cases:
                with self.subTest(valid_filename=fname):
                    reg = updates.register_disposable_render(
                        root, render_id=rid, filename=fname, content=b"ok",
                    )
                    self.assertTrue(reg["ok"], reg)
                    self.assertEqual(reg["locator"], f".exam-prep/renders/{rid}/{fname}")
                    self.assertTrue((root / reg["locator"]).is_file())
            cleaned = updates.cleanup_disposable_renders(root, retention="remove", validated=True)
            self.assertTrue(cleaned["ok"], cleaned)
            self.assertEqual(sorted(cleaned["removed"]), [rid for rid, _ in valid_cases])
            self.assertEqual(cleaned["skipped"], [])

            # CLI accepts a path to a valid basename and rejects reserved/backslash basenames.
            src_dir = base / "src"
            src_dir.mkdir()
            valid_src = src_dir / "page-001.png"
            valid_src.write_bytes(b"cli-ok")
            ok_proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "updates.py"),
                 "register-render", "--root", str(root),
                 "--id", "cli-ok", "--file", str(valid_src)],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stdout + ok_proc.stderr)
            ok_payload = json.loads(ok_proc.stdout)
            self.assertTrue(ok_payload["ok"], ok_payload)
            self.assertEqual(ok_payload["locator"], ".exam-prep/renders/cli-ok/page-001.png")

            cli_fresh = base / "cli-fresh"
            cli_fresh.mkdir()
            bad_cli_names = ["manifest.json"]
            if os.name != "nt":
                bad_cli_names.append(r"a\b.png")
            for bad_name in bad_cli_names:
                with self.subTest(cli_bad=bad_name):
                    bad_src = src_dir / bad_name
                    bad_src.write_bytes(b"cli-bad")
                    proc = subprocess.run(
                        [sys.executable, str(ROOT / "scripts" / "updates.py"),
                         "register-render", "--root", str(cli_fresh),
                         "--id", "cli-bad", "--file", str(bad_src)],
                        capture_output=True, text=True, encoding="utf-8", check=False,
                    )
                    self.assertNotEqual(proc.returncode, 0, proc.stdout)
                    payload = json.loads(proc.stdout)
                    self.assertFalse(payload["ok"], payload)
                    self.assertFalse((cli_fresh / ".exam-prep").exists())


class TestRunReport(unittest.TestCase):
    def test_report_distinguishes_wall_from_worker_time_and_labels_missing_usage(self) -> None:
        from scripts import updates

        report = updates.build_run_report(
            wall_seconds=100,
            attempts=[
                {"attempt_id": "a1", "role": "exam_reader", "duration_s": 30, "status": "completed"},
                {"attempt_id": "a2", "role": "exam_reader", "duration_s": 40, "status": "completed"},
                {"attempt_id": "a3", "role": "exam_reader", "duration_s": 12, "status": "failed"},
            ],
            user_wait_seconds=10,
            queue_delay_seconds=5,
            peak_concurrency=2,
            retries=1,
            skipped_duplicates=3,
            gaps=["page 4 unreadable"],
            cache_reuse={"source": "inventory_sha256", "reused_sources": 4},
            role_models=[
                {"role": "fresh_matching_planner",
                 "requested": {"provider": "alpha", "model_id": "alpha-core", "effort": "high"},
                 "effective": {"provider": "alpha", "model_id": "alpha-core", "effort": None}},
            ],
            provider_usage=[{"subscription_percent": 80, "quota_reset": "weekly"}],
        )
        self.assertEqual(report["wall_time_s"], 100)
        self.assertEqual(report["summed_worker_time_s"], 82)
        self.assertEqual(report["active_processing_s"], 82)
        self.assertEqual(report["user_wait_s"], 10)
        self.assertEqual(report["queue_delay_s"], 5)
        self.assertEqual(report["peak_concurrency"], 2)
        self.assertEqual(report["retries"], 1)
        self.assertEqual(report["skipped_duplicates"], 3)
        self.assertEqual(report["gaps"], ["page 4 unreadable"])
        self.assertEqual(report["cache_reuse"]["reused_sources"], 4)
        role = report["roles"][0]
        self.assertEqual(role["requested"]["effort"], "high")
        self.assertIsNone(role["effective"]["effort"])
        self.assertEqual(role["effective_effort_status"], "unavailable")
        for field in ("input_tokens", "output_tokens", "cached_tokens", "cost"):
            self.assertEqual(report["usage"][field]["status"], "unavailable", field)
            self.assertIsNone(report["usage"][field]["value"], field)
        self.assertIn("never inferred", report["usage"]["note"])
        self.assertIn("Wall time", report["summary_text"])
        self.assertIn("Summed worker time", report["summary_text"])
        self.assertIn("unavailable", report["summary_text"])

    def test_report_keeps_provider_reported_counters_with_units(self) -> None:
        from scripts import updates

        report = updates.build_run_report(
            wall_seconds=20,
            attempts=[{"attempt_id": "a1", "duration_s": 15, "status": "completed"}],
            provider_usage=[{
                "provider": "alpha", "input_tokens": 1200, "output_tokens": 300,
                "cached_tokens": 50, "cost": 0.42, "cost_unit": "USD",
            }],
        )
        self.assertEqual(report["usage"]["input_tokens"]["value"], 1200)
        self.assertEqual(report["usage"]["input_tokens"]["unit"], "tokens")
        self.assertEqual(report["usage"]["input_tokens"]["status"], "provider_reported")
        self.assertEqual(report["usage"]["cost"]["value"], 0.42)
        self.assertEqual(report["usage"]["cost"]["unit"], "USD")

    def test_report_distinguishes_absent_timing_from_measured_zero(self) -> None:
        from scripts import updates

        empty = updates.build_run_report(wall_seconds=10, attempts=[])
        self.assertIsNone(empty["summed_worker_time_s"])
        self.assertIsNone(empty["active_processing_s"])
        self.assertIn("- Summed worker time: unavailable", empty["summary_text"])
        self.assertIn("- Active processing: unavailable", empty["summary_text"])

        untimed = updates.build_run_report(
            attempts=[{"attempt_id": "a1", "status": "completed"}],
        )
        self.assertIsNone(untimed["summed_worker_time_s"])
        self.assertIsNone(untimed["active_processing_s"])

        zero = updates.build_run_report(
            attempts=[{"attempt_id": "a1", "duration_s": 0, "status": "completed"}],
        )
        self.assertEqual(zero["summed_worker_time_s"], 0)
        self.assertEqual(zero["active_processing_s"], 0)
        self.assertIn("- Summed worker time: 0s", zero["summary_text"])
        self.assertIn("- Active processing: 0s", zero["summary_text"])

    def test_e04_host_run_report_from_simulated_host_events(self) -> None:
        from scripts import updates
        from tests.sim_host import FakeClock, SimulatedHost

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            _write_subject(root)
            reg = updates.register_disposable_render(
                root, render_id="scan-1", filename="scan-1.png", content=b"pixels",
            )
            clock = FakeClock()
            host = SimulatedHost(_host_caps(), clock=clock)
            host.spawn("w1", role="exam_reader", provider="alpha", model_id="alpha-core", effort="medium")
            host.spawn("w2", role="exam_reader", provider="alpha", model_id="alpha-core", effort="medium")
            clock.advance(30)
            host.complete("w1", {"questions": 2})
            host.poll_events()
            clock.advance(20)
            host.complete("w2", {"questions": 1})
            host.poll_events()
            attempts = [
                {"attempt_id": d["attempt_id"], "role": d["role"],
                 "started_at": d["started_at"], "finished_at": d["finished_at"], "status": d["status"]}
                for d in host.dispatches
            ]
            report = updates.build_run_report(
                wall_seconds=clock.now, attempts=attempts,
                peak_concurrency=host.peak_concurrency, root=root,
            )
            self.assertEqual(report["wall_time_s"], 50)
            self.assertEqual(report["summed_worker_time_s"], 80)
            self.assertEqual(report["peak_concurrency"], 2)
            self.assertEqual(report["usage"]["cost"]["status"], "unavailable")
            self.assertTrue((root / ".exam-prep" / "run-report.json").is_file())
            self.assertTrue((root / ".exam-prep" / "run-summary.md").is_file())
            cleanup = updates.cleanup_disposable_renders(root, retention="remove", validated=True)
            self.assertTrue(cleanup["ok"], cleanup)
            self.assertFalse((root / reg["locator"]).exists())

    def test_report_records_d16_optional_fields_and_defaults_without_fabricating(self) -> None:
        from scripts import updates

        defaults = updates.build_run_report(wall_seconds=12)
        self.assertIsNone(defaults["stage_durations"])
        self.assertEqual(defaults["solution_audits"], [])
        self.assertEqual(defaults["review_decisions"], [])
        self.assertIsNone(defaults["validation_status"])
        self.assertEqual(defaults["execution_constraints"], [])
        self.assertIn("Validation status: unavailable", defaults["summary_text"])

        full = updates.build_run_report(
            wall_seconds=90,
            stage_durations={"intake": 5.0, "evidence_synthesis": 32.5, "draft": 40},
            solution_audits=[
                {"qid": "2024-q1", "issue_category": "math_error", "private_reasoning": "drop me"},
            ],
            review_decisions=[
                {"finding_id": "F1", "decision": "accept", "reason": "Confirmed by rubric."},
            ],
            validation_status={"overall": "passed", "checks": ["schedule", "markdown_lint"]},
            execution_constraints=[
                {"kind": "unavailable_callback", "detail": "Host did not expose idle timer callbacks."},
            ],
        )
        self.assertEqual(full["stage_durations"], {"intake": 5, "evidence_synthesis": 32.5, "draft": 40})
        self.assertEqual(len(full["solution_audits"]), 1)
        self.assertNotIn("private_reasoning", full["solution_audits"][0])
        self.assertEqual(full["review_decisions"][0]["decision"], "accept")
        self.assertEqual(full["validation_status"]["overall"], "passed")
        self.assertEqual(full["execution_constraints"][0]["kind"], "unavailable_callback")
        self.assertIn("Validation status: passed", full["summary_text"])
        self.assertIn("Execution constraints: 1 recorded", full["summary_text"])


class TestUpdatesCli(unittest.TestCase):
    def test_cli_plan_classify_and_handoff(self) -> None:
        import subprocess

        script = ROOT / "scripts" / "updates.py"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            _write_subject(root)
            for args in (
                ["classify", "--change", "scope"],
                ["plan", "--root", str(root)],
                ["plan", "--root", str(root)],
                ["handoff", "--root", str(root), "--next-action", "Attempt T02."],
            ):
                proc = subprocess.run(
                    [sys.executable, str(script), *args], cwd=tmp,
                    capture_output=True, text=True, encoding="utf-8", check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue((root / ".exam-prep" / "update-plan.json").is_file())
            plan_doc = json.loads((root / ".exam-prep" / "update-plan.json").read_text(encoding="utf-8"))
            # Second identical plan run is a no-change validation.
            self.assertEqual(plan_doc["classification"], "no_change")
            self.assertIn("Attempt T02.", (root / ".exam-prep" / "HANDOFF.md").read_text(encoding="utf-8"))


class TestIncrementalVerifiedReuse(unittest.TestCase):
    def test_rescan_compares_the_live_schema_and_persists_slice_status(self) -> None:
        from scripts import inventory, subject_state, updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = _write_subject(root)
            _init_gated_state(root)
            inventory.scan_inventory(root, write=True)
            path = state / "evidence" / "reconciled.json"
            path.parent.mkdir(exist_ok=True)
            old = {"slice_id": "A", "locator": "course-lecture.md", "verified": True,
                   "content_hash": "a" * 64, "schema_digest": "obsolete", "topic_id": "TOP01"}
            subject_state.atomic_write_json(path, {"evidence_slices": [old]})
            result = updates.rescan_and_plan(root)
            self.assertEqual(result["classification"], "material")
            pending, = result["slices_to_extract"]
            self.assertEqual(pending["reason"], "schema_digest_changed")
            self.assertEqual(result["affected_topics"], ["TOP01"])

            verified = {**old, "schema_digest": pending["schema_digest"]}
            subject_state.atomic_write_json(path, {"evidence_slices": [verified]})
            result = updates.rescan_and_plan(root)
            self.assertEqual(result["slices_to_extract"], [])
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["evidence_slices"][0]["status"], "reused_verified")

    def test_retired_task_slice_reopens_its_topic_and_graph_dependents(self) -> None:
        from scripts import updates

        result = updates.plan_incremental_evidence_reuse(
            [{"slice_id": "A", "task_id": "T1"}], [],
            study_plan={"tasks": [{"id": "T1", "topic_id": "base"}]},
            prerequisite_graph={"nodes": {
                "topic:next": {"prerequisites": ["topic:base"]},
                "task:T2": {"prerequisites": ["topic:next"]},
            }},
        )
        self.assertEqual(result["affected_topics"], ["base", "next"])
        self.assertEqual(result["affected_tasks"], ["T1", "T2"])

    def test_changed_slice_stays_unverified_until_extracted_again(self) -> None:
        from scripts import updates

        old = {"slice_id": "A", "content_hash": "a" * 64, "schema_digest": "s",
               "verified": True, "verification_status": "verified"}
        changed = {**old, "content_hash": "b" * 64}
        first = updates.plan_incremental_evidence_reuse([old], [changed])
        retry = updates.plan_incremental_evidence_reuse(first["evidence_slices"], [changed])
        self.assertEqual(retry["reused_verified_slices"], [])
        self.assertFalse(first["slices_to_extract"][0]["verified"])

    def test_reuses_only_verified_matching_hash_and_schema_and_reaudits_dependents(self) -> None:
        from scripts import review_flow, updates

        schema_v1 = {"version": "1.2.0", "fields": ["question_type", "topic_id", "source_locator"]}
        schema_d1 = review_flow.semantic_sha256(schema_v1)
        schema_d2 = review_flow.semantic_sha256({**schema_v1, "fields": [*schema_v1["fields"], "difficulty"]})

        previous_slices = [
            {
                "slice_id": "s-unchanged",
                "locator": "Courses/ch1.pdf",
                "page_range": [1, 10],
                "content_hash": "a" * 64,
                "schema_digest": schema_d1,
                "verified": True,
                "topic_ids": ["TOP01"],
                "task_ids": ["T01"],
            },
            {
                "slice_id": "s-renamed",
                "locator": "Courses/old-ch2.pdf",
                "page_range": [1, 5],
                "content_hash": "b" * 64,
                "schema_digest": schema_d1,
                "verification_status": "verified",
                "topic_ids": ["TOP02"],
                "task_ids": ["T02"],
            },
            {
                "slice_id": "s-changed",
                "locator": "Exams/2024.pdf",
                "page_range": [1, 4],
                "content_hash": "c" * 64,
                "schema_digest": schema_d1,
                "verified": True,
                "topic_ids": ["TOP03"],
                "task_ids": ["T03"],
            },
            {
                "slice_id": "s-schema-drift",
                "locator": "TD/td1.pdf",
                "page_range": [1, 3],
                "content_hash": "d" * 64,
                "schema_digest": schema_d1,
                "verified": True,
                "topic_ids": ["TOP04"],
                "task_ids": ["T04"],
            },
            {
                "slice_id": "s-unverified",
                "locator": "TD/td2.pdf",
                "page_range": [1, 2],
                "content_hash": "e" * 64,
                "schema_digest": schema_d1,
                "verified": False,
                "topic_ids": ["TOP05"],
                "task_ids": ["T05"],
            },
            {
                "slice_id": "s-removed",
                "locator": "Exams/2020.pdf",
                "page_range": [1, 4],
                "content_hash": "f" * 64,
                "schema_digest": schema_d1,
                "verified": True,
                "topic_ids": ["TOP06"],
                "task_ids": ["T06"],
            },
            {
                "slice_id": "s-missing-hash",
                "locator": "TD/td3.pdf",
                "page_range": [1, 2],
                "content_hash": "",
                "schema_digest": schema_d1,
                "verified": True,
                "topic_ids": ["TOP07"],
                "task_ids": ["T07"],
            },
        ]
        current_slices = [
            {
                "slice_id": "s-unchanged",
                "locator": "Courses/ch1.pdf",
                "page_range": [1, 10],
                "content_hash": "a" * 64,
                "schema_digest": schema_d1,
                "topic_ids": ["TOP01"],
                "task_ids": ["T01"],
            },
            {
                "slice_id": "s-renamed",
                "locator": "Courses/new-ch2.pdf",
                "page_range": [1, 5],
                "content_hash": "b" * 64,
                "schema_digest": schema_d1,
                "topic_ids": ["TOP02"],
                "task_ids": ["T02"],
            },
            {
                "slice_id": "s-changed",
                "locator": "Exams/2024.pdf",
                "page_range": [1, 4],
                "content_hash": "9" * 64,
                "schema_digest": schema_d1,
                "topic_ids": ["TOP03"],
                "task_ids": ["T03"],
            },
            {
                "slice_id": "s-schema-drift",
                "locator": "TD/td1.pdf",
                "page_range": [1, 3],
                "content_hash": "d" * 64,
                "schema_digest": schema_d2,
                "topic_ids": ["TOP04"],
                "task_ids": ["T04"],
            },
            {
                "slice_id": "s-unverified",
                "locator": "TD/td2.pdf",
                "page_range": [1, 2],
                "content_hash": "e" * 64,
                "schema_digest": schema_d1,
                "topic_ids": ["TOP05"],
                "task_ids": ["T05"],
            },
            {
                "slice_id": "s-missing-hash",
                "locator": "TD/td3.pdf",
                "page_range": [1, 2],
                "content_hash": "",
                "schema_digest": schema_d1,
                "topic_ids": ["TOP07"],
                "task_ids": ["T07"],
            },
        ]
        study_plan = {
            "tasks": [
                {"id": "T01", "topic_id": "TOP01", "source_locator": "Courses/ch1.pdf", "needs": []},
                {"id": "T02", "topic_id": "TOP02", "source_locator": "Courses/new-ch2.pdf", "needs": []},
                {"id": "T03", "topic_id": "TOP03", "source_locator": "Exams/2024.pdf", "needs": []},
                {"id": "T08", "topic_id": "TOP08", "source_locator": "Courses/ch8.pdf", "needs": ["T03"]},
            ]
        }
        prereq_graph = {
            "nodes": {
                "topic:TOP01": {"id": "topic:TOP01", "kind": "topic", "topic_id": "TOP01", "prerequisites": []},
                "topic:TOP04": {"id": "topic:TOP04", "kind": "topic", "topic_id": "TOP04", "prerequisites": []},
                "topic:TOP09": {"id": "topic:TOP09", "kind": "topic", "topic_id": "TOP09", "prerequisites": ["topic:TOP04"]},
            }
        }

        res = updates.plan_incremental_evidence_reuse(
            previous_slices,
            current_slices,
            renamed_map={"Courses/old-ch2.pdf": "Courses/new-ch2.pdf"},
            study_plan=study_plan,
            prerequisite_graph=prereq_graph,
        )
        by_id = {s["slice_id"]: s for s in res["evidence_slices"]}
        self.assertEqual(by_id["s-unchanged"]["status"], "reused_verified")
        self.assertFalse(by_id["s-unchanged"]["needs_reextraction"])
        self.assertEqual(by_id["s-renamed"]["status"], "reused_verified")
        self.assertEqual(by_id["s-changed"]["reason"], "content_hash_changed")
        self.assertEqual(by_id["s-schema-drift"]["reason"], "schema_digest_changed")
        self.assertEqual(by_id["s-unverified"]["reason"], "not_verified")
        self.assertEqual(by_id["s-missing-hash"]["reason"], "missing_content_hash")
        self.assertEqual({s["slice_id"] for s in res["reused_verified_slices"]}, {"s-unchanged", "s-renamed"})
        self.assertEqual({s["slice_id"] for s in res["retired_slices"]}, {"s-removed"})
        self.assertTrue(res["reaudit_required"])
        self.assertEqual(res["audits_to_reaudit"], list(review_flow.REVIEW_AUDITS))

        # Direct affected + transitive dependents included; unaffected TOP01/T01 and TOP02/T02 excluded.
        self.assertTrue(
            {"TOP03", "TOP04", "TOP05", "TOP06", "TOP07", "TOP08", "TOP09"}.issubset(set(res["affected_topics"]))
        )
        self.assertTrue(
            {"T03", "T04", "T05", "T06", "T07", "T08"}.issubset(set(res["affected_tasks"]))
        )
        self.assertNotIn("TOP01", res["affected_topics"])
        self.assertNotIn("T01", res["affected_tasks"])
        self.assertNotIn("TOP02", res["affected_topics"])
        self.assertNotIn("T02", res["affected_tasks"])

        # All unchanged verified slices -> no re-audit required.
        clean = updates.plan_incremental_evidence_reuse(
            previous_slices[:1],
            current_slices[:1],
            study_plan=study_plan,
            prerequisite_graph=prereq_graph,
        )
        self.assertFalse(clean["reaudit_required"])
        self.assertEqual(clean["audits_to_reaudit"], [])
        self.assertEqual(clean["affected_topics"], [])
        self.assertEqual(clean["affected_tasks"], [])

    def test_build_apply_and_refresh_integrate_reused_verified_and_schema_drift_escalation(self) -> None:
        from scripts import review_flow, subject_state, updates

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            _write_subject(root)
            _init_gated_state(root)

            schema_d1 = review_flow.semantic_sha256({"schema": "v1"})
            schema_d2 = review_flow.semantic_sha256({"schema": "v2"})
            inv = {
                "files": {
                    "course-lecture.md": {"source_id": "S001", "sha256": "a" * 64, "role": "course", "status": "indexed"},
                }
            }
            prev_slices = [
                {
                    "slice_id": "S001#p1-2",
                    "locator": "course-lecture.md",
                    "content_hash": "a" * 64,
                    "schema_digest": schema_d1,
                    "verified": True,
                    "topic_ids": ["TOP01"],
                    "task_ids": ["T01"],
                },
                {
                    "slice_id": "S002#p1-3",
                    "locator": "td1.pdf",
                    "content_hash": "b" * 64,
                    "schema_digest": schema_d1,
                    "verified": True,
                    "topic_ids": ["TOP02"],
                    "task_ids": ["T02"],
                },
            ]
            curr_slices = [
                {
                    "slice_id": "S001#p1-2",
                    "locator": "course-lecture.md",
                    "content_hash": "a" * 64,
                    "schema_digest": schema_d1,
                    "topic_ids": ["TOP01"],
                    "task_ids": ["T01"],
                },
                {
                    "slice_id": "S002#p1-3",
                    "locator": "td1.pdf",
                    "content_hash": "b" * 64,
                    "schema_digest": schema_d2,
                    "topic_ids": ["TOP02"],
                    "task_ids": ["T02"],
                },
            ]

            plan = updates.build_update_plan(
                inv,
                inv,
                previous_slices=prev_slices,
                current_slices=curr_slices,
            )
            self.assertEqual(plan["classification"], "material")
            self.assertTrue(plan["reaudit_required"])
            self.assertEqual({s["slice_id"] for s in plan["reused_verified_slices"]}, {"S001#p1-2"})
            self.assertEqual({s["slice_id"] for s in plan["slices_to_extract"]}, {"S002#p1-3"})
            self.assertIn("TOP02", plan["affected_topics"])
            self.assertIn("T02", plan["affected_tasks"])
            self.assertEqual(plan["audits_to_reaudit"], list(review_flow.REVIEW_AUDITS))

            applied = updates.apply_update_plan(root, plan)
            self.assertEqual(applied["approvals_reopened"], ["adjudicated_plan", "checklists"])
            self.assertEqual({s["slice_id"] for s in applied["reused_verified_slices"]}, {"S001#p1-2"})
            state = subject_state.StateManifest(root).load()
            self.assertEqual(state["approvals"]["adjudicated_plan"]["status"], "pending")
            self.assertEqual(state["approvals"]["checklists"]["status"], "invalidated")

            reconciled = {
                "assessments": [],
                "question_bank": [],
                "unreadable_sources": [],
                "evidence_slices": prev_slices,
            }
            refreshed = updates.refresh_affected_evidence(
                reconciled,
                changed_locators=["td1.pdf"],
                current_schema_digest=schema_d1,
            )
            self.assertEqual(len(refreshed["evidence_slices"]), 1)
            self.assertEqual(refreshed["evidence_slices"][0]["slice_id"], "S001#p1-2")
            self.assertEqual(refreshed["evidence_slices"][0]["status"], "reused_verified")
            self.assertEqual(refreshed["affected_topics"], ["TOP02"])
            self.assertEqual(refreshed["affected_tasks"], ["T02"])
            self.assertEqual(refreshed["audits_to_reaudit"], list(review_flow.REVIEW_AUDITS))


if __name__ == "__main__":
    unittest.main()
