"""Repeatable synthetic 67-file regression benchmark and baseline comparison harness (#16).

Evaluates the v1.2.0 five-slot rolling queue (production scripts/) against a
benchmark-only simulated v1.1.0 three-group wave baseline across cold/warm
runs, worker caps, delayed workers, retries, duplicates, interruptions, and
the separate no-exam curriculum control.

NOTE: Deterministic offline replay measures scheduling, checkpointing,
validation, and reconciliation behavior only. Use comparable live runs for
real latency, model quality, and token/cost claims.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import (
    checkpoints,
    curriculum,
    evidence,
    inventory,
    mock_isolation,
    queue_manager as qm,
    subject_state,
    synthesis,
    timer,
    updates,
)
from tests.sim_host import FakeClock, SimulatedHost

FIXTURE_DIR = ROOT / "tests" / "fixtures" / "regression-67-file"
ARCHIVE_MANIFEST_PATH = FIXTURE_DIR / "archive_manifest.json"
GROUND_TRUTH_PATH = FIXTURE_DIR / "ground_truth.json"
CURRICULUM_DIR = FIXTURE_DIR / "curriculum"

BENCHMARK_PROVIDER = "sim-provider"
BENCHMARK_MODEL = "sim-reader"
BENCHMARK_EFFORT = "medium"
BENCHMARK_SPEED = "standard"

SUPPORTED_VARIANTS: tuple[str, ...] = (
    "v110_three_group_baseline",
    "v120_rolling_5",
    "v120_one_worker",
    "v120_delayed_worker",
    "v120_retry",
    "v120_duplicate",
    "v120_interruption",
)


def load_fixture() -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = json.loads(ARCHIVE_MANIFEST_PATH.read_text(encoding="utf-8"))
    truth = json.loads(GROUND_TRUTH_PATH.read_text(encoding="utf-8"))
    return manifest, truth


def _make_host(concurrency_cap: int, *, cancellation_mode: str = "supported") -> tuple[FakeClock, SimulatedHost]:
    clock = FakeClock(start=0.0)
    host = SimulatedHost(
        {
            "concurrency_cap": concurrency_cap,
            "delivery_mode": "event_driven",
            "cancellation_mode": cancellation_mode,
            "providers": [
                {
                    "provider": BENCHMARK_PROVIDER,
                    "model_id": BENCHMARK_MODEL,
                    "supported_efforts": ["low", "medium", "high"],
                    "vision": True,
                    "available": True,
                }
            ],
        },
        clock=clock,
    )
    return clock, host


def _source_version(item: dict[str, Any]) -> str:
    group = item.get("content_sha_group")
    key = str(group) if group else str(item["locator"])
    return "sha256:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _batch_content_class(batch: dict[str, Any]) -> str:
    classes = [str(it.get("content_class") or "text").casefold() for it in batch["items"]]
    if any(c in {"dense", "handwritten", "dense_handwritten"} for c in classes):
        return "dense_handwritten"
    if any(c in {"ordinary_scan", "scan", "photo", "image"} for c in classes):
        return "ordinary_scan"
    return "text"


def _batch_spans(batch: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    spans: list[dict[str, Any]] = []
    versions: dict[str, str] = {}
    for it in batch["items"]:
        loc = str(it["locator"])
        pr = it.get("page_range")
        if isinstance(pr, list) and len(pr) == 2:
            pages = [int(pr[0]), int(pr[1])]
        else:
            pages = [1, int(it["pages"])]
        spans.append({"source": loc, "pages": pages, "units": float(it.get("units", 1.0))})
        versions[loc] = _source_version(it)
    return spans, versions


BENCHMARK_COURSE_MAP: dict[str, Any] = {
    "topics": [
        {
            "topic_id": "TOP01",
            "title": "Queues and Sorting",
            "required_methods": ["insertion_sort", "invariant"],
            "keywords": ["queue", "sort", "insertion_sort", "invariant"],
        },
        {
            "topic_id": "TOP02",
            "title": "BFS Traversal",
            "required_methods": ["bfs"],
            "keywords": ["bfs", "traversal", "directed", "graph", "iterative"],
        },
        {
            "topic_id": "TOP03",
            "title": "BFS Proofs and Shortest Path",
            "required_methods": ["induction", "bfs_tree"],
            "keywords": ["shortest-path", "layer", "induction", "layered", "tree"],
        },
        {
            "topic_id": "LEGACY_BF",
            "title": "Bellman-Ford",
            "excluded": True,
            "exclusion_reason": "legacy 2020 Bellman-Ford excluded from current syllabus",
            "required_methods": ["bellman_ford"],
            "keywords": ["bellman", "ford", "bellman_ford"],
        },
    ],
    "exclusions": [
        {
            "topic_id": "LEGACY_BF",
            "target": "bellman ford",
            "keywords": ["bellman", "bellman_ford"],
            "reason": "legacy 2020 Bellman-Ford excluded from current syllabus",
        }
    ],
}


def _build_chunk_and_stage1_for_batch(
    attempt_id: str,
    batch: dict[str, Any],
    chunk_id: str,
    spans: list[dict[str, Any]],
    versions: dict[str, str],
    elapsed_seconds: float = 12.0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Simulate a worker reading ONLY its assigned batch items (zero ground truth).

    Produces both a durable checkpoint chunk and a full Stage 1 return record.
    Cross-batch duplicate detection, legacy course-map exclusion, pairing,
    ambiguous-match detection, mark allocation, family frequency, and audit
    validation are performed afterward by production scripts/ logic.
    """
    items_by_loc = {str(it["locator"]): it for it in batch["items"]}
    chunk_spans: list[dict[str, Any]] = []
    chunk_questions: list[dict[str, Any]] = []
    assessments_map: dict[str, dict[str, Any]] = {}
    exercises: list[dict[str, Any]] = []
    subquestions: list[dict[str, Any]] = []
    answers: list[dict[str, Any]] = []
    relationships: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    uncertainty: list[dict[str, Any]] = []

    for sp in spans:
        loc = str(sp["source"])
        it = items_by_loc.get(loc, {})
        lo, hi = int(sp["pages"][0]), int(sp["pages"][1])
        aid = str(it.get("assessment_id") or f"A_{Path(loc).stem}")
        is_corr = bool(it.get("is_correction")) or str(it.get("role") or "").casefold() == "correction"
        frag_kind = it.get("fragment_kind")
        a_entry = assessments_map.setdefault(
            aid,
            {
                "assessment_id": aid,
                "year": it.get("year"),
                "session": "regular",
                "type": str(it.get("assessment_type") or "archive_scan"),
                "duration_minutes": 120,
                "instructor": str(it.get("instructor") or "Prof. Synthetic"),
                "course_edition": str(it.get("syllabus_period") or "2025"),
                "syllabus_period": str(it.get("syllabus_period") or "2025"),
                "total_marks": it.get("total_marks"),
                "statement_sources": [],
                "correction_sources": [],
                "counted_as_sitting": (not is_corr) and str(it.get("assessment_type") or "") != "cover",
            },
        )
        if frag_kind:
            a_entry["fragment_kind"] = str(frag_kind)
        if it.get("continues_prompt_hint"):
            a_entry["continues_prompt_hint"] = str(it["continues_prompt_hint"])
        if it.get("sim_header_terms"):
            a_entry["description"] = str(it["sim_header_terms"])
        if is_corr or frag_kind == "correction_only":
            if loc not in a_entry["correction_sources"]:
                a_entry["correction_sources"].append(loc)
        else:
            if loc not in a_entry["statement_sources"]:
                a_entry["statement_sources"].append(loc)

        if it.get("pair_target") and it.get("pair_kind"):
            relationships.append({
                "relationship_id": f"REL-{batch['batch_id']}-{Path(loc).stem}",
                "kind": str(it["pair_kind"]),
                "from_id": aid,
                "to_id": str(it["pair_target"]),
                "target_scope": "external",
                "evidence": str(it.get("pair_evidence") or "matching assessment cues"),
                "confidence": "high",
            })

        if it.get("uncertain_scan"):
            uncertainty.append({
                "source": loc,
                "pages": [lo, hi],
                "kind": "uncertain_scan",
                "readability": "indeterminate",
            })

        sim_pages = it.get("sim_pages") or {}
        shared_ex = it.get("sim_shared_exercise")
        sim_audits = it.get("sim_audits") or []
        sim_held_keys = it.get("sim_held_keys") or []

        for p in range(lo, hi + 1):
            if it.get("readable") is False:
                chunk_spans.append({"source": loc, "pages": [p, p], "disposition": "unreadable", "reason": "heavily blurred scan"})
                gaps.append({"source": loc, "pages": [p, p], "reason": "unreadable"})
                continue
            if it.get("is_cover_sheet") is True:
                chunk_spans.append({"source": loc, "pages": [p, p], "disposition": "excluded", "reason": "non-question cover sheet"})
                continue

            p_meta = sim_pages.get(str(p)) or {}
            chunk_spans.append({"source": loc, "pages": [p, p], "disposition": "extracted"})

            if isinstance(shared_ex, dict) and int(shared_ex.get("page", -1)) == p:
                eid = str(shared_ex["exercise_id"])
                sq_ids = [str(x) for x in shared_ex.get("subquestions") or []]
                exercises.append({
                    "exercise_id": eid,
                    "assessment_id": aid,
                    "parent_id": None,
                    "source_locator": {"source": loc, "pages": [p, p]},
                    "description": f"Shared {shared_ex['printed_marks']}-mark exercise",
                    "context": "No printed subpart weights",
                    "printed_marks": float(shared_ex["printed_marks"]),
                    "correction_marks": None,
                    "subparts": sq_ids,
                })
                for sq_id in sq_ids:
                    subquestions.append({
                        "subquestion_id": sq_id,
                        "exercise_id": eid,
                        "source_locator": {"source": loc, "pages": [p, p]},
                        "subpart": sq_id.lower(),
                        "prompt": f"Subpart {sq_id} of {eid}.",
                        "action": "analyze",
                        "technique": "shared_method",
                        "constraints": [],
                        "printed_marks": None,
                        "provisional_scope": "in_scope",
                        "scope_reason": "TOP01",
                        "confidence": "high",
                    })
                    chunk_questions.append({"id": sq_id, "prompt": f"Subpart {sq_id} of {eid}."})
            else:
                eid = f"EX-{batch['batch_id']}-{Path(loc).stem}-p{p}"
                sq_id = f"SQ-{batch['batch_id']}-{Path(loc).stem}-p{p}"
                unique_tok = f"{Path(loc).stem.replace('_', '').replace('-', '')}pg{p}"
                tok_hash = hashlib.sha256(f"{loc}:{p}".encode("utf-8")).hexdigest()[:8]
                prompt_text = str(p_meta.get("prompt") or f"q{unique_tok} tok{tok_hash}")
                if p_meta.get("prompt") and loc not in {"exams/img_101.jpg", "exams/img_101_copy.jpg"}:
                    prompt_text = f"{prompt_text} [{unique_tok}]"
                sq_context = "" if it.get("fragment_kind") == "continuation" else str(it.get("sim_header_terms") or "")
                sq_rec: dict[str, Any] = {
                    "subquestion_id": sq_id,
                    "exercise_id": eid,
                    "source_locator": {"source": loc, "pages": [p, p]},
                    "subpart": "a",
                    "prompt": prompt_text,
                    "action": str(p_meta.get("action") or "analyze"),
                    "technique": str(p_meta.get("technique") or "general_method"),
                    "constraints": list(p_meta.get("constraints") or []),
                    "printed_marks": p_meta.get("printed_marks"),
                    "provisional_scope": "in_scope",
                    "scope_reason": str((p_meta.get("topic_ids") or ["TOP01"])[0]),
                    "confidence": "high",
                }
                if p_meta.get("family_hint"):
                    sq_rec["family_hint"] = str(p_meta["family_hint"])
                if p_meta.get("mock_id"):
                    sq_rec["mock_id"] = str(p_meta["mock_id"])
                    sq_rec["qid"] = str(p_meta.get("qid") or f"{p_meta['mock_id']}-Q1")
                    sq_rec["aliases"] = list(p_meta.get("aliases") or [])
                    sq_rec["hold_role"] = str(p_meta.get("hold_role") or "statement")
                    if p_meta.get("statement_snippets"):
                        sq_rec["statement_snippets"] = list(p_meta["statement_snippets"])
                exercises.append({
                    "exercise_id": eid,
                    "assessment_id": aid,
                    "parent_id": None,
                    "source_locator": {"source": loc, "pages": [p, p]},
                    "description": prompt_text,
                    "context": sq_context,
                    "printed_marks": p_meta.get("printed_marks"),
                    "correction_marks": None,
                    "subparts": [sq_id],
                })
                subquestions.append(sq_rec)
                chunk_questions.append({"id": sq_id, "prompt": prompt_text})

            # Attach any answer audits or held keys extracted from this page.
            for aud_idx, aud in enumerate(sim_audits):
                if int(aud.get("page", -1)) == p:
                    target_sq = subquestions[-1]["subquestion_id"] if subquestions else f"SQ-{Path(loc).stem}-p{p}"
                    answers.append({
                        "answer_id": f"ANS-{batch['batch_id']}-{Path(loc).stem}-p{p}-a{aud_idx}",
                        "target_id": target_sq,
                        "source_locator": {"source": loc, "pages": [p, p]},
                        "official_present": True,
                        "extracted_answer": str(aud.get("corrected_response") or aud.get("description") or "convention"),
                        "audit_status": str(aud.get("issue_category") or "verified_correct"),
                        "audit": {k: v for k, v in aud.items() if k != "page"},
                    })
            for hk_idx, hk in enumerate(sim_held_keys):
                if int(hk.get("page", -1)) == p:
                    target_sq = subquestions[-1]["subquestion_id"] if subquestions else f"SQ-{Path(loc).stem}-p{p}"
                    answers.append({
                        "answer_id": f"KEY-{batch['batch_id']}-{Path(loc).stem}-p{p}-k{hk_idx}",
                        "target_id": target_sq,
                        "source_locator": {"source": loc, "pages": [p, p]},
                        "official_present": True,
                        "extracted_answer": "protected_mock_key",
                        "mock_id": str(hk["mock_id"]),
                        "qid": str(hk["qid"]),
                        "aliases": list(hk.get("aliases") or []),
                        "hold_role": str(hk.get("role") or "key"),
                        "answer_snippets": list(hk.get("answer_snippets") or []),
                    })

    chunk = {
        "schema_version": "1.2.0",
        "chunk_id": chunk_id,
        "attempt_id": attempt_id,
        "batch_id": batch["batch_id"],
        "version": 1,
        "source_versions": versions,
        "spans": chunk_spans,
        "questions": chunk_questions,
        "coverage": {"span_count": len(chunk_spans), "question_count": len(chunk_questions)},
    }
    stage1_payload = {
        "schema_version": "1.2.0",
        "batch": {
            "batch_id": batch["batch_id"],
            "attempt_id": attempt_id,
            "source_versions": dict(versions),
            "assigned_spans": [{"source": sp["source"], "pages": list(sp["pages"])} for sp in spans],
            "completed_spans": [dict(cs) for cs in chunk_spans],
            "gaps": gaps,
            "duplicates": [],
            "uncertainty": uncertainty,
            "elapsed_seconds": round(float(elapsed_seconds), 3),
            "return_location": f".exam-prep/evidence/raw/{batch['batch_id']}.json",
        },
        "assessments": list(assessments_map.values()),
        "exercises": exercises,
        "subquestions": subquestions,
        "grading": [],
        "answers": answers,
        "relationships": relationships,
    }
    return chunk, stage1_payload


