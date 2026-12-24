"""Inventory source files without modifying them. Reuse PDF metadata by content."""
from pathlib import Path
import hashlib, json, os, re, shutil, subprocess, sys

OUT = Path(".exam-prep")
GENERATED = {"STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt",
             "STUDY_PLAN_GEMINI.md", "study-plan.zip"}


def configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def write_utf8(path, text):
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def digest(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_pdf(p):
    if not shutil.which("pdfinfo"):
        return {"status": "needs page count"}
    try:
        result = subprocess.run(["pdfinfo", str(p.resolve())], capture_output=True,
                                env={**os.environ, "LC_ALL": "C"}, timeout=15)
        match = re.search(rb"^Pages:\s+(\d+)", result.stdout, re.M)
        if match:
            return {"pages": int(match[1]), "status": "indexed"}
        if b"password" in result.stderr.lower():
            return {"status": "locked"}
    except (OSError, subprocess.TimeoutExpired):
        pass
    return {"status": "needs inspection"}


def main():
    configure_stdio()
    OUT.mkdir(mode=0o700, exist_ok=True)
    path = OUT / "inventory.json"
    old = json.loads(path.read_text(encoding="utf-8"))["files"] if path.exists() else {}
    cache = {v["sha256"]: v for v in old.values() if v.get("pages") and v.get("sha256")}
    files, seen = {}, {}
    for root, dirs, names in os.walk("."):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in
                         {"node_modules", "__pycache__"} and not (Path(root) / d).is_symlink())
        for name in sorted(names):
            p = Path(root) / name
            rel = p.relative_to(Path(".")).as_posix()
            if name.startswith(".") or rel in GENERATED or p.is_symlink() or not p.is_file():
                continue
            try:
                key = digest(p)
                row = {"sha256": key, "bytes": p.stat().st_size, "status": "indexed"}
                if p.suffix.lower() == ".pdf":
                    if key in cache:
                        row["pages"] = cache[key]["pages"]
                    else:
                        row.update(inspect_pdf(p))
                        cache[key] = row
                elif p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
                    row["pages"] = 1
                if key in seen:
                    row["duplicate_of"] = seen[key]
                else:
                    seen[key] = rel
            except OSError:
                row = {"status": "unreadable"}
            files[rel] = row
    delta = {"added": sorted(files.keys() - old.keys()),
             "removed": sorted(old.keys() - files.keys()),
             "changed": sorted(k for k in files.keys() & old.keys() if
                               files[k].get("sha256") != old[k].get("sha256"))}
    if old and files == old:
        print("No changes since last scan")
    else:
        if path.exists():
            shutil.copy2(path, OUT / "inventory.previous.json")
        tmp = path.with_suffix(".tmp")
        write_utf8(tmp, json.dumps({"files": files, "delta": delta}, ensure_ascii=False, indent=2) + "\n")
        tmp.replace(path)
    print(len(files), "files,", len(seen), "unique readable byte streams.",
          {k: len(v) for k, v in delta.items()})
    for k, v in files.items():
        if v["status"] != "indexed":
            print(v["status"], k)


if __name__ == "__main__":
    main()
