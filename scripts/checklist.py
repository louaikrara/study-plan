"""Build and audit two checklists from .exam-prep/tasks.json."""
import argparse, json, re, shutil, sys, textwrap
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote

BASE = Path(".exam-prep")
PLAN = Path("STUDY_PLAN.md")
MD = Path("STUDY_CHECKLIST.md")
TXT = Path("STUDY_CHECKLIST_MOBILE.txt")
ID = r"[A-Za-z0-9][A-Za-z0-9._-]*"
ROW = re.compile(r"^(?:- )?\[([xX ])\] (" + ID + r") ", re.M)


def configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def read(name):
    return json.loads((BASE / name).read_text(encoding="utf-8"))


def save(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        f.write(data)
    tmp.replace(path)


def checked():
    return {i for p in [MD, TXT] if p.exists()
            for mark, i in ROW.findall(p.read_text(encoding="utf-8")) if mark.strip()}


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def link(path):
    return quote(path, safe="/-._~")


def check_md(body):
    require(body.strip() and not re.search(r"[$\\]|\*\*\*|</?[A-Za-z][^>]*>", body),
            "empty document or unsupported math, escape, emphasis or HTML")
    for line in body.splitlines():
        require(line.count(chr(96)) % 2 == 0, "use balanced inline code only")
        targets = re.findall(r"\]\(([^)]*)\)", line)
        require(line.count("](") == len(targets), "broken link syntax")
        for target in targets:
            path = unquote(target)
            require(target == link(path) and local(path), "invalid local link " + target)


def local(name):
    if not name or "\\" in name or name.startswith("/"):
        return False
    p = Path(name)
    if p.is_absolute() or p.drive or not p.is_file():
        return False
    try:
        return p.resolve().is_relative_to(Path.cwd().resolve())
    except OSError:
        return False


def plain(s):
    require(isinstance(s, str) and s.strip() and not re.search(r"[\n\r\t]|\]\(", s),
            "use single-line text fields")
    return s


def make():
    profile = read("student-profile.json")
    files = read("inventory.json")["files"]
    data = read("tasks.json")
    days = profile["days"]
    require("extra" not in days and days and all(re.fullmatch(ID, k) and type(v) is int and v >= 0
                         for k, v in days.items()), "invalid daily capacity")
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
        require(kind in {"learn", "practice", "review", "mock", "correction", "diagnostic", "retry"},
                f"{i} invalid kind")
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
        act, gate = plain(t["action"]), plain(t["done"])
        sig = (act.casefold(), json.dumps(t["refs"], sort_keys=True))
        require(sig not in signatures, f"{i} repeated task, specify distinct retry")
        signatures.add(sig)
        mark = "x" if t.get("checked") is True else " "
        row = f"[{mark}] {i} ({n} min) {act}"
        md.append("- " + row)
        phone.append(textwrap.fill(row, width=54, subsequent_indent="  ",
                                   break_long_words=False, break_on_hyphens=False))
        require(t["refs"] or t.get("self_test") is True, f"{i} needs sources or self_test")
        for r in t["refs"]:
            path = r["file"]
            require(path in files and local(path), f"{i} missing file {path}")
            entry = files[path]
            require(entry.get("status") == "indexed", f"{i} inaccessible source")
            require(not re.search(r"[\[\]\n]", path), f"{i} use a safe local alias")
            desc = ""
            if "pages" in r or path.lower().endswith(".pdf"):
                lo, hi = r["pages"]
                require(type(lo) is int and type(hi) is int and
                        1 <= lo <= hi <= entry.get("pages", 0), f"{i} invalid pages {path}")
                desc = f"p. {lo}" if lo == hi else f"pp. {lo}–{hi}"
            if r.get("part"):
                desc = (desc + " " + plain(r["part"])).strip()
            if kind in {"mock", "correction"}:
                require(r.get("qid"), f"{i} missing canonical question ID")
            if r.get("qid"):
                q = aliases.get(r["qid"], r["qid"])
                require(r.get("part"), f"{i} missing exercise identifier")
                if q in held:
                    if kind == "mock":
                        require(q not in released, f"{i} reused unseen question {q}")
                        released.add(q)
                    else:
                        require(kind in {"correction", "retry"} and q in released,
                                f"{i} exposes held question {q}")
            md.append(f"  - [{path}]({link(path)}) {desc}".rstrip())
            phone.extend(["  " + path] + (["    " + desc] if desc else []))
        for key, value in [("done", gate), ("help", t.get("stuck"))]:
            if value:
                line = plain(labels[key]) + " — " + plain(value)
                md.append("  - " + line)
                phone.append(textwrap.fill(line, width=54, initial_indent="  ", subsequent_indent="    ",
                                           break_long_words=False, break_on_hyphens=False))
        md.append("")
        phone.append("")
        seen.add(i)
    require(held == released, "unscheduled held questions " + str(held - released))
    plan = PLAN.read_text(encoding="utf-8")
    check_md(plan)
    for day, n in totals.items():
        expected = f"- {day} | {n}/{days[day]} min"
        require(expected in plan.splitlines(), "plan must contain " + expected)
    require(f"- +{optional} min" in plan.splitlines(), "optional total disagrees with plan")
    body, mobile = "\n".join(md) + "\n", "\n".join(phone) + "\n"
    check_md(body)
    require(ROW.findall(body) == ROW.findall(mobile) and len(ROW.findall(body)) == len(rows),
            "checklist ID mismatch")
    return {MD: body, TXT: mobile}, dict(count=len(rows), days=totals, minutes=sum(totals.values()),
                                       capacity=sum(days.values()), optional=optional)


def main():
    configure_stdio()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("operation", choices=["progress", "build", "verify"])
    args = p.parse_args()
    if args.operation == "progress":
        print(json.dumps(sorted(checked()), ensure_ascii=False))
        return 0
    BASE.mkdir(exist_ok=True)
    report = {"ok": False}
    try:
        outputs, stats = make()
        report.update(stats)
        if args.operation == "build":
            retained = set(read("student-profile.json").get("completed", []))
            retained.update(i for m, i in ROW.findall(outputs[MD]) if m.strip())
            require(checked() <= retained, "import progress first " + str(checked() - retained))
            backup = BASE / "history" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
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
    save(BASE / "validation.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False))
    return int(not report["ok"])


if __name__ == "__main__":
    sys.exit(main())
