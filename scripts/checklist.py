"""Build and audit two checklists from .exam-prep/tasks.json."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

try:
    from scripts import mock_isolation, schedule, subject_state
except ImportError:
    import mock_isolation
    import schedule
    import subject_state

BASE = Path(".exam-prep")
PLAN = Path("STUDY_PLAN.md")
MD = Path("STUDY_CHECKLIST.md")
TXT = Path("STUDY_CHECKLIST_MOBILE.txt")
ID = r"[A-Za-z0-9][A-Za-z0-9._-]*"
ROW = re.compile(r"^(?:- )?\[([xX ])\] (" + ID + r") ", re.M)


def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _paths(root: Path | None = None) -> tuple[Path, Path, Path, Path]:
    if root is None:
        return BASE, PLAN, MD, TXT
    return root / ".exam-prep", root / "STUDY_PLAN.md", root / "STUDY_CHECKLIST.md", root / "STUDY_CHECKLIST_MOBILE.txt"


def read(name: str, *, base: Path | None = None) -> Any:
    target_base = base if base is not None else BASE
    return json.loads((target_base / name).read_text(encoding="utf-8"))


def _read_optional(name: str, *, base: Path) -> dict[str, Any] | None:
    path = base / name
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else None


def save(path: Path, data: str) -> None:
    subject_state.atomic_write_text(path, data)


def checked(*, root: Path | None = None) -> set[str]:
    _, _, md_path, txt_path = _paths(root)
    return {
        i
        for p in [md_path, txt_path]
        if p.exists()
        for mark, i in ROW.findall(p.read_text(encoding="utf-8"))
        if mark.strip()
    }


def require(ok: Any, msg: str) -> None:
    if not ok:
        raise ValueError(msg)


def link(path: str) -> str:
    return quote(path, safe="/-._~")


def check_md(body: str, *, root: Path | None = None) -> None:
    require(
        body.strip() and not re.search(r"[$\\]|\*\*\*|</?[A-Za-z][^>]*>", body),
        "empty document or unsupported math, escape, emphasis or HTML",
    )
    for line in body.splitlines():
        require(line.count(chr(96)) % 2 == 0, "use balanced inline code only")
        targets = re.findall(r"\]\(([^)]*)\)", line)
        require(line.count("](") == len(targets), "broken link syntax")
        for target in targets:
            path = unquote(target)
            require(target == link(path) and local(path, root=root), "invalid local link " + target)


def local(name: str, *, root: Path | None = None) -> bool:
    if not name or "\\" in name or name.startswith("/"):
        return False
    base_root = root.resolve() if root is not None else Path.cwd().resolve()
    p = base_root / name if root is not None and not Path(name).is_absolute() else Path(name)
    if Path(name).is_absolute() or Path(name).drive or not p.is_file():
        return False
    try:
        return p.resolve().is_relative_to(base_root)
    except OSError:
        return False


def plain(s: Any) -> str:
    require(
        isinstance(s, str) and s.strip() and not re.search(r"[\n\r\t]|\]\(", s),
        "use single-line text fields",
    )
    return s


def is_v12_mode(profile: dict[str, Any]) -> bool:
    """Return True when profile opts into v1.2.0 scheduling rules."""
    return (
        profile.get("schema_version") == "1.2.0"
        or "windows" in profile
        or "availability" in profile
    )


def _render_and_check_refs(
    t: dict[str, Any],
    *,
    files: dict[str, Any],
    held: set[str],
    aliases: dict[str, str],
    released: set[str],
    signatures: set[tuple[str, str]],
    root: Path | None,
    md: list[str],
    phone: list[str],
    labels: dict[str, str],
    hold_index: dict[str, Any] | None = None,
    released_mocks: set[str] | None = None,
    artifacts_doc: dict[str, Any] | None = None,
    candidate_revision: int | None = None,
    answer_visibility: str | None = None,
    v12_isolation: bool = False,
) -> None:
    i, n, kind = t["id"], t["min"], t["kind"]
    act, gate = plain(t["action"]), plain(t["done"])
    sig = (act.casefold(), json.dumps(t["refs"], sort_keys=True))
    require(sig not in signatures, f"{i} repeated task, specify distinct retry")
    signatures.add(sig)
    mark = "x" if t.get("checked") is True else " "
    row = f"[{mark}] {i} ({n} min) {act}"
    md.append("- " + row)
    phone.append(
        textwrap.fill(
            row,
            width=54,
            subsequent_indent="  ",
            break_long_words=False,
            break_on_hyphens=False,
        )
    )
    require(t["refs"] or t.get("self_test") is True, f"{i} needs sources or self_test")
    all_artifacts = dict((artifacts_doc or {}).get("artifacts") or {}) if v12_isolation else {}
    pending_released_q: set[str] = set()
    for r in t["refs"]:
        path = r["file"]
        require(local(path, root=root), f"{i} missing file {path}")
        require(not re.search(r"[\[\]\n]", path), f"{i} use a safe local alias")
        in_inv = path in files
        entry: dict[str, Any] | None = files.get(path) if in_inv else None
        if v12_isolation:
            active_arts = [
                a for a in all_artifacts.values()
                if isinstance(a, dict)
                and a.get("locator") == path
                and a.get("status") in subject_state.ACTIVE_ARTIFACT_STATUSES
            ]
            require(not (in_inv and active_arts), f"{i} ambiguous reference {path}")
            require(len(active_arts) <= 1, f"{i} ambiguous artifact reference {path}")
            if active_arts:
                art = active_arts[0]
                if art.get("status") == "staged" and candidate_revision is not None:
                    require(
                        art.get("revision") == candidate_revision,
                        f"{i} stale staged artifact {art.get('id')} for {path}",
                    )
                source_is_artifact = True
            elif in_inv:
                source_is_artifact = False
                require(entry is not None and entry.get("status") == "indexed", f"{i} inaccessible source")
            else:
                require(False, f"{i} missing file {path}")
        else:
            require(in_inv, f"{i} missing file {path}")
            require(entry is not None and entry.get("status") == "indexed", f"{i} inaccessible source")
            source_is_artifact = False
        desc = ""
        if (not source_is_artifact) and ("pages" in r or path.lower().endswith(".pdf")):
            lo, hi = r["pages"]
            require(
                type(lo) is int and type(hi) is int and 1 <= lo <= hi <= (entry or {}).get("pages", 0),
                f"{i} invalid pages {path}",
            )
            desc = f"p. {lo}" if lo == hi else f"pp. {lo}–{hi}"
        if r.get("part"):
            desc = (desc + " " + plain(r["part"])).strip()
        if v12_isolation and hold_index is not None:
            exp = mock_isolation.check_ref_exposure(
                r,
                hold_index=hold_index,
                task_kind=kind,
                task_id=i,
                released_qids=released,
                released_mocks=released_mocks,
                is_answer_ref=False,
            )
            if not exp["ok"]:
                raise mock_isolation.MockIsolationError(exp["violations"])
        if kind in {"mock", "correction"}:
            require(r.get("qid"), f"{i} missing canonical question ID")
        if r.get("qid"):
            q = aliases.get(r["qid"], r["qid"])
            require(r.get("part"), f"{i} missing exercise identifier")
            if q in held:
                if kind == "mock":
                    require(q not in released, f"{i} reused unseen question {q}")
                    pending_released_q.add(q)
                else:
                    require(kind in {"correction", "retry"} and q in released, f"{i} exposes held question {q}")
        md.append(f"  - [{path}]({link(path)}) {desc}".rstrip())
        phone.extend(["  " + path] + (["    " + desc] if desc else []))
    answer_refs = t.get("answer_refs")
    if v12_isolation:
        ans_res = mock_isolation.validate_answer_refs(
            answer_refs,
            task_kind=kind,
            task_id=i,
            root=root if root is not None else Path.cwd(),
            inventory_files=files,
            artifacts_doc=artifacts_doc,
            hold_index=hold_index,
            released_qids=released,
            released_mocks=released_mocks,
            candidate_revision=candidate_revision,
            answer_visibility=answer_visibility,
            raise_on_error=True,
        )
        if answer_refs:
            ans_md_parts: list[str] = []
            ans_txt_parts: list[str] = []
            for ar in answer_refs:
                apath = ar["file"]
                require(not re.search(r"[\[\]\n]", apath), f"{i} use a safe local alias")
                adesc = ""
                if "pages" in ar:
                    alo, ahi = ar["pages"]
                    adesc = f"p. {alo}" if alo == ahi else f"pp. {alo}–{ahi}"
                if ar.get("part"):
                    adesc = (adesc + " " + plain(ar["part"])).strip()
                ans_md_parts.append(f"[{apath}]({link(apath)}) {adesc}".rstrip())
                ans_txt_parts.append(f"{apath} {adesc}".rstrip())
            ans_label = plain(labels.get("answers", "Answers"))
            md.append(f"  - {ans_label} — " + "; ".join(ans_md_parts))
            phone.append(
                textwrap.fill(
                    f"{ans_label} — " + "; ".join(ans_txt_parts),
                    width=54,
                    initial_indent="  ",
                    subsequent_indent="    ",
                    break_long_words=False,
                    break_on_hyphens=False,
                )
            )
            _ = ans_res
    if kind == "mock":
        released.update(pending_released_q)
        if released_mocks is not None and t.get("mock_id"):
            released_mocks.add(str(t["mock_id"]).strip())
    sub_fields: list[tuple[str, Any]] = [("done", gate)]
    if kind == "mock":
        pacing = t.get("pacing") if t.get("pacing") is not None else t.get("time_rule")
        if pacing:
            sub_fields.append(("pacing", pacing))
    else:
        sub_fields.append(("help", t.get("stuck")))
    for key, value in sub_fields:
        if value:
            line = plain(labels[key]) + " — " + plain(value)
            md.append("  - " + line)
            phone.append(
                textwrap.fill(
                    line,
                    width=54,
                    initial_indent="  ",
                    subsequent_indent="    ",
                    break_long_words=False,
                    break_on_hyphens=False,
                )
            )
    md.append("")
    phone.append("")


def _make_v12(
    *,
    root: Path | None,
    base: Path,
    plan_path: Path,
    md_path: Path,
    txt_path: Path,
    profile: dict[str, Any],
    files: dict[str, Any],
    data: dict[str, Any],
) -> tuple[dict[Path, str], dict[str, Any]]:
    held = set(profile.get("held", []))
    aliases = profile.get("aliases", {})
    require(not set(aliases).intersection(aliases.values()), "flatten question aliases first")
    require(not held.intersection(aliases), "reserve canonical IDs")

    avail = schedule.availability_from_profile(profile, raise_on_error=True)
    plan = plan_path.read_text(encoding="utf-8")
    check_md(plan, root=root)
    course_map = _read_optional("course-map.json", base=base)
    priorities = _read_optional("synthesis/topic-priorities.json", base=base)
    sched_report = schedule.validate_schedule(
        avail,
        data,
        plan_text=plan,
        profile=profile,
        course_map=course_map,
        topic_priorities=priorities,
        raise_on_error=True,
    )

    subject_root = root if root is not None else Path.cwd()
    sol_depth = profile.get("solution_depth")
    ans_vis = profile.get("answer_visibility")
    if sol_depth is not None or ans_vis is not None:
        mock_isolation.validate_solution_config(
            sol_depth or "balanced",
            ans_vis or "hints",
            model_setup=profile.get("model_setup"),
            raise_on_error=True,
        )
    if ans_vis is not None and str(ans_vis).strip().casefold() == "none":
        require(
            not (subject_root / "STUDY_SOLUTIONS.md").is_file(),
            "STUDY_SOLUTIONS.md must be omitted or retired when answer_visibility is 'none'",
        )

    mocks_doc = _read_optional("mocks.json", base=base)
    state_doc = _read_optional("state.json", base=base)
    artifacts_doc = subject_state.ArtifactRegistry(subject_root).load()
    if type(data.get("revision")) is int and data["revision"] >= 1:
        candidate_revision: int | None = data["revision"]
    elif isinstance(state_doc, dict) and type(state_doc.get("output_revision")) is int and state_doc["output_revision"] >= 1:
        candidate_revision = state_doc["output_revision"]
    else:
        candidate_revision = None

    holds, mocks_by_id = mock_isolation.collect_holds_from_state(
        profile=profile,
        tasks_doc=data,
        mocks_doc=mocks_doc,
        inventory_files=files,
    )
    hold_index = mock_isolation.build_hold_index(
        holds=holds,
        inventory_files=files,
        profile=profile,
    )

    protected_docs: dict[str, str] = {"STUDY_PLAN.md": plan}
    for doc_name in ("EXAM_PATTERNS.md", "STUDY_SOLUTIONS.md", "STUDY_HANDOFF.md"):
        doc_path = subject_root / doc_name
        if doc_path.is_file():
            protected_docs[doc_name] = doc_path.read_text(encoding="utf-8")
    mock_isolation.check_documents_exposure(
        protected_docs,
        hold_index=hold_index,
        raise_on_error=True,
    )

    for mid, meta in mocks_by_id.items():
        meta_qids = {
            hold_index["qid_aliases"].get(str(q).strip(), str(q).strip())
            for q in (meta.get("question_ids") or ())
            if isinstance(q, str) and str(q).strip()
        }
        task_claims_mock = any(
            t.get("kind") == "mock"
            and (
                t.get("mock_id") == mid
                or any(
                    hold_index["qid_aliases"].get(str(r.get("qid") or "").strip(), str(r.get("qid") or "").strip()) in meta_qids
                    for r in (t.get("refs") or ())
                    if isinstance(r, dict) and r.get("qid")
                )
            )
            for t in data.get("tasks", [])
        )
        mock_isolation.validate_mock_metadata(
            meta,
            exposed_qids=hold_index["exposed_qids"],
            aliases=hold_index["qid_aliases"],
            claimed_kind="mock" if task_claims_mock else None,
            raise_on_error=True,
        )
        mf_path = subject_root / str(meta.get("mock_file") or f"STUDY_MOCK_{mid}.md")
        kf_path = subject_root / str(meta.get("marking_file") or f"STUDY_MARKING_{mid}.md")
        if mf_path.is_file() and kf_path.is_file():
            mock_isolation.validate_mock_and_marking_docs(
                mock_id=mid,
                mock_text=mf_path.read_text(encoding="utf-8"),
                marking_text=kf_path.read_text(encoding="utf-8"),
                mock_file=mf_path.name,
                marking_file=kf_path.name,
                answer_snippets=meta.get("answer_snippets") or (),
                raise_on_error=True,
            )

    labels = {"extra": "If time remains", "done": "Done when", "help": "If stuck", "pacing": "Pacing", "answers": "Answers"}
    labels.update(data.get("labels", {}))
    title = plain(data["title"])
    md, phone = ["# " + title, ""], [title, ""]
    released: set[str] = set()
    released_mocks: set[str] = set()
    signatures: set[tuple[str, str]] = set()
    rows = data.get("tasks", [])
    last_day: str | None = None

    if sched_report["reference_only"] and not rows:
        note = "No core tasks scheduled (0 feasible minutes; reference-only mode)."
        md.extend([note, ""])
        phone.extend([textwrap.fill(note, width=54, break_long_words=False, break_on_hyphens=False), ""])

    for t in rows:
        day = t["day"]
        if day != last_day:
            heading = labels["extra"] if day == "extra" else day
            md.extend(["## " + plain(heading), ""])
            phone.extend([heading, ""])
            last_day = day
        _render_and_check_refs(
            t,
            files=files,
            held=held,
            aliases=aliases,
            released=released,
            signatures=signatures,
            root=root,
            md=md,
            phone=phone,
            labels=labels,
            hold_index=hold_index,
            released_mocks=released_mocks,
            artifacts_doc=artifacts_doc,
            candidate_revision=candidate_revision,
            answer_visibility=ans_vis,
            v12_isolation=True,
        )

    if sched_report["reference_only"]:
        require(not released, "zero-minute reference mode must not release held questions")
    else:
        require(held == released, "unscheduled held questions " + str(held - released))

    body, mobile = "\n".join(md) + "\n", "\n".join(phone) + "\n"
    for snip in hold_index["snippets"]:
        if snip["role"] != "answer":
            continue
        needle = snip["text"].casefold()
        require(needle not in body.casefold() and needle not in mobile.casefold(), f"checklist leaks protected answer text for {snip['qid'] or snip['mock_id']}")
    check_md(body, root=root)
    require(
        ROW.findall(body) == ROW.findall(mobile) and len(ROW.findall(body)) == len(rows),
        "checklist ID mismatch",
    )
    stats = {
        "mode": "1.2.0",
        "isolation_checked": True,
        "reference_only": sched_report["reference_only"],
        "count": sched_report["count"],
        "days": sched_report["days"],
        "minutes": sched_report["minutes"],
        "capacity": sched_report["capacity"],
        "optional": sched_report["optional"],
        "suspicious_chains": sched_report["suspicious_chains"],
        "justified_chains": sched_report["justified_chains"],
    }
    return {md_path: body, txt_path: mobile}, stats


def make(*, root: Path | None = None) -> tuple[dict[Path, str], dict[str, Any]]:
    base, plan_path, md_path, txt_path = _paths(root)
    profile = read("student-profile.json", base=base)
    files = read("inventory.json", base=base)["files"]
    data = read("tasks.json", base=base)
    if is_v12_mode(profile):
        return _make_v12(
            root=root,
            base=base,
            plan_path=plan_path,
            md_path=md_path,
            txt_path=txt_path,
            profile=profile,
            files=files,
            data=data,
        )

    days = profile["days"]
    require(
        "extra" not in days
        and days
        and all(re.fullmatch(ID, k) and type(v) is int and v >= 0 for k, v in days.items()),
        "invalid daily capacity",
    )
    allowed = set(profile["topics"]) - set(profile["excluded"])
    held = set(profile["held"])
    aliases = profile.get("aliases", {})
    require(not set(aliases).intersection(aliases.values()), "flatten question aliases first")
    require(not held.intersection(aliases), "reserve canonical IDs")
    labels = {"extra": "If time remains", "done": "Done when", "help": "If stuck"}
    labels.update(data.get("labels", {}))
    title = plain(data["title"])
    md, phone = ["# " + title, ""], [title, ""]
    totals = dict.fromkeys(days, 0)
    optional = 0
    seen, released, signatures = set(profile.get("completed", [])), set(), set()
    last, last_day = -1, None
    rows = data["tasks"]
    require(rows, "no tasks")
    for t in rows:
        i, day, n, kind = t["id"], t["day"], t["min"], t["kind"]
        require(re.fullmatch(ID, i) and i not in seen, f"duplicate or invalid task {i}")
        require(
            kind in {"learn", "practice", "review", "mock", "correction", "diagnostic", "retry"},
            f"{i} invalid kind",
        )
        require(kind != "diagnostic" or profile.get("diagnostic") is True, f"{i} diagnostic not authorized")
        require(type(n) is int and n > 0, f"{i} invalid duration")
        require(t["topics"] and set(t["topics"]) <= allowed, f"{i} topic outside scope")
        require(set(t["needs"]) <= seen, f"{i} missing or late prerequisite")
        rank = list(days).index(day) if day != "extra" else len(days)
        require(rank >= last, f"{i} days out of order")
        last = rank
        if day == "extra":
            optional += n
        else:
            totals[day] += n
            require(totals[day] <= days[day], f"{day} over budget at {i}")
        if day != last_day:
            heading = labels["extra"] if day == "extra" else day
            md.extend(["## " + plain(heading), ""])
            phone.extend([heading, ""])
            last_day = day
        _render_and_check_refs(
            t,
            files=files,
            held=held,
            aliases=aliases,
            released=released,
            signatures=signatures,
            root=root,
            md=md,
            phone=phone,
            labels=labels,
        )
        seen.add(i)
    require(held == released, "unscheduled held questions " + str(held - released))
    plan = plan_path.read_text(encoding="utf-8")
    check_md(plan, root=root)
    for day, n in totals.items():
        expected = f"- {day} | {n}/{days[day]} min"
        require(expected in plan.splitlines(), "plan must contain " + expected)
    require(f"- +{optional} min" in plan.splitlines(), "optional total disagrees with plan")
    body, mobile = "\n".join(md) + "\n", "\n".join(phone) + "\n"
    check_md(body, root=root)
    require(
        ROW.findall(body) == ROW.findall(mobile) and len(ROW.findall(body)) == len(rows),
        "checklist ID mismatch",
    )
    return {md_path: body, txt_path: mobile}, dict(
        count=len(rows),
        days=totals,
        minutes=sum(totals.values()),
        capacity=sum(days.values()),
        optional=optional,
    )


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("operation", choices=["progress", "build", "verify"])
    p.add_argument("--root", default=None, help="Explicit subject root directory.")
    args = p.parse_args(argv)
    try:
        root = subject_state.resolve_subject_root(args.root)
    except subject_state.UnsafeRootError as exc:
        print(json.dumps({"ok": False, "failure": str(exc)}, ensure_ascii=False))
        return 1

    base, _, md_path, _ = _paths(root)
    if args.operation == "progress":
        print(json.dumps(sorted(checked(root=root)), ensure_ascii=False))
        return 0
    base.mkdir(exist_ok=True)
    report: dict[str, Any] = {"ok": False}
    try:
        outputs, stats = make(root=root)
        report.update(stats)
        if args.operation == "build":
            retained = set(read("student-profile.json", base=base).get("completed", []))
            retained.update(i for m, i in ROW.findall(outputs[md_path]) if m.strip())
            cur_checked = checked(root=root)
            require(cur_checked <= retained, "import progress first " + str(cur_checked - retained))
            backup = base / "history" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            for file in outputs:
                if file.exists():
                    backup.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(file, backup / file.name)
            for file, content in outputs.items():
                save(file, content)
        for file, content in outputs.items():
            require(file.read_text(encoding="utf-8") == content, f"{file} differs from tasks.json")
        report["ok"] = True
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as e:
        report["failure"] = str(e)
    save(base / "validation.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False))
    return int(not report["ok"])


if __name__ == "__main__":
    sys.exit(main())
