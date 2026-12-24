"""Audit repository files for sensitive data, local paths, unexpected files, and license consistency."""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_PATTERNS = [
    (re.compile(r"/home/[A-Za-z0-9._-]+/"), "Absolute Linux home path"),
    (re.compile(r"/Users/[A-Za-z0-9._-]+/"), "Absolute macOS home path"),
    (re.compile(r"C:\\Users\\[A-Za-z0-9._-]+\\", re.I), "Absolute Windows user path (non-placeholder)"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "GitHub token"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS access key"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "Private key"),
    (re.compile(r"asd exam prep", re.I), "Reference to unrelated local exam folder"),
    (re.compile(r"\.t3/userdata/attachments/", re.I), "Private T3 attachment path"),
    (re.compile(r"\.exam-prep/exams/batches/"), None),  # allowed in docs/references; not forbidden
]

ALLOWED_PLACEHOLDER_WIN = re.compile(r"C:\\Users\\Student\\", re.I)

REQUIRED_FILES = [
    "LICENSE",
    "NOTICE",
    "README.md",
    "SKILL.md",
    "VERSION",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "install.sh",
    "install.ps1",
    "agents/openai.yaml",
    "assets/STUDY_PLAN_GEMINI.md",
    "assets/STUDY_PLAN_BASIC_CHAT.md",
    "assets/web-skill/SKILL.md",
    "docs/gemini-web-guide.md",
    "docs/claude-web-guide.md",
    "docs/chatgpt-web-guide.md",
    "docs/basic-chat-guide.md",
    "references/delegation.md",
    "references/intake.md",
    "references/outputs.md",
    "references/planning.md",
    "scripts/checklist.py",
    "scripts/inventory.py",
    "scripts/timer.py",
]


def tracked_or_repo_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    paths = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        p = ROOT / line
        if p.is_file():
            paths.append(p)
    return sorted(paths)


def main() -> int:
    errors: list[str] = []

    for rel in REQUIRED_FILES:
        if not (ROOT / rel).is_file():
            errors.append(f"Missing required repository file: {rel}")

    files = tracked_or_repo_files()
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        if rel.startswith("dist/") or rel.startswith(".exam-prep/"):
            errors.append(f"Unexpected artifact or hidden state tracked/unignored: {rel}")
            continue
        if p.name in {".DS_Store", "Thumbs.db"} or p.suffix in {".pyc", ".zip"}:
            errors.append(f"Unexpected binary/temporary file in repo: {rel}")
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"Non-UTF-8 file found: {rel}")
            continue

        # Skip self regex definitions in tools/audit_repo.py
        if rel == "tools/audit_repo.py":
            continue

        for lineno, line in enumerate(text.splitlines(), start=1):
            for pattern, label in FORBIDDEN_PATTERNS:
                if label is None:
                    continue
                if pattern.search(line):
                    if "Windows user path" in label and ALLOWED_PLACEHOLDER_WIN.search(line):
                        continue
                    errors.append(f"{rel}:{lineno}: {label}: {line.strip()[:120]}")

    # License consistency checks
    license_text = " ".join((ROOT / "LICENSE").read_text(encoding="utf-8").split())
    for required_phrase in [
        "louaikrara",
        "https://github.com/louaikrara/study-plan",
        "SOURCE-AVAILABLE",
        "NOT an Open Source Initiative (OSI) approved Open Source license",
        "USER OUTPUTS",
        "GitHub's Terms of Service",
    ]:
        if required_phrase not in license_text:
            errors.append(f"LICENSE missing required clause/phrase: {required_phrase}")

    readme_text = (ROOT / "README.md").read_text(encoding="utf-8") if (ROOT / "README.md").is_file() else ""
    if "source-available" not in readme_text.lower():
        errors.append("README.md must clearly label the project as source-available")
    if "npx " in readme_text.lower():
        errors.append("README.md contains unverified npx claim")

    if errors:
        for err in errors:
            print(f"AUDIT FAIL: {err}", file=sys.stderr)
        return 1

    print(f"AUDIT OK: checked {len(files)} files with 0 issues.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
