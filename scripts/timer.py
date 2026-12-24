"""Persist per-attempt deadlines. Host owns wakeups and cancellation."""
import argparse, json, math, statistics, sys, time
from pathlib import Path

ROOT = Path(".exam-prep/timers")


def configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def write_utf8(path, text):
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def budget(units, largest, speed, effort, history):
    base = {"fast": 32, "standard": 55, "slow": 85}[speed]
    prior = base * {"low": .85, "medium": 1, "high": 1.45, "deep": 2, "default": 1.2}[effort]
    sample = statistics.median(history) if history else prior
    weight = min(.75, len(history) / 6)
    rate = prior * (1 - weight) + min(3 * prior, max(.4 * prior, sample)) * weight
    idle = math.ceil(90 + 2 * largest * rate)
    hard = math.ceil(max(idle + 60, 120 + units * rate * 1.8))
    return idle, hard


def status(d, now):
    soft = d["progress"] + d["idle"]
    hard = d["start"] + d["hard"]
    return {"action": d.get("outcome") or ("hard" if now >= hard else
            "idle" if now >= soft else "continue"), "next_epoch": min(soft, hard),
            "hard_epoch": hard, "idle_seconds": d["idle"], "hard_seconds": d["hard"]}


def main():
    configure_stdio()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("op", choices=["arm", "progress", "check", "done", "stop"])
    p.add_argument("attempt", type=str)
    p.add_argument("--model", help="provider/model plus exact effort identifier")
    p.add_argument("--speed", choices=["fast", "standard", "slow"], default="standard")
    p.add_argument("--effort", choices=["low", "medium", "high", "deep", "default"], default="default")
    p.add_argument("--units", type=float)
    p.add_argument("--largest", type=float)
    p.add_argument("--completed", type=int, help="cumulative distinct checkpoints")
    a = p.parse_args()
    if not a.attempt or not all(c.isalnum() or c in "_-" for c in a.attempt):
        p.error("use a simple unique attempt ID")
    ROOT.mkdir(parents=True, exist_ok=True)
    path = ROOT / (a.attempt + ".json")
    now = time.time()
    if a.op == "arm":
        if path.exists() or not a.model or not a.units or not a.largest or not (
                0 < a.largest <= a.units < 1e6):
            p.error("need a new ID, --model, --units and --largest within total units")
        history = []
        for item in ROOT.glob("*.json"):
            r = json.loads(item.read_text(encoding="utf-8"))
            if (r.get("outcome") == "done" and r["model"] == a.model and
                    r["effort"] == a.effort and r["end"] > r["start"]):
                history.append((r["end"] - r["start"]) / r["units"])
        idle, hard = budget(a.units, a.largest, a.speed, a.effort, history)
        d = dict(start=now, progress=now, completed=0, idle=idle, hard=hard,
                 model=a.model, effort=a.effort, units=a.units)
    else:
        if not path.exists():
            p.error("unknown attempt")
        d = json.loads(path.read_text(encoding="utf-8"))
        if a.op != "check" and "outcome" in d:
            p.error("attempt closed")
        if a.op == "progress":
            if a.completed is None or a.completed <= d["completed"]:
                p.error("only increase after a new saved checkpoint")
            d.update(progress=now, completed=a.completed)
        elif a.op in ("done", "stop"):
            d.update(outcome=a.op, end=now)
    if a.op != "check":
        tmp = path.with_suffix(".tmp")
        write_utf8(tmp, json.dumps(d, ensure_ascii=False) + "\n")
        tmp.replace(path)
    print(json.dumps(status(d, now), ensure_ascii=False))


if __name__ == "__main__":
    main()
