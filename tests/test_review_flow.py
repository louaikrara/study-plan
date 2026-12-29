"""Automated CI and simulated-host tests for Ticket #9 (D12, D13, D20, D21)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import intake, review_flow, subject_state
from tests.publication_fixture import (
    FIVE_AUDITS,
    READING_AUDIT,
    init_legacy_gates,
    record_review_baseline,
    seed_legacy_study_plan,
    seed_minimal_planning_artifacts,
)
from tests.sim_host import FakeClock, SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent


def make_capabilities(**overrides: object) -> dict:
    caps: dict = {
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
                "cost_tier": "medium",
                "available": True,
            },
            {
                "provider": "beta",
                "model_id": "beta-review",
                "display_name": "Beta Review",
                "supported_efforts": ["medium", "high"],
                "vision": True,
                "cost_tier": "high",
                "available": True,
            },
        ],
    }
    caps.update(overrides)
    return caps


def make_brief() -> dict:
    return {
        "schema_version": "1.2.0",
        "effective_profile": {"strategy": "A", "execution": "interactive", "current_level": "beginner"},
        "budget_by_day": [{"day": "D1", "capacity_min": 120}],
        "approved_scope": {"included": ["TOP01", "TOP02"], "excluded": ["TOP99"]},
        "prerequisites": {"FAM01": [], "FAM02": ["FAM01"]},
        "ranked_families": [
            {"rank": 1, "family_id": "FAM01", "label": "Compute row-reduced form", "tier": "core"},
            {"rank": 2, "family_id": "FAM02", "label": "Diagonalize 3x3 matrix", "tier": "core"},
        ],
        "evidence_and_uncertainty": {"coverage_status": "complete", "coverage_gaps": []},
        "representative_td_tp_locators": [{"family_id": "FAM01", "source_ref": "TD1 Q2", "locator": "td1.pdf#p2"}],
        "grading_rules": {"partial_credit": [], "method_rules": [], "notation_conventions": []},
        "disputed_answers": [],
        "protected_ids": ["Q_HELD_1"],
        "deliberate_exclusions": [{"topic": "TOP99", "reason": "Removed from current syllabus"}],
        "requested_outputs": ["STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"],
        "deeper_lookup_references": [".exam-prep/synthesis/topic-priorities.json"],
    }


class TestPlannerDispatch(unittest.TestCase):
    def test_fresh_matching_planner_enforced_and_manual_fallback_preserves_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            brief = make_brief()
            brief_path = root / ".exam-prep" / "planning" / "planner-brief.json"
            subject_state.atomic_write_json(brief_path, brief)
            original_brief_bytes = brief_path.read_bytes()

            host = SimulatedHost(make_capabilities(), clock=FakeClock())
            dispatch = review_flow.prepare_planner_dispatch(
                root,
                brief=brief,
                capabilities=host.discover_capabilities(),
                revision=1,
                write=True,
            )
            self.assertTrue(dispatch["ok"])
            self.assertEqual(dispatch["status"], "ready_to_dispatch")
            self.assertTrue(dispatch["fresh_context"])
            self.assertFalse(dispatch["parent_authored"])
            self.assertEqual(dispatch["resolved"]["model_id"], "alpha-core")
            self.assertEqual(dispatch["observed"]["effort"], "medium")

            # Parent-authored first draft is strictly rejected.
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=host.discover_capabilities(),
                    author_role="parent",
                )

            # Mismatched explicit model selection is rejected.
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=host.discover_capabilities(),
                    requested_model={"provider": "beta", "model_id": "beta-review", "effort": "high"},
                )

            # Guaranteed inheritance with unreported effort is allowed and disclosed.
            unreported = review_flow.prepare_planner_dispatch(
                root,
                brief=brief,
                capabilities=make_capabilities(session_inheritance="guaranteed_effort_unreported"),
                revision=1,
            )
            self.assertTrue(unreported["ok"])
            self.assertEqual(unreported["inheritance_mode"], "guaranteed_effort_unreported")
            self.assertIsNone(unreported["observed"]["effort"])

            # When matching is impossible, preserve evidence and offer manual fallback without self-drafting/self-review.
            fallback = review_flow.prepare_planner_dispatch(
                root,
                brief=brief,
                capabilities=make_capabilities(session_inheritance="unavailable"),
                revision=1,
                write=True,
            )
            self.assertFalse(fallback["ok"])
            self.assertEqual(fallback["status"], "manual_fallback_offered")
            self.assertTrue(fallback["offer_manual_workflow"])
            self.assertTrue(fallback["evidence_preserved"])
            self.assertFalse(fallback["self_drafting_allowed"])
            self.assertFalse(fallback["self_review_allowed"])
            self.assertEqual(brief_path.read_bytes(), original_brief_bytes)

            # Non-parent writer cannot persist planner dispatch state.
            with self.assertRaises(subject_state.WriterOwnershipError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=host.discover_capabilities(),
                    write=True,
                    owner_role="planner",
                )

    def test_planner_dispatch_default_matching_and_explicit_intake_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            brief = make_brief()
            caps = make_capabilities(
                main_agent={
                    "provider": "alpha",
                    "model_id": "alpha-core",
                    "display_name": "Alpha Core",
                    "effort": "high",
                    "observed_effort": "high",
                },
            )
            caps["providers"].append({
                "provider": "gamma",
                "model_id": "gamma-paid",
                "display_name": "Gamma Paid",
                "supported_efforts": ["high"],
                "vision": True,
                "cost_tier": "high",
                "new_spending_required": True,
                "available": True,
            })
            inv = {
                "files": {
                    "course.pdf": {
                        "source_id": "S001",
                        "locator": "course.pdf",
                        "role": "course",
                        "file_type": "text",
                        "status": "indexed",
                    },
                },
            }
            form = intake.build_intake_form({}, inv, caps, root=root)

            # 1. Default (no override): exact main-agent model and thinking effort match.
            default_parsed = intake.parse_intake_reply(
                form, "accept suggestions, execution autonomous, language english", {}, caps
            )
            default_dispatch = review_flow.prepare_planner_dispatch(
                root,
                brief=brief,
                capabilities=caps,
                approved_override=default_parsed["role_selections"]["planner"],
                grants=default_parsed["grants"],
                consent=default_parsed["consent"],
                revision=1,
            )
            self.assertTrue(default_dispatch["ok"])
            self.assertEqual(default_dispatch["resolved"]["model_id"], "alpha-core")
            self.assertEqual(default_dispatch["resolved"]["effort"], "high")
            self.assertFalse(default_dispatch["overridden"])
            self.assertTrue(default_dispatch["matches_main_agent"])
            self.assertTrue(default_dispatch["fresh_context"])
            self.assertFalse(default_dispatch["share_parent_context"])
            self.assertFalse(default_dispatch["parent_authored"])

            # Strict thinking-effort mismatch rejected without override.
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    requested_model={"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                )

            # Non-override dict claiming a different model is rejected.
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    approved_override={
                        "provider": "beta",
                        "model_id": "beta-review",
                        "effort": "high",
                        "overridden": False,
                    },
                    grants={"beta": "granted"},
                )

            # 2. Explicit same-provider override with different effort is accepted.
            sp_parsed = intake.parse_intake_reply(
                form,
                "accept suggestions, override planner Alpha Core medium, execution autonomous, language english",
                {},
                caps,
            )
            sp_dispatch = review_flow.prepare_planner_dispatch(
                root,
                brief=brief,
                capabilities=caps,
                approved_override=sp_parsed["role_selections"]["planner"],
                grants=sp_parsed["grants"],
                consent=sp_parsed["consent"],
                revision=1,
                write=True,
            )
            self.assertTrue(sp_dispatch["ok"])
            self.assertTrue(sp_dispatch["overridden"])
            self.assertFalse(sp_dispatch["matches_main_agent"])
            self.assertEqual(sp_dispatch["inheritance_mode"], "explicit_override")
            self.assertEqual(sp_dispatch["resolved"]["effort"], "medium")
            self.assertTrue(sp_dispatch["fresh_context"])
            self.assertFalse(sp_dispatch["share_parent_context"])
            self.assertFalse(sp_dispatch["parent_authored"])

            # 3. Cross-provider override requires explicit sharing grant and spending consent.
            grant_num = form["key_to_number"]["provider_grant:beta"]
            cp_unconsented = intake.parse_intake_reply(
                form,
                "accept suggestions, planner Beta Review high, execution autonomous, language english",
                {},
                caps,
            )
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    approved_override=cp_unconsented["role_selections"]["planner"],
                    grants=cp_unconsented["grants"],
                )
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    approved_override=cp_unconsented["role_selections"]["planner"],
                    grants={"beta": "denied"},
                )

            cp_consented = intake.parse_intake_reply(
                form,
                f"accept suggestions, planner Beta Review high, {grant_num} B, execution autonomous, language english",
                {},
                caps,
            )
            cp_dispatch = review_flow.prepare_planner_dispatch(
                root,
                brief=brief,
                capabilities=caps,
                approved_override=cp_consented["role_selections"]["planner"],
                grants=cp_consented["grants"],
                consent=cp_consented["consent"],
            )
            self.assertTrue(cp_dispatch["ok"])
            self.assertTrue(cp_dispatch["overridden"])
            self.assertEqual(cp_dispatch["resolved"]["provider"], "beta")
            self.assertEqual(cp_dispatch["resolved"]["model_id"], "beta-review")
            self.assertEqual(cp_dispatch["resolved"]["effort"], "high")
            self.assertTrue(cp_dispatch["fresh_context"])
            self.assertFalse(cp_dispatch["parent_authored"])

            # Unapproved requested_model swap alongside an approved override is rejected.
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    approved_override=cp_consented["role_selections"]["planner"],
                    grants=cp_consented["grants"],
                    requested_model={"provider": "beta", "model_id": "beta-review", "effort": "medium"},
                )

            # Spending consent enforced for paid override.
            gamma_grant = form["key_to_number"]["provider_grant:gamma"]
            spend_num = form["key_to_number"]["spending_limit"]
            paid_no_spend = intake.parse_intake_reply(
                form,
                f"accept suggestions, planner Gamma Paid high, {gamma_grant} B, execution autonomous, language english",
                {},
                caps,
            )
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    approved_override=paid_no_spend["role_selections"]["planner"],
                    grants=paid_no_spend["grants"],
                    consent=paid_no_spend["consent"],
                )
            paid_ok = intake.parse_intake_reply(
                form,
                f"accept suggestions, planner Gamma Paid high, {gamma_grant} B, {spend_num} B, execution autonomous, language english",
                {},
                caps,
            )
            paid_dispatch = review_flow.prepare_planner_dispatch(
                root,
                brief=brief,
                capabilities=caps,
                approved_override=paid_ok["role_selections"]["planner"],
                grants=paid_ok["grants"],
                consent=paid_ok["consent"],
            )
            self.assertTrue(paid_dispatch["ok"])
            self.assertEqual(paid_dispatch["resolved"]["model_id"], "gamma-paid")

            # Unsupported effort on override is rejected.
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    approved_override={
                        "provider": "beta",
                        "model_id": "beta-review",
                        "effort": "low",
                        "overridden": True,
                    },
                    grants={"beta": "granted"},
                )

            # 4. Parent-authored drafts and non-fresh contexts remain strictly rejected even with override.
            for bad_author in ("parent", "main", "main_agent", "self"):
                with self.assertRaises(review_flow.PlannerMatchError):
                    review_flow.prepare_planner_dispatch(
                        root,
                        brief=brief,
                        capabilities=caps,
                        approved_override=cp_consented["role_selections"]["planner"],
                        grants=cp_consented["grants"],
                        author_role=bad_author,
                    )
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    approved_override={
                        **cp_consented["role_selections"]["planner"],
                        "fresh_context": False,
                    },
                    grants=cp_consented["grants"],
                )
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    approved_override={
                        **cp_consented["role_selections"]["planner"],
                        "share_parent_context": True,
                    },
                    grants=cp_consented["grants"],
                )

            # Explicit override works when session_inheritance is unavailable,
            # while concurrency_cap=0 still falls back to guided manual workflow.
            caps_unavail = make_capabilities(session_inheritance="unavailable")
            unavail_dispatch = review_flow.prepare_planner_dispatch(
                root,
                brief=brief,
                capabilities=caps_unavail,
                approved_override=cp_consented["role_selections"]["planner"],
                grants=cp_consented["grants"],
            )
            self.assertTrue(unavail_dispatch["ok"])
            self.assertEqual(unavail_dispatch["resolved"]["model_id"], "beta-review")

            zero_dispatch = review_flow.prepare_planner_dispatch(
                root,
                brief=brief,
                capabilities=make_capabilities(concurrency_cap=0),
                approved_override=cp_consented["role_selections"]["planner"],
                grants=cp_consented["grants"],
            )
            self.assertFalse(zero_dispatch["ok"])
            self.assertEqual(zero_dispatch["status"], "manual_fallback_offered")
            self.assertFalse(zero_dispatch["self_drafting_allowed"])

            # 5. CLI supports --approved-override, --grants, --consent, --requested-model.
            cli_proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "review_flow.py"),
                    "planner-dispatch",
                    "--root", str(root),
                    "--brief", json.dumps(brief),
                    "--capabilities", json.dumps(caps),
                    "--approved-override", json.dumps(cp_consented["role_selections"]["planner"]),
                    "--grants", json.dumps(cp_consented["grants"]),
                    "--consent", json.dumps(cp_consented["consent"]),
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cli_proc.returncode, 0, cli_proc.stderr)
            cli_payload = json.loads(cli_proc.stdout)
            self.assertTrue(cli_payload["ok"])
            self.assertTrue(cli_payload["overridden"])
            self.assertEqual(cli_payload["resolved"]["model_id"], "beta-review")

    def test_planner_dispatch_edge_cases_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            brief = make_brief()
            caps = make_capabilities()
            override = {
                "provider": "beta",
                "model_id": "beta-review",
                "effort": "high",
                "overridden": True,
            }

            # Empty/omitted providers catalog fails closed for explicit overrides.
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=make_capabilities(providers=[]),
                    approved_override=override,
                    grants={"beta": "granted"},
                )

            # Empty main_provider fails closed without an explicit sharing grant.
            caps_no_main_prov = make_capabilities(
                main_agent={"provider": "", "model_id": "alpha-core", "display_name": "Alpha Core", "effort": "medium"},
            )
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps_no_main_prov,
                    approved_override=override,
                    grants={},
                )

            # requested_model cannot bypass fresh-context isolation.
            for bad_req in (
                {"provider": "alpha", "model_id": "alpha-core", "effort": "medium", "fresh_context": False},
                {"provider": "alpha", "model_id": "alpha-core", "effort": "medium", "share_parent_context": True},
            ):
                with self.assertRaises(review_flow.PlannerMatchError):
                    review_flow.prepare_planner_dispatch(
                        root,
                        brief=brief,
                        capabilities=caps,
                        requested_model=bad_req,
                    )

            # Non-override effort=None when main_agent specifies an effort is rejected.
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    requested_model={"provider": "alpha", "model_id": "alpha-core", "effort": None},
                )
            with self.assertRaises(review_flow.PlannerMatchError):
                review_flow.prepare_planner_dispatch(
                    root,
                    brief=brief,
                    capabilities=caps,
                    approved_override={"provider": "alpha", "model_id": "alpha-core", "effort": None, "overridden": False},
                )


def make_complete_draft(**overrides: object) -> dict:
    draft: dict = {
        "author_role": "fresh_planner",
        "complete": True,
        "status": "complete",
        "content": (
            "# Draft Study Plan\n\n"
            "## Day 1 (120 min)\n"
            "- T01: Row reduction (40 min)\n"
            "- T02: Diagonalization (80 min)\n\n"
            "## Self-Evaluation\n"
            "PLANNER_SELF_EVAL_SECRET: 10/10 flawless plan!\n"
        ),
        "daily_totals": {"D1": 120},
        "omissions": [{"family_id": "FAM03", "reason": "low yield", "cost": "20 min", "recovery_option": "extra"}],
        "tradeoffs": ["Kept full mock over extra proof drill"],
        "self_evaluation": "PLANNER_SELF_EVAL_DICT_SECRET: confident 99%",
        "sections": [
            {
                "id": "S1",
                "title": "Priorities",
                "body": "FAM01 then FAM02",
                "self_assessment": "PLANNER_NESTED_SECRET: perfect",
            }
        ],
    }
    draft.update(overrides)
    return draft


class TestReviewerBundle(unittest.TestCase):
    def _init_approved_draft_gate(self, root: Path, *, execution: str = "interactive", revision: int = 1) -> None:
        intake.init_approval_gates(root, execution=execution, revision=revision)
        if execution == "interactive":
            for stage in ("intake", "course_map", "evidence_synthesis", "draft"):
                intake.approve_gate(root, stage, revision=revision)

    def test_reviewer_bundle_enforces_complete_draft_gate_and_strips_self_eval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            intake.init_approval_gates(root, execution="interactive", revision=1)
            intake.approve_gate(root, "intake", revision=1)
            intake.approve_gate(root, "course_map", revision=1)
            intake.approve_gate(root, "evidence_synthesis", revision=1)

            draft = make_complete_draft()
            seed_minimal_planning_artifacts(root, draft.get("study_plan"))
            reqs = {"strategy": "A", "execution": "interactive", "target": "pass"}
            course_map = {"topics": [{"id": "TOP01"}, {"id": "TOP02"}]}
            evidence_products = {"topic_priorities": {"priorities": []}, "frequency_matrix": {}}
            raw_subparts = [{"id": "Q1a", "source": "exam2024.pdf#p1"}]
            excluded_subparts = [{"id": "Q9x", "reason": "old_syllabus"}]
            merged_subparts = [{"id": "Q1a_dup", "canonical_id": "Q1a"}]
            source_refs = [{"locator": "td1.pdf#p2", "role": "td"}]
            mock = {"id": "M01", "duration_min": 60}
            rubric = {"total_marks": 20, "source": "official"}

            # Blocked before interactive draft gate is approved.
            with self.assertRaises(review_flow.GateBlockedError):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=draft,
                    student_requirements=reqs,
                    course_map=course_map,
                    evidence_products=evidence_products,
                    raw_subparts=raw_subparts,
                    excluded_subparts=excluded_subparts,
                    merged_subparts=merged_subparts,
                    source_access_refs=source_refs,
                    mock=mock,
                    rubric=rubric,
                    revision=1,
                    planner_context_id="ctx-planner-1",
                )

            intake.approve_gate(root, "draft", revision=1)

            # Rejects incomplete draft and parent-authored draft.
            with self.assertRaises(review_flow.ReviewerBundleError):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=make_complete_draft(complete=False),
                    student_requirements=reqs,
                    course_map=course_map,
                    evidence_products=evidence_products,
                    raw_subparts=raw_subparts,
                    revision=1,
                    planner_context_id="ctx-planner-1",
                )
            with self.assertRaises(review_flow.ReviewerBundleError):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=make_complete_draft(author_role="parent"),
                    student_requirements=reqs,
                    course_map=course_map,
                    evidence_products=evidence_products,
                    raw_subparts=raw_subparts,
                    revision=1,
                    planner_context_id="ctx-planner-1",
                )

            # Rejects sharing the planner's context.
            with self.assertRaises(review_flow.ReviewerBundleError):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=draft,
                    student_requirements=reqs,
                    course_map=course_map,
                    evidence_products=evidence_products,
                    raw_subparts=raw_subparts,
                    revision=1,
                    planner_context_id="ctx-planner-1",
                    reviewer_context_id="ctx-planner-1",
                )

            # Same model in a fresh context is allowed, self-evaluation is stripped, family audit required.
            bundle = review_flow.prepare_reviewer_bundle(
                root,
                draft=draft,
                student_requirements=reqs,
                course_map=course_map,
                evidence_products=evidence_products,
                raw_subparts=raw_subparts,
                excluded_subparts=excluded_subparts,
                merged_subparts=merged_subparts,
                source_access_refs=source_refs,
                mock=mock,
                rubric=rubric,
                revision=1,
                planner_context_id="ctx-planner-1",
                reviewer_config={"provider": "alpha", "model_id": "alpha-core", "effort": "medium"},
                write=True,
            )
            self.assertTrue(bundle["fresh_context"])
            self.assertNotEqual(bundle["reviewer_context_id"], "ctx-planner-1")
            serialized = json.dumps(bundle)
            self.assertNotIn("PLANNER_SELF_EVAL_SECRET", serialized)
            self.assertNotIn("PLANNER_SELF_EVAL_DICT_SECRET", serialized)
            self.assertNotIn("PLANNER_NESTED_SECRET", serialized)
            self.assertIn("self_evaluation", bundle["stripped_fields"])
            self.assertIn("sections[0].self_assessment", bundle["stripped_fields"])
            self.assertIn("content:## Self-Evaluation", bundle["stripped_fields"])

            # Required evidence and mock/rubric are forwarded verbatim.
            self.assertEqual(bundle["student_requirements"], reqs)
            self.assertEqual(bundle["course_map"], course_map)
            self.assertEqual(bundle["evidence_products"], evidence_products)
            self.assertEqual(bundle["raw_subparts"], raw_subparts)
            self.assertEqual(bundle["excluded_subparts"], excluded_subparts)
            self.assertEqual(bundle["merged_subparts"], merged_subparts)
            self.assertEqual(bundle["source_access_refs"], source_refs)
            self.assertEqual(bundle["mock"], mock)
            self.assertEqual(bundle["rubric"], rubric)

            # Fresh Track 3 reviewer bundle emits the unified five mandatory audits on the same reviewer.
            audits_inst = bundle["review_instructions"]["audits"]
            self.assertTrue(audits_inst["same_reviewer"])
            self.assertEqual(
                set(audits_inst["required_audits"]),
                {"evidence", "foundations", "minimality", "coverage", "progression"},
            )
            self.assertNotIn("family_formation_audit", bundle["review_instructions"])
            self.assertTrue((root / review_flow.REVIEWER_BUNDLE_REL).is_file())


class TestReviewerOutputValidation(unittest.TestCase):
    def test_validates_structured_findings_and_clean_review_checked_evidence(self) -> None:
        # Clean review MUST still log concrete non-empty checked_evidence.
        missing_ev = review_flow.validate_reviewer_output({"findings": [], "checked_evidence": []})
        self.assertFalse(missing_ev["ok"])
        self.assertTrue(any("checked_evidence" in e for e in missing_ev["errors"]))

        vague_ev = review_flow.validate_reviewer_output({"findings": [], "checked_evidence": ["looks good"]})
        self.assertFalse(vague_ev["ok"])

        clean_ok = review_flow.validate_reviewer_output({
            "findings": [],
            "checked_evidence": [
                {"target": "FAM01", "ref": "exam2024.pdf#p1-2", "check": "verified no false merge against Q1a and Q1b"},
                {"target": "excluded:Q9x", "ref": "exam2022.pdf#p4", "check": "confirmed removed from 2026 syllabus"},
            ],
            "family_audit": {
                "false_merges": "Checked FAM01 members Q1a/Q1b; both demand Gaussian elimination.",
                "missed_variants": "Scanned TD1-TD2 for row-reduction variants; none missed.",
                "old_syllabus_weighting": "Confirmed 2022 Q9x excluded from ranking and weights.",
                "denominator_membership": "Verified 3 readable finals, 2 indeterminate excluded from denominator.",
                "td_tp_transformations": "Matched TP1 matrix product step to exam Q2 trace.",
            },
            "limits": ["Handwritten margin note on scan p5 remains illegible"],
        }, require_family_audit=True)
        self.assertTrue(clean_ok["ok"])
        self.assertTrue(clean_ok["clean_review"])
        self.assertEqual(clean_ok["missing_family_checks"], [])

        # Missing required finding field and duplicate IDs fail.
        bad_finding = review_flow.validate_reviewer_output({
            "findings": [
                {
                    "id": "R1",
                    "impact": "high",
                    "location": "D1/T02",
                    "evidence": "td2.pdf#p3 shows 15-min setup omitted",
                    "smallest_fix": "Add 15 min setup",
                    # missing time_cut
                },
                {
                    "id": "R1",
                    "impact": "medium",
                    "location": "FAM02",
                    "evidence": "exam2023.pdf#p2 is an unrelated tree problem",
                    "smallest_fix": "Split family",
                    "time_cut": "0 min",
                },
            ],
            "checked_evidence": ["exam2023.pdf#p2 checked directly"],
        })
        self.assertFalse(bad_finding["ok"])
        self.assertTrue(any("time_cut" in e for e in bad_finding["errors"]))
        self.assertTrue(any("duplicate" in e.casefold() for e in bad_finding["errors"]))

        # Full valid seeded-defect review (D12 rubric coverage).
        d12_review = {
            "findings": [
                {
                    "id": "R1",
                    "impact": "critical",
                    "location": "exam2024_corr.pdf#p2",
                    "evidence": "Sign error in eigenvalue lambda=-2; det(A+2I)=0 gives eigenvector (1,-1), not (1,1).",
                    "smallest_fix": "Correct eigenvector sign and add audit note.",
                    "time_cut": "0 min (replaces wrong check)",
                },
                {
                    "id": "R2",
                    "impact": "high",
                    "location": "FAM01",
                    "evidence": "Merged unrelated determinant proof Q3b into row-reduction family FAM01.",
                    "smallest_fix": "Split Q3b into distinct family FAM04.",
                    "time_cut": "Trim 15 min from optional T09",
                },
                {
                    "id": "R3",
                    "impact": "medium",
                    "location": "frequency_matrix.FAM02",
                    "evidence": "Counted 2 indeterminate scans in denominator (3/7 instead of 3/5 readable).",
                    "smallest_fix": "Exclude indeterminate scans from denominator and list separately.",
                    "time_cut": "0 min",
                },
            ],
            "checked_evidence": [
                {"target": "exam2024_corr.pdf#p2", "check": "recomputed det(A - lambda I) directly"},
                {"target": "raw_subparts", "check": "compared Q3b demand against FAM01"},
                {"target": "frequency_matrix", "check": "checked readability flags for all 7 finals"},
            ],
        }
        res = review_flow.validate_reviewer_output(d12_review)
        self.assertTrue(res["ok"])
        self.assertFalse(res["clean_review"])
        self.assertEqual(len(res["findings"]), 3)


class TestAdjudication(unittest.TestCase):
    def test_adjudication_recomputes_totals_routes_rewrite_rereview_and_checks_traceability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            intake.init_approval_gates(root, execution="interactive", revision=1)
            for stage in ("intake", "course_map", "evidence_synthesis", "draft"):
                intake.approve_gate(root, stage, revision=1)
            seed_minimal_planning_artifacts(root, {"planning_mode": "legacy", "tasks": []})
            record_review_baseline(root, {"planning_mode": "legacy", "tasks": []}, 1)

            # Seed existing good deliverable to verify adjudication never overwrites it.
            plan_file = root / "STUDY_PLAN.md"
            plan_file.write_text("# Last known good plan\n", encoding="utf-8")

            review_out = {
                "audits": FIVE_AUDITS,
                "findings": [
                    {
                        "id": "F1",
                        "impact": "high",
                        "location": "D1/T02",
                        "evidence": "TP1 setup requires 15 min extra.",
                        "smallest_fix": "Extend D1 T02 by 15 min and cut D1 optional T09.",
                        "time_cut": "Cut T09 (-15 min)",
                    },
                    {
                        "id": "F2",
                        "impact": "medium",
                        "location": "FAM02",
                        "evidence": "Instructor convention uses 0-indexed rows; not an error.",
                        "smallest_fix": "No change needed.",
                        "time_cut": "0 min",
                    },
                    {
                        "id": "F3",
                        "impact": "high",
                        "location": "D2/T05",
                        "evidence": "Beginner task combines implementation and proof in 20 min.",
                        "smallest_fix": "Split into guided + independent tasks (+10 min net).",
                        "time_cut": "Trim D2 T06 by 5 min",
                    },
                ],
                "checked_evidence": [
                    {"target": "TP1", "ref": "tp1.pdf#p1", "check": "measured setup steps"},
                    {"target": "FAM02", "ref": "course.pdf#p7", "check": "confirmed 0-index convention"},
                ],
            }

            # Missing finding decision is rejected.
            with self.assertRaises(review_flow.AdjudicationError):
                review_flow.record_adjudication(
                    root,
                    review_output=review_out,
                    decisions=[
                        {"finding_id": "F1", "disposition": "accept", "reason": "valid", "evidence": "tp1.pdf#p1", "time_tradeoff": "0 min"}
                    ],
                    daily_totals={"D1": 120, "D2": 90},
                )

            # Non-parent writer cannot persist decisions.
            with self.assertRaises(subject_state.WriterOwnershipError):
                review_flow.record_adjudication(
                    root,
                    review_output=review_out,
                    decisions=[
                        {"finding_id": "F1", "disposition": "accept", "reason": "valid", "evidence": "tp1.pdf#p1", "time_tradeoff": "0 min"},
                        {"finding_id": "F2", "disposition": "reject", "reason": "convention", "evidence": "course.pdf#p7", "time_tradeoff": "0 min"},
                        {"finding_id": "F3", "disposition": "modify", "reason": "split", "evidence": "td2.pdf#p4", "time_tradeoff": "+5 min"},
                    ],
                    write=True,
                    owner_role="reviewer",
                )

            # Accept + reject + modify (material, not major rewrite) -> independent_rereview.
            adj = review_flow.record_adjudication(
                root,
                review_output=review_out,
                decisions=[
                    {
                        "finding_id": "F1",
                        "disposition": "accept",
                        "reason": "TP1 setup is mandatory.",
                        "evidence": "tp1.pdf#p1",
                        "time_tradeoff": "+15 min T02, -15 min T09 (net 0 min)",
                        "day_deltas": {"D1": 0},
                    },
                    {
                        "finding_id": "F2",
                        "disposition": "reject",
                        "reason": "Matches fixed instructor convention.",
                        "evidence": "course.pdf#p7",
                        "time_tradeoff": "0 min",
                        "day_deltas": {"D1": 999},  # Rejected delta must NOT be applied!
                    },
                    {
                        "finding_id": "F3",
                        "disposition": "modify",
                        "reason": "Split task into guided + independent and trim T06 by 5 min.",
                        "evidence": "td2.pdf#p4",
                        "time_tradeoff": "+10 min split, -5 min T06 (net +5 min D2)",
                        "day_deltas": {"D2": 5},
                        "material": True,
                    },
                ],
                daily_totals={"D1": 120, "D2": 90},
                mark_totals={"M01": 20},
                topic_priorities={
                    "priorities": [
                        {"family_id": "FAM01", "tier": "core", "high_value": True, "topic_ids": ["TOP01"]},
                    ]
                },
                tasks=[{"id": "T01", "family_id": "FAM01", "topic_ids": ["TOP01"], "extra": False}],
                revision=1,
                write=True,
            )
            self.assertEqual(adj["recomputed_totals"]["after"], {"D1": 120, "D2": 95})
            self.assertEqual(adj["recomputed_totals"]["total_before"], 210)
            self.assertEqual(adj["recomputed_totals"]["total_after"], 215)
            self.assertEqual(adj["recomputed_totals"]["delta_total"], 5)
            self.assertTrue(adj["requires_rereview"])
            self.assertFalse(adj["requires_planner_rewrite"])
            self.assertEqual(adj["next_action"], "independent_rereview")
            self.assertEqual(adj["target_revision"], 2)
            self.assertTrue(adj["traceability"]["ok"])
            self.assertTrue((root / review_flow.DECISIONS_REL).is_file())
            self.assertTrue((root / review_flow.DECISIONS_MD_REL).is_file())
            self.assertEqual(plan_file.read_text(encoding="utf-8"), "# Last known good plan\n")

            # Prior rev 1 draft approval is NOT reused after material revision bumps gate_revision to 2.
            with self.assertRaises(review_flow.GateBlockedError):
                review_flow.assert_gate_approved(root, "adjudicated_plan", revision=2)

            # Major rewrite routes back to the matching fresh planner AND requires re-review.
            record_review_baseline(root, {"planning_mode": "legacy", "tasks": []}, 2)
            major = review_flow.record_adjudication(
                root,
                review_output={
                    "audits": FIVE_AUDITS,
                    "findings": [review_out["findings"][0]],
                    "checked_evidence": review_out["checked_evidence"],
                },
                decisions=[
                    {
                        "finding_id": "F1",
                        "disposition": "accept",
                        "reason": "Core schedule needs full rebuild.",
                        "evidence": "tp1.pdf#p1",
                        "time_tradeoff": "Rebuild D1 and D2",
                        "major_rewrite": True,
                    }
                ],
                revision=2,
                write=True,
            )
            self.assertTrue(major["requires_planner_rewrite"])
            self.assertTrue(major["requires_rereview"])
            self.assertEqual(major["next_action"], "return_to_matching_planner")
            self.assertEqual(major["target_role"], "fresh_planner")
            self.assertEqual(major["target_revision"], 3)
            gate_state = intake.get_gate_status(root)
            self.assertEqual(gate_state["gate_revision"], 3)
            self.assertEqual(gate_state["approvals"]["draft"]["status"], "pending")
            self.assertEqual(gate_state["approvals"]["adjudicated_plan"]["status"], "invalidated")


class TestRevisionGatesAndFinalCheckRouting(unittest.TestCase):
    def test_d20_revision_bound_gates_preserve_last_known_good_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            # Missing state.json blocks cleanly with GateBlockedError.
            with self.assertRaises(review_flow.GateBlockedError):
                review_flow.assert_gate_approved(root, action="build_checklist", revision=1)

            good_plan = root / "STUDY_PLAN.md"
            good_check = root / "STUDY_CHECKLIST.md"
            good_mob = root / "STUDY_CHECKLIST_MOBILE.txt"
            good_plan.write_text("# Good rev 0 plan\n", encoding="utf-8")
            good_check.write_text("# Good rev 0 checklist\n", encoding="utf-8")
            good_mob.write_text("Good rev 0 mobile\n", encoding="utf-8")
            snapshots = {p: p.read_bytes() for p in (good_plan, good_check, good_mob)}

            intake.init_approval_gates(root, execution="interactive", revision=1)
            for stage in ("intake", "course_map", "evidence_synthesis", "draft"):
                intake.approve_gate(root, stage, revision=1)

            # Checklist build blocked before adjudicated_plan approval.
            with self.assertRaises(review_flow.GateBlockedError):
                review_flow.assert_gate_approved(root, action="build_checklist", revision=1)
            for p, raw in snapshots.items():
                self.assertEqual(p.read_bytes(), raw)

            seed_minimal_planning_artifacts(root, {"planning_mode": "legacy", "tasks": []})
            record_review_baseline(root, {"planning_mode": "legacy", "tasks": []}, 1)
            intake.approve_gate(root, "adjudicated_plan", revision=1)
            review_flow.assert_gate_approved(root, action="build_checklist", revision=1)

            # Publication blocked before final checklists approval.
            with self.assertRaises(review_flow.GateBlockedError):
                review_flow.assert_gate_approved(root, action="publish", revision=1)
            for p, raw in snapshots.items():
                self.assertEqual(p.read_bytes(), raw)

            intake.approve_gate(root, "checklists", revision=1)
            review_flow.assert_gate_approved(root, action="publish", revision=1)

            # Material revision 2 invalidates prior approvals; rev 1 approvals cannot be reused.
            review_flow.invalidate_approvals_for_revision(
                root,
                new_revision=2,
                invalidate_from="adjudicated_plan",
                reason="Deadline squeeze removed core task",
            )
            with self.assertRaises(review_flow.GateBlockedError):
                review_flow.assert_gate_approved(root, action="build_checklist", revision=1)
            with self.assertRaises(review_flow.GateBlockedError):
                review_flow.assert_gate_approved(root, action="build_checklist", revision=2)
            with self.assertRaises(review_flow.GateBlockedError):
                review_flow.assert_gate_approved(root, action="publish")
            for p, raw in snapshots.items():
                self.assertEqual(p.read_bytes(), raw)

            # Fresh rev 2 approvals unblock both transitions.
            record_review_baseline(root, {"planning_mode": "legacy", "tasks": []}, 2)
            intake.approve_gate(root, "adjudicated_plan", revision=2)
            review_flow.assert_gate_approved(root, action="build_checklist", revision=2)
            intake.approve_gate(root, "checklists", revision=2)
            review_flow.assert_gate_approved(root, action="publish", revision=2)

    def test_d13_policy_routing_requires_draft_review_and_logs_reasons(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            intake.init_approval_gates(root, execution="autonomous", revision=1)

            # Missing independent draft review blocks ALL three policies.
            for policy in ("automatic", "always", "scripts_only"):
                blocked = review_flow.decide_final_check_route(
                    policy,
                    is_material_revision=True,
                    draft_review_completed=False,
                    root=root,
                    revision=1,
                )
                self.assertFalse(blocked["ok"])
                self.assertEqual(blocked["status"], "blocked_missing_draft_review")
                self.assertFalse(blocked["downgraded_to_scripts_only"])

            # On a material revision: automatic & always invoke fresh checker; scripts_only omits it
            # while still requiring draft review and parent semantic verification.
            auto_mat = review_flow.decide_final_check_route(
                "Automatic",
                is_material_revision=True,
                draft_review_completed=True,
                root=root,
                revision=1,
                write=True,
            )
            self.assertTrue(auto_mat["ok"])
            self.assertTrue(auto_mat["run_final_checker"])
            self.assertIn("major_revision", auto_mat["triggered_risk_signals"])
            self.assertTrue(auto_mat["reason"])

            auto_low = review_flow.decide_final_check_route(
                "automatic",
                risk_signals={},
                is_material_revision=False,
                draft_review_completed=True,
                parent_semantic_verified=True,
            )
            self.assertTrue(auto_low["ok"])
            self.assertFalse(auto_low["run_final_checker"])
            self.assertTrue(auto_low["requires_parent_semantic_verification"])

            always_low = review_flow.decide_final_check_route(
                "Always",
                risk_signals={},
                is_material_revision=False,
                draft_review_completed=True,
            )
            self.assertTrue(always_low["ok"])
            self.assertTrue(always_low["run_final_checker"])
            self.assertTrue(always_low["reason"])

            scripts_pending = review_flow.decide_final_check_route(
                "Scripts only",
                is_material_revision=True,
                draft_review_completed=True,
                parent_semantic_verified=False,
            )
            self.assertFalse(scripts_pending["ok"])
            self.assertEqual(scripts_pending["status"], "pending_parent_semantic_verification")

            scripts_ok = review_flow.decide_final_check_route(
                "scripts_only",
                is_material_revision=True,
                draft_review_completed=True,
                parent_semantic_verified=True,
            )
            self.assertTrue(scripts_ok["ok"])
            self.assertFalse(scripts_ok["run_final_checker"])
            self.assertTrue(scripts_ok["requires_draft_review"])
            self.assertTrue(scripts_ok["requires_parent_semantic_verification"])
            self.assertTrue(scripts_ok["reason"])

            # Every high-risk condition individually triggers automatic.
            for sig in ("disputed_math", "difficult_math", "major_revision", "uncertain_coverage", "complex_mock"):
                r = review_flow.decide_final_check_route(
                    "automatic",
                    risk_signals={sig: True},
                    draft_review_completed=True,
                )
                self.assertTrue(r["run_final_checker"], f"Expected {sig} to trigger automatic check")
                self.assertIn(sig, r["triggered_risk_signals"])

    def test_d21_disputed_math_missing_checker_retry_defect_and_reverification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            intake.init_approval_gates(root, execution="autonomous", revision=1)
            seed_minimal_planning_artifacts(root, {"planning_mode": "legacy", "tasks": []})
            record_review_baseline(root, {"planning_mode": "legacy", "tasks": []}, 1)
            clock = FakeClock()
            host = SimulatedHost(make_capabilities(), clock=clock)

            route = review_flow.decide_final_check_route(
                "automatic",
                risk_signals={"disputed_math": True},
                draft_review_completed=True,
                capabilities=host.discover_capabilities(),
                root=root,
                revision=1,
                write=True,
            )
            self.assertTrue(route["run_final_checker"])
            self.assertIn("disputed_math", route["triggered_risk_signals"])

            # Simulate missing checker (beta-review unavailable) -> unverified_final_check, no silent downgrade.
            host.set_model_available("beta", "beta-review", False)
            missing_res = review_flow.record_final_check_outcome(
                root,
                route_decision=route,
                outcome="unavailable",
                failure_reason="beta/beta-review unavailable",
                revision=1,
            )
            self.assertEqual(missing_res["status"], "unverified_final_check")
            self.assertFalse(missing_res["overall_success"])
            self.assertFalse(missing_res["downgraded_to_scripts_only"])
            self.assertTrue(missing_res["retry_offered"])
            self.assertEqual(missing_res["failed_stage"], "final_check")
            state = subject_state.StateManifest(root).load()
            self.assertEqual(state["status"], "unverified_final_check")

            # Unapproved retry is rejected.
            with self.assertRaises(review_flow.FinalCheckError):
                review_flow.record_final_check_outcome(
                    root,
                    route_decision=route,
                    outcome="retry_approved",
                    retry_approved=False,
                    revision=1,
                )

            # Approved retry restores checker and passes full staged bundle.
            retry_res = review_flow.record_final_check_outcome(
                root,
                route_decision=route,
                outcome="retry_approved",
                retry_approved=True,
                retry_attempt=0,
                revision=1,
            )
            self.assertEqual(retry_res["status"], "retry_scheduled")
            self.assertEqual(retry_res["retry_attempt"], 1)

            host.set_model_available("beta", "beta-review", True)
            staged_bundle = {
                "effective_profile": {"strategy": "A"},
                "ranked_families": [{"family_id": "FAM01"}],
                "decisions": [{"finding_id": "F1", "disposition": "accept"}],
                "staged_plan": "# Plan rev 1\n",
                "checklists": {"desktop": "# Checklist\n", "mobile": "Checklist\n"},
                "optional_outputs": {},
                "mocks": [],
                "marking_guides": [],
                "source_refs": ["exam2024_corr.pdf#p2"],
                "deterministic_results": {"ok": True},
            }
            host.spawn(
                "fc-1",
                role="final_checker",
                provider="beta",
                model_id="beta-review",
                effort="high",
                payload=staged_bundle,
            )
            host.complete("fc-1", {"status": "findings_reported"})
            events = host.poll_events()
            self.assertEqual(events[-1].event_type, "completed")

            defect_review = {
                "findings": [
                    {
                        "id": "FC1",
                        "impact": "critical",
                        "location": "STUDY_SOLUTIONS.md#T02",
                        "evidence": "Sign flip in eigenvector check for lambda=-2.",
                        "smallest_fix": "Correct sign and rerun verification.",
                        "time_cut": "0 min",
                    }
                ],
                "checked_evidence": [
                    {"target": "STUDY_SOLUTIONS.md#T02", "check": "multiplied A * v directly"},
                ],
            }
            defect_res = review_flow.record_final_check_outcome(
                root,
                route_decision=route,
                outcome="findings_reported",
                findings=defect_review,
                checked_bundle=staged_bundle,
                revision=1,
            )
            self.assertEqual(defect_res["status"], "adjudication_required")
            self.assertFalse(defect_res["overall_success"])
            self.assertTrue(defect_res["requires_revalidation"])
            self.assertEqual(defect_res["missing_bundle_items"], [])

            # Parent adjudicates defect and re-verifies revision 2.
            adj = review_flow.record_adjudication(
                root,
                review_output={**defect_review, "audits": FIVE_AUDITS},
                decisions=[
                    {
                        "finding_id": "FC1",
                        "disposition": "accept",
                        "reason": "Direct multiplication confirmed sign flip.",
                        "evidence": "exam2024_corr.pdf#p2",
                        "time_tradeoff": "0 min",
                        "material": True,
                    }
                ],
                revision=1,
                write=True,
            )
            self.assertEqual(adj["target_revision"], 2)

            host.spawn(
                "fc-2",
                role="final_checker",
                provider="beta",
                model_id="beta-review",
                effort="high",
                payload=staged_bundle,
            )
            host.complete("fc-2", {"status": "passed"})
            host.poll_events()

            final_res = review_flow.record_final_check_outcome(
                root,
                route_decision=route,
                outcome="passed",
                checked_bundle=staged_bundle,
                deterministic_passed=True,
                parent_semantic_verified=True,
                revision=2,
            )
            self.assertEqual(final_res["status"], "verified")
            self.assertTrue(final_res["overall_success"])
            self.assertEqual(final_res["verified_revision"], 2)
            self.assertEqual(subject_state.StateManifest(root).load()["status"], "verified")


class TestReviewFlowCLI(unittest.TestCase):
    def _run(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "review_flow.py"), *args],
            cwd=cwd or REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def test_final_checker_can_report_a_locator_defect_without_time_cuts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            route = review_flow.decide_final_check_route("always", draft_review_completed=True)
            findings = {"checked_evidence": [{"target": "T01", "ref": "TD 1 p. 4", "check": "Exercise 3"}], "findings": [{
                "id": "F1", "impact": "high", "location": "T01",
                "evidence": "TD 1 exercise 3 starts on page 4", "smallest_fix": "Link page 4",
            }]}
            result = self._run("final-check-outcome", "--root", tmp, "--route", json.dumps(route),
                               "--outcome", "findings_reported", "--findings", json.dumps(findings),
                               "--budget-free", "--json")
            self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
            self.assertEqual(json.loads(result.stdout)["status"], "adjudication_required")

    def test_cli_root_gate_route_and_unsafe_root_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            intake.init_approval_gates(root, execution="interactive", revision=1)
            intake.approve_gate(root, "intake", revision=1)

            # Unsafe root inside .exam-prep is rejected before writing.
            state_dir = root / ".exam-prep"
            bad = self._run("check-gate", "--root", str(state_dir), "--stage", "intake", "--json")
            self.assertEqual(bad.returncode, 2)
            self.assertFalse(json.loads(bad.stdout)["ok"])

            # Gate check respects --root and revision.
            ok_gate = self._run("check-gate", "--root", str(root), "--stage", "intake", "--revision", "1", "--json")
            self.assertEqual(ok_gate.returncode, 0, ok_gate.stdout + ok_gate.stderr)
            self.assertTrue(json.loads(ok_gate.stdout)["ok"])

            blocked_gate = self._run("check-gate", "--root", str(root), "--action", "build_checklist", "--revision", "1", "--json")
            self.assertEqual(blocked_gate.returncode, 1)
            self.assertFalse(json.loads(blocked_gate.stdout)["ok"])

            # Final-check route CLI writes JSON cleanly.
            route = self._run(
                "final-check-route",
                "--root",
                str(root),
                "--policy",
                "automatic",
                "--risk-signals",
                json.dumps({"disputed_math": True}),
                "--revision",
                "1",
                "--write",
                "--json",
            )
            self.assertEqual(route.returncode, 0, route.stdout + route.stderr)
            route_data = json.loads(route.stdout)
            self.assertTrue(route_data["run_final_checker"])
            self.assertTrue((root / review_flow.FINAL_CHECK_REL).is_file())


def make_five_audits(**overrides: object) -> dict:
    import copy
    from tests.publication_fixture import FIVE_AUDITS

    audits: dict = copy.deepcopy(FIVE_AUDITS)
    audits.update(overrides)
    return audits


class TestFiveMandatoryAudits(unittest.TestCase):
    def test_validate_reviewer_output_requires_all_five_audits_status_and_concrete_evidence(self) -> None:
        base_evidence = [
            {"target": "exam2024.pdf#page=2", "check": "verified question type count and citation"},
        ]

        # Missing top-level audits fails when required.
        missing = review_flow.validate_reviewer_output(
            {"findings": [], "checked_evidence": base_evidence},
            require_five_audits=True,
        )
        self.assertFalse(missing["ok"])
        self.assertFalse(missing["clean_review"])
        self.assertFalse(missing["all_audits_passed"])
        self.assertEqual(
            set(missing["missing_audits"]),
            {"evidence", "foundations", "minimality", "coverage", "progression"},
        )

        # Valid complete five-audit submission passes cleanly (folding minimality checks).
        ok_res = review_flow.validate_reviewer_output(
            {
                "findings": [],
                "checked_evidence": base_evidence,
                "audits": make_five_audits(),
            },
            require_five_audits=True,
            require_reading_minimality=True,
        )
        self.assertTrue(ok_res["ok"], ok_res["errors"])
        self.assertTrue(ok_res["clean_review"])
        self.assertTrue(ok_res["all_audits_passed"])
        self.assertEqual(ok_res["missing_audits"], [])
        self.assertEqual(ok_res["failing_audits"], [])
        self.assertEqual(ok_res["missing_reading_minimality_checks"], [])

        # Missing single audit fails.
        missing_one = make_five_audits()
        del missing_one["progression"]
        res_one = review_flow.validate_reviewer_output(
            {"findings": [], "checked_evidence": base_evidence, "audits": missing_one},
            require_five_audits=True,
        )
        self.assertFalse(res_one["ok"])
        self.assertEqual(res_one["missing_audits"], ["progression"])

        # Unknown top-level audit key fails.
        with_unknown = make_five_audits()
        with_unknown["extra_audit"] = {"status": "pass", "evidence": "Checked extra condition on exam 2024.", "checks": {}}
        res_unknown = review_flow.validate_reviewer_output(
            {"findings": [], "checked_evidence": base_evidence, "audits": with_unknown},
            require_five_audits=True,
        )
        self.assertFalse(res_unknown["ok"])
        self.assertTrue(any("extra_audit" in e for e in res_unknown["errors"]))

        # Vague filler evidence rejected on both top-level audit and sub-check (including punctuation/placeholder bypasses).
        for filler in (
            "ok",
            "looks good",
            "Looks good!",
            "looks good?",
            "looks good to me",
            "all good",
            "passed",
            "lgtm",
            "verified",
            "none",
            "tbd",
            "...",
            "........",
            "--------",
            "ok ok ok",
            "todo: check",
            "12345678",
            {"target": "a", "check": "b"},
            {"target": "...", "check": "..."},
            {"target": "T01", "check": "verified"},
        ):
            vague_top = make_five_audits()
            vague_top["evidence"]["evidence"] = filler
            r_top = review_flow.validate_reviewer_output(
                {"findings": [], "checked_evidence": base_evidence, "audits": vague_top},
                require_five_audits=True,
            )
            self.assertFalse(r_top["ok"], f"Expected filler {filler!r} to fail on top-level audit")

            vague_sub = make_five_audits()
            vague_sub["foundations"]["checks"]["beginner_reachability"]["evidence"] = filler
            r_sub = review_flow.validate_reviewer_output(
                {"findings": [], "checked_evidence": base_evidence, "audits": vague_sub},
                require_five_audits=True,
            )
            self.assertFalse(r_sub["ok"], f"Expected filler {filler!r} to fail on sub-check")

        # Invalid status values rejected.
        for bad_status in ("ok", "warning", "skipped", "", None, True):
            bad = make_five_audits()
            bad["coverage"]["status"] = bad_status
            r_bad = review_flow.validate_reviewer_output(
                {"findings": [], "checked_evidence": base_evidence, "audits": bad},
                require_five_audits=True,
            )
            self.assertFalse(r_bad["ok"], f"Expected status {bad_status!r} to fail")

        # Parent audit cannot claim 'pass' when a sub-check is 'fail'.
        contradiction = make_five_audits()
        contradiction["minimality"]["checks"]["shorten_passage"]["status"] = "fail"
        contradiction["minimality"]["checks"]["shorten_passage"]["evidence"] = (
            "T01 assigns pp. 1-10 even though pp. 1-4 repeat prerequisite notation already taught."
        )
        r_contra = review_flow.validate_reviewer_output(
            {"findings": [], "checked_evidence": base_evidence, "audits": contradiction},
            require_five_audits=True,
        )
        self.assertFalse(r_contra["ok"])
        self.assertIn("minimality", r_contra["failing_audits"])
        self.assertTrue(any("shorten_passage" in e for e in r_contra["errors"]))

        # Valid failing audit is structurally valid (ok=True) yet NOT clean and NOT passed.
        failing = make_five_audits()
        failing["progression"]["status"] = "fail"
        failing["progression"]["evidence"] = "Dependent task T05 appears before prerequisite task T02 in Essential (80/20)."
        failing["progression"]["checks"]["prerequisites_before_dependents"]["status"] = "fail"
        failing["progression"]["checks"]["prerequisites_before_dependents"]["evidence"] = (
            "T05 requires Gaussian elimination taught in T02, which is placed later in Road to Excellence."
        )
        r_fail = review_flow.validate_reviewer_output(
            {"findings": [], "checked_evidence": base_evidence, "audits": failing},
            require_five_audits=True,
        )
        self.assertTrue(r_fail["ok"], r_fail["errors"])
        self.assertFalse(r_fail["clean_review"])
        self.assertFalse(r_fail["all_audits_passed"])
        self.assertEqual(r_fail["failing_audits"], ["progression"])

        # Legacy v2.0.0 review output without audits remains valid when not required.
        legacy = review_flow.validate_reviewer_output({"findings": [], "checked_evidence": base_evidence})
        self.assertTrue(legacy["ok"])
        self.assertTrue(legacy["clean_review"])
        self.assertIsNone(legacy["all_audits_passed"])

    def test_reviewer_bundle_emits_unified_five_audits_with_canonical_terms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            intake.init_approval_gates(root, execution="interactive", revision=1)
            for stage in ("intake", "course_map", "evidence_synthesis", "draft"):
                intake.approve_gate(root, stage, revision=1)

            draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": {
                    "planning_mode": "simplified",
                    "tasks": [
                        {
                            "id": "T01",
                            "kind": "read",
                            "title": "Binary basics",
                            "topic_id": "TOP01",
                            "passage_label": "Section 1.1",
                            "pages": [1, 2],
                            "justification": {
                                "needed_by_task_ids": ["T02"],
                                "without_it": "Without Section 1.1, the student cannot convert operands in T02.",
                            },
                        },
                        {"id": "T02", "kind": "td_tp", "title": "TD1 Q1", "topic_id": "TOP01"},
                    ],
                },
                "omissions": [],
                "tradeoffs": ["Kept reading minimal to two pages."],
            }
            seed_minimal_planning_artifacts(root, draft.get("study_plan"))

            bundle = review_flow.prepare_reviewer_bundle(
                root,
                draft=draft,
                student_requirements={"execution": "interactive"},
                course_map={"topics": [{"id": "TOP01", "title": "Binary"}]},
                evidence_products={"topic_priorities": {"priorities": []}},
                raw_subparts=[{"id": "Q1a", "source": "exam2024.pdf#page=1"}],
                planner_context_id="ctx-planner-5",
                simplified_planning=True,
                require_five_audits=True,
                write=True,
            )
            self.assertTrue(bundle["requires_five_audits"])
            instructions = bundle["review_instructions"]
            self.assertIn("audits", instructions)
            self.assertNotIn("family_formation_audit", instructions)
            self.assertEqual(
                set(instructions["audits"]["required_audits"]),
                {"evidence", "foundations", "minimality", "coverage", "progression"},
            )
            self.assertEqual(instructions["audits"]["allowed_statuses"], ["pass", "fail"])
            self.assertTrue(instructions["audits"]["same_reviewer"])
            self.assertTrue(instructions["audits"]["require_concrete_evidence"])
            self.assertEqual(instructions["reading_minimality_audit"]["folded_into"], "audits.minimality")

            serialized_instructions = json.dumps(instructions).casefold()
            for retired in ("question family", "question families", "exercise family", "family formation"):
                self.assertNotIn(retired, serialized_instructions)
            for canonical in ("question type", "evidence gap", "study task", "essential (80/20)", "road to excellence"):
                self.assertIn(canonical, serialized_instructions)

            # Legacy v2.0.0 bundle (unmarked persisted study-plan.json, no Track 3 artifacts) preserves legacy shape.
            lroot = Path(tmp) / "legacy-bundle"
            lroot.mkdir()
            init_legacy_gates(lroot, execution="interactive", revision=1)
            for stage in ("intake", "course_map", "evidence_synthesis", "draft"):
                intake.approve_gate(lroot, stage, revision=1)
            seed_legacy_study_plan(lroot, draft["study_plan"])
            legacy_bundle = review_flow.prepare_reviewer_bundle(
                lroot,
                draft=draft,
                student_requirements={"execution": "interactive"},
                course_map={"topics": [{"id": "TOP01", "title": "Binary"}]},
                evidence_products={"topic_priorities": {"priorities": []}},
                raw_subparts=[],
                planner_context_id="ctx-planner-legacy",
                simplified_planning=True,
            )
            self.assertFalse(legacy_bundle.get("requires_five_audits", False))
            self.assertIn("family_formation_audit", legacy_bundle["review_instructions"])

    def test_adjudication_and_publication_block_missing_or_failed_audits_and_allow_v2_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            state_dir = subject_state.ensure_state_dir(root)
            intake.init_approval_gates(root, execution="interactive", revision=1)
            for stage in ("intake", "course_map", "evidence_synthesis", "draft", "adjudicated_plan", "checklists"):
                intake.approve_gate(root, stage, revision=1)

            profile = {"execution": "interactive", "final_check_policy": "automatic"}
            plan = {
                "planning_mode": "simplified",
                "requires_five_audits": True,
                "tasks": [
                    {
                        "id": "T01",
                        "kind": "read",
                        "title": "Binary basics",
                        "topic_id": "TOP01",
                        "passage_label": "Section 1.1",
                        "pages": [1, 2],
                        "justification": {
                            "needed_by_task_ids": ["T02"],
                            "without_it": "Without Section 1.1, the student cannot perform radix conversion in T02.",
                        },
                    },
                    {"id": "T02", "kind": "td_tp", "title": "TD1 Q1", "topic_id": "TOP01"},
                ],
            }
            seed_minimal_planning_artifacts(root, plan)
            draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": plan,
                "omissions": [],
                "tradeoffs": ["Minimal reading."],
            }
            base_ev = [{"target": "T01", "ref": "Course 01 p. 1-2", "check": "verified passage precedes T02"}]

            record_review_baseline(root, plan, 1)
            # 1. Missing audits blocks adjudication approval.
            with self.assertRaisesRegex(review_flow.ReviewerValidationError, "audits"):
                review_flow.record_adjudication(
                    root,
                    review_output={"findings": [], "checked_evidence": base_ev},
                    decisions=[],
                    draft=draft,
                    budget_free=True,
                )

            # 2. Clean review with a failing audit blocks approval.
            failing_audits = make_five_audits()
            failing_audits["foundations"]["status"] = "fail"
            failing_audits["foundations"]["evidence"] = "T02 uses two's complement without teaching sign bits."
            failing_audits["foundations"]["checks"]["beginner_reachability"]["status"] = "fail"
            failing_audits["foundations"]["checks"]["beginner_reachability"]["evidence"] = (
                "No preceding study task defines sign bits before T02."
            )
            with self.assertRaisesRegex(review_flow.AdjudicationError, "foundations"):
                review_flow.record_adjudication(
                    root,
                    review_output={"findings": [], "checked_evidence": base_ev, "audits": failing_audits},
                    decisions=[],
                    draft=draft,
                    budget_free=True,
                )

            # 3. Failing audit + rejected finding (not routing to re-review) still blocks approval.
            finding = {
                "id": "F1",
                "impact": "high",
                "location": "T02",
                "evidence": "Sign bits are missing before T02.",
                "smallest_fix": "Add inline sign-bit prerequisite before T02.",
            }
            with self.assertRaisesRegex(review_flow.AdjudicationError, "foundations"):
                review_flow.record_adjudication(
                    root,
                    review_output={"findings": [finding], "checked_evidence": base_ev, "audits": failing_audits},
                    decisions=[
                        {
                            "finding_id": "F1",
                            "disposition": "reject",
                            "reason": "Declaring resolved without re-review must not pass.",
                            "evidence": "Course 01 p. 2",
                        }
                    ],
                    draft=draft,
                    budget_free=True,
                )

            # 4. Failing audit + material accepted finding routes to independent_rereview with approval_blocked=True.
            routed = review_flow.record_adjudication(
                root,
                review_output={"findings": [finding], "checked_evidence": base_ev, "audits": failing_audits},
                decisions=[
                    {
                        "finding_id": "F1",
                        "disposition": "accept",
                        "reason": "Adding sign-bit foundation requires re-review.",
                        "evidence": "Course 01 p. 2",
                        "material": True,
                    }
                ],
                draft=draft,
                revision=1,
                budget_free=True,
                write=True,
            )
            self.assertTrue(routed["approval_blocked"])
            self.assertFalse(routed["all_audits_passed"])
            self.assertEqual(routed["failing_audits"], ["foundations"])
            self.assertEqual(routed["next_action"], "independent_rereview")
            self.assertEqual(routed["target_revision"], 2)

            # 5. All five audits passing (with list evidence on minimality sub-check) approves rev 2.
            passing_audits = make_five_audits()
            passing_audits["minimality"]["checks"]["shorten_passage"]["evidence"] = [
                {"target": "T01", "ref": "Course 01 p. 1-2", "check": "both pages required for T02"},
            ]
            record_review_baseline(root, plan, 2)
            approved = review_flow.record_adjudication(
                root,
                review_output={"findings": [], "checked_evidence": base_ev, "audits": passing_audits},
                decisions=[],
                draft=draft,
                revision=2,
                budget_free=True,
                write=True,
            )
            self.assertFalse(approved["approval_blocked"])
            self.assertTrue(approved["all_audits_passed"])
            self.assertTrue(approved["requires_five_audits"])
            self.assertEqual(approved["failing_audits"], [])
            self.assertEqual(
                set(approved["reading_minimality_audit"]),
                {"shorten_passage", "remove_unneeded_reading", "replace_with_tighter_passage"},
            )
            decisions_md = (root / review_flow.DECISIONS_MD_REL).read_text(encoding="utf-8")
            self.assertIn("Five Audits", decisions_md)
            self.assertIn("progression", decisions_md)

            route = review_flow.decide_final_check_route("automatic", is_material_revision=True, revision=2)
            review_flow.record_final_check_outcome(root, route_decision=route, revision=2, outcome="passed")
            manifest = subject_state.StateManifest(root)
            review_flow.require_verified_publication(state_dir, manifest.load(), profile, plan)

            # 6. Tampering decisions.json to fail an audit or use vague filler blocks publication even if all_audits_passed=True.
            decisions_path = root / review_flow.DECISIONS_REL
            valid_decisions_bytes = decisions_path.read_bytes()
            tampered_fail = json.loads(valid_decisions_bytes.decode("utf-8"))
            tampered_fail["audits"]["coverage"]["status"] = "fail"
            tampered_fail["all_audits_passed"] = True
            decisions_path.write_text(json.dumps(tampered_fail), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "coverage"):
                review_flow.require_verified_publication(state_dir, manifest.load(), profile, plan)

            tampered_missing = json.loads(valid_decisions_bytes.decode("utf-8"))
            tampered_missing.pop("audits")
            decisions_path.write_text(json.dumps(tampered_missing), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "audits"):
                review_flow.require_verified_publication(state_dir, manifest.load(), profile, plan)

            tampered_vague = json.loads(valid_decisions_bytes.decode("utf-8"))
            tampered_vague["audits"]["evidence"]["evidence"] = "looks good"
            decisions_path.write_text(json.dumps(tampered_vague), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "evidence"):
                review_flow.require_verified_publication(state_dir, manifest.load(), profile, plan)

            decisions_path.write_bytes(valid_decisions_bytes)

            # 7. CLI --require-five-audits enforces five audits on validate-review and adjudicate.
            proc_bad = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "review_flow.py"),
                    "validate-review",
                    "--root", str(root),
                    "--review", json.dumps({"findings": [], "checked_evidence": base_ev}),
                    "--require-five-audits",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_bad.returncode, 1)
            self.assertEqual(len(json.loads(proc_bad.stdout)["missing_audits"]), 5)

            proc_ok = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "review_flow.py"),
                    "adjudicate",
                    "--root", str(root),
                    "--review", json.dumps({"findings": [], "checked_evidence": base_ev, "audits": passing_audits}),
                    "--decisions", "[]",
                    "--draft", json.dumps(draft),
                    "--revision", "2",
                    "--budget-free",
                    "--require-five-audits",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr + proc_ok.stdout)
            self.assertTrue(json.loads(proc_ok.stdout)["all_audits_passed"])

        # 8. Historical v2.0.0 review record without audits remains readable through publication gate.
        with tempfile.TemporaryDirectory() as tmp_legacy:
            lroot = Path(tmp_legacy) / "legacy"
            lroot.mkdir()
            lstate_dir = subject_state.ensure_state_dir(lroot)
            init_legacy_gates(lroot, execution="interactive", revision=1)
            for stage in ("intake", "course_map", "evidence_synthesis", "draft", "adjudicated_plan", "checklists"):
                intake.approve_gate(lroot, stage, revision=1)
            lprofile = {"execution": "interactive", "final_check_policy": "automatic"}
            lplan = {
                "planning_mode": "simplified",
                "tasks": [{"id": "T01", "kind": "td_tp", "title": "TD1 Q1", "topic_id": "TOP01"}],
            }
            seed_legacy_study_plan(lroot, lplan)
            review_flow.record_adjudication(
                lroot,
                review_output={
                    "findings": [],
                    "checked_evidence": [{"target": "T01", "check": "Verified v2.0.0 legacy task"}],
                },
                decisions=[],
                draft={"planning_mode": "simplified", "study_plan": lplan},
                revision=1,
                budget_free=True,
                write=True,
            )
            lroute = review_flow.decide_final_check_route("automatic", revision=1)
            review_flow.record_final_check_outcome(lroot, route_decision=lroute, revision=1, outcome="passed")
            review_flow.require_verified_publication(
                lstate_dir, subject_state.StateManifest(lroot).load(), lprofile, lplan
            )
            legacy_decisions = json.loads((lroot / review_flow.DECISIONS_REL).read_text(encoding="utf-8"))
            self.assertNotIn("approval_blocked", legacy_decisions)
            self.assertNotIn("audits", legacy_decisions)

            # Legacy v2.0.0 dict checked_evidence with concise "verified"/"done" remains valid.
            legacy_ev = review_flow.validate_reviewer_output(
                {"findings": [], "checked_evidence": [{"target": "FAM01", "check": "verified"}]}
            )
            self.assertTrue(legacy_ev["ok"], legacy_ev["errors"])

    def test_validate_review_cli_and_adjudicate_auto_enforce_persisted_five_audit_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            intake.init_approval_gates(root, execution="interactive", revision=1)
            for stage in ("intake", "course_map", "evidence_synthesis", "draft"):
                intake.approve_gate(root, stage, revision=1)

            bare_draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": {"planning_mode": "simplified", "tasks": [{"id": "T01", "kind": "td_tp", "title": "TD1", "topic_id": "TOP01"}]},
                "omissions": [],
                "tradeoffs": ["Short plan."],
            }
            seed_minimal_planning_artifacts(root, bare_draft["study_plan"])
            review_flow.prepare_reviewer_bundle(
                root,
                draft=bare_draft,
                student_requirements={"execution": "interactive"},
                course_map={"topics": [{"id": "TOP01", "title": "Basics"}]},
                evidence_products={"topic_priorities": {"priorities": []}},
                raw_subparts=[],
                planner_context_id="ctx-auto-1",
                simplified_planning=True,
                require_five_audits=True,
                write=True,
            )

            base_ev = [{"target": "T01", "check": "verified task citation against TD1"}]
            # CLI validate-review omits --require-five-audits and --draft yet reads bundle's requires_five_audits=True.
            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "review_flow.py"),
                    "validate-review",
                    "--root", str(root),
                    "--review", json.dumps({"findings": [], "checked_evidence": base_ev}),
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(len(json.loads(proc.stdout)["missing_audits"]), 5)

            # record_adjudication with explicit bare draft (no requires_five_audits) still honors persisted bundle marker.
            with self.assertRaisesRegex(review_flow.ReviewerValidationError, "audits"):
                review_flow.record_adjudication(
                    root,
                    review_output={"findings": [], "checked_evidence": base_ev},
                    decisions=[],
                    draft=bare_draft,
                    budget_free=True,
                )

            # Dual reading_minimality_audit with list evidence matches audits.minimality cleanly.
            dual_ok = review_flow.validate_reviewer_output(
                {
                    "findings": [],
                    "checked_evidence": base_ev,
                    "audits": make_five_audits(),
                    "reading_minimality_audit": {
                        "shorten_passage": [{"target": "T01", "ref": "Course 01 p. 1-2", "check": "both pages required"}],
                        "remove_unneeded_reading": "All readings feed live tasks.",
                        "replace_with_tighter_passage": "No tighter passage exists in Course 01.",
                    },
                },
                require_five_audits=True,
                require_reading_minimality=True,
            )
            self.assertTrue(dual_ok["ok"], dual_ok["errors"])

    def test_fresh_build_study_plan_automatically_enforces_five_audits_end_to_end(self) -> None:
        from scripts import synthesis

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            course_map = {
                "schema_version": "1.2.0",
                "topics": [
                    {
                        "id": "TOP01",
                        "title": "Binary basics",
                        "prerequisites": [],
                        "source_ref": "course1.pdf#page=1",
                        "passages": [
                            {
                                "label": "Section 1.1",
                                "pages": [1, 2],
                                "source_ref": "course1.pdf#page=1",
                                "covers": ["binary conversion"],
                            }
                        ],
                    }
                ],
            }
            products = {
                "topic_priorities": {
                    "schema_version": "1.2.0",
                    "priorities": [
                        {
                            "family_id": "FAM01",
                            "topic_id": "TOP01",
                            "topic_ids": ["TOP01"],
                            "label": "Convert decimal to binary",
                            "tier": "core",
                            "high_value": True,
                            "recurrence": "2/2",
                        }
                    ],
                },
                "frequency_matrix": {
                    "schema_version": "1.2.0",
                    "total_comparable_exams": 2,
                    "by_topic": {"TOP01": {"count": 2, "denominator": 2}},
                    "by_family": {"FAM01": {"count": 2, "denominator": 2}},
                },
                "td_tp_mapping": {
                    "schema_version": "1.2.0",
                    "mappings": [
                        {
                            "family_id": "FAM01",
                            "topic_id": "TOP01",
                            "source_ref": "td1.pdf#page=1",
                            "exercise_label": "TD1 Ex1",
                            "skill": "binary conversion",
                        }
                    ],
                },
            }
            profile = {"execution": "interactive", "final_check_policy": "automatic", "output_language": "english"}
            intake.init_approval_gates(root, execution="interactive", revision=1)
            for stage in ("intake", "course_map", "evidence_synthesis", "draft", "adjudicated_plan", "checklists"):
                intake.approve_gate(root, stage, revision=1)
            plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)
            self.assertTrue(plan.get("requires_five_audits"))
            self.assertTrue(subject_state.StateManifest(root).load().get("requires_five_audits"))

            draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": plan,
                "omissions": [],
                "tradeoffs": ["Fresh Track 3 plan."],
            }
            # No explicit require_five_audits flag needed on fresh Track 3 runs!
            bundle = review_flow.prepare_reviewer_bundle(
                root,
                draft=draft,
                student_requirements=profile,
                course_map=course_map,
                evidence_products=products,
                raw_subparts=[],
                planner_context_id="ctx-fresh-planner",
                simplified_planning=True,
                write=True,
            )
            self.assertTrue(bundle["requires_five_audits"])
            self.assertIn("audits", bundle["review_instructions"])
            self.assertNotIn("family_formation_audit", bundle["review_instructions"])

            base_ev = [{"target": "TOP01", "ref": "course1.pdf#page=1", "check": "verified source citation"}]
            with self.assertRaisesRegex(review_flow.ReviewerValidationError, "audits"):
                review_flow.record_adjudication(
                    root,
                    review_output={"findings": [], "checked_evidence": base_ev},
                    decisions=[],
                    draft=draft,
                    budget_free=True,
                )

            # Supplying passing five audits allows approval and publication.
            review_flow.record_adjudication(
                root,
                review_output={"findings": [], "checked_evidence": base_ev, "audits": make_five_audits()},
                decisions=[],
                draft=draft,
                budget_free=True,
                write=True,
            )
            route = review_flow.decide_final_check_route("automatic", revision=1)
            review_flow.record_final_check_outcome(root, route_decision=route, revision=1, outcome="passed")
            review_flow.require_verified_publication(
                subject_state.ensure_state_dir(root),
                subject_state.StateManifest(root).load(),
                profile,
                plan,
            )


class TestSemanticDigestInvalidation(unittest.TestCase):
    def _seed_semantic_workspace(self, root: Path) -> tuple[dict, dict, dict, dict]:
        from scripts import synthesis

        state_dir = subject_state.ensure_state_dir(root)
        syn_dir = state_dir / "synthesis"
        syn_dir.mkdir(parents=True, exist_ok=True)
        course_map = {
            "schema_version": "1.2.0",
            "topics": [
                {
                    "id": "TOP01",
                    "title": "Binary basics",
                    "prerequisites": [],
                    "source_ref": "course1.pdf#page=1",
                    "passages": [
                        {
                            "label": "Section 1.1",
                            "pages": [1, 2],
                            "source_ref": "course1.pdf#page=1",
                            "covers": ["binary conversion"],
                        }
                    ],
                }
            ],
        }
        products = {
            "topic_priorities": {
                "schema_version": "1.2.0",
                "priorities": [
                    {
                        "family_id": "FAM01",
                        "topic_id": "TOP01",
                        "topic_ids": ["TOP01"],
                        "label": "Convert decimal to binary",
                        "tier": "core",
                        "high_value": True,
                        "recurrence": "2/2",
                    }
                ],
            },
            "frequency_matrix": {
                "schema_version": "1.2.0",
                "total_comparable_exams": 2,
                "by_topic": {"TOP01": {"count": 2, "denominator": 2}},
                "by_family": {"FAM01": {"count": 2, "denominator": 2}},
                "recorded_at": "2026-01-01T00:00:00Z",
            },
            "td_tp_mapping": {
                "schema_version": "1.2.0",
                "mappings": [
                    {
                        "family_id": "FAM01",
                        "topic_id": "TOP01",
                        "source_ref": "td1.pdf#page=1",
                        "exercise_label": "TD1 Ex1",
                        "skill": "binary conversion",
                    }
                ],
            },
        }
        profile = {
            "execution": "interactive",
            "final_check_policy": "automatic",
            "exam_guidance": {"included_chapters": ["Ch1"], "notes": "No calculator"},
            "excluded": ["TOP99"],
            "mastered_topics": ["TOP00"],
            "output_language": "english",
            "updated_at": "2026-01-01T00:00:00Z",
            "completed": ["T00"],
            "bookkeeping": {"last_sync": "2026-01-01"},
        }
        subject_state.atomic_write_json(state_dir / "student-profile.json", profile)
        subject_state.atomic_write_json(syn_dir / "frequency-matrix.json", products["frequency_matrix"])
        plan = synthesis.build_study_plan(products, course_map=course_map, profile=profile, root=root, write=True)

        plan_path = state_dir / "planning" / "study-plan.json"
        plan["recorded_at"] = "2026-01-01T00:00:00Z"
        plan["run_metadata"] = {"run_id": "run-001", "attempt_id": "att-1", "elapsed_seconds": 4.2}
        subject_state.atomic_write_json(plan_path, plan)

        prereq_path = state_dir / "planning" / "prerequisite-graph.json"
        prereq_doc = json.loads(prereq_path.read_text(encoding="utf-8"))
        prereq_doc["updated_at"] = "2026-01-01T00:00:00Z"
        subject_state.atomic_write_json(prereq_path, prereq_doc)

        sel_path = state_dir / "planning" / "selection-rationale.json"
        sel_doc = json.loads(sel_path.read_text(encoding="utf-8"))
        sel_doc["generated_at"] = "2026-01-01T00:00:00Z"
        subject_state.atomic_write_json(sel_path, sel_doc)
        return plan, profile, course_map, products

    def test_canonical_semantic_digests_ignore_timestamps_and_detect_semantic_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            state_dir = subject_state.ensure_state_dir(root)
            self._seed_semantic_workspace(root)

            base = review_flow.compute_semantic_digests(root)
            self.assertEqual(base["algorithm"], "sha256")
            self.assertEqual(len(base["combined_sha256"]), 64)
            for key in ("study_plan", "prerequisite_graph", "selection_rationale", "synthesis", "profile"):
                self.assertEqual(len(base["artifacts"][key]), 64, key)
            self.assertIn(".exam-prep/synthesis/frequency-matrix.json", base["synthesis_files"])

            # Mutate only timestamps, run bookkeeping, and non-planning profile fields.
            plan_path = state_dir / "planning" / "study-plan.json"
            plan_doc = json.loads(plan_path.read_text(encoding="utf-8"))
            plan_doc["recorded_at"] = "2027-05-05T12:34:56Z"
            plan_doc["run_metadata"] = {"run_id": "run-999", "attempt_id": "att-99", "elapsed_seconds": 99.9}
            plan_path.write_text(json.dumps(plan_doc, indent=4), encoding="utf-8")

            prereq_path = state_dir / "planning" / "prerequisite-graph.json"
            prereq_doc = json.loads(prereq_path.read_text(encoding="utf-8"))
            prereq_doc["updated_at"] = "2027-05-05T12:34:56Z"
            prereq_path.write_text(json.dumps(prereq_doc), encoding="utf-8")

            sel_path = state_dir / "planning" / "selection-rationale.json"
            sel_doc = json.loads(sel_path.read_text(encoding="utf-8"))
            sel_doc["generated_at"] = "2027-05-05T12:34:56Z"
            sel_path.write_text(json.dumps(sel_doc), encoding="utf-8")

            freq_path = state_dir / "synthesis" / "frequency-matrix.json"
            freq_doc = json.loads(freq_path.read_text(encoding="utf-8"))
            freq_doc["recorded_at"] = "2027-05-05T12:34:56Z"
            freq_path.write_text(json.dumps(freq_doc), encoding="utf-8")

            profile_path = state_dir / "student-profile.json"
            profile_doc = json.loads(profile_path.read_text(encoding="utf-8"))
            profile_doc["updated_at"] = "2027-05-05T12:34:56Z"
            profile_doc["completed"] = ["T00", "T01"]
            profile_doc["bookkeeping"] = {"last_sync": "2027-05-05"}
            profile_path.write_text(json.dumps(profile_doc), encoding="utf-8")

            after_meta = review_flow.compute_semantic_digests(root)
            self.assertEqual(review_flow.diff_semantic_digests(base, after_meta), [])
            self.assertEqual(after_meta["combined_sha256"], base["combined_sha256"])

            # Topic/plan semantic content change IS semantic and must change study_plan digest.
            plan_doc["core_topics"][0]["title"] = "Altered topic title"
            plan_path.write_text(json.dumps(plan_doc), encoding="utf-8")
            reordered = review_flow.compute_semantic_digests(root)
            drift = review_flow.diff_semantic_digests(base, reordered)
            self.assertIn("study_plan", {d["artifact"] for d in drift})

            # Planning-relevant profile fields each alter profile digest.
            for field, new_val in (
                ("exam_guidance", {"included_chapters": ["Ch1", "Ch2"], "notes": "Calculator allowed"}),
                ("excluded", ["TOP98"]),
                ("mastered_topics", ["TOP00", "TOP01"]),
                ("output_language", "french"),
            ):
                mutated = dict(profile_doc)
                mutated[field] = new_val
                profile_path.write_text(json.dumps(mutated), encoding="utf-8")
                prof_drift = review_flow.diff_semantic_digests(base, review_flow.compute_semantic_digests(root))
                self.assertIn("profile", {d["artifact"] for d in prof_drift}, field)

            # Adding a new synthesis artifact alters synthesis digest.
            profile_path.write_text(json.dumps(profile_doc), encoding="utf-8")
            extra_syn = state_dir / "synthesis" / "topic-priorities.json"
            extra_syn.write_text(json.dumps({"priorities": []}), encoding="utf-8")
            syn_drift = review_flow.diff_semantic_digests(base, review_flow.compute_semantic_digests(root))
            self.assertTrue(any(d["artifact"].startswith("synthesis") for d in syn_drift))

            # Tampering a digest field without updating combined_sha256 is caught.
            tampered = json.loads(json.dumps(base))
            tampered["artifacts"]["prerequisite_graph"] = "0" * 64
            tamper_drift = review_flow.diff_semantic_digests(tampered, after_meta)
            self.assertTrue(tamper_drift)

    def _approve_full_bundle(self, root: Path) -> tuple[dict, dict, dict, dict]:
        plan, profile, course_map, products = self._seed_semantic_workspace(root)
        intake.init_approval_gates(root, execution="interactive", revision=1)
        for stage in ("intake", "course_map", "evidence_synthesis", "draft"):
            intake.approve_gate(root, stage, revision=1)
        draft = {
            "author_role": "fresh_planner",
            "planning_mode": "simplified",
            "complete": True,
            "study_plan": plan,
            "omissions": [],
            "tradeoffs": ["Minimal reading."],
        }
        review_flow.prepare_reviewer_bundle(
            root,
            draft=draft,
            student_requirements=profile,
            course_map=course_map,
            evidence_products=products,
            raw_subparts=[],
            planner_context_id="ctx-planner-digest",
            simplified_planning=True,
            require_five_audits=True,
            write=True,
        )
        base_ev = [{"target": "TOP01", "ref": "course1.pdf#page=1", "check": "verified source citation"}]
        adj = review_flow.record_adjudication(
            root,
            review_output={"findings": [], "checked_evidence": base_ev, "audits": make_five_audits()},
            decisions=[],
            draft=draft,
            revision=1,
            budget_free=True,
            write=True,
        )
        self.assertFalse(adj["requires_rereview"])
        self.assertFalse(adj["auto_invalidated"])
        self.assertEqual(adj["digest_drift"], [])
        intake.approve_gate(root, "adjudicated_plan", revision=1)
        intake.approve_gate(root, "checklists", revision=1)
        route = review_flow.decide_final_check_route("automatic", revision=1)
        review_flow.record_final_check_outcome(root, route_decision=route, revision=1, outcome="passed")
        return plan, profile, draft, adj

    def test_deleted_graph_invalidates_even_when_adjudication_validation_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, _, draft, adj = self._approve_full_bundle(root)
            (root / ".exam-prep/planning/prerequisite-graph.json").unlink()
            with self.assertRaisesRegex(review_flow.ReviewerValidationError, "prerequisite-graph"):
                review_flow.record_adjudication(
                    root, draft=draft, decisions=[], budget_free=True, write=True,
                    review_output={"findings": [], "checked_evidence": adj["checked_evidence"],
                                   "audits": make_five_audits()},
                )
            self.assertEqual(subject_state.StateManifest(root).load()["gate_revision"], 2)

    def test_review_inputs_match_persisted_guidance_and_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, profile, draft, _ = self._approve_full_bundle(root)
            bundle = review_flow.prepare_reviewer_bundle(
                root, draft=draft, student_requirements={"scope_topics": "stale"},
                evidence_products={"frequency_matrix": {"stale": True}}, course_map={},
                raw_subparts=[], planner_context_id="planner", simplified_planning=True)
            self.assertEqual(bundle["student_requirements"], profile)
            self.assertEqual(bundle["evidence_products"]["frequency_matrix"]["total_comparable_exams"], 2)

    def test_unmarked_fresh_draft_requires_planning_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            intake.init_approval_gates(root, execution="autonomous")
            draft = {"author_role": "fresh_planner", "planning_mode": "simplified",
                     "complete": True, "study_plan": {"tasks": [{"id": "T01"}]},
                     "omissions": [], "tradeoffs": []}
            with self.assertRaisesRegex(review_flow.ReviewerBundleError, "prerequisite-graph"):
                review_flow.prepare_reviewer_bundle(
                    root, draft=draft, student_requirements={}, evidence_products={},
                    course_map={}, raw_subparts=[], planner_context_id="planner")

    def test_unmarked_plan_still_requires_selection_and_five_audits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan, profile, course, products = self._seed_semantic_workspace(root)
            planning = root / ".exam-prep/planning"
            (planning / "study-plan.json").unlink()
            intake.init_approval_gates(root, execution="autonomous")
            for key in list(plan):
                if key.startswith("requires_") or key.endswith("_rel"):
                    plan.pop(key)
            draft = {"author_role": "fresh_planner", "planning_mode": "simplified",
                     "complete": True, "study_plan": plan, "omissions": [], "tradeoffs": []}
            def dispatch():
                return review_flow.prepare_reviewer_bundle(
                    root, draft=draft, student_requirements=profile, evidence_products=products,
                    course_map=course, raw_subparts=[], planner_context_id="planner")
            self.assertTrue(dispatch()["requires_five_audits"])
            (planning / "selection-rationale.json").unlink()
            with self.assertRaisesRegex(review_flow.ReviewerBundleError, "selection-rationale"):
                dispatch()

    def test_absent_records_cannot_certify_current_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, _, draft, adj = self._approve_full_bundle(root)
            for name in ("decisions", "reviewer-bundle"):
                (root / ".exam-prep/planning" / (name + ".json")).unlink()
            result = review_flow.record_adjudication(
                root, draft=draft, decisions=[], budget_free=True, write=True,
                review_output={"findings": [], "checked_evidence": adj["checked_evidence"],
                               "audits": make_five_audits()})
            self.assertTrue(result["auto_invalidated"])
            self.assertIsNone(result["reviewed_digests"])

    def test_missing_review_digests_cannot_be_replaced_by_adjudication(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, _, draft, adj = self._approve_full_bundle(root)
            planning = root / ".exam-prep" / "planning"
            (planning / "decisions.json").unlink()
            path = planning / "reviewer-bundle.json"
            bundle = json.loads(path.read_text(encoding="utf-8"))
            del bundle["reviewed_digests"]
            subject_state.atomic_write_json(path, bundle)
            result = review_flow.record_adjudication(
                root, draft=draft, decisions=[], budget_free=True, write=True,
                review_output={"findings": [], "checked_evidence": adj["checked_evidence"],
                               "audits": make_five_audits()},
            )
            self.assertTrue(result["auto_invalidated"])
            self.assertEqual(subject_state.StateManifest(root).load()["gate_revision"], 2)

    def test_silent_edit_before_adjudication_auto_invalidates_without_material_flag(self) -> None:
        cases = (
            ("study_plan_disk", "planning/study-plan.json", lambda d: d["core_topics"][0].update({"title": "Silently renamed topic"})),
            ("prerequisite_graph", "planning/prerequisite-graph.json", lambda d: d["nodes"]["topic:TOP01"].update({"label": "Altered node"})),
            ("selection_rationale", "planning/selection-rationale.json", lambda d: d["summary"].update({"notes": "Altered rationale note."})),
            ("synthesis", "synthesis/frequency-matrix.json", lambda d: d["by_topic"]["TOP01"].update({"count": 1})),
            *((key, "student-profile.json", lambda d, k=key: d.update({k: "changed"}))
              for key in ("exam_format", "scope_topics", "professor_messages", "instructor_continuity")),
            ("profile_guidance", "student-profile.json", lambda d: d["exam_guidance"].update({"notes": "Open book"})),
            ("profile_excluded", "student-profile.json", lambda d: d.update({"excluded": ["TOP99", "TOP01"]})),
            ("profile_mastered", "student-profile.json", lambda d: d.update({"mastered_topics": ["TOP00", "TOP01"]})),
            ("profile_language", "student-profile.json", lambda d: d.update({"output_language": "french"})),
        )
        for label, rel, mutate in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp) / "subj"
                    root.mkdir()
                    state_dir = subject_state.ensure_state_dir(root)
                    plan, profile, course_map, products = self._seed_semantic_workspace(root)
                    intake.init_approval_gates(root, execution="interactive", revision=1)
                    for stage in ("intake", "course_map", "evidence_synthesis", "draft"):
                        intake.approve_gate(root, stage, revision=1)
                    draft = {
                        "author_role": "fresh_planner",
                        "planning_mode": "simplified",
                        "complete": True,
                        "study_plan": plan,
                        "omissions": [],
                        "tradeoffs": ["Minimal reading."],
                    }
                    bundle = review_flow.prepare_reviewer_bundle(
                        root,
                        draft=draft,
                        student_requirements=profile,
                        course_map=course_map,
                        evidence_products=products,
                        raw_subparts=[],
                        planner_context_id="ctx-planner-silent",
                        simplified_planning=True,
                        require_five_audits=True,
                        write=True,
                    )
                    intake.approve_gate(root, "adjudicated_plan", revision=1)
                    intake.approve_gate(root, "checklists", revision=1)

                    target = state_dir / rel
                    doc = json.loads(target.read_text(encoding="utf-8"))
                    mutate(doc)
                    target.write_text(json.dumps(doc), encoding="utf-8")

                    base_ev = [{"target": "TOP01", "ref": "course1.pdf#page=1", "check": "verified source citation"}]
                    finding = {
                        "id": "F1",
                        "impact": "low",
                        "location": "TOP01",
                        "evidence": "Minor wording adjustment noted in TD1.",
                        "smallest_fix": "Update wording only.",
                    }
                    adj = review_flow.record_adjudication(
                        root,
                        review_output={"findings": [finding], "checked_evidence": base_ev, "audits": make_five_audits()},
                        decisions=[{
                            "finding_id": "F1",
                            "disposition": "accept",
                            "reason": "Claimed non-material edit without flag.",
                            "evidence": "td1.pdf#p1",
                            "material": False,
                        }],
                        draft=draft,
                        revision=1,
                        budget_free=True,
                        write=True,
                    )
                    self.assertTrue(adj["auto_invalidated"])
                    self.assertTrue(adj["requires_rereview"])
                    self.assertTrue(adj["approval_blocked"])
                    self.assertEqual(adj["next_action"], "independent_rereview")
                    self.assertEqual(adj["target_revision"], 2)
                    self.assertTrue(adj["digest_drift"])
                    self.assertEqual(adj["reviewed_digests"], bundle["reviewed_digests"])

                    state = subject_state.StateManifest(root).load()
                    self.assertEqual(state["gate_revision"], 2)
                    self.assertEqual(state["approvals"]["adjudicated_plan"]["status"], "pending")
                    self.assertEqual(state["approvals"]["checklists"]["status"], "invalidated")
                    with self.assertRaises(review_flow.GateBlockedError):
                        review_flow.assert_gate_approved(root, "adjudicated_plan")
                    with self.assertRaises(review_flow.GateBlockedError):
                        review_flow.assert_gate_approved(root, action="publish")

    def test_timestamp_stability_and_post_approval_silent_edits_invalidate_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj"
            root.mkdir()
            state_dir = subject_state.ensure_state_dir(root)
            plan, profile, _draft, _adj = self._approve_full_bundle(root)

            # Harmless timestamp / bookkeeping edits do NOT invalidate gates or publication.
            for rel, patch in (
                ("planning/study-plan.json", {"recorded_at": "2028-01-01T00:00:00Z", "run_metadata": {"run_id": "r2"}}),
                ("planning/prerequisite-graph.json", {"updated_at": "2028-01-01T00:00:00Z"}),
                ("planning/selection-rationale.json", {"generated_at": "2028-01-01T00:00:00Z"}),
                ("synthesis/frequency-matrix.json", {"recorded_at": "2028-01-01T00:00:00Z"}),
                ("student-profile.json", {"updated_at": "2028-01-01T00:00:00Z", "completed": ["T00", "T01"]}),
            ):
                p = state_dir / rel
                doc = json.loads(p.read_text(encoding="utf-8"))
                doc.update(patch)
                p.write_text(json.dumps(doc), encoding="utf-8")

            review_flow.assert_gate_approved(root, "adjudicated_plan", revision=1)
            review_flow.assert_gate_approved(root, action="publish", revision=1)
            review_flow.require_verified_publication(
                state_dir, subject_state.StateManifest(root).load(), profile, plan
            )

        # Post-approval silent edit on disk invalidates at assert_gate_approved.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj-gate"
            root.mkdir()
            state_dir = subject_state.ensure_state_dir(root)
            self._approve_full_bundle(root)

            freq_path = state_dir / "synthesis" / "frequency-matrix.json"
            freq_doc = json.loads(freq_path.read_text(encoding="utf-8"))
            freq_doc["by_topic"]["TOP01"]["count"] = 1
            freq_path.write_text(json.dumps(freq_doc), encoding="utf-8")

            with self.assertRaisesRegex(review_flow.GateBlockedError, "synthesis"):
                review_flow.assert_gate_approved(root, action="publish", revision=1)
            state = subject_state.StateManifest(root).load()
            self.assertEqual(state["gate_revision"], 2)
            self.assertEqual(state["approvals"]["adjudicated_plan"]["status"], "pending")
            self.assertEqual(state["approvals"]["checklists"]["status"], "invalidated")

        # Post-approval silent edit in memory invalidates at require_verified_publication.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj-pub"
            root.mkdir()
            state_dir = subject_state.ensure_state_dir(root)
            plan, profile, _draft, _adj = self._approve_full_bundle(root)

            edited_plan = json.loads(json.dumps(plan))
            edited_plan["core_topics"][0]["title"] = "Silently edited topic"
            with self.assertRaisesRegex(ValueError, "digest"):
                review_flow.require_verified_publication(
                    state_dir, subject_state.StateManifest(root).load(), profile, edited_plan
                )
            state = subject_state.StateManifest(root).load()
            self.assertEqual(state["gate_revision"], 2)
            self.assertEqual(state["approvals"]["adjudicated_plan"]["status"], "pending")
            self.assertEqual(state["approvals"]["checklists"]["status"], "invalidated")

        # Stripping reviewed_digests or forging decisions.json without re-running reviewer bundle is blocked.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj-strip"
            root.mkdir()
            state_dir = subject_state.ensure_state_dir(root)
            plan, profile, _draft, _adj = self._approve_full_bundle(root)

            decisions_path = state_dir / "planning" / "decisions.json"
            decisions_doc = json.loads(decisions_path.read_text(encoding="utf-8"))
            decisions_doc.pop("reviewed_digests")
            decisions_path.write_text(json.dumps(decisions_doc), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "digest"):
                review_flow.require_verified_publication(
                    state_dir, subject_state.StateManifest(root).load(), profile, plan
                )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj-forge"
            root.mkdir()
            state_dir = subject_state.ensure_state_dir(root)
            plan, profile, _draft, _adj = self._approve_full_bundle(root)

            sel_path = state_dir / "planning" / "selection-rationale.json"
            sel_doc = json.loads(sel_path.read_text(encoding="utf-8"))
            sel_doc["summary"]["notes"] = "Forged without reviewer."
            sel_path.write_text(json.dumps(sel_doc), encoding="utf-8")
            decisions_path = state_dir / "planning" / "decisions.json"
            decisions_doc = json.loads(decisions_path.read_text(encoding="utf-8"))
            decisions_doc["reviewed_digests"] = review_flow.compute_semantic_digests(root, study_plan=plan, profile=profile)
            decisions_path.write_text(json.dumps(decisions_doc), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "digest"):
                review_flow.require_verified_publication(
                    state_dir, subject_state.StateManifest(root).load(), profile, plan
                )

        # Deleting a persisted study-plan.json after approval invalidates gate.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj-del"
            root.mkdir()
            state_dir = subject_state.ensure_state_dir(root)
            self._approve_full_bundle(root)
            (state_dir / "planning" / "study-plan.json").unlink()
            with self.assertRaisesRegex(review_flow.GateBlockedError, "study_plan"):
                review_flow.assert_gate_approved(root, "adjudicated_plan", revision=1)

    def test_fresh_subject_without_approval_gate_markers_enforces_track3_gates(self) -> None:
        from tests.publication_fixture import FIVE_AUDITS, READING_AUDIT

        for label, init_kind in (("manifest", "manifest"), ("raw_state", "raw")):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / label
                root.mkdir()
                state_dir = subject_state.ensure_state_dir(root)
                if init_kind == "manifest":
                    subject_state.StateManifest(root).init(subject_name="Fresh")
                    state = subject_state.StateManifest(root).load()
                    state["execution"] = "autonomous"
                    subject_state.StateManifest(root).save(state)
                else:
                    (state_dir / "state.json").write_text(
                        json.dumps({"schema_version": "1.2.0", "execution": "autonomous"}),
                        encoding="utf-8",
                    )

                bare_plan = {
                    "planning_mode": "simplified",
                    "tasks": [{"id": "T01", "kind": "td_tp", "title": "TD1", "topic_id": "TOP01"}],
                }
                draft = {
                    "author_role": "fresh_planner",
                    "planning_mode": "simplified",
                    "complete": True,
                    "study_plan": bare_plan,
                    "omissions": [],
                    "tradeoffs": ["Minimal plan."],
                }

                # 1. prepare_reviewer_bundle requires prerequisite-graph.json & selection-rationale.json.
                with self.assertRaisesRegex(review_flow.ReviewerBundleError, "prerequisite graph"):
                    review_flow.prepare_reviewer_bundle(
                        root,
                        draft=draft,
                        student_requirements={"execution": "autonomous"},
                        course_map={"topics": [{"id": "TOP01", "title": "T1"}]},
                        evidence_products={},
                        raw_subparts=[],
                        planner_context_id="ctx-planner-fresh",
                    )

                # 2. record_adjudication enforces five audits and S1 baseline even without markers.
                with self.assertRaisesRegex(review_flow.ReviewerValidationError, "prerequisite graph"):
                    review_flow.record_adjudication(
                        root,
                        draft=draft,
                        review_output={"findings": [], "checked_evidence": [{"target": "T01", "check": "ok"}]},
                        decisions=[],
                        revision=1,
                        budget_free=True,
                    )

                # With planning artifacts present (but still unmarked state.json), bundle emits five audits
                # and adjudication rejects missing five audits & blocks missing reviewed_digests baseline.
                plan, profile, course, products = self._seed_semantic_workspace(root)
                (state_dir / "planning" / "study-plan.json").unlink()
                unmarked_plan = {
                    k: v for k, v in plan.items() if not k.startswith("requires_") and not k.endswith("_rel")
                }
                full_draft = {
                    "author_role": "fresh_planner",
                    "planning_mode": "simplified",
                    "complete": True,
                    "study_plan": unmarked_plan,
                    "omissions": [],
                    "tradeoffs": ["Minimal plan."],
                }
                bundle = review_flow.prepare_reviewer_bundle(
                    root,
                    draft=full_draft,
                    student_requirements=profile,
                    course_map=course,
                    evidence_products=products,
                    raw_subparts=[],
                    planner_context_id="ctx-planner-fresh-2",
                )
                self.assertTrue(bundle["requires_five_audits"])
                self.assertIn("audits", bundle["review_instructions"])
                self.assertNotIn("family_formation_audit", bundle["review_instructions"])

                adj = review_flow.record_adjudication(
                    root,
                    draft=full_draft,
                    review_output={
                        "findings": [],
                        "audits": FIVE_AUDITS,
                        "reading_minimality_audit": READING_AUDIT,
                        "checked_evidence": [{"target": "T01", "check": "verified citation against TD1"}],
                    },
                    decisions=[],
                    revision=1,
                    budget_free=True,
                )
                self.assertTrue(adj["auto_invalidated"])
                self.assertIsNone(adj["reviewed_digests"])
                self.assertEqual(adj["next_action"], "independent_rereview")

    def test_corrupt_persisted_synthesis_raises_reviewer_bundle_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "subj-corrupt-syn"
            root.mkdir()
            plan, profile, course, products = self._seed_semantic_workspace(root)
            intake.init_approval_gates(root, execution="autonomous", revision=1)
            syn_dir = root / ".exam-prep" / "synthesis"
            syn_dir.mkdir(parents=True, exist_ok=True)
            (syn_dir / "frequency-matrix.json").write_text("{not valid json", encoding="utf-8")
            draft = {
                "author_role": "fresh_planner",
                "planning_mode": "simplified",
                "complete": True,
                "study_plan": plan,
                "omissions": [],
                "tradeoffs": ["Minimal plan."],
            }
            with self.assertRaises(review_flow.ReviewerBundleError):
                review_flow.prepare_reviewer_bundle(
                    root,
                    draft=draft,
                    student_requirements=profile,
                    course_map=course,
                    evidence_products=products,
                    raw_subparts=[],
                    planner_context_id="ctx-corrupt",
                )

    def test_init_approval_gates_fails_closed_on_corrupt_planning_json_and_checks_all_markers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "corrupt-plan"
            root.mkdir()
            plan_dir = root / ".exam-prep" / "planning"
            plan_dir.mkdir(parents=True, exist_ok=True)
            (plan_dir / "study-plan.json").write_text("{broken json", encoding="utf-8")
            state = intake.init_approval_gates(root, execution="autonomous", revision=1)
            self.assertTrue(state.get("requires_five_audits"))
            self.assertTrue(state.get("requires_prerequisite_graph"))
            self.assertTrue(state.get("requires_selection_rationale"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mixed-markers"
            root.mkdir()
            plan_dir = root / ".exam-prep" / "planning"
            plan_dir.mkdir(parents=True, exist_ok=True)
            (plan_dir / "study-plan.json").write_text(json.dumps({"tasks": []}), encoding="utf-8")
            (plan_dir / "decisions.json").write_text(json.dumps({"audits": {}}), encoding="utf-8")
            state = intake.init_approval_gates(root, execution="autonomous", revision=1)
            self.assertTrue(state.get("requires_five_audits"))


if __name__ == "__main__":
    unittest.main()
