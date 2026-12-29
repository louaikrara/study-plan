"""Record the review prerequisites for tests exercising publication behavior."""
import json

from scripts import intake, review_flow


READING_AUDIT = {
    "shorten_passage": "The definition and worked steps are both needed for the exercise.",
    "remove_unneeded_reading": "Removing the definition leaves the first practice step unexplained.",
    "replace_with_tighter_passage": "The summary omits the worked steps shown in the source.",
}

FIVE_AUDITS = {
    "evidence": {
        "status": "pass",
        "evidence": "Verified recurrence counts, question type merges, denominators, and citations against supplied sources.",
        "checks": {
            "recurrence_counts": {
                "status": "pass",
                "evidence": "Matched recurrence counts directly to the comparable readable exam records.",
            },
            "question_type_merges": {
                "status": "pass",
                "evidence": "Confirmed each question type groups only subparts testing the same underlying skill.",
            },
            "denominators": {
                "status": "pass",
                "evidence": "Checked readable exam denominators exclude unreadable or indeterminate papers.",
            },
            "old_syllabus_weighting": {
                "status": "pass",
                "evidence": "Confirmed excluded or old-syllabus items do not distort ranking weights.",
            },
            "source_citations": {
                "status": "pass",
                "evidence": "Verified cited filenames, page ranges, and exercise locators against fixture sources.",
            },
        },
    },
    "foundations": {
        "status": "pass",
        "evidence": "Verified every study task is reachable from zero prior knowledge, mastered topics, or evidence gaps.",
        "checks": {
            "beginner_reachability": {
                "status": "pass",
                "evidence": "Checked each dependent study task has preceding readings or source-backed foundations.",
            },
            "mastered_topics": {
                "status": "pass",
                "evidence": "Verified only declared mastered topics omit introductory foundation tasks.",
            },
            "inline_evidence_gaps": {
                "status": "pass",
                "evidence": "Confirmed any missing prerequisite concept is surfaced inline as an evidence gap.",
            },
        },
    },
    "minimality": {
        "status": "pass",
        "evidence": "Verified every assigned reading is minimal without redundant passages.",
        "checks": {
            check_name: {"status": "pass", "evidence": text}
            for check_name, text in READING_AUDIT.items()
        },
    },
    "coverage": {
        "status": "pass",
        "evidence": "Verified important skills, variants, and distinct-learning-value exercises are covered.",
        "checks": {
            "important_skills": {
                "status": "pass",
                "evidence": "Confirmed priority question types map to study tasks or explicit evidence gaps.",
            },
            "missed_variants": {
                "status": "pass",
                "evidence": "Checked excluded and merged evidence shows no omitted meaningful variant.",
            },
            "td_tp_transformations": {
                "status": "pass",
                "evidence": "Confirmed TD/TP bridging exercises reflect observed exam transformations.",
            },
            "distinct_learning_value": {
                "status": "pass",
                "evidence": "Verified selected exercises contribute distinct learning value in the plan.",
            },
            "repetitive_drills_excluded": {
                "status": "pass",
                "evidence": "Confirmed unexcused repetitive drills are excluded with covering study task links.",
            },
        },
    },
    "progression": {
        "status": "pass",
        "evidence": "Verified learning order across Essential (80/20) and Road to Excellence.",
        "checks": {
            "essential_to_excellence_order": {
                "status": "pass",
                "evidence": "Core recurring question types appear in Essential (80/20) before Road to Excellence.",
            },
            "prerequisites_before_dependents": {
                "status": "pass",
                "evidence": "Every prerequisite study task appears before the work that depends on it.",
            },
            "cleanest_learning_order": {
                "status": "pass",
                "evidence": "Topics progress in dependency order without unnecessary backtracking.",
            },
        },
    },
}


def init_legacy_gates(root, **kwargs):
    """Reproduce the persisted approvals of a pre-Track-3 subject."""
    state = intake.init_approval_gates(root, **kwargs)
    for key in ("requires_five_audits", "requires_prerequisite_graph", "requires_selection_rationale"):
        state.pop(key, None)
    (root / ".exam-prep/state.json").write_text(json.dumps(state), encoding="utf-8")