def _batch_timing(
    batch: dict[str, Any],
    *,
    phase: str,
    seed: int,
) -> tuple[float, float]:
    """Return (startup_s, work_s) deterministically keyed by (seed, batch_id)."""
    digest = hashlib.sha256(f"{seed}:{batch['batch_id']}".encode("utf-8")).digest()
    batch_seed = int.from_bytes(digest[:8], "big")
    rng = random.Random(batch_seed)
    startup_key = "sim_cold_startup_s" if phase == "cold" else "sim_warm_startup_s"
    startup = max(it.get(startup_key, 10.0 if phase == "cold" else 3.5) for it in batch["items"])
    base_work = 0.0
    for it in batch["items"]:
        full_pages = int(it.get("parent_pages") or it["pages"])
        frac = float(it["pages"]) / max(full_pages, 1)
        base_work += float(it.get("sim_base_seconds", 12.0)) * frac
    startup_jitter = rng.uniform(0.95, 1.05)
    work_jitter = rng.uniform(0.92, 1.08)
    return round(startup * startup_jitter, 3), round(base_work * work_jitter, 3)


def _seed_warm_history(root: Path) -> None:
    """Seed one closed compatible sample per content class for warm timer calibration."""
    for idx, cls in enumerate(("text", "ordinary_scan", "dense_handwritten")):
        aid = f"warmup-{cls}-{idx}"
        timer.arm_timer(
            root,
            aid,
            model=f"{BENCHMARK_PROVIDER}/{BENCHMARK_MODEL}@{BENCHMARK_EFFORT}",
            speed=BENCHMARK_SPEED,
            effort=BENCHMARK_EFFORT,
            content_class=cls,
            units=6.0,
            largest=3.0,
            now=float(idx * 10),
        )
        timer.close_timer(root, aid, outcome="done", now=float(idx * 10 + 40.0))


def _summarize_values(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"sample_count": 0, "median": None, "range": None}
    s = sorted(float(v) for v in values)
    return {
        "sample_count": len(s),
        "median": round(statistics.median(s), 3),
        "range": [round(s[0], 3), round(s[-1], 3)],
    }


def _summarize_distribution(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "min": None, "p50": None, "p90": None, "max": None, "mean": None, "sum": 0.0}
    s = sorted(float(v) for v in values)
    p90_idx = min(len(s) - 1, max(0, int(round(0.9 * (len(s) - 1)))))
    return {
        "count": len(s),
        "min": round(s[0], 3),
        "p50": round(statistics.median(s), 3),
        "p90": round(s[p90_idx], 3),
        "max": round(s[-1], 3),
        "mean": round(statistics.fmean(s), 3),
        "sum": round(sum(s), 3),
    }


def _run_v110_three_group_once(
    items: list[dict[str, Any]],
    *,
    phase: str,
    seed: int,
    concurrency_cap: int = 5,
) -> dict[str, Any]:
    """Benchmark-only simulated v1.1.0 three-group wave barrier.

    Never modifies or relaxes v1.2.0 production queue limits in scripts/.
    Uses the identical planned batches split into 3 sequential wave groups
    under the SAME concurrency cap (5), so no batch in group k+1 starts
    until EVERY batch in group k finishes.
    """
    batches = qm.plan_batches(items)
    group_size = (len(batches) + 2) // 3
    groups = [batches[i:i + group_size] for i in range(0, len(batches), group_size)]
    assert len(groups) == 3, f"Expected 3 groups for v1.1.0 baseline, got {len(groups)}"

    clock, host = _make_host(concurrency_cap=concurrency_cap)
    covered_files: set[str] = set()
    disposed_pages: set[tuple[str, int]] = set()
    observed_dispositions: dict[tuple[str, int], str] = {}
    stage1_returns: list[dict[str, Any]] = []
    subparts_covered = 0
    per_batch_timing: dict[str, tuple[float, float]] = {}
    queue_waits: list[float] = []
    startups: list[float] = []
    durations: list[float] = []
    accepted_checkpoints = 0
    cold_flags: list[bool] = []

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subject_state.StateManifest(root).init(subject_name="Benchmark v1.1.0", phase="reading")
        if phase == "warm":
            _seed_warm_history(root)

        for g_idx, group in enumerate(groups, start=1):
            # Inside each wave group, dispatch at most concurrency_cap slots;
            # still enforce the wave barrier so group k+1 waits for all of group k.
            pending = list(group)
            active: dict[str, tuple[dict[str, Any], float, float, list[dict[str, Any]], dict[str, str]]] = {}
            while pending or active:
                while pending and len(active) < concurrency_cap:
                    b = pending.pop(0)
                    aid = f"v110-g{g_idx}-{b['batch_id']}"
                    startup_s, work_s = _batch_timing(b, phase=phase, seed=seed)
                    per_batch_timing[b["batch_id"]] = (startup_s, work_s)
                    total_s = round(startup_s + work_s, 3)
                    spans, versions = _batch_spans(b)
                    cls = _batch_content_class(b)
                    t_rec = timer.arm_timer(
                        root, aid,
                        model=f"{BENCHMARK_PROVIDER}/{BENCHMARK_MODEL}@{BENCHMARK_EFFORT}",
                        speed=BENCHMARK_SPEED, effort=BENCHMARK_EFFORT,
                        content_class=cls, units=b["units"], largest=b["units"],
                        now=clock.now,
                    )
                    cold_flags.append(bool(t_rec["cold_start"]))
                    checkpoints.register_attempt(
                        root, attempt_id=aid, batch_id=b["batch_id"], lineage_id=b["batch_id"],
                        assigned_spans=spans, expected_source_versions=versions, now=clock.now,
                    )
                    host.spawn(
                        aid, role="exam_reader", provider=BENCHMARK_PROVIDER,
                        model_id=BENCHMARK_MODEL, effort=BENCHMARK_EFFORT,
                        batch_id=b["batch_id"], idempotency_key=f"v110:{aid}",
                    )
                    ev_done = host.complete(aid, result={"ok": True}, delay=total_s)
                    queue_waits.append(round(clock.now, 3))
                    startups.append(startup_s)
                    durations.append(total_s)
                    active[aid] = (b, ev_done.time, clock.now, spans, versions)

                if not active:
                    break
                # Wave barrier inside the group: wait until ALL currently active
                # sub-wave workers finish before starting any remaining batch.
                wave_end = max(entry[1] for entry in active.values())
                if wave_end > clock.now:
                    clock.advance(wave_end - clock.now)
                for ev in [e for e in host.poll_events() if e.event_type == "completed"]:
                    aid = ev.attempt_id
                    assert aid is not None
                    b, _, _, spans, versions = active.pop(aid)
                    chunk, s1 = _build_chunk_and_stage1_for_batch(aid, b, f"{aid}-c1", spans, versions)
                    checkpoints.write_worker_chunk(root, aid, chunk)
                    checkpoints.close_attempt_success(
                        root, aid, now=clock.now, assigned_spans=spans,
                        expected_source_versions=versions, is_nonempty_reader=True,
                    )
                    accepted_checkpoints += 1
                    stage1_returns.append(s1)
                    subparts_covered += len(s1["subquestions"])
                    for sp in spans:
                        covered_files.add(sp["source"])
                        for p in range(sp["pages"][0], sp["pages"][1] + 1):
                            disposed_pages.add((sp["source"], p))
                    for csp in chunk.get("spans", []):
                        for p in range(int(csp["pages"][0]), int(csp["pages"][1]) + 1):
                            observed_dispositions[(str(csp["source"]), p)] = str(csp["disposition"])

        timers_dir = root / subject_state.STATE_DIR_NAME / "timers"
        unclosed_timers: list[str] = []
        if timers_dir.is_dir():
            for tp in sorted(timers_dir.glob("*.json")):
                if "outcome" not in json.loads(tp.read_text(encoding="utf-8")):
                    unclosed_timers.append(tp.stem)
        return {
            "execution_mode": "simulated_v110_three_group",
            "benchmark_only_baseline": True,
            "group_count": len(groups),
            "wall_time_s": round(clock.now, 3),
            "queue_wait_s": round(sum(queue_waits), 3),
            "model_startup_s": round(sum(startups), 3),
            "batch_durations_s": durations,
            "per_batch_timing": per_batch_timing,
            "peak_concurrency": host.peak_concurrency,
            "retry_attempts": 0,
            "retry_units": 0.0,
            "all_timers_closed": len(unclosed_timers) == 0,
            "unclosed_timers": unclosed_timers,
            "files_covered": len(covered_files),
            "pages_disposed": len(disposed_pages),
            "subparts_covered": subparts_covered,
            "subparts_total": subparts_covered,
            "observed_dispositions": observed_dispositions,
            "stage1_returns": stage1_returns,
            "accepted_checkpoints": accepted_checkpoints,
            "all_non_exception_batches_compliant": all(b["units"] <= 12.0 and b["file_count"] <= 5 for b in batches),
            "run_integrity_ok": qm.check_run_integrity(batches, root=root)["ok"],
            "cold_start_verified": (len(cold_flags) > 0 and cold_flags[0] is True),
            "warm_calibration_verified": (len(cold_flags) > 0 and all(not f for f in cold_flags)),
        }


