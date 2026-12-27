"""Repository audit, web-skill packaging, parity, link, and release tests."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_release  # noqa: E402


def parse_web_skill() -> tuple[str, str, str]:
    raw = (ROOT / "assets" / "web-skill" / "SKILL.md").read_text(encoding="utf-8")
    parts = raw.split("---", 2)
    if len(parts) != 3 or parts[0].strip() != "":
        raise AssertionError("assets/web-skill/SKILL.md must start with YAML frontmatter delimited by ---")
    fm_lines = [line for line in parts[1].strip().splitlines() if line.strip()]
    meta: dict[str, str] = {}
    for line in fm_lines:
        if ":" not in line:
            raise AssertionError(f"Invalid YAML frontmatter line: {line}")
        k, v = line.split(":", 1)
        meta[k.strip()] = v.strip()
    return meta.get("name", ""), meta.get("description", ""), parts[2].strip()


def extract_fenced_blocks(text: str) -> list[tuple[str, str]]:
    return [
        (lang.strip(), body.strip())
        for lang, body in re.findall(r"```([a-zA-Z0-9_-]*)\n(.*?)\n```", text, flags=re.S)
    ]


class TestValidationAndRelease(unittest.TestCase):
    def test_audit_repo_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dist_dir = Path(tmp) / "dist"
            build_release.build_release(dist_dir)
            res = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "audit_repo.py"), "--dist-dir", str(dist_dir)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("AUDIT OK", res.stdout)

    def test_audit_repo_handles_non_ascii_tracked_paths(self) -> None:
        raw = subprocess.run(
            ["git", "ls-files", "-z", "--cached"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        ).stdout
        tracked = [p.decode("utf-8") for p in raw.split(b"\0") if p]
        non_ascii = [p for p in tracked if not p.isascii()]
        self.assertTrue(non_ascii, "Expected at least one non-ASCII tracked fixture path")

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            for rel in tracked:
                target = repo / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, target)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "add", "."], cwd=repo, check=True)

            # Baseline check must count every tracked file including non-ASCII paths.
            ok = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "audit_repo.py"), "--root", str(repo)],
                cwd=repo,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn(f"checked {len(tracked)} files", ok.stdout)

            # Injecting a forbidden pattern into a non-ASCII tracked file must be caught.
            sample = non_ascii[0]
            sample_path = repo / sample
            sample_path.write_text(
                sample_path.read_text(encoding="utf-8") + "\n" + "/".join(["", "home", "alice", "secret.txt"]) + "\n",
                encoding="utf-8",
            )
            bad = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "audit_repo.py"), "--root", str(repo)],
                cwd=repo,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertNotEqual(bad.returncode, 0, f"Forbidden pattern in {sample} must fail audit")
            self.assertIn(sample, bad.stderr)

    def test_audit_allows_untracked_local_metadata_but_flags_undeclared_tracked_and_helpers(self) -> None:
        raw = subprocess.run(
            ["git", "ls-files", "-z", "--cached"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        ).stdout
        tracked = [p.decode("utf-8") for p in raw.split(b"\0") if p]

        def copy_tracked(dest: Path) -> None:
            for rel in tracked:
                target = dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, target)
            subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
            subprocess.run(["git", "add", "."], cwd=dest, check=True)

        def run_audit(repo_dir: Path) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, str(ROOT / "tools" / "audit_repo.py"), "--root", str(repo_dir)],
                cwd=repo_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # Untracked local metadata outside packaged dirs must pass audit.
            r_meta = base / "untracked-meta"
            copy_tracked(r_meta)
            (r_meta / ".scratch" / "v1.2.0").mkdir(parents=True)
            (r_meta / ".scratch" / "v1.2.0" / "notes.md").write_text("local scratch note\n", encoding="utf-8")
            (r_meta / "AGENTS.md").write_text("local agent instructions\n", encoding="utf-8")
            (r_meta / "docs" / "agents").mkdir(parents=True, exist_ok=True)
            (r_meta / "docs" / "agents" / "local.md").write_text("local doc note\n", encoding="utf-8")
            ok = run_audit(r_meta)
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn("AUDIT OK", ok.stdout)

            # Untracked new runtime helper in scripts/ must still fail audit.
            r_helper = base / "untracked-helper"
            copy_tracked(r_helper)
            (r_helper / "scripts" / "untracked_helper.py").write_text('"""Undeclared."""\n', encoding="utf-8")
            bad_helper = run_audit(r_helper)
            self.assertNotEqual(bad_helper.returncode, 0, "Untracked runtime helper must fail audit")
            self.assertIn("untracked_helper.py", bad_helper.stderr)

            # Tracked undeclared file outside packaged dirs must fail audit.
            r_tracked = base / "tracked-undeclared"
            copy_tracked(r_tracked)
            (r_tracked / "NEW_TRACKED.md").write_text("undeclared tracked file\n", encoding="utf-8")
            subprocess.run(["git", "add", "NEW_TRACKED.md"], cwd=r_tracked, check=True)
            bad_tracked = run_audit(r_tracked)
            self.assertNotEqual(bad_tracked.returncode, 0, "Tracked undeclared file must fail audit")
            self.assertIn("NEW_TRACKED.md", bad_tracked.stderr)

    def test_distribution_manifest_is_authoritative_and_excludes_dev_from_web(self) -> None:
        manifest_path = ROOT / "distribution-manifest.json"
        self.assertTrue(manifest_path.is_file(), "Missing authoritative distribution-manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(manifest.get("version"), version)

        files = manifest.get("files", {})
        self.assertIsInstance(files, dict)
        expected_helpers = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "scripts").glob("*.py"))
        self.assertGreaterEqual(len(expected_helpers), 16)
        for rel in expected_helpers:
            self.assertIn(rel, files, f"Helper missing from distribution manifest: {rel}")
            entry = files[rel]
            self.assertTrue(entry["local"], f"Helper must be in local membership: {rel}")
            self.assertFalse(entry["web"], f"Helper must be excluded from web membership: {rel}")
            self.assertTrue(entry["release"], f"Helper must be in release membership: {rel}")
            self.assertEqual(entry["disposition"], "runtime_helper")

        local_list = [rel for rel, entry in files.items() if entry.get("local")]
        self.assertEqual(build_release.load_local_files(), local_list)

        web_entries = [
            (entry["web_archive_path"], rel)
            for rel, entry in files.items()
            if entry.get("web")
        ]
        self.assertEqual(sorted(build_release.load_web_entries()), sorted(web_entries))
        for arcname, src_rel in web_entries:
            self.assertTrue(arcname.startswith("study-plan/"))
            self.assertFalse(src_rel.startswith(("scripts/", "tests/", "tools/", ".github/")))
            self.assertIn(Path(arcname).suffix, {".md", ".txt"})

    def test_openai_discovery_metadata_supports_courses_tds_tps_and_optional_exams(self) -> None:
        meta = (ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")
        self.assertIn("courses", meta.lower())
        self.assertIn("tds", meta.lower())
        self.assertIn("tps", meta.lower())
        self.assertIn("optional past exams", meta.lower())
        self.assertNotIn("daily checklists", meta.lower())

    def test_version_is_120_and_skill_aligned(self) -> None:
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(version, "1.2.0")
        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8").lower()
        for token in ("courses", "tds", "tps", "optional past exams", "queue_manager.py", "review_flow.py", "publish-module", "progress.py", "80/20", "excellence"):
            self.assertIn(token, skill, f"SKILL.md missing v1.2.0 reference: {token}")

    def test_local_workflow_uses_module_outputs_without_legacy_planning_steps(self) -> None:
        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        outputs = (ROOT / "references/outputs.md").read_text(encoding="utf-8")
        for retired in ("schedule.py", "mock_isolation.py", "availability-window schedules", "disable-solutions"):
            self.assertNotIn(retired, skill + outputs)
        for operation in ("publish-module", "verify", "import-progress", "undo"):
            self.assertIn(f'checklist.py" {operation}', outputs)
        self.assertNotIn('checklist.py" build', outputs)

    def test_release_audit_mutation_guards_e17(self) -> None:
        raw_tracked = subprocess.run(
            ["git", "ls-files", "-z", "--cached"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        ).stdout
        tracked_rel = [p.decode("utf-8") for p in raw_tracked.split(b"\0") if p]

        def copy_repo(dest: Path) -> None:
            for rel in tracked_rel:
                src = ROOT / rel
                if src.is_file():
                    target = dest / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, target)
            subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
            subprocess.run(["git", "add", "."], cwd=dest, check=True)

        def run_audit(repo_dir: Path, dist_dir: Path | None = None) -> subprocess.CompletedProcess[str]:
            cmd = [sys.executable, str(ROOT / "tools" / "audit_repo.py"), "--root", str(repo_dir)]
            if dist_dir is not None:
                cmd.extend(["--dist-dir", str(dist_dir)])
            return subprocess.run(cmd, cwd=repo_dir, capture_output=True, text=True, encoding="utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # Baseline temp copy passes audit with built dist dir
            baseline = base / "baseline"
            copy_repo(baseline)
            base_dist = base / "base-dist"
            build_release.build_release(base_dist)
            r_ok = run_audit(baseline, base_dist)
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            self.assertIn(f"({len(tracked_rel)} tracked)", r_ok.stdout)

            # 1. Omit a helper from install.sh
            m1 = base / "m1-sh"
            copy_repo(m1)
            sh_path = m1 / "install.sh"
            sh_text = sh_path.read_text(encoding="utf-8")
            self.assertIn('"scripts/updates.py"', sh_text)
            sh_path.write_text(sh_text.replace('  "scripts/updates.py"\n', ""), encoding="utf-8")
            r1 = run_audit(m1)
            self.assertNotEqual(r1.returncode, 0, "Omitting helper from install.sh must fail audit")
            self.assertIn("install.sh", r1.stderr)
            self.assertIn("scripts/updates.py", r1.stderr)

            # 2. Omit a helper from install.ps1
            m2 = base / "m2-ps1"
            copy_repo(m2)
            ps_path = m2 / "install.ps1"
            ps_text = ps_path.read_text(encoding="utf-8")
            mutated_ps = re.sub(r'[ \t]*"scripts/updates\.py",?\n', "", ps_text, count=1)
            self.assertNotEqual(mutated_ps, ps_text, "Mutation must actually remove scripts/updates.py from install.ps1")
            ps_path.write_text(mutated_ps, encoding="utf-8")
            r2 = run_audit(m2)
            self.assertNotEqual(r2.returncode, 0, "Omitting helper from install.ps1 must fail audit")
            self.assertIn("install.ps1", r2.stderr)
            self.assertIn("scripts/updates.py", r2.stderr)

            # 3. Omit a runtime file from the built local release archive
            bad_dist = base / "m3-bad-dist"
            build_release.build_release(bad_dist)
            version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
            zip_path = bad_dist / f"study-plan-v{version}.zip"
            trimmed_zip = bad_dist / "trimmed.zip"
            with zipfile.ZipFile(zip_path, "r") as zin, zipfile.ZipFile(trimmed_zip, "w") as zout:
                for info in zin.infolist():
                    if info.filename != "study-plan/scripts/updates.py":
                        zout.writestr(info, zin.read(info.filename))
            shutil.move(str(trimmed_zip), str(zip_path))
            # Update checksum so archive-content check (not just checksum) catches omission
            sums_path = bad_dist / "SHA256SUMS.txt"
            new_hash = build_release.sha256_file(zip_path)
            updated_sums = []
            for line in sums_path.read_text(encoding="utf-8").splitlines():
                _, name = line.split("  ", 1)
                if name == zip_path.name:
                    updated_sums.append(f"{new_hash}  {name}")
                else:
                    updated_sums.append(line)
            sums_path.write_text("\n".join(updated_sums) + "\n", encoding="utf-8")
            r3 = run_audit(baseline, bad_dist)
            self.assertNotEqual(r3.returncode, 0, "Omitting runtime file from archive must fail audit")
            self.assertIn("scripts/updates.py", r3.stderr)

            # 4. Outdated pinned download URL in current setup doc fails audit
            m4 = base / "m4-url"
            copy_repo(m4)
            guide = m4 / "docs" / "gemini-web-guide.md"
            guide.write_text(
                guide.read_text(encoding="utf-8")
                + "\nOld link: https://github.com/louaikrara/study-plan/releases/download/v1.1.0/STUDY_PLAN_GEMINI.md\n",
                encoding="utf-8",
            )
            r4 = run_audit(m4)
            self.assertNotEqual(r4.returncode, 0, "Outdated pinned URL in guide must fail audit")
            self.assertIn("v1.1.0", r4.stderr)

            # 5. Historical changelog entry with older release URL remains exempt
            m5 = base / "m5-changelog-exempt"
            copy_repo(m5)
            cl = m5 / "CHANGELOG.md"
            cl.write_text(
                cl.read_text(encoding="utf-8")
                + "\nHistorical ref: https://github.com/louaikrara/study-plan/releases/download/v1.0.0/study-plan-v1.0.0.zip\n",
                encoding="utf-8",
            )
            r5 = run_audit(m5)
            self.assertEqual(r5.returncode, 0, r5.stdout + r5.stderr)

            # 6. Undeclared runtime helper in scripts/ fails audit
            m6 = base / "m6-undeclared"
            copy_repo(m6)
            extra_script = m6 / "scripts" / "undeclared_helper.py"
            extra_script.write_text('"""Undeclared helper."""\n', encoding="utf-8")
            subprocess.run(["git", "add", "scripts/undeclared_helper.py"], cwd=m6, check=True)
            r6 = run_audit(m6)
            self.assertNotEqual(r6.returncode, 0, "Undeclared runtime helper must fail audit")
            self.assertIn("undeclared_helper.py", r6.stderr)

            # 7. Local script placed in web membership fails audit
            m7 = base / "m7-web-leak"
            copy_repo(m7)
            mp = m7 / "distribution-manifest.json"
            mdata = json.loads(mp.read_text(encoding="utf-8"))
            mdata["files"]["scripts/inventory.py"]["web"] = True
            mdata["files"]["scripts/inventory.py"]["web_archive_path"] = "study-plan/inventory.py"
            mp.write_text(json.dumps(mdata, indent=2) + "\n", encoding="utf-8")
            r7 = run_audit(m7)
            self.assertNotEqual(r7.returncode, 0, "Local script in web membership must fail audit")
            self.assertIn("scripts/inventory.py", r7.stderr)

            # 8. Corrupted SHA256SUMS.txt fails audit
            corrupt_dist = base / "m8-bad-sum"
            build_release.build_release(corrupt_dist)
            csums = corrupt_dist / "SHA256SUMS.txt"
            csums.write_text(csums.read_text(encoding="utf-8").replace(
                csums.read_text(encoding="utf-8")[:4], "0000", 1
            ), encoding="utf-8")
            r8 = run_audit(baseline, corrupt_dist)
            self.assertNotEqual(r8.returncode, 0, "Corrupted SHA256SUMS.txt must fail audit")
            self.assertIn("checksum", r8.stderr.lower())

    def test_deterministic_release_archives_and_checksums(self) -> None:
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            a1 = build_release.build_release(Path(tmp1))
            a2 = build_release.build_release(Path(tmp2))

            self.assertEqual(
                build_release.sha256_file(a1["zip"]),
                build_release.sha256_file(a2["zip"]),
                "Local agent release ZIP should be deterministic",
            )
            self.assertEqual(
                build_release.sha256_file(a1["web_zip"]),
                build_release.sha256_file(a2["web_zip"]),
                "Web skill release ZIP should be deterministic",
            )

            # Verify local agent ZIP contents
            with zipfile.ZipFile(a1["zip"], "r") as zf:
                names = set(zf.namelist())
            expected = {f"study-plan/{rel}" for rel in build_release.SKILL_FILES}
            self.assertEqual(names, expected)

            # Verify web skill ZIP structure (Claude.ai & Agent Skills ZIP rules)
            with zipfile.ZipFile(a1["web_zip"], "r") as zf:
                web_names = sorted(zf.namelist())
                self.assertEqual(
                    web_names,
                    [
                        "study-plan/LICENSE.txt",
                        "study-plan/NOTICE.txt",
                        "study-plan/SKILL.md",
                    ],
                )
                for member in web_names:
                    self.assertTrue(member.startswith("study-plan/"), f"Must reside inside study-plan/: {member}")
                    self.assertFalse(Path(member).name.startswith("."), f"No hidden files: {member}")
                    self.assertIn(Path(member).suffix, {".md", ".txt"}, f"Plain-text only: {member}")
                self.assertEqual(
                    zf.read("study-plan/SKILL.md"),
                    (ROOT / "assets" / "web-skill" / "SKILL.md").read_bytes(),
                )
                self.assertEqual(zf.read("study-plan/LICENSE.txt"), (ROOT / "LICENSE").read_bytes())
                self.assertEqual(zf.read("study-plan/NOTICE.txt"), (ROOT / "NOTICE").read_bytes())
            self.assertLess(a1["web_zip"].stat().st_size, 1_000_000)

            # Verify standalone release files match assets byte-for-byte
            self.assertEqual(
                a1["gemini"].read_bytes(),
                (ROOT / "assets" / "STUDY_PLAN_GEMINI.md").read_bytes(),
            )
            self.assertEqual(
                a1["basic_chat"].read_bytes(),
                (ROOT / "assets" / "STUDY_PLAN_BASIC_CHAT.md").read_bytes(),
            )

            # Verify SHA256SUMS.txt matches all four release artifacts
            sums = {}
            for line in a1["checksums"].read_text(encoding="utf-8").splitlines():
                digest, filename = line.split("  ", 1)
                sums[filename] = digest
            for key in ("zip", "web_zip", "gemini", "basic_chat"):
                path = a1[key]
                self.assertIn(path.name, sums)
                self.assertEqual(sums[path.name], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_web_skill_metadata_limits_and_isolation(self) -> None:
        name, desc, body = parse_web_skill()
        self.assertEqual(name, "study-plan")
        self.assertRegex(name, r"^[a-z0-9-]+$")
        self.assertLessEqual(len(name), 64)
        self.assertGreater(len(desc), 20)
        self.assertLessEqual(len(desc), 1024)
        self.assertGreater(len(body), 1000)
        # Keep instructions comfortably under ChatGPT Project ~8,000-char box ceiling
        self.assertLessEqual(len(body), 8000, f"Web skill body is {len(body)} chars (max 8000)")
        self.assertLess((ROOT / "assets" / "web-skill" / "SKILL.md").stat().st_size, 1_000_000)

        # Must never direct web users to inaccessible local scripts or CLI commands
        for forbidden in ("inventory.py", "checklist.py", "timer.py", ".exam-prep", "$study-plan", "install.sh", "install.ps1"):
            self.assertNotIn(forbidden, body, f"Web skill must not reference local CLI artifact: {forbidden}")

        # Attribution & core outputs must remain intact
        self.assertIn("louaikrara", body)
        self.assertIn("https://github.com/louaikrara/study-plan", body)
        for token in ("STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt", "STUDY_HANDOFF.md", "STUDY_REVIEW.md"):
            self.assertIn(token, body)

    def test_gemini_assets_and_guide_match_canonical_web_skill(self) -> None:
        name, desc, body = parse_web_skill()
        for rel in ("assets/STUDY_PLAN_GEMINI.md", "docs/gemini-web-guide.md"):
            content = (ROOT / rel).read_text(encoding="utf-8")
            blocks = extract_fenced_blocks(content)
            self.assertGreaterEqual(len(blocks), 3, f"{rel} must include Name, Description, and Instructions blocks")
            self.assertEqual(blocks[0][1], name, f"{rel} Name block drifted from assets/web-skill/SKILL.md")
            self.assertEqual(blocks[1][1], desc, f"{rel} Description block drifted from assets/web-skill/SKILL.md")
            self.assertEqual(blocks[2][1], body, f"{rel} Instructions block drifted from assets/web-skill/SKILL.md")

    def test_basic_chat_prompt_structure_and_size(self) -> None:
        content = (ROOT / "assets" / "STUDY_PLAN_BASIC_CHAT.md").read_text(encoding="utf-8")
        blocks = [body for lang, body in extract_fenced_blocks(content) if lang == "text"]
        self.assertEqual(len(blocks), 3, "Basic chat file must have Starter, Review, and Continuation prompt blocks")
        starter, review, cont = blocks
        self.assertLessEqual(len(starter), 8000, f"Basic chat starter prompt is {len(starter)} chars (max 8000)")
        for token in ("STUDY_HANDOFF.md", "STUDY_REVIEW.md", "STUDY_PLAN.md", "STUDY_CHECKLIST.md", "STUDY_CHECKLIST_MOBILE.txt"):
            self.assertIn(token, starter)
        self.assertIn("STUDY_REVIEW.md", review)
        self.assertIn("STUDY_HANDOFF.md", cont)

    # --- Issue #14 / spec D17 / scenario E12: browser parity -----------------
    _CORE_TOKENS = (
        "STUDY_HANDOFF.md",
        "STUDY_EVIDENCE_<batch>.md",
        "STUDY_REVIEW.md",
        "STUDY_SOLUTIONS.md",
        "EXAM_PATTERNS.md",
        "STUDY_MOCK_<id>.md",
        "STUDY_MARKING_<id>.md",
        "STUDY_PLAN.md",
        "STUDY_CHECKLIST.md",
        "STUDY_CHECKLIST_MOBILE.txt",
        "- T01 | D1/W1 | 0–25 | 25 min",
        "Simple (default)",
        "Manual Parallel",
        "up to five",
        "CONTINUE:",
        "task boundaries",
        "80/20",
        "Excellence",
    )
    _CORE_LOWER = (
        "spoiler-free",
        "no exams",
        "canonical id",
        "never quote",
        "family formation",
        "worker prompt",
        "no secondary upload is required to start",
        "never claim you launched, timed, or cancelled",
    )
    # Local-runtime controls a browser intake must omit (D17.2).
    _FORBIDDEN_BROWSER_CONTROLS = (
        "spending limit",
        "runtime ceiling",
        "runtime limit",
        "provider grant",
        "automated checker",
        "retry limit",
        "retry cap",
        "slot limit",
        "fallback model",
        "temporary render",
        "temp-render",
        "local dispatch",
    )

    def _basic_blocks(self) -> list[str]:
        content = (ROOT / "assets" / "STUDY_PLAN_BASIC_CHAT.md").read_text(encoding="utf-8")
        return [body for lang, body in extract_fenced_blocks(content) if lang == "text"]

    def test_browser_cores_carry_v120_directives_within_budget(self) -> None:
        _name, _desc, body = parse_web_skill()
        starter, _review, _cont = self._basic_blocks()
        for label, core in (("web skill", body), ("basic starter", starter)):
            self.assertLessEqual(len(core.strip()), 8000, f"{label} core exceeds 8000 chars")
            for token in self._CORE_TOKENS:
                self.assertIn(token, core, f"{label} core missing v1.2.0 directive token: {token}")
            lowered = core.lower()
            for token in self._CORE_LOWER:
                self.assertIn(token, lowered, f"{label} core missing directive: {token}")
            for token in ("td", "tp", "compact", "detailed", "reconcil", "before checklists", "subpart"):
                self.assertIn(token, lowered, f"{label} core missing directive: {token}")
            # One numbered intake: visible numbers 1-6 as line starts.
            numbers = {int(m.group(1)) for m in re.finditer(r"^([1-9])\.", core, flags=re.M)}
            self.assertTrue({1, 2, 3, 4, 5, 6}.issubset(numbers), f"{label} intake not numbered 1-6: {sorted(numbers)}")
            for forbidden in self._FORBIDDEN_BROWSER_CONTROLS:
                self.assertNotIn(forbidden, lowered, f"{label} core must omit local control: {forbidden}")

    def test_basic_review_and_continuation_blocks_synchronized(self) -> None:
        _starter, review, cont = self._basic_blocks()
        review_lower = review.lower()
        for token in ("study_review.md", "family formation", "canonical id"):
            self.assertIn(token, review_lower)
        self.assertIn("never quote", review_lower)
        self.assertIn("priorities", review_lower)
        cont_lower = cont.lower()
        self.assertIn("STUDY_HANDOFF.md", cont)
        self.assertIn("STUDY_EVIDENCE_<batch>.md", cont)
        self.assertIn("missing or changed", cont_lower)
        self.assertIn("CONTINUE:", cont)

    def test_web_skill_description_supports_td_tp_and_optional_exams(self) -> None:
        _name, desc, _body = parse_web_skill()
        self.assertIn("TD", desc)
        self.assertIn("TP", desc)
        self.assertIn("optional past exams", desc.lower())

    def test_all_four_browser_guides_carry_live_rubrics_and_fallbacks(self) -> None:
        guides = {
            "docs/gemini-web-guide.md": (),
            "docs/chatgpt-web-guide.md": (),
            "docs/claude-web-guide.md": ("study-plan/SKILL.md", "study-plan/LICENSE.txt", "study-plan/NOTICE.txt"),
            "docs/basic-chat-guide.md": (),
        }
        for rel, artifacts in guides.items():
            text = (ROOT / rel).read_text(encoding="utf-8")
            lowered = text.lower()
            self.assertIn("2026-12-24", text, f"{rel} missing checked date")
            self.assertIn("fallback", lowered, f"{rel} missing absent-feature fallback")
            self.assertIn("manual parallel", lowered, f"{rel} missing manual-parallel walkthrough")
            self.assertIn("STUDY_EVIDENCE_<batch>.md", text, f"{rel} missing progressive-evidence split")
            self.assertIn("no past exams", lowered, f"{rel} missing no-exam path")
            for scenario in ("E07", "E08", "E09", "E10", "E18", "E19"):
                self.assertIn(scenario, text, f"{rel} live rubric missing {scenario}")
            self.assertIn("live", lowered)
            for artifact in artifacts:
                self.assertIn(artifact, text, f"{rel} missing ZIP artifact {artifact}")
        self.assertIn("zero local scripts", (ROOT / "docs" / "claude-web-guide.md").read_text(encoding="utf-8").lower())

    def test_version_coherence_across_installers_and_docs(self) -> None:
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        tag = f"v{version}"
        install_sh = (ROOT / "install.sh").read_text(encoding="utf-8")
        install_ps1 = (ROOT / "install.ps1").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

        self.assertIn(f'DEFAULT_REF="{tag}"', install_sh)
        self.assertIn(f'[string]$Ref = "{tag}"', install_ps1)
        self.assertIn(f"study-plan-{tag}.zip", readme)
        self.assertIn(f"study-plan-web-skill-{tag}.zip", readme)
        self.assertIn(f"## [{version}]", changelog)

    def test_relative_markdown_links_resolve(self) -> None:
        md_files = [
            ROOT / "README.md",
            ROOT / "SKILL.md",
            ROOT / "CONTRIBUTING.md",
            *(ROOT / "docs").glob("*.md"),
            *(ROOT / "assets").glob("*.md"),
            *(ROOT / "assets" / "web-skill").glob("*.md"),
        ]
        link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
        for md in md_files:
            text = md.read_text(encoding="utf-8")
            # Strip fenced code blocks so example snippets are ignored
            stripped = re.sub(r"```.*?```", "", text, flags=re.S)
            for target in link_re.findall(stripped):
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                path_part = target.split("#", 1)[0]
                if not path_part:
                    continue
                resolved = (md.parent / path_part).resolve()
                self.assertTrue(
                    resolved.exists(),
                    f"Broken relative link in {md.relative_to(ROOT).as_posix()}: {target}",
                )


if __name__ == "__main__":
    unittest.main()