def record_review_baseline(root, plan, revision):
    planning = root / ".exam-prep/planning"
    planning.mkdir(parents=True, exist_ok=True)
    (planning / "reviewer-bundle.json").write_text(json.dumps({
        "revision": revision,
        "draft": plan,
        "reviewed_digests": review_flow.compute_semantic_digests(root, study_plan=plan),
    }), encoding="utf-8")


def review_for_publication(root, plan):
    base = root / ".exam-prep"
    state = base / "state.json"
    revision = json.loads(state.read_text(encoding="utf-8")).get("gate_revision", 1) if state.exists() else 1
    # Supply the synthetic planner's private evidence before independent review.
    for task in plan.get("tasks", []) + plan.get("optional_tasks", []):
        if task.get("kind") != "read":
            continue
        just = task.setdefault("justification", {})
        if not just.get("without_it"):
            label = task.get("passage_label") or task.get("title")
            just["without_it"] = f"Without the worked example in {label}, the student cannot reproduce the first derivation."
            just.pop("requires_resolution", None)
            plan.setdefault("reading_justifications", {})[task["id"]] = just
    saved = base / "planning/study-plan.json"
    if saved.exists():
        saved.write_text(json.dumps(plan), encoding="utf-8")
    sel_path = base / "planning/selection-rationale.json"
    if sel_path.is_file():
        sel_doc = json.loads(sel_path.read_text(encoding="utf-8"))
        if isinstance(sel_doc, dict) and isinstance(sel_doc.get("readings"), list):
            plan_justs = plan.get("reading_justifications") or {}
            for r_entry in sel_doc["readings"]:
                tid = r_entry.get("task_id") if isinstance(r_entry, dict) else None
                if tid and isinstance(plan_justs.get(tid), dict) and not r_entry.get("without_it"):
                    r_entry["without_it"] = plan_justs[tid].get("without_it", "")
            sel_path.write_text(json.dumps(sel_doc), encoding="utf-8")
    state_doc = json.loads(state.read_text(encoding="utf-8")) if state.exists() else None
    decisions_path = base / "planning/decisions.json"
    if decisions_path.is_file():
        prior_dec = json.loads(decisions_path.read_text(encoding="utf-8"))
        if isinstance(prior_dec, dict) and prior_dec.get("revision") == revision and "reviewed_digests" in prior_dec:
            profile_path = base / "student-profile.json"
            prof_doc = json.loads(profile_path.read_text(encoding="utf-8")) if profile_path.is_file() else None
            cur_digests = review_flow.compute_semantic_digests(root, study_plan=plan, profile=prof_doc)
            if review_flow.diff_semantic_digests(prior_dec["reviewed_digests"], cur_digests):
                revision += 1
                if not isinstance(state_doc, dict):
                    state_doc = {"schema_version": "1.2.0", "execution": "autonomous"}
                state_doc["gate_revision"] = revision
                state.write_text(json.dumps(state_doc), encoding="utf-8")
                if state_doc.get("execution") == "interactive":
                    for stage in ("draft", "adjudicated_plan", "checklists"):
                        intake.approve_gate(root, stage, revision=revision, note="fixture re-review")
    # Model the independent review that precedes adjudication in publication fixtures.
    record_review_baseline(root, plan, revision)
    review_flow.record_adjudication(
        root, draft=plan, review_output={"findings": [], "audits": FIVE_AUDITS, "reading_minimality_audit": READING_AUDIT, "checked_evidence": [
            {"target": "Inheritance", "ref": "Course 03", "check": "Reading precedes practice"}
        ]}, decisions=[], revision=revision, budget_free=True, write=True,
    )
    route = review_flow.decide_final_check_route("automatic", revision=revision, is_material_revision=revision > 1)
    review_flow.record_final_check_outcome(root, route_decision=route, revision=revision, outcome="passed")
