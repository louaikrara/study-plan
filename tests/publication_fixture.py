"""Record the review prerequisites for tests exercising publication behavior."""
import json

from scripts import review_flow


def review_for_publication(root):
    base = root / ".exam-prep"
    state = base / "state.json"
    revision = json.loads(state.read_text(encoding="utf-8")).get("gate_revision", 1) if state.exists() else 1
    review_flow.record_adjudication(
        root, review_output={"findings": [], "checked_evidence": [
            {"target": "Inheritance", "ref": "Course 03", "check": "Reading precedes practice"}
        ]}, decisions=[], revision=revision, budget_free=True, write=True,
    )
    route = review_flow.decide_final_check_route("automatic", revision=revision, is_material_revision=revision > 1)
    review_flow.record_final_check_outcome(root, route_decision=route, revision=revision, outcome="passed")
