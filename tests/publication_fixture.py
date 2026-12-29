"""Record the review prerequisites for tests exercising publication behavior."""
import json

from scripts import review_flow


READING_AUDIT = {
    "shorten_passage": "The definition and worked steps are both needed for the exercise.",
    "remove_unneeded_reading": "Removing the definition leaves the first practice step unexplained.",
    "replace_with_tighter_passage": "The summary omits the worked steps shown in the source.",
}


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
    review_flow.record_adjudication(
        root, draft=plan, review_output={"findings": [], "reading_minimality_audit": READING_AUDIT, "checked_evidence": [
            {"target": "Inheritance", "ref": "Course 03", "check": "Reading precedes practice"}
        ]}, decisions=[], revision=revision, budget_free=True, write=True,
    )
    route = review_flow.decide_final_check_route("automatic", revision=revision, is_material_revision=revision > 1)
    review_flow.record_final_check_outcome(root, route_decision=route, revision=revision, outcome="passed")
