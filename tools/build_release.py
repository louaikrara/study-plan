"""Build deterministic release artifacts and SHA-256 checksums for study-plan."""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKILL_FILES = [
    "SKILL.md",
    "VERSION",
    "LICENSE",
    "NOTICE",
    "agents/openai.yaml",
    "assets/STUDY_PLAN_GEMINI.md",
    "assets/STUDY_PLAN_BASIC_CHAT.md",
    "assets/web-skill/SKILL.md",
    "references/delegation.md",
    "references/intake.md",
    "references/outputs.md",
    "references/planning.md",
    "scripts/checklist.py",
    "scripts/inventory.py",
    "scripts/timer.py",
]

# Web-compatible Skill ZIP (for Claude.ai and compatible Agent Skills ZIP uploaders):
# Root folder matches skill name (`study-plan/`), plain-text `.md`/`.txt` files only,
# zero local scripts or hidden files.
WEB_SKILL_ZIP_ENTRIES = [
    ("study-plan/SKILL.md", "assets/web-skill/SKILL.md"),
    ("study-plan/LICENSE.txt", "LICENSE"),
    ("study-plan/NOTICE.txt", "NOTICE"),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_deterministic_zip(zip_path: Path, entries: list[tuple[str, Path]]) -> None:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for arcname, src in sorted(entries, key=lambda item: item[0]):
            if not src.is_file():
                raise FileNotFoundError(f"Missing required release file: {src}")
            info = zipfile.ZipInfo(filename=arcname, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, src.read_bytes())


def build_release(out_dir: Path, version: str | None = None) -> dict[str, Path]:
    ver = (version or (ROOT / "VERSION").read_text(encoding="utf-8").strip()).lstrip("v")
    tag = f"v{ver}"
    out_dir.mkdir(parents=True, exist_ok=True)

    zip_path = out_dir / f"study-plan-{tag}.zip"
    web_zip_path = out_dir / f"study-plan-web-skill-{tag}.zip"
    gemini_path = out_dir / "STUDY_PLAN_GEMINI.md"
    basic_chat_path = out_dir / "STUDY_PLAN_BASIC_CHAT.md"
    sums_path = out_dir / "SHA256SUMS.txt"

    _write_deterministic_zip(
        zip_path,
        [(f"study-plan/{rel}", ROOT / rel) for rel in SKILL_FILES],
    )
    _write_deterministic_zip(
        web_zip_path,
        [(arcname, ROOT / src_rel) for arcname, src_rel in WEB_SKILL_ZIP_ENTRIES],
    )

    shutil.copyfile(ROOT / "assets" / "STUDY_PLAN_GEMINI.md", gemini_path)
    shutil.copyfile(ROOT / "assets" / "STUDY_PLAN_BASIC_CHAT.md", basic_chat_path)

    artifact_list = [zip_path, web_zip_path, gemini_path, basic_chat_path]
    lines = [f"{sha256_file(p)}  {p.name}" for p in artifact_list]
    with sums_path.open("w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    return {
        "zip": zip_path,
        "web_zip": web_zip_path,
        "gemini": gemini_path,
        "basic_chat": basic_chat_path,
        "checksums": sums_path,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default="dist", help="Output directory for release artifacts")
    parser.add_argument("--version", default=None, help="Override version (defaults to VERSION file)")
    args = parser.parse_args()
    artifacts = build_release(Path(args.out_dir), args.version)
    for key, path in artifacts.items():
        print(f"{key}: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
