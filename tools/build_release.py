"""Build deterministic release artifacts and SHA-256 checksums for study-plan."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_NAME = "distribution-manifest.json"


def load_manifest(root: Path = ROOT) -> dict:
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing authoritative distribution manifest: {manifest_path}")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def load_local_files(root: Path = ROOT) -> list[str]:
    manifest = load_manifest(root)
    files = manifest.get("files", {})
    return [rel for rel, entry in files.items() if entry.get("local")]


def load_web_entries(root: Path = ROOT) -> list[tuple[str, str]]:
    """Return list of (archive_path, source_rel_path) for the web skill ZIP."""
    manifest = load_manifest(root)
    files = manifest.get("files", {})
    entries: list[tuple[str, str]] = []
    for rel, entry in files.items():
        if entry.get("web"):
            arcname = entry.get("web_archive_path")
            if not arcname:
                raise ValueError(f"Web manifest entry missing web_archive_path: {rel}")
            entries.append((arcname, rel))
    return entries


def load_standalone_assets(root: Path = ROOT) -> list[tuple[str, str]]:
    """Return list of (artifact_name, source_rel_path) for standalone release files."""
    manifest = load_manifest(root)
    files = manifest.get("files", {})
    assets: list[tuple[str, str]] = []
    for rel, entry in files.items():
        artifact = entry.get("standalone_artifact")
        if artifact:
            assets.append((artifact, rel))
    return assets


# Module-level compatibility constants populated from the authoritative manifest.
SKILL_FILES: list[str] = load_local_files(ROOT)
WEB_SKILL_ZIP_ENTRIES: list[tuple[str, str]] = load_web_entries(ROOT)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_deterministic_zip(zip_path: Path, entries: list[tuple[str, Path]]) -> None:
    # Use ZIP_STORED and pin all metadata fields so ZIP bytes stay identical across
    # zlib vs zlib-ng builds, Python versions, and host OSes (ZIP 2.0 compatible).
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for arcname, src in sorted(entries, key=lambda item: item[0]):
            if not src.is_file():
                raise FileNotFoundError(f"Missing required release file: {src}")
            info = zipfile.ZipInfo(filename=arcname, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3
            info.create_version = 20
            info.extract_version = 20
            info.internal_attr = 0
            info.external_attr = 0o644 << 16
            info.extra = b""
            info.comment = b""
            zf.writestr(info, src.read_bytes())


def build_release(out_dir: Path, version: str | None = None, root: Path = ROOT) -> dict[str, Path]:
    manifest = load_manifest(root)
    ver = (version or (root / "VERSION").read_text(encoding="utf-8").strip()).lstrip("v")
    tag = f"v{ver}"
    out_dir.mkdir(parents=True, exist_ok=True)

    release_cfg = manifest.get("release", {})
    local_cfg = release_cfg.get("local_zip", {})
    web_cfg = release_cfg.get("web_zip", {})
    local_prefix = local_cfg.get("root_prefix", "study-plan")
    local_name = local_cfg.get("name_template", "study-plan-v{version}.zip").format(version=ver)
    web_name = web_cfg.get("name_template", "study-plan-web-skill-v{version}.zip").format(version=ver)
    sums_name = release_cfg.get("checksums", "SHA256SUMS.txt")

    zip_path = out_dir / local_name
    web_zip_path = out_dir / web_name
    sums_path = out_dir / sums_name

    local_files = load_local_files(root)
    web_entries = load_web_entries(root)
    standalone_assets = load_standalone_assets(root)

    _write_deterministic_zip(
        zip_path,
        [(f"{local_prefix}/{rel}", root / rel) for rel in local_files],
    )
    _write_deterministic_zip(
        web_zip_path,
        [(arcname, root / src_rel) for arcname, src_rel in web_entries],
    )

    result: dict[str, Path] = {
        "zip": zip_path,
        "web_zip": web_zip_path,
    }
    artifact_list: list[Path] = [zip_path, web_zip_path]
    for artifact_name, src_rel in standalone_assets:
        src = root / src_rel
        if not src.is_file():
            raise FileNotFoundError(f"Missing standalone release asset: {src}")
        dst = out_dir / artifact_name
        shutil.copyfile(src, dst)
        artifact_list.append(dst)
        if artifact_name == "STUDY_PLAN_GEMINI.md":
            result["gemini"] = dst
        elif artifact_name == "STUDY_PLAN_BASIC_CHAT.md":
            result["basic_chat"] = dst
        else:
            result[artifact_name] = dst

    lines = [f"{sha256_file(p)}  {p.name}" for p in artifact_list]
    with sums_path.open("w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")

    result["checksums"] = sums_path
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default="dist", help="Output directory for release artifacts")
    parser.add_argument("--version", default=None, help="Override version (defaults to VERSION file)")
    parser.add_argument("--root", default=str(ROOT), help="Repository root containing distribution-manifest.json")
    args = parser.parse_args()
    artifacts = build_release(Path(args.out_dir), args.version, root=Path(args.root).resolve())
    for key, path in artifacts.items():
        print(f"{key}: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