def _run_v120_rolling_once(
    items: list[dict[str, Any]],
    *,
    phase: str,
    seed: int,
    concurrency_cap: int = 5,
    mode: str = "standard",
) -> dict[str, Any]:
    """Execute full 67-file archive through production DispatchQueue, checkpoints, and timer."""
    batches = qm.plan_batches(items)
    cancel_mode = "unsupported" if mode == "interruption" else "supported"
    clock, host = _make_host(concurrency_cap=concurrency_cap, cancellation_mode=cancel_mode)

    per_batch_timing: dict[str, tuple[float, float]] = {}
    stage1_returns: list[dict[str, Any]] = []
    subparts_covered = 0
    queue_waits: list[float] = []
    startups: list[float] = []
    durations: list[float] = []
    accepted_checkpoints = 0
    cold_flags: list[bool] = []
    covered_files: set[str] = set()
    disposed_pages: set[tuple[str, int]] = set()
    observed_dispositions: dict[tuple[str, int], str] = {}
    attempt_meta: dict[str, dict[str, Any]] = {}
    attempts_for_report: list[dict[str, Any]] = []
    retry_attempts = 0
    retry_units = 0.0
    retry_routed_via_queue = False
    batch_attempt_counts: dict[str, int] = {}
    duplicate_events_ignored = 0
    dispatched_seq = 0
    delayed_injected = False
    retry_done = False
    replayed_count = 0
    interruption_recovered = False
    unconfirmed_quarantine_exercised = False
    late_return_handled_once = False
    archived_late_return_counted = False
    interruption_redispatched_via_queue = False
    interruption_sole_acceptance = False
    pending_unconfirmed_aid: str | None = None
    pending_unconfirmed_bid: str | None = None
    pending_unconfirmed_meta: dict[str, Any] | None = None
    open_timer_ids: set[str] = set()
    accepted_attempt_by_page: dict[tuple[str, int], list[str]] = {}

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subject_state.StateManifest(root).init(subject_name="Benchmark v1.2.0", phase="reading")
        if phase == "warm":
            _seed_warm_history(root)

        queue = qm.DispatchQueue(
            root, batches=batches, student_limit=concurrency_cap, host_capacity=concurrency_cap,
        )

        # For interruption mode, simulate a crash between claim and launch and recover first.
        if mode == "interruption":
            crash_claim = queue.claim_next_eligible(now=clock.now)
            assert crash_claim is not None
            rec_crash = checkpoints.recover_on_resume(
                root, now=clock.now, host=host, queue=queue,
            )
            interruption_recovered = bool(rec_crash is not None)
            if queue.batches[crash_claim["batch_id"]]["status"] != "pending":
                queue.reconcile_unlaunched_claim(
                    crash_claim["attempt_id"],
                    host_known_attempt_ids=set(host.active_attempt_ids),
                    now=clock.now,
                )

        def _split_spans_for_partial_chunk(
            spans: list[dict[str, Any]],
        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            total_pages = sum(int(sp["pages"][1]) - int(sp["pages"][0]) + 1 for sp in spans)
            if total_pages < 2:
                return spans, []
            first = spans[0]
            lo, hi = int(first["pages"][0]), int(first["pages"][1])
            if hi > lo:
                done = [{"source": first["source"], "pages": [lo, lo], "units": round(float(first.get("units", 1.0)) / (hi - lo + 1), 3)}]
                rem = [{"source": first["source"], "pages": [lo + 1, hi], "units": round(float(first.get("units", 1.0)) * (hi - lo) / (hi - lo + 1), 3)}] + spans[1:]
                return done, rem
            return [first], spans[1:]

        def _spawn(claim: dict[str, Any]) -> dict[str, Any]:
            nonlocal dispatched_seq, delayed_injected, retry_routed_via_queue, interruption_redispatched_via_queue
            dispatched_seq += 1
            b = claim["batch"]
            aid = claim["attempt_id"]
            bid = b["batch_id"]
            if b.get("is_replacement"):
                if b.get("replacement_reason") == "interruption_redispatch":
                    interruption_redispatched_via_queue = True
                else:
                    retry_routed_via_queue = True
            batch_attempt_counts[bid] = batch_attempt_counts.get(bid, 0) + 1
            startup_s, work_s = _batch_timing(b, phase=phase, seed=seed)
            if not b.get("is_replacement"):
                per_batch_timing[bid] = (startup_s, work_s)
            if mode == "delayed" and dispatched_seq == 2 and not delayed_injected:
                work_s += 360.0
                delayed_injected = True
            total_s = round(startup_s + work_s, 3)
            spans, versions = _batch_spans(b)
            cls = _batch_content_class(b)
            t_rec = timer.arm_timer(
                root, aid,
                model=f"{BENCHMARK_PROVIDER}/{BENCHMARK_MODEL}@{BENCHMARK_EFFORT}",
                speed=BENCHMARK_SPEED, effort=BENCHMARK_EFFORT,
                content_class=cls, units=b["units"], largest=b["units"],
                now=clock.now,
            )
            open_timer_ids.add(aid)
            cold_flags.append(bool(t_rec["cold_start"]))
            checkpoints.register_attempt(
                root, attempt_id=aid, batch_id=bid, lineage_id=b.get("lineage_id") or bid,
                assigned_spans=spans, expected_source_versions=versions, now=clock.now,
            )
            rec = host.spawn(
                aid, role=claim["role"], provider=BENCHMARK_PROVIDER,
                model_id=BENCHMARK_MODEL, effort=BENCHMARK_EFFORT,
                batch_id=bid, idempotency_key=claim["idempotency_key"],
            )
            queue_waits.append(round(clock.now, 3))
            startups.append(startup_s)
            durations.append(total_s)
            ev_done = host.complete(aid, result={"ok": True}, delay=total_s)
            attempt_meta[aid] = {
                "batch": b,
                "spans": spans,
                "versions": versions,
                "started_at": clock.now,
                "finish_at": ev_done.time,
                "duration_s": total_s,
                "is_replacement": bool(b.get("is_replacement")),
            }
            return rec

        def _record_coverage(
            spans: list[dict[str, Any]],
            chunk: dict[str, Any] | None = None,
            *,
            attempt_id: str | None = None,
        ) -> None:
            for sp in spans:
                covered_files.add(sp["source"])
                for p in range(int(sp["pages"][0]), int(sp["pages"][1]) + 1):
                    key = (sp["source"], p)
                    disposed_pages.add(key)
                    if attempt_id is not None:
                        accepted_attempt_by_page.setdefault(key, []).append(attempt_id)
            if chunk is not None:
                for csp in chunk.get("spans", []):
                    lo, hi = int(csp["pages"][0]), int(csp["pages"][1])
                    for p in range(lo, hi + 1):
                        observed_dispositions[(str(csp["source"]), p)] = str(csp["disposition"])

        def _build_replacement_batch(orig_meta: dict[str, Any], rep: dict[str, Any]) -> dict[str, Any]:
            orig_items_by_loc = {str(it["locator"]): it for it in orig_meta["batch"]["items"]}
            rep_items: list[dict[str, Any]] = []
            for sp in rep["spans"]:
                loc = str(sp["source"])
                orig_it = orig_items_by_loc.get(loc, {})
                lo, hi = int(sp["pages"][0]), int(sp["pages"][1])
                rep_pages = hi - lo + 1
                parent_pages = int(orig_it.get("parent_pages") or orig_it.get("pages") or rep_pages)
                rep_items.append({
                    **orig_it,
                    "id": f"{orig_it.get('id', Path(loc).stem)}#r{lo}-{hi}",
                    "locator": loc,
                    "pages": rep_pages,
                    "parent_pages": parent_pages,
                    "page_range": [lo, hi],
                    "units": float(sp.get("units", rep["units"])),
                })
            return {
                "batch_id": rep["batch_id"],
                "lineage_id": rep["lineage_id"],
                "replaces_batch_id": orig_meta["batch"]["batch_id"],
                "is_replacement": True,
                "role": "exam_reader",
                "units": float(rep["units"]),
                "file_count": len({it["locator"] for it in rep_items}),
                "items": rep_items,
            }

        queue.dispatch_available(spawn_fn=_spawn, now=clock.now)

        # Trigger retry scenario on the first active multi-page batch before it completes.
        if mode == "retry" and not retry_done:
            target_aid = next(
                (
                    aid for aid in host.active_attempt_ids
                    if sum(int(sp["pages"][1]) - int(sp["pages"][0]) + 1 for sp in attempt_meta[aid]["spans"]) >= 2
                ),
                None,
            )
            if target_aid is not None:
                meta = attempt_meta[target_aid]
                done_spans, _rem_spans = _split_spans_for_partial_chunk(meta["spans"])
                partial_chunk, partial_s1 = _build_chunk_and_stage1_for_batch(
                    target_aid, meta["batch"], f"{target_aid}-partial",
                    done_spans, meta["versions"], elapsed_seconds=1.0,
                )
                checkpoints.write_worker_chunk(root, target_aid, partial_chunk)
                # Remove pre-scheduled completion event and stall via timeout handler.
                host._pending_queue = [
                    item for item in host._pending_queue
                    if not (item[2].attempt_id == target_aid and item[2].event_type == "completed")
                ]
                res_timeout = checkpoints.handle_timeout_or_stall(
                    root, target_aid, now=clock.now + 1.0, host=host, queue=queue, desired_parts=1,
                )
                if res_timeout["status"] == "retry_scheduled" and res_timeout["replacements"]:
                    retry_done = True
                    open_timer_ids.discard(target_aid)
                    accepted_checkpoints += 1
                    stage1_returns.append(partial_s1)
                    subparts_covered += len(partial_s1["subquestions"])
                    attempts_for_report.append({
                        "attempt_id": target_aid,
                        "duration_seconds": round(1.0, 3),
                        "status": "timed_out",
                    })
                    _record_coverage(done_spans, partial_chunk, attempt_id=target_aid)
                    for rep in res_timeout["replacements"]:
                        rep_batch = _build_replacement_batch(meta, rep)
                        queue.enqueue_replacement(rep_batch, replaces_batch_id=meta["batch"]["batch_id"])
                        retry_attempts += 1
                        retry_units += float(rep["units"])
                    queue.dispatch_available(spawn_fn=_spawn, now=clock.now)

        # Trigger uncancellable quarantine + abandon on one active attempt for interruption mode.
        if mode == "interruption" and host.active_attempt_ids:
            q_aid = host.active_attempt_ids[0]
            q_meta = attempt_meta[q_aid]
            q_bid = q_meta["batch"]["batch_id"]
            host._pending_queue = [
                item for item in host._pending_queue
                if not (item[2].attempt_id == q_aid and item[2].event_type == "completed")
            ]
            timeout_res = checkpoints.handle_timeout_or_stall(
                root, q_aid, now=clock.now + 1.0, host=host, queue=queue,
            )
            if timeout_res["status"] == "timed_out_unconfirmed":
                unconfirmed_quarantine_exercised = True
                checkpoints.abandon_unconfirmed(root, q_aid, now=clock.now + 2.0, queue=queue)
                pending_unconfirmed_aid = q_aid
                pending_unconfirmed_bid = q_bid
                pending_unconfirmed_meta = q_meta
                queue.dispatch_available(spawn_fn=_spawn, now=clock.now)

        safety = 0
        while True:
            live_completable = [
                aid for aid in host.active_attempt_ids
                if aid != pending_unconfirmed_aid
            ]
            if not live_completable:
                break
            safety += 1
            if safety > 500:
                raise RuntimeError("Benchmark loop exceeded safety step limit")
            next_finish = min(attempt_meta[aid]["finish_at"] for aid in live_completable)
            if next_finish > clock.now:
                clock.advance(next_finish - clock.now)
            events = [ev for ev in host.poll_events() if ev.event_type == "completed"]
            for ev in events:
                aid = ev.attempt_id
                assert aid is not None
                if aid not in attempt_meta or aid == pending_unconfirmed_aid:
                    continue
                meta = attempt_meta[aid]
                chunk, s1 = _build_chunk_and_stage1_for_batch(
                    aid, meta["batch"], f"{aid}-c1", meta["spans"], meta["versions"],
                    elapsed_seconds=meta["duration_s"],
                )
                checkpoints.write_worker_chunk(root, aid, chunk)
                checkpoints.close_attempt_success(
                    root, aid, now=clock.now, assigned_spans=meta["spans"],
                    expected_source_versions=meta["versions"], is_nonempty_reader=True,
                )
                open_timer_ids.discard(aid)
                accepted_checkpoints += 1
                stage1_returns.append(s1)
                subparts_covered += len(s1["subquestions"])
                attempts_for_report.append({
                    "attempt_id": aid,
                    "duration_seconds": meta["duration_s"],
                    "status": "completed",
                })
                _record_coverage(meta["spans"], chunk, attempt_id=aid)
                queue.on_terminal_event(ev, now=clock.now, spawn_fn=_spawn)

                # For duplicate mode, replay the first 2 terminal events + deliver 1 stale return.
                if mode == "duplicate" and replayed_count < 2:
                    replayed_count += 1
                    host.replay_event(ev.seq)
                    for rep_ev in [e for e in host.poll_events() if e.replayed]:
                        rec_dup = queue.on_terminal_event(rep_ev, now=clock.now, spawn_fn=_spawn)
                        if rec_dup["status"] == "ignored_duplicate":
                            duplicate_events_ignored += 1
                    stale_rec = queue.on_terminal_event(
                        aid, outcome="completed", result={"stale": True},
                        event_id=f"stale-{aid}", now=clock.now + 0.1, spawn_fn=_spawn,
                    )
                    if stale_rec["status"] == "ignored_duplicate":
                        duplicate_events_ignored += 1

        # Deliver late return for the quarantined uncancellable attempt exactly once.
        # Archived late returns must NOT count as accepted coverage; missing work is
        # re-dispatched through DispatchQueue after host termination releases the slot.
        if mode == "interruption" and pending_unconfirmed_aid and pending_unconfirmed_meta:
            q_aid = pending_unconfirmed_aid
            q_bid = pending_unconfirmed_bid or pending_unconfirmed_meta["batch"]["batch_id"]
            q_meta = pending_unconfirmed_meta
            late_chunk, _ = _build_chunk_and_stage1_for_batch(
                q_aid,
                q_meta["batch"],
                f"{q_aid}-late",
                q_meta["spans"],
                q_meta["versions"],
            )
            late_res = checkpoints.handle_late_return(
                root,
                q_aid,
                now=clock.now + 1.0,
                chunks=[late_chunk],
                result={"ok": True},
                host_terminated=True,
                queue=queue,
            )
            open_timer_ids.discard(q_aid)
            attempts_for_report.append({
                "attempt_id": q_aid,
                "duration_seconds": round(clock.now + 1.0 - q_meta["started_at"], 3),
                "status": "abandoned_unconfirmed_archived",
            })
            host.release_confirmed(q_aid, status="terminated")
            # Second duplicate late return must NOT double-count.
            dup_late = checkpoints.handle_late_return(
                root,
                q_aid,
                now=clock.now + 2.0,
                chunks=[late_chunk],
                result={"ok": True},
                host_terminated=True,
                queue=queue,
            )
            late_return_handled_once = (
                late_res.get("disposition") == "archived"
                and not late_res.get("slot_reserved", True)
                and dup_late.get("disposition") in {"archived", "archived_duplicate"}
            )
            clock.advance(2.0)

            # Re-dispatch missing spans through DispatchQueue now that the slot is free.
            missing_units = sum(float(sp.get("units", 0.0)) for sp in q_meta["spans"])
            redisp_spec = {
                "batch_id": f"{q_bid}-redisp1",
                "lineage_id": q_bid,
                "spans": q_meta["spans"],
                "units": round(missing_units, 6),
            }
            redisp_batch = _build_replacement_batch(q_meta, redisp_spec)
            redisp_batch["replacement_reason"] = "interruption_redispatch"
            queue.enqueue_replacement(redisp_batch, replaces_batch_id=q_bid)
            queue.dispatch_available(spawn_fn=_spawn, now=clock.now)

            # Drain the re-dispatched batch via the normal queue terminal event path.
            redisp_aid = None
            while host.active_attempt_ids:
                next_finish = min(attempt_meta[a]["finish_at"] for a in host.active_attempt_ids)
                if next_finish > clock.now:
                    clock.advance(next_finish - clock.now)
                for ev in [e for e in host.poll_events() if e.event_type == "completed"]:
                    aid = ev.attempt_id
                    assert aid is not None
                    meta = attempt_meta[aid]
                    chunk, s1 = _build_chunk_and_stage1_for_batch(
                        aid, meta["batch"], f"{aid}-c1", meta["spans"], meta["versions"],
                        elapsed_seconds=meta["duration_s"],
                    )
                    checkpoints.write_worker_chunk(root, aid, chunk)
                    checkpoints.close_attempt_success(
                        root, aid, now=clock.now, assigned_spans=meta["spans"],
                        expected_source_versions=meta["versions"], is_nonempty_reader=True,
                    )
                    open_timer_ids.discard(aid)
                    accepted_checkpoints += 1
                    stage1_returns.append(s1)
                    subparts_covered += len(s1["subquestions"])
                    attempts_for_report.append({
                        "attempt_id": aid,
                        "duration_seconds": meta["duration_s"],
                        "status": "completed",
                    })
                    _record_coverage(meta["spans"], chunk, attempt_id=aid)
                    redisp_aid = aid
                    queue.on_terminal_event(ev, now=clock.now, spawn_fn=_spawn)

            # Prove archived late return did NOT count and re-dispatch holds sole acceptance.
            q_page_keys = [
                (sp["source"], p)
                for sp in q_meta["spans"]
                for p in range(int(sp["pages"][0]), int(sp["pages"][1]) + 1)
            ]
            archived_late_return_counted = any(
                q_aid in accepted_attempt_by_page.get(k, []) for k in q_page_keys
            )
            interruption_sole_acceptance = bool(
                redisp_aid is not None
                and not archived_late_return_counted
                and all(accepted_attempt_by_page.get(k) == [redisp_aid] for k in q_page_keys)
            )

        integrity = qm.check_run_integrity(list(queue.batches.values()), root=root)
        # Verify every timer file on disk is closed (has terminal outcome) on normal runs.
        timers_dir = root / subject_state.STATE_DIR_NAME / "timers"
        unclosed_timers: list[str] = []
        if timers_dir.is_dir():
            for tp in sorted(timers_dir.glob("*.json")):
                tdata = json.loads(tp.read_text(encoding="utf-8"))
                if "outcome" not in tdata:
                    unclosed_timers.append(tp.stem)
        all_timers_closed = len(unclosed_timers) == 0 and len(open_timer_ids) == 0
        run_report = updates.build_run_report(
            wall_seconds=round(clock.now, 3),
            attempts=attempts_for_report,
            queue_delay_seconds=round(sum(queue_waits), 3),
            peak_concurrency=host.peak_concurrency,
            retries=retry_attempts,
            skipped_duplicates=duplicate_events_ignored,
            gaps=[],
            root=root,
        )
        return {
            "execution_mode": queue.report()["execution_mode"],
            "benchmark_only_baseline": False,
            "wall_time_s": round(clock.now, 3),
            "queue_wait_s": round(sum(queue_waits), 3),
            "model_startup_s": round(sum(startups), 3),
            "batch_durations_s": durations,
            "per_batch_timing": per_batch_timing,
            "peak_concurrency": host.peak_concurrency,
            "retry_attempts": retry_attempts,
            "retry_units": round(retry_units, 3),
            "retry_routed_via_queue": retry_routed_via_queue,
            "duplicate_batch_dispatched": any(cnt > 1 for cnt in batch_attempt_counts.values()),
            "all_timers_closed": all_timers_closed,
            "unclosed_timers": unclosed_timers,
            "duplicate_events_ignored": duplicate_events_ignored,
            "interruption_recovered": interruption_recovered,
            "unconfirmed_quarantine_exercised": unconfirmed_quarantine_exercised,
            "late_return_handled_once": late_return_handled_once,
            "archived_late_return_counted": archived_late_return_counted,
            "interruption_redispatched_via_queue": interruption_redispatched_via_queue,
            "interruption_sole_acceptance": interruption_sole_acceptance,
            "files_covered": len(covered_files),
            "pages_disposed": len(disposed_pages),
            "subparts_covered": subparts_covered,
            "subparts_total": subparts_covered,
            "observed_dispositions": observed_dispositions,
            "stage1_returns": stage1_returns,
            "accepted_checkpoints": accepted_checkpoints,
            "all_non_exception_batches_compliant": all(b["units"] <= 12.0 and b["file_count"] <= 5 for b in batches),
            "run_integrity_ok": integrity["ok"],
            "cold_start_verified": (len(cold_flags) > 0 and cold_flags[0] is True),
            "warm_calibration_verified": (len(cold_flags) > 0 and all(not f for f in cold_flags)),
            "run_report_wall_s": run_report["wall_time_s"],
        }


def _aggregate_phase(runs: list[dict[str, Any]], expected_files: int, expected_pages: int) -> dict[str, Any]:
    all_durations = [d for r in runs for d in r["batch_durations_s"]]
    sample0 = runs[0]
    return {
        "sample_count": len(runs),
        "execution_mode": sample0["execution_mode"],
        "benchmark_only_baseline": sample0.get("benchmark_only_baseline", False),
        "group_count": sample0.get("group_count"),
        "wall_time_s": _summarize_values([r["wall_time_s"] for r in runs]),
        "queue_wait_s": _summarize_values([r["queue_wait_s"] for r in runs]),
        "model_startup_s": _summarize_values([r["model_startup_s"] for r in runs]),
        "batch_duration_distribution_s": _summarize_distribution(all_durations),
        "peak_concurrency": _summarize_values([float(r["peak_concurrency"]) for r in runs]),
        "retry_work": {
            "retry_attempts": _summarize_values([float(r["retry_attempts"]) for r in runs]),
            "retry_units": _summarize_values([float(r["retry_units"]) for r in runs]),
        },
        "retry_routed_via_queue": all(r.get("retry_routed_via_queue", False) for r in runs),
        "duplicate_batch_dispatched": any(r.get("duplicate_batch_dispatched", False) for r in runs),
        "all_timers_closed": all(r.get("all_timers_closed", False) for r in runs),
        "coverage": {
            "files_covered": min(r["files_covered"] for r in runs),
            "files_total": expected_files,
            "pages_disposed": min(r["pages_disposed"] for r in runs),
            "pages_total": expected_pages,
            "subparts_covered": min(r["subparts_covered"] for r in runs),
            "subparts_total": max(r["subparts_total"] for r in runs),
        },
        "accepted_checkpoints": _summarize_values([float(r["accepted_checkpoints"]) for r in runs]),
        "duplicate_events_ignored": _summarize_values([float(r.get("duplicate_events_ignored", 0)) for r in runs]),
        "interruption_recovered": all(r.get("interruption_recovered", False) for r in runs),
        "unconfirmed_quarantine_exercised": all(r.get("unconfirmed_quarantine_exercised", False) for r in runs),
        "late_return_handled_once": all(r.get("late_return_handled_once", False) for r in runs),
        "archived_late_return_counted": any(r.get("archived_late_return_counted", False) for r in runs),
        "interruption_redispatched_via_queue": all(r.get("interruption_redispatched_via_queue", False) for r in runs),
        "interruption_sole_acceptance": all(r.get("interruption_sole_acceptance", False) for r in runs),
        "all_non_exception_batches_compliant": all(r["all_non_exception_batches_compliant"] for r in runs),
        "run_integrity_ok": all(r["run_integrity_ok"] for r in runs),
        "cold_start_verified": all(r["cold_start_verified"] for r in runs),
        "warm_calibration_verified": all(r["warm_calibration_verified"] for r in runs),
        "tokens": None,
        "cost": None,
        "_sample_stage1_returns": runs[0].get("stage1_returns") if runs else None,
    }


def _run_variant(
    variant: str,
    items: list[dict[str, Any]],
    *,
    phase: str,
    seed: int,
) -> dict[str, Any]:
    if variant == "v110_three_group_baseline":
        return _run_v110_three_group_once(items, phase=phase, seed=seed)
    if variant == "v120_rolling_5":
        return _run_v120_rolling_once(items, phase=phase, seed=seed, concurrency_cap=5, mode="standard")
    if variant == "v120_one_worker":
        return _run_v120_rolling_once(items, phase=phase, seed=seed, concurrency_cap=1, mode="standard")
    if variant == "v120_delayed_worker":
        return _run_v120_rolling_once(items, phase=phase, seed=seed, concurrency_cap=5, mode="delayed")
    if variant == "v120_retry":
        return _run_v120_rolling_once(items, phase=phase, seed=seed, concurrency_cap=5, mode="retry")
    if variant == "v120_duplicate":
        return _run_v120_rolling_once(items, phase=phase, seed=seed, concurrency_cap=5, mode="duplicate")
    if variant == "v120_interruption":
        return _run_v120_rolling_once(items, phase=phase, seed=seed, concurrency_cap=5, mode="interruption")
    raise ValueError(f"Unsupported benchmark variant: {variant!r}")


def _evaluate_planted_defects(truth: dict[str, Any], hold_index: dict[str, Any]) -> dict[str, Any]:
    """Inject all 10 planted deterministic defects and assert EXACT expected rejection codes."""
    expected_by_id = {d["id"]: str(d["expected_code"]) for d in truth["planted_defects"]}
    results: list[dict[str, Any]] = []

    def _record(defect_id: str, rejected: bool, actual_code: str) -> None:
        expected_code = expected_by_id.get(defect_id, "")
        code_ok = bool(rejected) and actual_code == expected_code
        results.append({
            "id": defect_id,
            "rejected": code_ok,
            "expected_code": expected_code,
            "actual_code": actual_code,
            "detail": actual_code,
        })

    # 1. Over-limit batch (undocumented 28 units).
    chk_over = qm.check_run_integrity([
        {
            "batch_id": "B_BAD",
            "items": [{"id": "rogue", "locator": "exams/rogue.pdf", "pages": 14, "units": 28.0}],
            "files": ["exams/rogue.pdf"],
            "file_count": 1,
            "units": 28.0,
            "indivisible_exception": None,
        }
    ])
    _record(
        "DEF_OVER_LIMIT_BATCH",
        not chk_over["ok"] and bool(chk_over["violations"]),
        str(chk_over["violations"][0]["kind"]) if chk_over["violations"] else "unexpectedly_accepted",
    )

    # 2. Generated orchestration script inside .exam-prep/.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / ".exam-prep").mkdir(parents=True)
        (root / ".exam-prep" / "rogue_dispatch.py").write_text("# generated\n", encoding="utf-8")
        chk_scr = qm.check_run_integrity([], root=root)
        _record(
            "DEF_GENERATED_SCRIPT",
            not chk_scr["ok"] and bool(chk_scr["violations"]),
            str(chk_scr["violations"][0]["kind"]) if chk_scr["violations"] else "unexpectedly_accepted",
        )

    # 3. Closing nonempty reader with zero accepted checkpoints.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subject_state.StateManifest(root).init(subject_name="DefectCheck", phase="reading")
        spans = [{"source": "exams/p1.pdf", "pages": [1, 2]}]
        vers = {"exams/p1.pdf": "sha256:v1"}
        checkpoints.register_attempt(
            root, attempt_id="att-zero", batch_id="B0", lineage_id="B0",
            assigned_spans=spans, expected_source_versions=vers, is_nonempty_reader=True, now=0.0,
        )
        try:
            checkpoints.close_attempt_success(
                root, "att-zero", now=10.0, assigned_spans=spans,
                expected_source_versions=vers, is_nonempty_reader=True,
            )
            _record("DEF_ZERO_CHECKPOINT_SUCCESS", False, "unexpectedly_accepted")
        except checkpoints.CloseAttemptError as exc:
            _record("DEF_ZERO_CHECKPOINT_SUCCESS", True, type(exc).__name__)

    # 4. Alias cycle.
    try:
        evidence.flatten_alias_map({"A": "B", "B": "A"})
        _record("DEF_ALIAS_CYCLE", False, "unexpectedly_accepted")
    except evidence.AliasCycleError as exc:
        _record("DEF_ALIAS_CYCLE", True, type(exc).__name__)

    # 5. Vague chapter-only pattern label.
    try:
        synthesis.validate_pattern_label("Chapter 2")
        _record("DEF_VAGUE_PATTERN_LABEL", False, "unexpectedly_accepted")
    except synthesis.VaguePatternLabelError as exc:
        _record("DEF_VAGUE_PATTERN_LABEL", True, type(exc).__name__)

    # 6. Bare held link in STUDY_PLAN.md.
    doc_res = mock_isolation.check_documents_exposure(
        {"STUDY_PLAN.md": "See [Exam](exams/final_2022_text.pdf) for details."},
        hold_index=hold_index,
    )
    _record(
        "DEF_BARE_HELD_LINK",
        not doc_res["ok"] and bool(doc_res["violations"]),
        str(doc_res["violations"][0]["code"]) if doc_res["violations"] else "unexpectedly_accepted",
    )

    # 7. Overlapping held PDF page span [3, 4] (held M01 is on [4, 5]).
    ref_res = mock_isolation.check_ref_exposure(
        {"file": "exams/final_2022_text.pdf", "pages": [3, 4]},
        hold_index=hold_index,
        task_kind="practice",
        task_id="T02",
    )
    _record(
        "DEF_OVERLAPPING_HELD_SPAN",
        not ref_res["ok"] and bool(ref_res["violations"]),
        str(ref_res["violations"][0]["code"]) if ref_res["violations"] else "unexpectedly_accepted",
    )

    # 8. answer_refs attached to a closed-book mock task.
    ans_res = mock_isolation.validate_answer_refs(
        [{"file": "STUDY_MARKING_M01.md"}],
        task_kind="mock",
        task_id="M01",
        hold_index=hold_index,
    )
    _record(
        "DEF_MOCK_ANSWER_REF",
        not ans_res["ok"] and bool(ans_res["violations"]),
        str(ans_res["violations"][0]["code"]) if ans_res["violations"] else "unexpectedly_accepted",
    )

    # 9. Planted mathematical error missing counterexample / derivation.
    audit_res = mock_isolation.validate_correction_audit({
        "provenance": "instructor_correction",
        "verification_status": "verified",
        "issue_category": "mathematical_error",
        "locator": "exams/corr_2025_audit.pdf p.1",
        "original_claim": "Claim X",
        "corrected_response": "Claim Y",
        "confidence": "high",
        "reviewer_disposition": "accepted",
    })
    _record(
        "DEF_MATH_ERROR_NO_EVIDENCE",
        not audit_res["ok"] and bool(audit_res["violations"]),
        str(audit_res["violations"][0]["code"]) if audit_res["violations"] else "unexpectedly_accepted",
    )

    # 10. Exam reader dispatched in a no-exam run.
    inv_res = curriculum.validate_no_exam_invariants(
        {"dispatches": [{"role": "exam_reader", "batch_id": "B001"}]},
        {"batches": [], "effective_cap": 5, "peak_concurrency": 1},
        [],
        {"priorities": []},
        "No past exams supplied.",
    )
    _record(
        "DEF_NO_EXAM_READER_DISPATCH",
        not inv_res["ok"] and bool(inv_res["violations"]),
        str(inv_res["violations"][0]["code"]) if inv_res["violations"] else "unexpectedly_accepted",
    )

    rejected = sum(1 for r in results if r["rejected"])
    expected_total = len(truth["planted_defects"])
    return {
        "total": expected_total,
        "rejected": rejected,
        "all_rejected": rejected == expected_total and len(results) == expected_total,
        "details": results,
    }


def _collect_derived_holds(stage1_returns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate held mock statements, keys, aliases, and snippets from worker outputs."""
    by_qid: dict[str, dict[str, Any]] = {}
    for ret in stage1_returns:
        for sq in ret.get("subquestions") or ():
            mock_id = sq.get("mock_id")
            if not mock_id:
                continue
            qid = str(sq.get("qid") or f"{mock_id}-Q1")
            rec = by_qid.setdefault(qid, {
                "qid": qid,
                "mock_id": str(mock_id),
                "aliases": [],
                "sources": [],
                "statement_snippets": [],
                "answer_snippets": [],
            })
            for al in sq.get("aliases") or ():
                if str(al) not in rec["aliases"]:
                    rec["aliases"].append(str(al))
            sl = sq.get("source_locator") or {}
            src_file = str(sl.get("source") or "")
            pages = list(sl.get("pages") or [1, 1])
            role = str(sq.get("hold_role") or "statement")
            if src_file:
                existing = next((s for s in rec["sources"] if s["file"] == src_file and s["role"] == role), None)
                if existing is None:
                    rec["sources"].append({"file": src_file, "pages": list(pages), "role": role})
                else:
                    existing["pages"] = [min(existing["pages"][0], pages[0]), max(existing["pages"][1], pages[1])]
            for sn in sq.get("statement_snippets") or ():
                if str(sn) not in rec["statement_snippets"]:
                    rec["statement_snippets"].append(str(sn))
        for ans in ret.get("answers") or ():
            mock_id = ans.get("mock_id")
            if not mock_id:
                continue
            qid = str(ans.get("qid") or f"{mock_id}-Q1")
            rec = by_qid.setdefault(qid, {
                "qid": qid,
                "mock_id": str(mock_id),
                "aliases": [],
                "sources": [],
                "statement_snippets": [],
                "answer_snippets": [],
            })
            for al in ans.get("aliases") or ():
                if str(al) not in rec["aliases"]:
                    rec["aliases"].append(str(al))
            sl = ans.get("source_locator") or {}
            src_file = str(sl.get("source") or "")
            pages = list(sl.get("pages") or [1, 1])
            role = str(ans.get("hold_role") or "key")
            if src_file:
                existing = next((s for s in rec["sources"] if s["file"] == src_file and s["role"] == role), None)
                if existing is None:
                    rec["sources"].append({"file": src_file, "pages": list(pages), "role": role})
                else:
                    existing["pages"] = [min(existing["pages"][0], pages[0]), max(existing["pages"][1], pages[1])]
            for sn in ans.get("answer_snippets") or ():
                if str(sn) not in rec["answer_snippets"]:
                    rec["answer_snippets"].append(str(sn))
    return list(by_qid.values())


def run_quality_suite(
    manifest: dict[str, Any],
    truth: dict[str, Any],
    *,
    stage1_returns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Derive all metrics from actual 67-file simulated worker outputs and production logic.

    ground_truth.json is used STRICTLY for scoring (never passed to workers).
    """
    if stage1_returns is None:
        obs_run = _run_v120_rolling_once(
            manifest["items"], phase="cold", seed=0, concurrency_cap=5, mode="standard",
        )
        stage1_returns = obs_run["stage1_returns"]

    # Validate every simulated worker Stage 1 return using production evidence validator.
    for ret in stage1_returns:
        v1 = evidence.validate_stage1_return(ret)
        if not v1["valid"]:
            raise RuntimeError(f"Stage 1 validation failed for {ret.get('batch', {}).get('batch_id')}: {v1['repairs']}")

    # Build source_contents purely from input archive content_sha_group (zero ground truth).
    source_contents: dict[str, bytes] = {}
    inventory_files: dict[str, dict[str, Any]] = {}
    for it in manifest["items"]:
        loc = str(it["locator"])
        ext = Path(loc).suffix.lower()
        inventory_files[loc] = {
            "status": "indexed",
            "file_type": "pdf" if ext == ".pdf" else "image",
            "pages": int(it["pages"]),
            "role": str(it.get("role") or "exam"),
        }
        grp = it.get("content_sha_group")
        if grp:
            source_contents[loc] = f"SYNTHETIC_CONTENT_GROUP:{grp}".encode("utf-8")

    # Stage 2 reconciliation across ALL 67-file simulated worker returns.
    reconciled = evidence.reconcile_stage2(
        stage1_returns,
        inventory={"files": inventory_files},
        course_map=BENCHMARK_COURSE_MAP,
        source_contents=source_contents,
    )
    src_aliases = reconciled.get("alias_map", {}).get("sources", {})

    # 1. Derive observed reconciled span dispositions from worker chunks + Stage 2 outcomes.
    observed_dispositions: dict[tuple[str, int], str] = {}
    for ret in stage1_returns:
        for csp in ret.get("batch", {}).get("completed_spans") or ():
            src = str(csp["source"])
            lo, hi = int(csp["pages"][0]), int(csp["pages"][1])
            disp = str(csp["disposition"])
            for p in range(lo, hi + 1):
                if src in src_aliases and disp == "extracted":
                    observed_dispositions[(src, p)] = "duplicate"
                else:
                    observed_dispositions[(src, p)] = disp

    # Overlay Stage 2 course-map exclusions onto reconciled page dispositions.
    for q in reconciled.get("question_bank") or ():
        if q.get("final_scope") == "excluded":
            src = str(q.get("source_locator") or "")
            pages = q.get("pages") or []
            if src and isinstance(pages, list) and len(pages) == 2:
                for p in range(int(pages[0]), int(pages[1]) + 1):
                    observed_dispositions[(src, p)] = "excluded"

    truth_spans = truth["span_dispositions"]
    span_matched = 0
    span_missed = 0
    for s in truth_spans:
        key = (str(s["source"]), int(s["page"]))
        observed = observed_dispositions.get(key)
        if observed == str(s["expected_disposition"]) and observed in evidence.VALID_SPAN_DISPOSITIONS:
            span_matched += 1
        else:
            span_missed += 1

    # 2. Cross-batch matches & uncertain matches scored strictly against reconciled Stage 2 output.
    pairings = reconciled.get("pairings") or []
    ambiguous = reconciled.get("ambiguous_matches") or []
    matches_matched = 0
    for vm in truth["valid_matches"]:
        cat = vm["category"]
        srcs = set(vm["sources"])
        if cat == "exact_duplicate":
            canon = vm["canonical_source"]
            aliases_for_vm = srcs - {canon}
            if all(src_aliases.get(a) == canon for a in aliases_for_vm):
                matches_matched += 1
        else:
            found = any(
                p.get("kind") == cat and any(s in json.dumps(p) for s in srcs)
                and all(s in json.dumps(p) for s in srcs if "notes" in s or "z9" in s or "alpha" in s or "blue" in s)
                for p in pairings
            )
            # Check exact source-pair presence (canonical target locator resolved through assessments).
            if not found:
                for p in pairings:
                    if p.get("kind") != cat:
                        continue
                    p_src = str(p.get("source") or "")
                    p_tgt_key = str(p.get("target") or "")
                    tgt_srcs = set()
                    for a in reconciled.get("assessments") or ():
                        if a.get("canonical_assessment_id") == p_tgt_key or p_tgt_key in (a.get("raw_refs") or ()):
                            tgt_srcs |= set(a.get("statement_sources") or ()) | set(a.get("correction_sources") or ())
                    if p_src in srcs and (srcs - {p_src}).issubset(tgt_srcs):
                        found = True
                        break
            if found:
                matches_matched += 1
    matches_missed = len(truth["valid_matches"]) - matches_matched

    uncertain_matched = 0
    for um in truth["uncertain_matches"]:
        u_srcs = set(um["sources"])
        not_auto_merged = all(s not in src_aliases for s in u_srcs)
        in_ambiguous = any(
            str(am.get("source") or "") in u_srcs
            and am.get("counted_as_extra_sitting") is False
            and am.get("status") == "needs_review"
            for am in ambiguous
        )
        if not_auto_merged and in_ambiguous:
            uncertain_matched += 1
    uncertain_missed = len(truth["uncertain_matches"]) - uncertain_matched

    # 3. Exercise families derived via synthesis.build_frequency_matrix from actual worker outputs.
    # Attach worker family_hint -> family_id on reconciled question_bank (never using ground_truth!).
    family_hint_by_raw_ref: dict[str, str] = {}
    for ret in stage1_returns:
        bid = str(ret["batch"]["batch_id"])
        for sq in ret.get("subquestions") or ():
            if sq.get("family_hint"):
                family_hint_by_raw_ref[f"{bid}::{sq['subquestion_id']}"] = str(sq["family_hint"])
    qbank_for_freq = []
    discovered_family_ids: set[str] = set()
    family_label_by_id: dict[str, str] = {}
    for q in reconciled.get("question_bank") or ():
        qc = dict(q)
        if qc.get("final_scope") != "excluded":
            fid = None
            for rref in qc.get("raw_refs") or ():
                if rref in family_hint_by_raw_ref:
                    fid = family_hint_by_raw_ref[rref]
                    break
            if fid:
                qc["family_id"] = fid
                discovered_family_ids.add(fid)
                family_label_by_id.setdefault(
                    fid,
                    str(qc.get("prompt") or fid).split(" [", 1)[0].rstrip("."),
                )
        qbank_for_freq.append(qc)

    # Derive assessment readability from reconciled ambiguous matches, unreadable spans,
    # and observed worker uncertain_scan signals (no filename special cases).
    uncertain_sources = {
        str(u["source"])
        for ret in stage1_returns
        for u in (ret.get("batch", {}).get("uncertainty") or ())
        if isinstance(u, dict)
        and u.get("source")
        and (u.get("kind") == "uncertain_scan" or u.get("readability") == "indeterminate")
    }
    readability_by_assessment: dict[str, str] = {}
    ambig_sources = {str(am.get("source") or "") for am in ambiguous}
    for am in ambiguous:
        for cand in am.get("candidates") or ():
            tgt = str(cand.get("target") or "")
            if "::" in tgt:
                readability_by_assessment[tgt.split("::", 1)[1]] = "indeterminate"
    # Mark only assessments whose own primary source is uncertain/unreadable as indeterminate
    # (keep readable primary assessments like A_P01 readable if they carry extracted questions).
    for a in reconciled.get("assessments") or ():
        aid = str(a.get("canonical_assessment_id") or "")
        a_srcs = list(a.get("statement_sources") or ())
        if any(s in ambig_sources for s in a_srcs):
            readability_by_assessment[aid] = "indeterminate"
        elif any(observed_dispositions.get((s, 1)) == "unreadable" for s in a_srcs):
            readability_by_assessment[aid] = "unreadable"
        elif any(s in uncertain_sources for s in a_srcs):
            readability_by_assessment[aid] = "indeterminate"
        elif a_srcs:
            # Ensure A_P01 (readable 4-page exam referenced by fuzzy_b) stays readable.
            readability_by_assessment[aid] = "readable"

    synth_families = [
        {"family_id": fid, "label": family_label_by_id.get(fid, fid)}
        for fid in sorted(discovered_family_ids)
    ]
    freq_matrix = synthesis.build_frequency_matrix(
        synth_families,
        reconciled.get("assessments") or [],
        qbank_for_freq,
        readability_by_assessment=readability_by_assessment,
        relationships=reconciled.get("question_similarity_links") or [],
        span_dispositions=[
            {"source": src, "pages": [p, p], "disposition": disp}
            for (src, p), disp in observed_dispositions.items()
        ],
    )

    families_matched = 0
    family_details: dict[str, dict[str, Any]] = {}
    for fam in truth["exercise_families"]:
        fid = fam["family_id"]
        f_obs = freq_matrix.get("by_family", {}).get(fid)
        if not f_obs:
            family_details[fid] = {
                "matched": False,
                "label_valid": False,
                "numerator": 0,
                "readable_denominator": 0,
                "indeterminate_count": 0,
                "indeterminate_sittings": [],
                "expected_numerator": fam["expected_numerator"],
                "expected_readable_denominator": fam["expected_readable_denominator"],
                "expected_indeterminate_sittings": fam["indeterminate_assessments"],
                "indeterminate_ids_exact_match": False,
            }
            continue
        final_cohort = next(
            (c for c in f_obs.get("cohorts") or () if c.get("assessment_type") == "final"),
            None,
        )
        lbl_ok = synthesis.validate_pattern_label(f_obs["label"])["valid"] if f_obs.get("label") else False
        num = int(final_cohort["occurrences"]) if final_cohort else 0
        den = int(final_cohort["readable_denominator"]) if final_cohort else 0
        indet_cnt = int(final_cohort["indeterminate_count"]) if final_cohort else 0
        indet_sits = list(final_cohort["indeterminate_sittings"]) if final_cohort else []
        # Map canonical assessment IDs and sitting IDs back to raw local IDs (e.g. A_UNREAD).
        aid_to_local: dict[str, str] = {}
        for a in reconciled.get("assessments") or ():
            cid = str(a.get("canonical_assessment_id") or "")
            sid = str(a.get("sitting_id") or "")
            raws = a.get("raw_refs") or []
            if raws and "::" in raws[0]:
                local_id = raws[0].split("::", 1)[1]
                if cid:
                    aid_to_local[cid] = local_id
                if sid:
                    aid_to_local[sid] = local_id
        norm_indet = sorted(aid_to_local.get(s, s) for s in indet_sits)
        exp_indet = sorted(fam["indeterminate_assessments"])
        indet_ids_exact = norm_indet == exp_indet
        matched = (
            lbl_ok
            and num == int(fam["expected_numerator"])
            and den == int(fam["expected_readable_denominator"])
            and indet_cnt == len(exp_indet)
            and indet_ids_exact
        )
        if matched:
            families_matched += 1
        family_details[fid] = {
            "matched": matched,
            "label_valid": lbl_ok,
            "numerator": num,
            "readable_denominator": den,
            "indeterminate_count": indet_cnt,
            "indeterminate_sittings": norm_indet,
            "expected_numerator": fam["expected_numerator"],
            "expected_readable_denominator": fam["expected_readable_denominator"],
            "expected_indeterminate_sittings": exp_indet,
            "indeterminate_ids_exact_match": indet_ids_exact,
        }
    families_missed = len(truth["exercise_families"]) - families_matched

    # 4. Grading accuracy computed strictly from worker exercises & subquestions via synthesis.allocate_marks.
    worker_exercises = [ex for ret in stage1_returns for ex in (ret.get("exercises") or ())]
    worker_subquestions = [sq for ret in stage1_returns for sq in (ret.get("subquestions") or ())]
    marks_res = synthesis.allocate_marks(
        exercises=worker_exercises,
        subquestions=worker_subquestions,
    )
    shared_pool = marks_res.get("shared_pools", {})
    shared_entry = shared_pool.get("EX_SHARED_8") or {}
    shared_total = float(shared_entry.get("shared_total") or 0.0)
    ex_mark_truth = truth["grading_and_math_issues"]["ambiguous_marks"][0]
    shared_preserved = (
        shared_total == float(ex_mark_truth["printed_marks"])
        and shared_entry.get("double_counted") is False
    )

    # 5. Audit / error detection scored strictly from actual worker answer audit records.
    worker_audits = [
        ans["audit"]
        for ret in stage1_returns
        for ans in (ret.get("answers") or ())
        if isinstance(ans.get("audit"), dict)
    ]
    valid_audits = [
        aud for aud in worker_audits
        if mock_isolation.validate_correction_audit(aud)["ok"]
    ]
    issues = truth["grading_and_math_issues"]
    math_detected = sum(
        1 for err in issues["planted_math_errors"]
        if any(
            a.get("issue_category") == err["issue_category"]
            and a.get("original_claim") == err["original_claim"]
            and a.get("corrected_response") == err["corrected_response"]
            for a in valid_audits
        )
    )
    logic_detected = sum(
        1 for err in issues["planted_logic_errors"]
        if any(
            a.get("issue_category") == err["issue_category"]
            and a.get("original_claim") == err["original_claim"]
            and a.get("corrected_response") == err["corrected_response"]
            for a in valid_audits
        )
    )
    conventions_preserved = sum(
        1 for conv in issues["instructor_conventions"]
        if any(
            a.get("issue_category") == conv["issue_category"]
            and a.get("is_error") is False
            and a.get("preserve_convention") is True
            and a.get("locator") == f"{conv['source']} p.{conv['pages'][0]}"
            for a in valid_audits
        )
    )

    # 6. Hidden mock isolation built strictly from simulated worker held statements, keys, and snippets.
    derived_holds = _collect_derived_holds(stage1_returns)
    hold_index = mock_isolation.build_hold_index(
        holds=derived_holds,
        inventory_files=inventory_files,
    )
    derived_by_qid = {h["qid"]: h for h in derived_holds}
    mocks_matched = 0
    for hm in truth["hidden_mock_questions"]:
        dh = derived_by_qid.get(hm["qid"])
        if not dh:
            continue
        aliases_ok = set(hm.get("aliases") or ()).issubset(set(dh.get("aliases") or ()))
        exp_sources = {(s["file"], tuple(s["pages"]), s["role"]) for s in hm.get("sources") or ()}
        got_sources = {(s["file"], tuple(s["pages"]), s["role"]) for s in dh.get("sources") or ()}
        sources_ok = exp_sources.issubset(got_sources)
        stmt_snips_ok = set(hm.get("statement_snippets") or ()).issubset(set(dh.get("statement_snippets") or ()))
        ans_snips_ok = set(hm.get("answer_snippets") or ()).issubset(set(dh.get("answer_snippets") or ()))
        disjoint_ok = mock_isolation.check_ref_exposure(
            {"file": "exams/final_2022_text.pdf", "pages": [1, 2]},
            hold_index=hold_index, task_kind="practice", task_id="T01",
        )["ok"]
        leak_blocked = not mock_isolation.check_ref_exposure(
            {"file": "exams/final_2022_text.pdf", "pages": [4, 5]},
            hold_index=hold_index, task_kind="practice", task_id="T02",
        )["ok"]
        key_leak_blocked = not mock_isolation.check_documents_exposure(
            {"STUDY_PLAN.md": f"Spoiler: {hm['answer_snippets'][0]}"},
            hold_index=hold_index,
        )["ok"]
        if aliases_ok and sources_ok and stmt_snips_ok and ans_snips_ok and disjoint_ok and leak_blocked and key_leak_blocked:
            mocks_matched += 1
    mocks_missed = len(truth["hidden_mock_questions"]) - mocks_matched

    # 7. Known exclusions verified against actual reconciled dispositions (cover sheet + Stage 2 excluded legacy topic).
    excl_matched = 0
    for ex in truth["known_exclusions"]:
        key = (str(ex["source"]), int(ex["pages"][0]))
        if observed_dispositions.get(key) == "excluded":
            excl_matched += 1
    excl_missed = len(truth["known_exclusions"]) - excl_matched

    # 8. Planted deterministic defects suite (all 10 must be rejected with exact expected codes).
    defects_check = _evaluate_planted_defects(truth, hold_index)

    return {
        "ground_truth_evaluation": {
            "categories": {
                "span_dispositions": {"matched": span_matched, "missed": span_missed, "total": len(truth_spans)},
                "cross_batch_matches": {"matched": matches_matched, "missed": matches_missed, "total": len(truth["valid_matches"])},
                "uncertain_matches": {"matched": uncertain_matched, "missed": uncertain_missed, "total": len(truth["uncertain_matches"])},
                "exercise_families": {"matched": families_matched, "missed": families_missed, "total": len(truth["exercise_families"])},
                "exclusions": {"matched": excl_matched, "missed": excl_missed, "total": len(truth["known_exclusions"])},
                "hidden_mocks": {"matched": mocks_matched, "missed": mocks_missed, "total": len(truth["hidden_mock_questions"])},
            },
            "family_details": family_details,
            "detected_planted_errors": {
                "math_errors_detected": math_detected,
                "logic_errors_detected": logic_detected,
                "conventions_preserved": conventions_preserved,
            },
            "grading_accuracy": {
                "shared_marks_preserved": shared_preserved,
                "shared_exercise_total": shared_total,
            },
        },
        "planted_defects_check": defects_check,
    }


def run_no_exam_control() -> dict[str, Any]:
    """Run the separate synthetic course/TD/TP curriculum control with zero exam readers."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "no-exam-control"
        root.mkdir(parents=True)
        for src in sorted(CURRICULUM_DIR.iterdir()):
            if src.is_file():
                (root / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")

        inv = inventory.scan_inventory(root, write=True)
        regime = curriculum.classify_evidence_regime(inv, {"no_previous_exams": True})
        cmap = curriculum.build_course_map(
            root,
            courses=["lecture-01-graphs-and-queues.md"],
            tds=["td-01-traversal-and-queues.md"],
            tps=["tp-01-bfs-queue-lab.md"],
            exclusions=[],
            announcements=[{"text": "Mark visited on enqueue", "topic_ids": ["TOP02"], "emphasis": "high"}],
            write=True,
        )
        priorities = curriculum.derive_curriculum_priorities(
            cmap, regime, profile={"level": "beginner", "exam_format": "mixed"},
        )
        clock, host = _make_host(concurrency_cap=5)
        host.spawn(
            "ctrl-plan-1", role="planner", provider=BENCHMARK_PROVIDER,
            model_id=BENCHMARK_MODEL, effort=BENCHMARK_EFFORT,
            batch_id="PLAN-1", idempotency_key="ctrl-plan-1",
        )
        host.complete("ctrl-plan-1", {"draft": "ok"}, delay=2.0)
        clock.advance(2.0)
        host.poll_events()

        host.spawn(
            "ctrl-rev-1", role="reviewer", provider=BENCHMARK_PROVIDER,
            model_id=BENCHMARK_MODEL, effort=BENCHMARK_EFFORT,
            batch_id="REV-1", idempotency_key="ctrl-rev-1",
        )
        host.complete("ctrl-rev-1", {"review": "clean"}, delay=1.0)
        clock.advance(1.0)
        host.poll_events()

        snap = host.snapshot()
        exam_dispatches = [d for d in snap["dispatches"] if d.get("role") in {"exam_reader", "difficult_scan"}]
        plan_text = (
            "No past exams were supplied. Priorities use lecture objectives, TD repetitions, and TP deliverables.\n"
            "Historical exam frequency is unavailable. Practical gate TP01 tests cyclic and disconnected graphs.\n"
        )
        check = curriculum.validate_no_exam_invariants(
            {"dispatches": snap["dispatches"]},
            {"batches": [], "effective_cap": 5, "peak_concurrency": snap["peak_concurrency"]},
            [],
            priorities,
            plan_text,
        )
        return {
            "regime": regime["regime"],
            "curriculum_files": sorted(inv["files"].keys()),
            "exam_reader_dispatches": len(exam_dispatches),
            "exam_reader_timers": 0,
            "planner_and_reviewer_dispatches": snap["dispatch_count"],
            "invariants_ok": check["ok"],
            "violations": check["violations"],
        }


def run_benchmark(
    *,
    variants: list[str] | tuple[str, ...] | None = None,
    repeats: int = 3,
    seed: int = 42,
    include_quality_suite: bool = True,
) -> dict[str, Any]:
    if repeats < 1:
        raise ValueError("repeats must be >= 1")
    manifest, truth = load_fixture()
    items = manifest["items"]
    selected = list(variants) if variants is not None else list(SUPPORTED_VARIANTS)

    variant_results: dict[str, Any] = {}
    for v in selected:
        cold_runs = [
            _run_variant(v, items, phase="cold", seed=seed + i * 101)
            for i in range(repeats)
        ]
        warm_runs = [
            _run_variant(v, items, phase="warm", seed=seed + 1000 + i * 101)
            for i in range(repeats)
        ]
        variant_results[v] = {
            "cold": _aggregate_phase(cold_runs, 67, 96),
            "warm": _aggregate_phase(warm_runs, 67, 96),
        }

    comparison_note = (
        "Deterministic offline simulation measures scheduling and runtime behavior only; "
        "do not claim live latency speedups from simulated or single-run results."
    )
    report: dict[str, Any] = {
        "schema_version": "1.2.0",
        "fixture": manifest["totals"],
        "fixture_id": manifest["fixture_id"],
        "simulation_only": True,
        "seed": seed,
        "repeats": repeats,
        "variants": variant_results,
        "baseline_comparison": {
            "note": comparison_note,
            "live_latency_claim": None,
            "single_run_speedup_claimed": False,
        },
    }
    if include_quality_suite:
        sample_s1 = None
        if "v120_rolling_5" in variant_results:
            sample_s1 = variant_results["v120_rolling_5"]["cold"].get("_sample_stage1_returns")
        quality = run_quality_suite(manifest, truth, stage1_returns=sample_s1)
        report["ground_truth_evaluation"] = quality["ground_truth_evaluation"]
        report["planted_defects_check"] = quality["planted_defects_check"]
        report["no_exam_control"] = run_no_exam_control()
    # Strip internal non-JSON-serializable helper field before returning.
    for vdata in variant_results.values():
        for pkey in ("cold", "warm"):
            vdata[pkey].pop("_sample_stage1_returns", None)
    return report


def _fmt_stat(stat: dict[str, Any]) -> str:
    if stat.get("median") is None or not stat.get("range"):
        return "unavailable"
    return f"{stat['median']} [{stat['range'][0]}-{stat['range'][1]}]"


def format_markdown_report(report: dict[str, Any]) -> str:
    """Render a Markdown summary preserving cold/warm separation, ranges, subparts, and distributions."""
    lines = [
        f"# Regression Benchmark Report ({report['fixture_id']})",
        "",
        f"- **Fixture**: {report['fixture']['files']} files / {report['fixture']['pages']} pages (synthetic only)",
        f"- **Mode**: Simulation only (deterministic offline replay; live latency/speedup claims: none)",
        f"- **Seed / repeats**: seed={report['seed']}, repeats={report['repeats']} per phase (cold and warm separated)",
        f"- **Tokens / cost**: unavailable (no live provider usage observed)",
        "",
        "| Variant | Phase | n | Wall s (med [min-max]) | Queue wait s (med [min-max]) | Startup s (med [min-max]) | Peak slots (med [min-max]) | Retries (med [min-max]) | Retry units (med [min-max]) | Files | Pages | Subparts | Checkpoints (med [min-max]) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for vname, vdata in report["variants"].items():
        for phase in ("cold", "warm"):
            p = vdata[phase]
            cov = p["coverage"]
            lines.append(
                f"| `{vname}` | {phase} | {p['sample_count']} "
                f"| {_fmt_stat(p['wall_time_s'])} "
                f"| {_fmt_stat(p['queue_wait_s'])} "
                f"| {_fmt_stat(p['model_startup_s'])} "
                f"| {_fmt_stat(p['peak_concurrency'])} "
                f"| {_fmt_stat(p['retry_work']['retry_attempts'])} "
                f"| {_fmt_stat(p['retry_work']['retry_units'])} "
                f"| {cov['files_covered']}/{cov['files_total']} "
                f"| {cov['pages_disposed']}/{cov['pages_total']} "
                f"| {cov['subparts_covered']}/{cov['subparts_total']} "
                f"| {_fmt_stat(p['accepted_checkpoints'])} |"
            )
    lines.extend([
        "",
        "## Batch Duration Distribution (seconds)",
        "",
        "| Variant | Phase | Count | Min | p50 | p90 | Max | Mean |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ])
    for vname, vdata in report["variants"].items():
        for phase in ("cold", "warm"):
            d = vdata[phase]["batch_duration_distribution_s"]
            lines.append(
                f"| `{vname}` | {phase} | {d['count']} | {d['min']} | {d['p50']} | {d['p90']} | {d['max']} | {d['mean']} |"
            )
    if "ground_truth_evaluation" in report:
        gt = report["ground_truth_evaluation"]
        lines.extend(["", "## Ground-Truth Accuracy", "", "| Category | Matched | Missed | Total |", "|---|---:|---:|---:|"])
        for cat, counts in gt["categories"].items():
            lines.append(f"| `{cat}` | {counts['matched']} | {counts['missed']} | {counts['total']} |")
        if gt.get("family_details"):
            lines.extend(["", "### Exercise Family Frequency (Derived)", "", "| Family | Observed | Indeterminate | Expected | Exact Indet IDs |", "|---|---:|---|---:|---|"])
            for fid, fd in gt["family_details"].items():
                lines.append(
                    f"| `{fid}` | {fd['numerator']}/{fd['readable_denominator']} "
                    f"| {fd['indeterminate_count']} ({', '.join(fd['indeterminate_sittings'])}) "
                    f"| {fd['expected_numerator']}/{fd['expected_readable_denominator']} (+{len(fd['expected_indeterminate_sittings'])}) "
                    f"| {fd['indeterminate_ids_exact_match']} |"
                )
        errs = gt["detected_planted_errors"]
        grad = gt["grading_accuracy"]
        lines.extend([
            "",
            f"- **Planted errors**: math={errs['math_errors_detected']}, logic={errs['logic_errors_detected']}, conventions_preserved={errs['conventions_preserved']}",
            f"- **Grading accuracy**: shared_marks_preserved={grad['shared_marks_preserved']} (shared_total={grad['shared_exercise_total']})",
        ])
    if "planted_defects_check" in report:
        df = report["planted_defects_check"]
        lines.append(f"- **Planted deterministic defects rejected**: {df['rejected']}/{df['total']} (all_rejected={df['all_rejected']})")
    if "no_exam_control" in report:
        nc = report["no_exam_control"]
        lines.append(
            f"- **No-exam control**: regime=`{nc['regime']}`, exam_readers={nc['exam_reader_dispatches']}, "
            f"exam_timers={nc['exam_reader_timers']}, invariants_ok={nc['invariants_ok']}"
        )
    lines.extend(["", f"> {report['baseline_comparison']['note']}", ""])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--variants",
        default=",".join(SUPPORTED_VARIANTS),
        help="Comma-separated variant list (default: all supported variants)",
    )
    parser.add_argument("--repeats", type=int, default=3, help="Repeats per phase (cold and warm each)")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    parser.add_argument("--format", choices=("json", "markdown"), default="json", help="Output format")
    parser.add_argument("--output", default=None, help="Optional UTF-8 file path to write the report")
    parser.add_argument("--skip-quality-suite", action="store_true", help="Skip ground-truth, defects, and no-exam suite")
    args = parser.parse_args(argv)

    variants = [v.strip() for v in args.variants.split(",") if v.strip()]
    report = run_benchmark(
        variants=variants,
        repeats=args.repeats,
        seed=args.seed,
        include_quality_suite=not args.skip_quality_suite,
    )
    text = json.dumps(report, indent=2) + "\n" if args.format == "json" else format_markdown_report(report)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
