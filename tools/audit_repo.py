"""Audit repository files, distribution manifest, installers, URLs, archives, and license consistency."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_NAME = "distribution-manifest.json"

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

STALE_LICENSE_PATTERNS = [
    (re.compile(r"source[\s-]+available", re.I), "Stale source-available license reference"),
    (re.compile(r"No-Sale\s+License", re.I), "Stale No-Sale License reference"),
    (re.compile(r"study-plan/NOTICE\.txt|\[NOTICE\]\(NOTICE\)", re.I), "Stale NOTICE license reference"),
]

CANONICAL_MIT_LICENSE = " ".join(
    """MIT License

Copyright (c) 2026 louaikrara

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.""".split()
)

PACKAGED_DIRS = ("scripts/", "references/", "assets/", "agents/")
FORBIDDEN_WEB_PREFIXES = ("scripts/", "tests/", "tools/", ".github/")
FORBIDDEN_WEB_DISPOSITIONS = {"runtime_helper", "development", "development_test", "release_tooling", "reference", "skill_core", "skill_metadata"}

PINNED_URL_PATTERNS = [
    re.compile(r"https://raw\.githubusercontent\.com/louaikrara/study-plan/([^/\s\"'`)>]+)"),
    re.compile(r"https://github\.com/louaikrara/study-plan/releases/download/([^/\s\"'`)>]+)"),
    re.compile(r"https://github\.com/louaikrara/study-plan/releases/tag/([^/\s\"'`)>]+)"),
]

PINNED_ARCHIVE_RE = re.compile(r"\bstudy-plan-(?:web-skill-)?(v\d+\.\d+\.\d+)\.zip\b")

LOCAL_TRACK2_PATHS: frozenset[str] = frozenset({
    "SKILL.md",
    "agents/openai.yaml",
    "references/intake.md",
    "references/planning.md",
    "references/outputs.md",
    "references/delegation.md",
})
EXAMPLE_TRACK2_PREFIX = "examples/"
TRACK2_TEXT_SUFFIXES: frozenset[str] = frozenset({".md", ".txt", ".yaml", ".yml"})

LOCAL_STRATEGY_REGRESSION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:80/20\s+or\s+excellence|excellence\s+or\s+80/20)\b", re.I), "selectable 80/20 vs Excellence strategy"),
    (re.compile(r"\b(?:80/20\s+(?:strategy|mode|example)|excellence\s+(?:strategy|mode))\b", re.I), "retired 80/20 or Excellence mode/strategy"),
    (re.compile(r"\bchoose\b[^\n]{0,40}\b80/20\b", re.I), "selectable 80/20 choice prompt"),
    (re.compile(r"\b(?:a\s+80/20|b\s+excellence|80/20\s*\(a\)|excellence\s*\(b\))\b", re.I), "selectable A/B strategy option"),
    (re.compile(r"\bstudy\s+strategy\b", re.I), "study strategy intake prompt"),
    (re.compile(r"\bcapture\b[^\n]{0,40}\bstrategy\b", re.I), "strategy capture requirement"),
    (re.compile(r"\bstrategy[_\s]+fit\b", re.I), "retired strategy_fit review area"),
    (re.compile(r"(?:##\s*optional\s+work|\boptional\s+work\b)", re.I), "retired Optional work grouping"),
)

LOCAL_LANGUAGE_REGRESSION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:d\s+custom\s+mix|custom\s+mix|custom\s+mixed-language)\b", re.I), "retired custom mixed-language option"),
    (re.compile(r"\blanguage_mix_instructions\b", re.I), "retired language_mix_instructions prompt/field"),
    (re.compile(r"\bmixing\s+instructions\b", re.I), "retired mixing instructions prompt/field"),
)

BIDI_CONTROL_CHAR_RE = re.compile(r"[\u200e\u200f\u2066-\u2069]")
LOCAL_BIDI_RULE_RE = re.compile(
    r"\b(?:emit|insert|add|wrap|inject|surround|prefix|suffix|generate)\b[^\n]{0,40}\b(?:RLM|LRM|LRI|RLI|FSI|PDI|bidi\s+(?:control|isolate|marker)s?|RTL\s+markers?)\b",
    re.I,
)
_CLAUSE_NEGATION_RE = re.compile(r"\b(?:never|not|no|zero|without|avoid|forbid|reject|stop|don't)\b", re.I)

PREVIEW_GATE_REQUIRED_DOCS: frozenset[str] = frozenset({
    "SKILL.md",
    "references/outputs.md",
})
PREVIEW_GATE_REQUIRED_TOKENS: tuple[str, ...] = ("zed_preview.py", "zed-preview.json")
PREVIEW_SPLIT_REQUIRED_TOKENS: tuple[str, ...] = (
    "ordinary_links",
    "portable_pdf_references",
    "native_pdf_navigation",
)
LEGACY_COMBINED_PREVIEW_CHECK_RE = re.compile(r"\blinks_and_pdf_jumps\b")
_HISTORICAL_PRESERVATION_RE = re.compile(
    r"\b(?:historical|legacy|retired|old\s+schema|preserve|previous)\b",
    re.I,
)
LOCAL_RETIRED_UNDO_RE = re.compile(r'checklist\.py"?\s+undo\b', re.I)

CONTRIBUTOR_AGENT_DOCS: tuple[str, ...] = (
    "AGENTS.md",
    "CODING_STANDARDS.md",
    "docs/agents/domain.md",
    "docs/agents/issue-tracker.md",
)
_CONTRIBUTOR_DOC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (rel, re.compile(rf"(?<![A-Za-z0-9_.-]){re.escape(rel)}(?![A-Za-z0-9_.-])", re.I))
    for rel in CONTRIBUTOR_AGENT_DOCS
)
_CONTRIBUTOR_AGENTS_DIR_RE = re.compile(r"(?<![A-Za-z0-9_.-])docs/agents\**(?:/|$|[\s\"'`,);:}&|])", re.I)
_POLICY_INTRO = r"(?:including|such\s+as|e\.g\.,?)"
_POLICY_MARKDOWN = r"(?:`markdown`|markdown)"
_POLICY_PATH_SEG = r"\.?[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*"
_POLICY_PATH_TOKEN = (
    rf"\.?[A-Za-z0-9_-]+(?:(?:\.[A-Za-z0-9_-]+)+(?:/{_POLICY_PATH_SEG})*"
    rf"|(?:/{_POLICY_PATH_SEG})+)"
)
_POLICY_PATH = rf"(?:`{_POLICY_PATH_TOKEN}`|{_POLICY_PATH_TOKEN})"
_POLICY_ITEM = (
    rf"(?:not\s+(?:only|just)\s+(?:in\s+)?{_POLICY_MARKDOWN}(?:\s+files)?"
    rf"|non-{_POLICY_MARKDOWN}\s+(?:files|metadata)(?:\s+(?:such\s+as|e\.g\.,?)\s+{_POLICY_PATH})?"
    r"|standalone\s+prompts?"
    rf"|{_POLICY_PATH})"
)
_POLICY_EXAMPLE = (
    rf"\((?:{_POLICY_INTRO}\s+)?{_POLICY_ITEM}"
    rf"(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+){_POLICY_ITEM})*\)"
)
AGENT_DOC_POLICY_RE = re.compile(
    r"^(?:(?:[-*+]|\d+\.)\s+)?"
    r"(?:\*\*(?:Agent-consumed documents|Documentation(?: standard)?):\*\*\s+)?"
    r"(?:always\s+)?apply\s+`?(?-i:/writing-for-agents)`?(?![A-Za-z0-9_/-])"
    r"\s+when(?:ever)?\s+creating\s+or\s+updating\s+any\s+agent-consumed\s+document"
    r"(?:\s+in\s+this\s+repository)?"
    rf"(?:\s+{_POLICY_EXAMPLE}|\s*,\s*e\.g\.,?\s+{_POLICY_PATH})?"
    r"(?:\s*,\s*|\s+)regardless\s+of\s+(?:the\s+)?file\s+extension"
    rf"(?:\s+{_POLICY_EXAMPLE})?\.?$",
    re.I,
)
_MARKDOWN_UNIT_START_RE = re.compile(r"^(?:[-*+]\s|\d+\.\s)")
_MARKDOWN_HEADING_RE = re.compile(r"^#{1,6}(?:\s|$)")
_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
_INSTALLER_NAMES: tuple[str, ...] = ("install.sh", "install.ps1")


def _local_texts(root: Path, tracked_files: list[Path]) -> Iterator[tuple[str, str]]:
    for path in tracked_files:
        rel = path.relative_to(root).as_posix()
        if path.suffix not in TRACK2_TEXT_SUFFIXES:
            continue
        if rel in LOCAL_TRACK2_PATHS or rel.startswith(EXAMPLE_TRACK2_PREFIX):
            try:
                yield rel, path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue  # The general file audit already reports invalid UTF-8.


def audit_local_strategy_contract(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    """Reject stale selectable 80/20 vs Excellence strategy wording in tracked local assets and examples."""
    for rel, text in _local_texts(root, tracked_files):
        for lineno, line in enumerate(text.splitlines(), start=1):
            for pat, label in LOCAL_STRATEGY_REGRESSION_PATTERNS:
                if pat.search(line):
                    errors.append(
                        f"{rel}:{lineno}: local strategy contract violation ({label}): {line.strip()[:120]}"
                    )


def audit_local_language_contract(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    """Reject retired custom mixed-language wording in tracked local assets and examples."""
    for rel, text in _local_texts(root, tracked_files):
        for lineno, line in enumerate(text.splitlines(), start=1):
            for pat, label in LOCAL_LANGUAGE_REGRESSION_PATTERNS:
                if pat.search(line):
                    errors.append(
                        f"{rel}:{lineno}: local language contract violation ({label}): {line.strip()[:120]}"
                    )


def audit_local_bidi_contract(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    """Reject literal Unicode bidi controls and generated RTL-marker rules in tracked local assets and examples."""
    for rel, text in _local_texts(root, tracked_files):
        for lineno, line in enumerate(text.splitlines(), start=1):
            ctrl = BIDI_CONTROL_CHAR_RE.search(line)
            if ctrl:
                errors.append(
                    f"{rel}:{lineno}: local bidi contract violation (literal U+{ord(ctrl.group(0)):04X} control)"
                )
            for match in LOCAL_BIDI_RULE_RE.finditer(line):
                clause_prefix = re.split(r"[.;!]", line[: match.start()])[-1]
                if _CLAUSE_NEGATION_RE.search(clause_prefix):
                    continue
                errors.append(
                    f"{rel}:{lineno}: local bidi contract violation (generated RTL-marker rule): {line.strip()[:120]}"
                )


def audit_local_preview_and_manual_contract(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    """Require Zed preview gate references and reject retired checklist.py undo workflows in tracked local assets."""
    for rel, text in _local_texts(root, tracked_files):
        if rel in PREVIEW_GATE_REQUIRED_DOCS:
            for token in PREVIEW_GATE_REQUIRED_TOKENS:
                if token not in text:
                    errors.append(
                        f"{rel}: local preview gate contract violation (missing required reference {token!r})"
                    )
        for lineno, line in enumerate(text.splitlines(), start=1):
            if LOCAL_RETIRED_UNDO_RE.search(line):
                errors.append(
                    f"{rel}:{lineno}: local preview/manual contract violation (retired checklist.py undo workflow): {line.strip()[:120]}"
                )


def audit_local_portable_preview_contract(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    """Require split portable preview checks in local docs and reject live regressions to links_and_pdf_jumps."""
    tracked_by_rel = {p.relative_to(root).as_posix(): p for p in tracked_files}
    targets: list[tuple[str, str]] = list(_local_texts(root, tracked_files))
    for web_rel in WEB_ASSET_PATHS:
        web_path = tracked_by_rel.get(web_rel)
        if web_path is not None and web_path.is_file():
            try:
                targets.append((web_rel, web_path.read_text(encoding="utf-8")))
            except UnicodeDecodeError:
                continue

    for rel, text in targets:
        if rel in PREVIEW_GATE_REQUIRED_DOCS:
            for token in PREVIEW_SPLIT_REQUIRED_TOKENS:
                if token not in text:
                    errors.append(
                        f"{rel}: local portable preview contract violation (missing required check reference {token!r})"
                    )
        for lineno, line in enumerate(text.splitlines(), start=1):
            for match in LEGACY_COMBINED_PREVIEW_CHECK_RE.finditer(line):
                before = re.split(r"[.;!]", line[: match.start()])[-1]
                after = re.split(r"[.;!]", line[match.end() :])[0]
                clause = f"{before} {after}"
                if _HISTORICAL_PRESERVATION_RE.search(clause):
                    continue
                errors.append(
                    f"{rel}:{lineno}: local portable preview contract violation (retired combined links_and_pdf_jumps check): {line.strip()[:120]}"
                )


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def git_ls_files(root: Path, *extra_args: str) -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-z", *extra_args],
        cwd=root,
        capture_output=True,
        check=True,
    )
    paths: list[Path] = []
    for raw in result.stdout.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8")
        p = root / rel
        if p.is_file():
            paths.append(p)
    return sorted(paths)


def tracked_or_repo_files(root: Path) -> list[Path]:
    return sorted(
        set(git_ls_files(root, "--cached"))
        | set(git_ls_files(root, "--others", "--exclude-standard"))
    )


def parse_sh_skill_files(text: str) -> list[str] | None:
    m = re.search(r"SKILL_FILES=\(\s*(.*?)\s*\)", text, flags=re.S)
    if not m:
        return None
    return re.findall(r'"([^"]+)"', m.group(1))


def parse_ps1_skill_files(text: str) -> list[str] | None:
    m = re.search(r"\$SkillFiles\s*=\s*@\((.*?)\)", text, flags=re.S)
    if not m:
        return None
    return re.findall(r'"([^"]+)"', m.group(1))


def check_list_parity(label: str, actual: list[str] | None, expected: list[str], errors: list[str]) -> None:
    if actual is None:
        errors.append(f"{label}: could not parse skill file list.")
        return
    missing = [item for item in expected if item not in actual]
    extra = [item for item in actual if item not in expected]
    if missing:
        errors.append(f"{label}: missing entries compared to distribution manifest: {', '.join(missing)}")
    if extra:
        errors.append(f"{label}: unexpected entries not in distribution manifest: {', '.join(extra)}")
    if not missing and not extra and actual != expected:
        errors.append(f"{label}: entry order differs from distribution manifest.")


def audit_manifest_and_installers(
    root: Path,
    tracked_files: list[Path],
    version: str,
    errors: list[str],
    untracked_files: list[Path] | None = None,
) -> dict | None:
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file():
        errors.append(f"Missing required authoritative manifest: {MANIFEST_NAME}")
        return None

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"Invalid {MANIFEST_NAME}: {exc}")
        return None

    if manifest.get("version") != version:
        errors.append(f"{MANIFEST_NAME}: version {manifest.get('version')!r} does not match VERSION {version!r}")

    declared = manifest.get("files")
    if not isinstance(declared, dict) or not declared:
        errors.append(f"{MANIFEST_NAME}: 'files' must be a non-empty object.")
        return manifest

    prep = declared.get("scripts/doc_prep.py", {})
    if (not isinstance(prep, dict) or prep.get("disposition") != "runtime_helper"
            or prep.get("local") is not True or prep.get("web") is not False or prep.get("release") is not True):
        errors.append(f"{MANIFEST_NAME}: scripts/doc_prep.py must be a local runtime helper included in the release and excluded from web")

    # Verify every declared file exists and has explicit membership flags
    for rel, entry in declared.items():
        if not isinstance(entry, dict):
            errors.append(f"{MANIFEST_NAME}: entry for {rel} must be an object.")
            continue
        for key in ("disposition", "local", "web", "release"):
            if key not in entry:
                errors.append(f"{MANIFEST_NAME}: entry for {rel} missing required key {key!r}.")
        if not (root / rel).is_file():
            errors.append(f"{MANIFEST_NAME}: declared file does not exist: {rel}")

        if entry.get("web"):
            disp = str(entry.get("disposition", ""))
            arc = str(entry.get("web_archive_path", ""))
            if rel.startswith(FORBIDDEN_WEB_PREFIXES) or disp in FORBIDDEN_WEB_DISPOSITIONS:
                errors.append(f"{MANIFEST_NAME}: forbidden file in web membership: {rel} (disposition={disp})")
            if not arc.startswith("study-plan/"):
                errors.append(f"{MANIFEST_NAME}: web_archive_path must start with 'study-plan/': {rel} -> {arc!r}")
            if any(part.startswith(".") for part in Path(arc).parts):
                errors.append(f"{MANIFEST_NAME}: web_archive_path must not contain hidden segments: {arc!r}")
            if Path(arc).suffix not in {".md", ".txt"}:
                errors.append(f"{MANIFEST_NAME}: web_archive_path must be plain-text (.md/.txt): {arc!r}")

    # Verify every tracked file has an explicit disposition
    non_pkg = manifest.get("non_packaged", {})
    non_pkg_exact = non_pkg.get("exact", {})
    non_pkg_prefixes = non_pkg.get("prefixes", {})
    for p in tracked_files:
        rel = p.relative_to(root).as_posix()
        if rel in declared:
            continue
        if rel.startswith(PACKAGED_DIRS):
            errors.append(f"{MANIFEST_NAME}: undeclared packaged-directory file: {rel}")
            continue
        if rel in non_pkg_exact or any(rel.startswith(pref) for pref in non_pkg_prefixes):
            continue
        errors.append(f"{MANIFEST_NAME}: tracked file has no declared disposition: {rel}")

    # Retain detection of undeclared new files dropped into packaged directories
    for p in untracked_files or ():
        rel = p.relative_to(root).as_posix()
        if rel in declared:
            continue
        if rel.startswith(PACKAGED_DIRS):
            errors.append(f"{MANIFEST_NAME}: undeclared packaged-directory file: {rel}")

    local_expected = [rel for rel, entry in declared.items() if isinstance(entry, dict) and entry.get("local")]
    py_helpers = [rel for rel in local_expected if rel.endswith(".py")]
    tag = f"v{version}"

    # Verify install.sh
    sh_path = root / "install.sh"
    if not sh_path.is_file():
        errors.append("Missing required repository file: install.sh")
    else:
        sh_text = sh_path.read_text(encoding="utf-8")
        check_list_parity("install.sh SKILL_FILES", parse_sh_skill_files(sh_text), local_expected, errors)
        if f'DEFAULT_REF="{tag}"' not in sh_text:
            errors.append(f'install.sh: expected DEFAULT_REF="{tag}"')
        if '"$rel" == *.py' not in sh_text:
            for helper in py_helpers:
                if helper not in sh_text:
                    errors.append(f"install.sh: Python syntax check omits helper {helper}")

    # Verify install.ps1
    ps_path = root / "install.ps1"
    if not ps_path.is_file():
        errors.append("Missing required repository file: install.ps1")
    else:
        ps_bytes = ps_path.read_bytes()
        if ps_bytes.startswith(b"\xef\xbb\xbf"):
            errors.append("install.ps1: must not contain a UTF-8 BOM (keep pure ASCII for Windows PowerShell 5.1 compatibility)")
        non_ascii_idx = next((idx for idx, byte in enumerate(ps_bytes) if byte >= 128), None)
        if non_ascii_idx is not None:
            line_no = ps_bytes[:non_ascii_idx].count(b"\n") + 1
            errors.append(
                f"install.ps1:{line_no}: must be pure ASCII for Windows PowerShell 5.1 compatibility "
                f"(found byte 0x{ps_bytes[non_ascii_idx]:02x}; use [char]0x... escapes instead)"
            )
        ps_text = ps_bytes.decode("utf-8")
        check_list_parity("install.ps1 $SkillFiles", parse_ps1_skill_files(ps_text), local_expected, errors)
        if f'[string]$Ref = "{tag}"' not in ps_text:
            errors.append(f'install.ps1: expected [string]$Ref = "{tag}"')
        if "*.py" not in ps_text:
            for helper in py_helpers:
                win_helper = helper.replace("/", "\\")
                if helper not in ps_text and win_helper not in ps_text:
                    errors.append(f"install.ps1: Python syntax check omits helper {helper}")

    return manifest


def audit_pinned_urls(root: Path, files: list[Path], manifest: dict | None, version: str, errors: list[str]) -> None:
    tag = f"v{version}"
    url_cfg = (manifest or {}).get("url_audit", {})
    exempt_paths = set(url_cfg.get("exempt_paths", ["CHANGELOG.md"]))
    exempt_prefixes = tuple(url_cfg.get("exempt_prefixes", ["tests/fixtures/"]))
    allow_main_markers = tuple(m.lower() for m in url_cfg.get("allow_main_branch_markers", ["--ref main", "-ref main", "track latest main"]))

    for p in files:
        rel = p.relative_to(root).as_posix()
        if rel == "tools/audit_repo.py" or rel in exempt_paths or rel.startswith(exempt_prefixes):
            continue
        if p.suffix not in {".md", ".yaml", ".yml", ".sh", ".ps1", ".txt"}:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        lines = text.splitlines()
        for idx, line in enumerate(lines, start=1):
            prev_line = lines[idx - 2].lower() if idx >= 2 else ""
            context = f"{prev_line} {line.lower()}"
            for pat in PINNED_URL_PATTERNS:
                for m in pat.finditer(line):
                    ref = m.group(1)
                    if ref == tag:
                        continue
                    if ref == "main" and any(marker in context for marker in allow_main_markers):
                        continue
                    errors.append(f"{rel}:{idx}: outdated or unexpected pinned URL ref {ref!r} (expected {tag!r}): {m.group(0)}")
            for m in PINNED_ARCHIVE_RE.finditer(line):
                ref = m.group(1)
                if ref != tag:
                    errors.append(f"{rel}:{idx}: outdated release archive reference {ref!r} (expected {tag!r}): {m.group(0)}")


WEB_ASSET_PATHS: tuple[str, ...] = (
    "assets/web-skill/SKILL.md",
    "assets/STUDY_PLAN_GEMINI.md",
    "assets/STUDY_PLAN_BASIC_CHAT.md",
)

WEB_ASSET_BIDI_CONTROL_RE = re.compile(r"[\u200e\u200f\u2066-\u2069]")

WEB_ASSET_STALE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bchoose\s+80/20\b", re.I), "stale selectable 80/20 vs Excellence strategy prompt"),
    (re.compile(r"\b(?:80/20|excellence)\s+strategy\b", re.I), "stale selectable strategy terminology"),
    (re.compile(r"\bcustom\s+mix\b", re.I), "stale custom mixed-language prompt"),
    (re.compile(r"\bhow\s+to\s+handle\s+technical\s+vocabulary\b", re.I), "stale mixed-language technical vocabulary follow-up"),
    (
        re.compile(r"\b(?:insert|emit|add|use|wrap\s+with)\s+(?:unicode\s+)?(?:rlm|lrm|lri|rli|fsi|pdi)\b", re.I),
        "stale generated Unicode bidi marker rule",
    ),
    (re.compile(r"\bexplicit\s+undo\b", re.I), "stale explicit undo workflow rule"),
)

WEB_ASSET_REQUIRED_MARKERS: tuple[tuple[str, str], ...] = (
    ("essential", "Essential (80/20) progressive section"),
    ("road to excellence", "Road to Excellence progressive section"),
    ("milestone", "manual Essential milestone checkbox"),
    ("zero prior knowledge", "zero-prior-knowledge default"),
    ("missing foundation", "inline missing-foundation callout"),
    ("disjoint", "disjoint targeted prerequisite reading"),
    ("reading minimality", "independent reading-minimality challenge"),
    ("verbatim", "verbatim original source titles/labels"),
    ("arabic, english, or french", "standalone Arabic, English, or French language rule"),
    ("bidi", "zero generated Unicode bidi controls rule"),
    ("44", "phone-width (~44 char) wrapped mobile checklist rule"),
    ("unicode math", "Unicode math + inline code rule"),
    ("zed", "Zed Markdown preview target and Arabic formatting"),
    ("unverified", "honest unverified live Zed preview disclosure"),
)


LOCAL_WORKFLOW_DIRECTIVES = {
    "SKILL.md": ("role-assignment table", "doc_prep.py", "prerequisite-graph.json",
                 "selection-rationale.json", "five mandatory audits", "semantic digest",
                 "retry only missing or rejected slices", "already approved"),
    "references/intake.md": ("role-assignment table", "high + vision", "medium + vision",
                             "explicit intake override"),
    "references/delegation.md": ("doc_prep.py", "already approved", "missing or rejected slices"),
    "references/planning.md": ("prerequisite-graph.json", "selection-rationale.json",
                               "five mandatory audits", "semantic digest"),
    "references/outputs.md": ("semantic digest", "cache hits", "slice retries", "unavailable"),
}
BROWSER_WORKFLOW_DIRECTIVES = (
    "five mandatory audits", "evidence (", "foundations (", "minimality (", "coverage (",
    "progression (", "distinct learning value", "skip repetitive drills",
    "recursive prerequisites", "course, td, tp", "diagrams", "unverified visual as an evidence gap",
)


def check_workflow_directives(rel: str, text: str, markers: tuple[str, ...], errors: list[str]) -> None:
    lowered = text.lower()
    for marker in markers:
        if marker not in lowered:
            errors.append(f"{rel}: missing Track 3 directive {marker!r}")


def audit_workflow_directives(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    for rel, text in _local_texts(root, tracked_files):
        if rel in LOCAL_WORKFLOW_DIRECTIVES:
            check_workflow_directives(rel, text, LOCAL_WORKFLOW_DIRECTIVES[rel], errors)


def browser_instructions(rel: str, text: str) -> str:
    """Check the prompt a student copies, excluding metadata and follow-up prompts."""
    if rel == "assets/web-skill/SKILL.md":
        return text.split("---", 2)[-1].strip()
    blocks = re.findall(r"^```text\n(.*?)\n```", text, re.M | re.S)
    index = 2 if rel == "assets/STUDY_PLAN_GEMINI.md" else 0
    return blocks[index].strip() if len(blocks) > index else ""


def audit_domain_terms(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    tracked = {p.relative_to(root).as_posix() for p in tracked_files}
    for rel in ("GLOSSARY.md", *LOCAL_TRACK2_PATHS, *WEB_ASSET_PATHS):
        if rel not in tracked or not (root / rel).is_file():
            if rel == "GLOSSARY.md":
                errors.append("Missing tracked GLOSSARY.md")
            continue
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if rel == "GLOSSARY.md":
            for term in ("Question type", "Evidence gap"):
                if not re.search(rf"^\*\*{term}\*\*:\n\S", text, re.M):
                    errors.append(f"{rel}: missing definition for {term}")
            text = text.replace("_Avoid_: Question family, exercise family", "")
        if re.search(r"\bquestion[\s_-]+famil(?:y|ies)\b", text, re.I):
            errors.append(f"{rel}: retired terminology, use question type")


def audit_web_assets(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    """Audit tracked web/chat assets for workflow parity and zero stale regressions."""
    tracked_by_rel = {p.relative_to(root).as_posix(): p for p in tracked_files}
    for rel in WEB_ASSET_PATHS:
        path = tracked_by_rel.get(rel)
        if path is None or not path.is_file():
            errors.append(f"Missing tracked web/chat asset: {rel}")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"{rel}: non-UTF-8 web/chat asset")
            continue

        for lineno, line in enumerate(text.splitlines(), start=1):
            if WEB_ASSET_BIDI_CONTROL_RE.search(line):
                errors.append(f"{rel}:{lineno}: literal Unicode bidi control character is forbidden in web/chat assets")
            for pattern, label in WEB_ASSET_STALE_PATTERNS:
                if pattern.search(line):
                    errors.append(f"{rel}:{lineno}: {label}: {line.strip()[:120]}")

        lowered = text.lower()
        check_workflow_directives(rel, browser_instructions(rel, text), BROWSER_WORKFLOW_DIRECTIVES, errors)
        for token, description in WEB_ASSET_REQUIRED_MARKERS:
            if token not in lowered:
                errors.append(f"{rel}: missing required Track 2 directive ({description}): expected {token!r}")


def audit_dist_dir(root: Path, dist_dir: Path, manifest: dict, version: str, errors: list[str]) -> None:
    declared = manifest.get("files", {})
    release_cfg = manifest.get("release", {})
    local_cfg = release_cfg.get("local_zip", {})
    web_cfg = release_cfg.get("web_zip", {})
    local_prefix = local_cfg.get("root_prefix", "study-plan")
    local_name = local_cfg.get("name_template", "study-plan-v{version}.zip").format(version=version)
    web_name = web_cfg.get("name_template", "study-plan-web-skill-v{version}.zip").format(version=version)
    sums_name = release_cfg.get("checksums", "SHA256SUMS.txt")

    if not dist_dir.is_dir():
        errors.append(f"Distribution directory does not exist: {dist_dir}")
        return

    local_expected = {
        f"{local_prefix}/{rel}": root / rel
        for rel, entry in declared.items()
        if isinstance(entry, dict) and entry.get("local")
    }
    web_expected = {
        entry["web_archive_path"]: root / rel
        for rel, entry in declared.items()
        if isinstance(entry, dict) and entry.get("web") and entry.get("web_archive_path")
    }
    standalone_expected = {
        entry["standalone_artifact"]: root / rel
        for rel, entry in declared.items()
        if isinstance(entry, dict) and entry.get("standalone_artifact")
    }

    local_zip = dist_dir / local_name
    if not local_zip.is_file():
        errors.append(f"Missing local release archive: {local_zip}")
    else:
        with zipfile.ZipFile(local_zip, "r") as zf:
            names = set(zf.namelist())
            missing = sorted(set(local_expected) - names)
            extra = sorted(names - set(local_expected))
            if missing:
                errors.append(f"{local_name}: missing entries: {', '.join(missing)}")
            if extra:
                errors.append(f"{local_name}: unexpected entries: {', '.join(extra)}")
            for arcname, src in local_expected.items():
                if arcname in names and src.is_file() and zf.read(arcname) != src.read_bytes():
                    errors.append(f"{local_name}: content mismatch for {arcname}")

    web_zip = dist_dir / web_name
    if not web_zip.is_file():
        errors.append(f"Missing web skill archive: {web_zip}")
    else:
        with zipfile.ZipFile(web_zip, "r") as zf:
            names = set(zf.namelist())
            missing = sorted(set(web_expected) - names)
            extra = sorted(names - set(web_expected))
            if missing:
                errors.append(f"{web_name}: missing entries: {', '.join(missing)}")
            if extra:
                errors.append(f"{web_name}: unexpected entries: {', '.join(extra)}")
            for arcname in sorted(names):
                if not arcname.startswith("study-plan/") or Path(arcname).suffix not in {".md", ".txt"}:
                    errors.append(f"{web_name}: forbidden web archive entry: {arcname}")
                if any(part.startswith(".") for part in Path(arcname).parts):
                    errors.append(f"{web_name}: hidden entry in web archive: {arcname}")
            for arcname, src in web_expected.items():
                if arcname in names and src.is_file() and zf.read(arcname) != src.read_bytes():
                    errors.append(f"{web_name}: content mismatch for {arcname}")

    for artifact_name, src in standalone_expected.items():
        dst = dist_dir / artifact_name
        if not dst.is_file():
            errors.append(f"Missing standalone release asset: {dst}")
        elif src.is_file() and dst.read_bytes() != src.read_bytes():
            errors.append(f"{artifact_name}: content mismatch with {src.relative_to(root).as_posix()}")

    sums_path = dist_dir / sums_name
    if not sums_path.is_file():
        errors.append(f"Missing checksum file: {sums_path}")
    else:
        recorded: dict[str, str] = {}
        for lineno, line in enumerate(sums_path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            parts = line.split("  ", 1)
            if len(parts) != 2:
                errors.append(f"{sums_name}:{lineno}: malformed checksum line: {line!r}")
                continue
            recorded[parts[1].strip()] = parts[0].strip().lower()
        expected_artifacts = [local_name, web_name, *sorted(standalone_expected)]
        for name in expected_artifacts:
            ap = dist_dir / name
            if name not in recorded:
                errors.append(f"{sums_name}: missing checksum entry for {name}")
            elif ap.is_file():
                actual = sha256_file(ap).lower()
                if recorded[name] != actual:
                    errors.append(f"{sums_name}: checksum mismatch for {name} (expected {recorded[name]}, got {actual})")


def audit_license_consistency(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    license_path = root / "LICENSE"
    if not license_path.is_file():
        errors.append("Missing required repository file: LICENSE")
    else:
        license_text = " ".join(license_path.read_text(encoding="utf-8").split())
        if license_text != CANONICAL_MIT_LICENSE:
            errors.append("LICENSE does not match canonical MIT License text for Copyright (c) 2026 louaikrara")

    readme_path = root / "README.md"
    readme_text = readme_path.read_text(encoding="utf-8") if readme_path.is_file() else ""
    if "mit license" not in readme_text.lower():
        errors.append("README.md must reference the MIT License")

    for p in tracked_files:
        rel = p.relative_to(root).as_posix()
        if rel in {"CHANGELOG.md", "tools/audit_repo.py"}:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for pattern, label in STALE_LICENSE_PATTERNS:
            for match in pattern.finditer(text):
                lineno = text.count("\n", 0, match.start()) + 1
                snippet = " ".join(match.group(0).split())[:120]
                errors.append(f"{rel}:{lineno}: {label}: {snippet}")


def _strip_html_comments(line: str, in_comment: bool) -> tuple[str, bool, bool]:
    out: list[str] = []
    pos = 0
    had_comment = in_comment
    while pos < len(line):
        marker = "-->" if in_comment else "<!--"
        idx = line.find(marker, pos)
        if idx == -1:
            if not in_comment:
                out.append(line[pos:])
            break
        if not in_comment:
            out.append(line[pos:idx])
            had_comment = True
        pos = idx + len(marker)
        in_comment = not in_comment
    return "".join(out), in_comment, had_comment


def _markdown_units(text: str) -> list[str]:
    """Strip comments, fences, and indented code blocks; return paragraph/list/heading units."""
    units: list[str] = []
    current: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    in_comment = False

    def flush() -> None:
        if current:
            units.append(" ".join(" ".join(current).split()))
            current.clear()

    for raw_line in text.splitlines():
        if fence_char is not None:
            close = raw_line.rstrip(" \t")
            lead = len(close) - len(close.lstrip(" "))
            body = close[lead:]
            if lead <= 3 and len(body) >= fence_len and body == fence_char * len(body):
                fence_char, fence_len = None, 0
            continue

        if not in_comment and not current:
            raw_expanded = raw_line.expandtabs(4)
            if len(raw_expanded) - len(raw_expanded.lstrip(" ")) >= 4:
                continue

        line, in_comment, had_comment = _strip_html_comments(raw_line, in_comment)
        stripped = line.strip()
        if not stripped:
            if not had_comment:
                flush()
            continue

        expanded = line.expandtabs(4)
        if not current and len(expanded) - len(expanded.lstrip(" ")) >= 4:
            continue

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            marker, info = fence_match.group(1), fence_match.group(2)
            if not (marker[0] == "`" and "`" in info):
                flush()
                fence_char, fence_len = marker[0], len(marker)
                continue

        if _MARKDOWN_HEADING_RE.match(stripped):
            flush()
            units.append(stripped)
            continue

        if _MARKDOWN_UNIT_START_RE.match(stripped) and current:
            flush()
        current.append(stripped)

    flush()
    return units


def _has_affirmative_policy(unit: str) -> bool:
    return AGENT_DOC_POLICY_RE.fullmatch(unit) is not None


def _strip_installer_comments(text: str, is_powershell: bool) -> Iterator[tuple[int, str]]:
    """Strip Bash line comments or PowerShell line/block comments outside quotes and here-strings."""
    escape = "`" if is_powershell else "\\"
    quote: str | None = None
    in_block = False
    here_quote: str | None = None

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        out: list[str] = []
        i, n = 0, len(raw_line)
        closed_token = False
        if here_quote is not None:
            if not raw_line.startswith(here_quote + "@"):
                yield lineno, raw_line
                continue
            out.append(raw_line[:2])
            i, here_quote, closed_token = 2, None, True

        while i < n:
            ch = raw_line[i]
            nxt = raw_line[i + 1 : i + 2]
            if in_block:
                end = raw_line.find("#>", i)
                if end == -1:
                    break
                in_block, i = False, end + 2
                closed_token = True
                out.append(" ")
                continue
            if quote is not None:
                if (quote == '"' and ch == escape and i + 1 < n) or (is_powershell and ch == quote and nxt == quote):
                    out.append(raw_line[i : i + 2])
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                    closed_token = is_powershell
                out.append(ch)
                i += 1
                continue
            if ch == escape and i + 1 < n:
                out.append(raw_line[i : i + 2])
                i += 2
                closed_token = False
                continue
            if is_powershell and ch == "@" and nxt in ('"', "'") and not raw_line[i + 2 :].strip():
                out.append(raw_line[i:])
                here_quote = nxt
                break
            if is_powershell and ch == "<" and nxt == "#":
                in_block, i = True, i + 2
                closed_token = False
                continue
            if ch == "#" and (
                i == 0
                or closed_token
                or raw_line[i - 1] in " \t;|&("
                or (is_powershell and raw_line[i - 1] in "{})")
                # Only a simple standalone subshell is unambiguous. A word
                # expansion such as $(cmd)#tag can precede an active copy.
                or (not is_powershell and re.fullmatch(r"\s*\([\w \t.-]+\)", raw_line[:i]))
                or (is_powershell and raw_line[i - 1] == "]"
                    and re.search(r"(?:^|[\s;(])\$\w+\[\d+\]$", raw_line[:i]))
            ):
                break
            if ch in ('"', "'"):
                quote = ch
            closed_token = False
            out.append(ch)
            i += 1

        yield lineno, "".join(out)


def audit_contributor_agent_docs(
    root: Path,
    tracked_files: list[Path],
    manifest: dict | None,
    errors: list[str],
) -> None:
    """Require tracked non-packaged contributor steering docs, installer exclusion, and /writing-for-agents policy."""
    tracked_rels = {p.relative_to(root).as_posix() for p in tracked_files}
    if isinstance(manifest, dict):
        declared = manifest.get("files") if isinstance(manifest.get("files"), dict) else {}
        non_pkg = manifest.get("non_packaged") if isinstance(manifest.get("non_packaged"), dict) else {}
        non_pkg_exact = non_pkg.get("exact") if isinstance(non_pkg.get("exact"), dict) else {}
    else:
        declared = {}
        non_pkg_exact = {}

    for rel in CONTRIBUTOR_AGENT_DOCS:
        if rel not in tracked_rels or not (root / rel).is_file():
            errors.append(f"Missing tracked contributor agent doc: {rel}")
        if manifest is not None:
            if rel in declared:
                errors.append(f"{MANIFEST_NAME}: contributor agent doc must not be packaged in 'files': {rel}")
            if non_pkg_exact.get(rel) != "documentation":
                errors.append(
                    f"{MANIFEST_NAME}: contributor agent doc must be declared as 'documentation' "
                    f"under non_packaged.exact: {rel}"
                )

    for installer_name in _INSTALLER_NAMES:
        installer_path = root / installer_name
        if not installer_path.is_file():
            continue
        try:
            installer_text = installer_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        is_powershell = installer_name.endswith(".ps1")
        for lineno, line in _strip_installer_comments(installer_text, is_powershell=is_powershell):
            if not line.strip():
                continue
            normalized = re.sub(r"/+", "/", line.replace("\\", "/"))
            matched_agents_dir_doc = False
            for rel, pattern in _CONTRIBUTOR_DOC_PATTERNS:
                if pattern.search(normalized):
                    if rel.startswith("docs/agents/"):
                        matched_agents_dir_doc = True
                    errors.append(
                        f"{installer_name}:{lineno}: contributor agent doc must not be referenced in installer: {rel}"
                    )
            if not matched_agents_dir_doc and _CONTRIBUTOR_AGENTS_DIR_RE.search(normalized):
                errors.append(
                    f"{installer_name}:{lineno}: contributor agent doc directory must not be referenced in installer: docs/agents"
                )

    agents_path = root / "AGENTS.md"
    if "AGENTS.md" in tracked_rels and agents_path.is_file():
        try:
            agents_text = agents_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return  # The general file audit already reports invalid UTF-8.
        if not any(_has_affirmative_policy(unit) for unit in _markdown_units(agents_text)):
            errors.append(
                "AGENTS.md: must explicitly require /writing-for-agents when creating or updating "
                "any agent-consumed document regardless of file extension"
            )


_NON_TEXT_OPEN_RECEIVERS = frozenset({
    "os",
    "mod",
    "zipfile",
    "tarfile",
    "webbrowser",
    "fitz",
    "pdfplumber",
    "zf",
    "tf",
})
_UTF8_ENCODINGS = frozenset({"utf-8", "utf8", "utf-8-sig"})


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def audit_scripts_stdlib_only(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    script_files = [
        p for p in tracked_files
        if p.suffix == ".py" and p.relative_to(root).as_posix().startswith("scripts/")
    ]
    local_modules = {p.stem for p in script_files} | {"scripts"}
    allowed = set(sys.stdlib_module_names) | {"__future__"} | local_modules
    for p in script_files:
        rel = p.relative_to(root).as_posix()
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=rel)
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            errors.append(f"{rel}: failed to parse Python source for stdlib audit: {exc}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in allowed:
                        errors.append(f"{rel}:{node.lineno}: non-stdlib import in scripts/: {top!r}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top not in allowed:
                    errors.append(f"{rel}:{node.lineno}: non-stdlib import in scripts/: {top!r}")


def audit_python_utf8_io(root: Path, tracked_files: list[Path], errors: list[str]) -> None:
    py_files = [
        p for p in tracked_files
        if p.suffix == ".py"
        and p.relative_to(root).as_posix().startswith(("scripts/", "tests/"))
    ]
    for p in py_files:
        rel = p.relative_to(root).as_posix()
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=rel)
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            errors.append(f"{rel}: failed to parse Python source for UTF-8 I/O audit: {exc}")
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            enc_node: ast.AST | None = None
            call_label: str | None = None
            if isinstance(fn, ast.Attribute) and fn.attr in {"read_text", "write_text"}:
                call_label = fn.attr
                pos_idx = 0 if fn.attr == "read_text" else 1
                enc_node = kw.get("encoding") or (node.args[pos_idx] if len(node.args) > pos_idx else None)
            elif isinstance(fn, ast.Name) and fn.id == "open":
                call_label = "open"
                mode_val = _const_str(kw.get("mode") or (node.args[1] if len(node.args) >= 2 else None))
                if mode_val and "b" in mode_val:
                    continue
                enc_node = kw.get("encoding") or (node.args[3] if len(node.args) >= 4 else None)
            elif isinstance(fn, ast.Attribute) and fn.attr == "open":
                if isinstance(fn.value, ast.Name) and fn.value.id == "io":
                    call_label = "io.open"
                    mode_val = _const_str(kw.get("mode") or (node.args[1] if len(node.args) >= 2 else None))
                    if mode_val and "b" in mode_val:
                        continue
                    enc_node = kw.get("encoding") or (node.args[3] if len(node.args) >= 4 else None)
                elif isinstance(fn.value, ast.Name) and fn.value.id in _NON_TEXT_OPEN_RECEIVERS:
                    continue
                else:
                    call_label = "Path.open"
                    mode_val = _const_str(kw.get("mode") or (node.args[0] if len(node.args) >= 1 else None))
                    if mode_val and "b" in mode_val:
                        continue
                    enc_node = kw.get("encoding") or (node.args[2] if len(node.args) >= 3 else None)
            else:
                continue
            enc_val = _const_str(enc_node)
            if enc_val is None or enc_val.lower() not in _UTF8_ENCODINGS:
                errors.append(f"{rel}:{node.lineno}: {call_label}() missing explicit UTF-8 encoding")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(ROOT), help="Repository root to audit")
    parser.add_argument("--dist-dir", default=None, help="Optional built release directory to verify against manifest")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    errors: list[str] = []

    version_path = root / "VERSION"
    if not version_path.is_file():
        errors.append("Missing required repository file: VERSION")
        version = ""
    else:
        version = version_path.read_text(encoding="utf-8").strip().lstrip("v")

    tracked_files = git_ls_files(root, "--cached")
    untracked_files = git_ls_files(root, "--others", "--exclude-standard")
    files = sorted(set(tracked_files) | set(untracked_files))
    manifest = (
        audit_manifest_and_installers(root, tracked_files, version, errors, untracked_files=untracked_files)
        if version
        else None
    )

    for p in files:
        rel = p.relative_to(root).as_posix()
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

    if version:
        audit_pinned_urls(root, files, manifest, version, errors)

    audit_workflow_directives(root, tracked_files, errors)
    audit_domain_terms(root, tracked_files, errors)
    audit_web_assets(root, tracked_files, errors)

    if args.dist_dir and manifest and version:
        audit_dist_dir(root, Path(args.dist_dir).resolve(), manifest, version, errors)

    audit_local_strategy_contract(root, tracked_files, errors)
    audit_local_language_contract(root, tracked_files, errors)
    audit_local_bidi_contract(root, tracked_files, errors)
    audit_local_preview_and_manual_contract(root, tracked_files, errors)
    audit_local_portable_preview_contract(root, tracked_files, errors)

    audit_license_consistency(root, tracked_files, errors)
    audit_contributor_agent_docs(root, tracked_files, manifest, errors)
    audit_scripts_stdlib_only(root, tracked_files, errors)
    audit_python_utf8_io(root, tracked_files, errors)

    readme_text = (root / "README.md").read_text(encoding="utf-8") if (root / "README.md").is_file() else ""
    if "npx " in readme_text.lower():
        errors.append("README.md contains unverified npx claim")

    # Discovery metadata check
    openai_path = root / "agents" / "openai.yaml"
    if openai_path.is_file():
        meta = openai_path.read_text(encoding="utf-8").lower()
        for required_term in ("courses", "tds", "tps", "optional past exams"):
            if required_term not in meta:
                errors.append(f"agents/openai.yaml must explicitly mention {required_term!r}")

    if errors:
        for err in errors:
            print(f"AUDIT FAIL: {err}", file=sys.stderr)
        return 1

    print(f"AUDIT OK: checked {len(files)} files ({len(tracked_files)} tracked) with 0 issues.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
