"""Automated CI and simulated-host tests for Ticket #9 (D12, D13, D20, D21)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import intake, review_flow, subject_state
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

            # Family-formation audit instructions cover all 5 required checks with same reviewer.
            fa = bundle["review_instructions"]["family_formation_audit"]
            self.assertTrue(fa["enabled"])
            self.assertTrue(fa["same_reviewer"])
            self.assertEqual(
                set(fa["required_checks"]),
                {
                    "false_merges",
                    "missed_variants",
                    "old_syllabus_weighting",
                    "denominator_membership",
                    "td_tp_transformations",
                },
            )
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

            # Seed existing good deliverable to verify adjudication never overwrites it.
            plan_file = root / "STUDY_PLAN.md"
            plan_file.write_text("# Last known good plan\n", encoding="utf-8")

            review_out = {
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
            major = review_flow.record_adjudication(
                root,
                review_output={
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
                review_output=defect_review,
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


if __name__ == "__main__":
    unittest.main()
