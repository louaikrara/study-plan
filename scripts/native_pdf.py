"""Opt-in Linux/Zed/Okular native PDF page navigation helper (#43)."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

SCHEME = "study-plan-pdf"
HOST = "open"
MIME_TYPE = "x-scheme-handler/study-plan-pdf"
DESKTOP_ID = "study-plan-pdf.desktop"
LAUNCHER_NAME = "study-plan-pdf-open"
MANAGED_LAUNCHER_MARKER = "# study-plan managed native-pdf launcher (issue-43)"
MANAGED_DESKTOP_MARKER = "# study-plan managed native-pdf desktop entry (issue-43)"
REGISTRY_SCHEMA_VERSION = 1
STATE_DIR_NAME = ".exam-prep"

EXIT_OK = 0
EXIT_INVALID_ARGS = 2
EXIT_INVALID_URI = 3
EXIT_UNAUTHORIZED = 4
EXIT_INVALID_TARGET = 5
EXIT_INVALID_PAGE = 6
EXIT_MISSING_TOOL = 7
EXIT_CONFLICT = 8
EXIT_LAUNCH_FAILED = 9

SUBJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PAGE_RE = re.compile(r"^[1-9][0-9]*$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_PCT_ESCAPE_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_SHELL_META_RE = re.compile(r"[;&|`$<>\\\r\n\x00]")
_RAW_URI_FORBIDDEN_RE = re.compile(r"[\s\x00-\x1f\x7f;|`$<>\\]")
_SAFE_UNQUOTED_EXEC_RE = re.compile(r"^[A-Za-z0-9/._+-]+$")
_PDFINFO_PAGES_RE = re.compile(r"^Pages:\s+([1-9][0-9]*)\s*$", re.M)

_ACTION_LABELS: dict[str, str] = {
    "english": "Open p. {page} in Okular",
    "french": "Ouvrir p. {page} dans Okular",
    "arabic": "فتح ص. {page} في Okular",
}


class NativePdfError(ValueError):
    """Structured fail-closed error with a distinct exit code and user-safe notification text."""

    def __init__(self, exit_code: int, message: str, *, notify_body: str | None = None) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)
        self.message = message
        self.notify_body = notify_body or "Unable to open PDF page in Okular."


@dataclass(frozen=True)
class ParsedNativePdfUri:
    subject_id: str
    rel_file: str
    page: int


@dataclass(frozen=True)
class HostPaths:
    home: Path
    config_home: Path
    data_home: Path
    bin_dir: Path
    launcher_path: Path
    applications_dir: Path
    desktop_path: Path
    mimeapps_path: Path
    registry_dir: Path
    registry_path: Path


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def generate_subject_id() -> str:
    """Generate a new valid subject identifier."""
    return f"subj-{uuid.uuid4().hex[:12]}"


def _effective_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    if env is None:
        return dict(os.environ)
    return {str(k): str(v) for k, v in env.items()}


def resolve_host_paths(env: Mapping[str, str] | None = None) -> HostPaths:
    """Resolve per-user XDG and launcher paths honoring environment overrides."""
    eff = _effective_env(env)
    home = Path(eff["HOME"]) if eff.get("HOME") else Path.home()
    config_home = Path(eff["XDG_CONFIG_HOME"]) if eff.get("XDG_CONFIG_HOME") else home / ".config"
    data_home = Path(eff["XDG_DATA_HOME"]) if eff.get("XDG_DATA_HOME") else home / ".local" / "share"
    bin_dir = (
        Path(eff["STUDY_PLAN_NATIVE_BIN_DIR"])
        if eff.get("STUDY_PLAN_NATIVE_BIN_DIR")
        else home / ".local" / "bin"
    )
    applications_dir = data_home / "applications"
    registry_dir = config_home / "study-plan"
    return HostPaths(
        home=home,
        config_home=config_home,
        data_home=data_home,
        bin_dir=bin_dir,
        launcher_path=bin_dir / LAUNCHER_NAME,
        applications_dir=applications_dir,
        desktop_path=applications_dir / DESKTOP_ID,
        mimeapps_path=config_home / "mimeapps.list",
        registry_dir=registry_dir,
        registry_path=registry_dir / "native-pdf.json",
    )


def _atomic_write_text(path: Path, text: str, *, mode: int | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    open_mode = mode if mode is not None else 0o644
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp_path, flags, open_mode)
    try:
        if mode is not None and hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            fd = -1
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return path


def _atomic_write_json(path: Path, payload: Any, *, mode: int | None = None) -> Path:
    return _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", mode=mode)


def is_valid_subject_id(subject_id: object) -> bool:
    """Return True if subject_id matches the strict subject identifier pattern."""
    return isinstance(subject_id, str) and bool(SUBJECT_ID_RE.fullmatch(subject_id))


def _validate_rel_pdf_path(path: str) -> str:
    if not isinstance(path, str) or not path or path.strip() != path:
        raise NativePdfError(EXIT_INVALID_URI, "Invalid relative PDF path")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
        raise NativePdfError(EXIT_INVALID_URI, "Control characters are disallowed in PDF path")
    if _SHELL_META_RE.search(path):
        raise NativePdfError(EXIT_INVALID_URI, "Unsafe shell metacharacters are disallowed in PDF path")
    if "\\" in path or path.startswith("/") or _DRIVE_PREFIX_RE.match(path):
        raise NativePdfError(EXIT_INVALID_URI, "PDF path must be a relative POSIX path")
    raw_parts = path.split("/")
    if any(part in {"", ".", "..", STATE_DIR_NAME} for part in raw_parts):
        raise NativePdfError(EXIT_INVALID_URI, "PDF path must be normalized and stay inside the subject root")
    name = raw_parts[-1]
    if not name.lower().endswith(".pdf") or len(name) <= 4:
        raise NativePdfError(EXIT_INVALID_URI, "Target must be a .pdf file")
    return path


def _validate_page_int(page: object) -> int:
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise NativePdfError(EXIT_INVALID_PAGE, f"Page must be a positive integer (got {page!r})")
    return page


def build_native_pdf_uri(subject_id: str, rel_posix_path: str, page: int) -> str:
    """Build a canonical study-plan-pdf://open?... URI without embedding host paths."""
    if not is_valid_subject_id(subject_id):
        raise NativePdfError(EXIT_INVALID_URI, f"Invalid subject_id: {subject_id!r}")
    clean_rel = _validate_rel_pdf_path(rel_posix_path)
    clean_page = _validate_page_int(page)
    encoded_file = quote(clean_rel, safe="/-._~")
    return f"{SCHEME}://{HOST}?subject={subject_id}&file={encoded_file}&page={clean_page}"


def parse_native_pdf_uri(uri: str, *, strict_encoding: bool = False) -> ParsedNativePdfUri:
    """Strictly parse and validate a study-plan-pdf:// URI."""
    if not isinstance(uri, str) or not uri:
        raise NativePdfError(EXIT_INVALID_URI, "URI must be a non-empty string")
    if _RAW_URI_FORBIDDEN_RE.search(uri):
        raise NativePdfError(EXIT_INVALID_URI, "URI contains forbidden whitespace, control, or shell characters")
    if "#" in uri:
        raise NativePdfError(EXIT_INVALID_URI, "URI fragments are disallowed")
    if not uri.startswith(f"{SCHEME}://"):
        raise NativePdfError(EXIT_INVALID_URI, f"Unsupported URI scheme (expected {SCHEME}://)")

    try:
        parsed = urlsplit(uri)
    except ValueError as exc:
        raise NativePdfError(EXIT_INVALID_URI, "Malformed native PDF URI") from exc
    if parsed.scheme != SCHEME:
        raise NativePdfError(EXIT_INVALID_URI, f"Unsupported URI scheme: {parsed.scheme!r}")
    if parsed.netloc != HOST:
        raise NativePdfError(EXIT_INVALID_URI, f"Invalid URI host: {parsed.netloc!r}")
    if parsed.path not in {"", "/"}:
        raise NativePdfError(EXIT_INVALID_URI, f"Unexpected URI path: {parsed.path!r}")
    if parsed.fragment or not parsed.query:
        raise NativePdfError(EXIT_INVALID_URI, "URI must include query parameters and no fragment")

    params: dict[str, str] = {}
    for pair in parsed.query.split("&"):
        key, sep, raw_val = pair.partition("=")
        if not sep or not key or "=" in raw_val:
            raise NativePdfError(EXIT_INVALID_URI, "Malformed query parameter")
        if key in params:
            raise NativePdfError(EXIT_INVALID_URI, f"Duplicate query parameter: {key!r}")
        params[key] = raw_val

    if set(params.keys()) != {"subject", "file", "page"}:
        raise NativePdfError(EXIT_INVALID_URI, "URI must contain exact query parameters: subject, file, page")

    raw_subject = params["subject"]
    if not is_valid_subject_id(raw_subject) or unquote(raw_subject) != raw_subject:
        raise NativePdfError(EXIT_INVALID_URI, "Invalid subject identifier")

    raw_page = params["page"]
    if not PAGE_RE.fullmatch(raw_page):
        raise NativePdfError(EXIT_INVALID_PAGE, "Page must be a strict positive base-10 integer")
    page = int(raw_page)

    raw_file = params["file"]
    if not raw_file or _PCT_ESCAPE_RE.search(raw_file):
        raise NativePdfError(EXIT_INVALID_URI, "Malformed percent-encoding in file parameter")
    try:
        decoded_file = unquote(raw_file, errors="strict")
    except UnicodeDecodeError as exc:
        raise NativePdfError(EXIT_INVALID_URI, "Invalid UTF-8 percent-encoding in file parameter") from exc

    clean_rel = _validate_rel_pdf_path(decoded_file)
    if strict_encoding and raw_file != quote(clean_rel, safe="/-._~"):
        raise NativePdfError(EXIT_INVALID_URI, "File parameter must use canonical percent-encoding")

    return ParsedNativePdfUri(subject_id=raw_subject, rel_file=clean_rel, page=page)


def _norm_lang(lang: str | None) -> str:
    low = " ".join(str(lang or "").split()).strip().casefold()
    if low in {"fr", "french", "français", "francais"}:
        return "french"
    if low in {"ar", "arabic", "العربية", "عربي"}:
        return "arabic"
    return "english"


def format_native_pdf_action_md(
    subject_id: str,
    rel_posix_path: str,
    page: int,
    *,
    lang: str = "english",
) -> str:
    """Format the inline localized Okular action Markdown link for a validated PDF page."""
    uri = build_native_pdf_uri(subject_id, rel_posix_path, page)
    label = _ACTION_LABELS[_norm_lang(lang)].format(page=page)
    return f"[{label}]({uri})"


def _current_uid() -> int:
    return os.geteuid() if hasattr(os, "geteuid") else 0


def _assert_safe_owned_dir(path: Path, *, check_perms: bool = False) -> os.stat_result:
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise NativePdfError(EXIT_UNAUTHORIZED, f"Required directory is inaccessible: {path.name}") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise NativePdfError(EXIT_UNAUTHORIZED, f"Expected real non-symlink directory: {path.name}")
    if hasattr(os, "geteuid") and st.st_uid != _current_uid():
        raise NativePdfError(EXIT_UNAUTHORIZED, f"Directory is not owned by the current user: {path.name}")
    if check_perms and (st.st_mode & 0o022) != 0:
        raise NativePdfError(EXIT_UNAUTHORIZED, f"Directory has unsafe group/world write permissions: {path.name}")
    return st


def _assert_safe_owned_file(path: Path, *, check_perms: bool = False) -> os.stat_result:
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise NativePdfError(EXIT_UNAUTHORIZED, f"Required file is missing or inaccessible: {path.name}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise NativePdfError(EXIT_UNAUTHORIZED, f"Expected regular non-symlink file: {path.name}")
    if hasattr(os, "geteuid") and st.st_uid != _current_uid():
        raise NativePdfError(EXIT_UNAUTHORIZED, f"File is not owned by the current user: {path.name}")
    if check_perms and (st.st_mode & 0o022) != 0:
        raise NativePdfError(EXIT_UNAUTHORIZED, f"File has unsafe group/world write permissions: {path.name}")
    return st


def _read_json_dict_safe(path: Path, label: str, *, exit_code: int = EXIT_UNAUTHORIZED) -> dict[str, Any]:
    _assert_safe_owned_file(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise NativePdfError(exit_code, f"{label} is unreadable or invalid JSON") from exc
    if not isinstance(data, dict):
        raise NativePdfError(exit_code, f"{label} must be a JSON object")
    return data


def _read_managed_marker(path: Path, marker: str) -> tuple[bool, bool]:
    """Return (exists_or_symlink, is_managed_regular_file)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return (False, False)
    except OSError:
        return (True, False)
    if not stat.S_ISREG(st.st_mode):
        return (True, False)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return (True, False)
    return (True, marker in text)


def _read_mimeapps_lines(mimeapps_path: Path, *, allow_missing: bool) -> list[str] | None:
    try:
        st = os.lstat(mimeapps_path)
    except FileNotFoundError:
        return [] if allow_missing else None
    except OSError as exc:
        raise NativePdfError(EXIT_CONFLICT, f"Unable to inspect {mimeapps_path.name}: {exc}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise NativePdfError(
            EXIT_CONFLICT,
            f"Refusing to modify symlink or non-regular {mimeapps_path.name}",
        )
    try:
        return mimeapps_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise NativePdfError(EXIT_CONFLICT, f"Unable to read {mimeapps_path.name}: {exc}") from exc


def _update_mimeapps_sections(
    lines: list[str],
    mime_type: str,
    *,
    set_desktop_id: str | None = None,
    remove_desktop_id: str | None = None,
) -> tuple[list[str], bool]:
    out: list[str] = []
    in_default = False
    in_added = False
    seen_default = False
    handled = False
    changed = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_default and set_desktop_id is not None and not handled:
                out.append(f"{mime_type}={set_desktop_id}")
                handled = True
                changed = True
            in_default = stripped == "[Default Applications]"
            in_added = stripped == "[Added Associations]"
            if in_default:
                seen_default = True
            out.append(line)
            continue
        if (in_default or (in_added and remove_desktop_id is not None)) and "=" in stripped:
            key, val = stripped.split("=", 1)
            if key.strip() == mime_type:
                if set_desktop_id is not None:
                    new_line = f"{mime_type}={set_desktop_id}"
                    out.append(new_line)
                    handled = True
                    if line != new_line:
                        changed = True
                    continue
                if remove_desktop_id is not None:
                    entries = [item.strip() for item in val.split(";") if item.strip()]
                    if remove_desktop_id in entries:
                        remaining = [item for item in entries if item != remove_desktop_id]
                        changed = True
                        if remaining:
                            trailing = ";" if val.endswith(";") else ""
                            out.append(f"{mime_type}={';'.join(remaining)}{trailing}")
                        continue
        out.append(line)

    if set_desktop_id is not None:
        if not seen_default:
            if out and out[-1].strip():
                out.append("")
            out.append("[Default Applications]")
            out.append(f"{mime_type}={set_desktop_id}")
            changed = True
        elif in_default and not handled:
            out.append(f"{mime_type}={set_desktop_id}")
            changed = True

    return out, changed


def _read_mimeapps_default(mimeapps_path: Path, mime_type: str) -> str | None:
    try:
        lines = _read_mimeapps_lines(mimeapps_path, allow_missing=False)
    except NativePdfError:
        return None
    if lines is None:
        return None
    in_default = False
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            in_default = stripped == "[Default Applications]"
            continue
        if in_default and "=" in stripped:
            key, val = stripped.split("=", 1)
            if key.strip() == mime_type:
                entries = [item.strip() for item in val.split(";") if item.strip()]
                return entries[0] if entries else None
    return None


def _query_mime_default(mime_type: str, *, paths: HostPaths, env: dict[str, str]) -> str | None:
    local_val = _read_mimeapps_default(paths.mimeapps_path, mime_type)
    if local_val:
        return local_val
    xdg_mime = shutil.which("xdg-mime", path=env.get("PATH"))
    if not xdg_mime:
        return None
    try:
        proc = subprocess.run(
            [xdg_mime, "query", "default", mime_type],
            capture_output=True,
            text=True,
            env=env,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode == 0:
        out = proc.stdout.strip()
        return out or None
    return None


def _set_mimeapps_default_direct(mimeapps_path: Path, mime_type: str, desktop_id: str) -> None:
    lines = _read_mimeapps_lines(mimeapps_path, allow_missing=True)
    assert lines is not None
    updated, _ = _update_mimeapps_sections(lines, mime_type, set_desktop_id=desktop_id)
    _atomic_write_text(mimeapps_path, "\n".join(updated) + "\n")


def _remove_managed_mimeapps_entry(mimeapps_path: Path, mime_type: str, desktop_id: str) -> bool:
    """Remove only our desktop_id from mime_type in default and KDE added associations."""
    try:
        lines = _read_mimeapps_lines(mimeapps_path, allow_missing=False)
    except NativePdfError:
        return False
    if lines is None:
        return False
    updated, changed = _update_mimeapps_sections(lines, mime_type, remove_desktop_id=desktop_id)
    if not changed:
        return False
    new_text = ("\n".join(updated) + "\n") if updated else ""
    _atomic_write_text(mimeapps_path, new_text)
    return True


def _refresh_desktop_database(applications_dir: Path, *, env: dict[str, str]) -> bool:
    updater = shutil.which("update-desktop-database", path=env.get("PATH"))
    if not updater or not applications_dir.is_dir():
        return False
    try:
        proc = subprocess.run(
            [updater, str(applications_dir)],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _desktop_exec_quote(path_str: str) -> str:
    if not path_str or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path_str):
        raise NativePdfError(EXIT_CONFLICT, "Exec path contains invalid control characters")
    escaped = (
        path_str.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
        .replace("%", "%%")
    )
    return f'"{escaped}"'


def _format_desktop_exec_token(path_str: str) -> str:
    if not path_str or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path_str):
        raise NativePdfError(EXIT_CONFLICT, "Exec path contains invalid control characters")
    if _SAFE_UNQUOTED_EXEC_RE.fullmatch(path_str):
        return path_str
    return _desktop_exec_quote(path_str)


def _python_supports_310(python_bin: str) -> bool:
    try:
        proc = subprocess.run(
            [python_bin, "-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _python_exec_path(env: dict[str, str]) -> str:
    override = env.get("STUDY_PLAN_PYTHON", "").strip()
    if override:
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in override):
            raise NativePdfError(EXIT_CONFLICT, "STUDY_PLAN_PYTHON contains invalid control characters")
        return override
    if Path("/usr/bin/python3").is_file() and _python_supports_310("/usr/bin/python3"):
        return "/usr/bin/python3"
    return sys.executable


def _render_launcher_script(*, python_bin: str, helper_script: Path) -> str:
    if any(ch in python_bin for ch in ("\r", "\n", "\x00")):
        raise NativePdfError(EXIT_CONFLICT, "Python executable path contains invalid control characters")
    helper_literal = repr(str(helper_script.resolve()))
    shebang = f"#!{python_bin} -I\n" if not any(ch.isspace() for ch in python_bin) else "#!/usr/bin/env python3\n"
    return (
        f"{shebang}"
        f"{MANAGED_LAUNCHER_MARKER}\n"
        "from __future__ import annotations\n"
        "import importlib.util\n"
        "import sys\n"
        "from pathlib import Path\n\n"
        f"HELPER_PATH = Path({helper_literal})\n"
        "if not HELPER_PATH.is_file() or HELPER_PATH.is_symlink():\n"
        "    sys.stderr.write('study-plan native PDF helper is unavailable.\\n')\n"
        "    sys.exit(7)\n"
        "spec = importlib.util.spec_from_file_location('_study_plan_native_pdf', HELPER_PATH)\n"
        "if spec is None or spec.loader is None:\n"
        "    sys.stderr.write('Unable to load study-plan native PDF helper.\\n')\n"
        "    sys.exit(7)\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "sys.modules[spec.name] = mod\n"
        "spec.loader.exec_module(mod)\n"
        "sys.exit(mod.main(['open', *sys.argv[1:]]))\n"
    )


def _render_desktop_entry(*, python_bin: str, launcher_path: Path) -> str:
    py_tok = _format_desktop_exec_token(python_bin)
    exec_line = f"{py_tok} -I {_desktop_exec_quote(str(launcher_path))} %u"
    return (
        "[Desktop Entry]\n"
        f"{MANAGED_DESKTOP_MARKER}\n"
        "Type=Application\n"
        "Name=Study Plan Native PDF Opener\n"
        "Comment=Opt-in Okular page navigation for authorized study-plan subjects\n"
        f"Exec={exec_line}\n"
        f"MimeType={MIME_TYPE};\n"
        "NoDisplay=true\n"
        "Terminal=false\n"
    )


def _load_registry_safe(paths: HostPaths, *, require_exists: bool) -> dict[str, Any]:
    if not paths.registry_path.exists() and not paths.registry_path.is_symlink():
        if require_exists:
            raise NativePdfError(
                EXIT_UNAUTHORIZED,
                "Native PDF subject registry does not exist; run register --root <dir> first.",
                notify_body="This study-plan subject is not registered for native PDF links.",
            )
        if paths.registry_dir.exists() or paths.registry_dir.is_symlink():
            _assert_safe_owned_dir(paths.registry_dir, check_perms=True)
        return {"schema_version": REGISTRY_SCHEMA_VERSION, "subjects": {}}

    _assert_safe_owned_dir(paths.registry_dir, check_perms=True)
    _assert_safe_owned_file(paths.registry_path, check_perms=True)
    try:
        data = json.loads(paths.registry_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise NativePdfError(EXIT_UNAUTHORIZED, "Native PDF subject registry is unreadable or invalid JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("subjects"), dict):
        raise NativePdfError(EXIT_UNAUTHORIZED, "Native PDF subject registry has invalid structure")
    return data


def _save_registry_safe(paths: HostPaths, registry: dict[str, Any]) -> Path:
    if paths.registry_dir.exists() or paths.registry_dir.is_symlink():
        _assert_safe_owned_dir(paths.registry_dir, check_perms=True)
    else:
        paths.registry_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(paths.registry_dir, 0o700)
    if paths.registry_path.exists() or paths.registry_path.is_symlink():
        _assert_safe_owned_file(paths.registry_path, check_perms=True)
    payload = {
        "schema_version": REGISTRY_SCHEMA_VERSION,
        "subjects": dict(registry.get("subjects") or {}),
        "updated_at": _utc_now(),
    }
    return _atomic_write_json(paths.registry_path, payload, mode=0o600)


def is_subject_registered(
    subject_id: str | None,
    *,
    root: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True iff subject_id is safely registered (and matches root when supplied)."""
    if not is_valid_subject_id(subject_id):
        return False
    paths = resolve_host_paths(env)
    try:
        reg = _load_registry_safe(paths, require_exists=True)
    except NativePdfError:
        return False
    entry = reg["subjects"].get(subject_id)
    if not isinstance(entry, dict) or not isinstance(entry.get("root"), str) or not entry["root"].strip():
        return False
    if root is not None:
        try:
            expected_root = Path(root).resolve(strict=False)
        except OSError:
            return False
        return Path(entry["root"]) == expected_root
    return True


def _restore_file_backup(path: Path, previous_text: str | None, *, mode: int) -> None:
    try:
        if previous_text is None:
            if path.exists() and not path.is_symlink():
                path.unlink()
        else:
            _atomic_write_text(path, previous_text, mode=mode)
    except OSError:
        pass


def setup_native_pdf(
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> dict[str, Any]:
    """Install managed per-user launcher, .desktop file, and study-plan-pdf:// handler on Linux."""
    eff_platform = platform if platform is not None else sys.platform
    if not eff_platform.startswith("linux"):
        raise NativePdfError(
            EXIT_MISSING_TOOL,
            "Native PDF navigation v1 supports Linux + Zed + Okular only; portable #42 output remains usable without setup.",
        )

    eff = _effective_env(env)
    paths = resolve_host_paths(eff)

    okular_bin = shutil.which("okular", path=eff.get("PATH"))
    if not okular_bin:
        raise NativePdfError(
            EXIT_MISSING_TOOL,
            "Required viewer 'okular' was not found in PATH. Portable #42 output remains usable without setup.",
        )
    pdfinfo_bin = shutil.which("pdfinfo", path=eff.get("PATH"))
    if not pdfinfo_bin:
        raise NativePdfError(
            EXIT_MISSING_TOOL,
            "Required tool 'pdfinfo' (Poppler) was not found in PATH. Portable #42 output remains usable without setup.",
        )

    # Validate mimeapps.list is not a symlink or unreadable before modifying anything
    _read_mimeapps_lines(paths.mimeapps_path, allow_missing=True)

    # Conflict checks before writing anything
    existing_handler = _query_mime_default(MIME_TYPE, paths=paths, env=eff)
    desktop_exists, desktop_managed = _read_managed_marker(paths.desktop_path, MANAGED_DESKTOP_MARKER)
    if existing_handler and (existing_handler != DESKTOP_ID or not desktop_managed):
        raise NativePdfError(
            EXIT_CONFLICT,
            f"Refusing to overwrite foreign scheme handler for {MIME_TYPE}: {existing_handler}",
        )

    launcher_exists, launcher_managed = _read_managed_marker(paths.launcher_path, MANAGED_LAUNCHER_MARKER)
    if launcher_exists and not launcher_managed:
        raise NativePdfError(
            EXIT_CONFLICT,
            f"Refusing to overwrite unmanaged file at {paths.launcher_path}",
        )

    if desktop_exists and not desktop_managed:
        raise NativePdfError(
            EXIT_CONFLICT,
            f"Refusing to overwrite unmanaged file at {paths.desktop_path}",
        )

    prev_launcher = paths.launcher_path.read_text(encoding="utf-8") if launcher_exists else None
    prev_desktop = paths.desktop_path.read_text(encoding="utf-8") if desktop_exists else None

    python_bin = _python_exec_path(eff)
    launcher_body = _render_launcher_script(python_bin=python_bin, helper_script=Path(__file__))
    desktop_body = _render_desktop_entry(python_bin=python_bin, launcher_path=paths.launcher_path)

    paths.bin_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(paths.launcher_path, launcher_body, mode=0o700)
    paths.applications_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(paths.desktop_path, desktop_body, mode=0o644)

    xdg_mime = shutil.which("xdg-mime", path=eff.get("PATH"))
    try:
        if xdg_mime:
            proc = subprocess.run(
                [xdg_mime, "default", DESKTOP_ID, MIME_TYPE],
                capture_output=True,
                text=True,
                env=eff,
                timeout=10,
                check=False,
            )
            if proc.returncode != 0:
                raise NativePdfError(
                    EXIT_LAUNCH_FAILED,
                    f"xdg-mime default failed (exit {proc.returncode}): {proc.stderr.strip()}",
                )
        else:
            _set_mimeapps_default_direct(paths.mimeapps_path, MIME_TYPE, DESKTOP_ID)
    except (OSError, subprocess.TimeoutExpired) as exc:
        _restore_file_backup(paths.launcher_path, prev_launcher, mode=0o700)
        _restore_file_backup(paths.desktop_path, prev_desktop, mode=0o644)
        raise NativePdfError(EXIT_LAUNCH_FAILED, f"Failed to register {MIME_TYPE}: {exc}") from exc
    except BaseException:
        _restore_file_backup(paths.launcher_path, prev_launcher, mode=0o700)
        _restore_file_backup(paths.desktop_path, prev_desktop, mode=0o644)
        raise

    db_updated = _refresh_desktop_database(paths.applications_dir, env=eff)
    return {
        "ok": True,
        "scheme": SCHEME,
        "mime_type": MIME_TYPE,
        "desktop_id": DESKTOP_ID,
        "launcher_path": str(paths.launcher_path),
        "desktop_path": str(paths.desktop_path),
        "mimeapps_path": str(paths.mimeapps_path),
        "okular_path": okular_bin,
        "pdfinfo_path": pdfinfo_bin,
        "desktop_database_updated": db_updated,
    }


def _validate_registered_subject_root(
    root_path: Path,
    *,
    expected_subject_id: str | None = None,
    require_state_exists: bool = True,
    error_code_on_missing: int = EXIT_UNAUTHORIZED,
) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    """Shared strict validation of a subject root, .exam-prep/, state.json, and inventory.json."""
    if root_path.is_symlink():
        raise NativePdfError(EXIT_INVALID_TARGET, "Symlinked subject root is not allowed")
    _assert_safe_owned_dir(root_path)
    try:
        canonical_root = root_path.resolve(strict=True)
    except OSError as exc:
        raise NativePdfError(error_code_on_missing, "Subject root is inaccessible") from exc
    if canonical_root != root_path or STATE_DIR_NAME in canonical_root.parts:
        raise NativePdfError(
            EXIT_INVALID_TARGET,
            "Subject root is a symlink or invalid path",
            notify_body="Registered subject folder is invalid.",
        )

    state_dir = canonical_root / STATE_DIR_NAME
    _assert_safe_owned_dir(state_dir)

    inv_path = state_dir / "inventory.json"
    inv_doc = _read_json_dict_safe(inv_path, "Subject .exam-prep/inventory.json", exit_code=error_code_on_missing)
    if not isinstance(inv_doc.get("files"), dict):
        raise NativePdfError(error_code_on_missing, "Subject .exam-prep/inventory.json must contain a files object")

    state_path = state_dir / "state.json"
    if state_path.exists() or state_path.is_symlink():
        state_doc = _read_json_dict_safe(state_path, "Subject .exam-prep/state.json", exit_code=error_code_on_missing)
    elif require_state_exists:
        raise NativePdfError(error_code_on_missing, "Subject .exam-prep/state.json is missing")
    else:
        # Only registration initializes state. The isolated open launcher
        # loads this helper by path and needs no sibling module imports.
        if __package__:
            from .subject_state import StateManifest
        else:
            from subject_state import StateManifest
        state_doc = StateManifest(canonical_root).initial_record(subject_name=canonical_root.name)

    if expected_subject_id is not None and state_doc.get("subject_id") != expected_subject_id:
        raise NativePdfError(
            EXIT_UNAUTHORIZED,
            "Subject state.json subject_id does not match URI subject",
            notify_body="Subject identity verification failed.",
        )
    return canonical_root, state_doc, inv_doc


def register_subject(
    root: str | Path,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Authorize a subject root in ~/.config/study-plan/native-pdf.json and enable persisted opt-in."""
    eff = _effective_env(env)
    paths = resolve_host_paths(eff)

    raw_root = Path(root)
    if raw_root.is_symlink():
        raise NativePdfError(EXIT_INVALID_TARGET, "Symlinked subject root is not allowed")
    if not raw_root.exists() or not raw_root.is_dir():
        raise NativePdfError(EXIT_INVALID_TARGET, f"Subject root does not exist or is not a directory: {raw_root}")
    canonical_root = raw_root.resolve(strict=True)
    canonical_root, state_doc, _ = _validate_registered_subject_root(
        canonical_root,
        require_state_exists=False,
        error_code_on_missing=EXIT_INVALID_TARGET,
    )

    # Validate host registry before mutating state.json so a corrupt/unsafe registry leaves state.json untouched.
    registry = _load_registry_safe(paths, require_exists=False)

    sid = state_doc.get("subject_id")
    if not is_valid_subject_id(sid):
        sid = generate_subject_id()
    assert isinstance(sid, str)

    subjects = dict(registry.get("subjects") or {})
    subjects[sid] = {
        "root": str(canonical_root),
        "subject_name": state_doc.get("subject_name"),
        "updated_at": _utc_now(),
    }
    registry["subjects"] = subjects
    _save_registry_safe(paths, registry)

    state_doc["subject_id"] = sid
    state_doc["subject_root"] = canonical_root.as_posix()
    state_doc["native_pdf_enabled"] = True
    state_doc["updated_at"] = _utc_now()
    _atomic_write_json(canonical_root / STATE_DIR_NAME / "state.json", state_doc)

    return {
        "ok": True,
        "subject_id": sid,
        "root": str(canonical_root),
        "registry_path": str(paths.registry_path),
        "native_pdf_enabled": True,
    }


def _clear_subject_state_opt_in(subject_root: Path, expected_subject_id: str) -> bool:
    state_path = subject_root / STATE_DIR_NAME / "state.json"
    try:
        _assert_safe_owned_dir(subject_root)
        _assert_safe_owned_dir(subject_root / STATE_DIR_NAME)
        state_doc = _read_json_dict_safe(state_path, "Subject .exam-prep/state.json")
    except NativePdfError:
        return False
    if state_doc.get("subject_id") != expected_subject_id:
        return False
    if state_doc.get("native_pdf_enabled") is False:
        return False
    state_doc["native_pdf_enabled"] = False
    state_doc["updated_at"] = _utc_now()
    _atomic_write_json(state_path, state_doc)
    return True


def unregister_subject(
    *,
    root: str | Path | None = None,
    subject_id: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Revoke one subject from the registry and clear its persisted opt-in without affecting other subjects."""
    if root is None and not subject_id:
        raise NativePdfError(EXIT_INVALID_ARGS, "Either --root or --subject is required for unregister")
    eff = _effective_env(env)
    paths = resolve_host_paths(eff)

    resolved_root: Path | None = None
    target_sid = subject_id.strip() if isinstance(subject_id, str) and subject_id.strip() else None
    if root is not None:
        raw_root = Path(root)
        if not raw_root.is_symlink() and raw_root.is_dir():
            resolved_root = raw_root.resolve(strict=True)
            state_dir = resolved_root / STATE_DIR_NAME
            state_path = state_dir / "state.json"
            if state_path.exists() or state_path.is_symlink():
                _assert_safe_owned_dir(state_dir)
                state_doc = _read_json_dict_safe(
                    state_path, "Subject .exam-prep/state.json", exit_code=EXIT_INVALID_ARGS
                )
                state_sid = state_doc.get("subject_id")
                if isinstance(state_sid, str) and state_sid:
                    if target_sid and target_sid != state_sid:
                        raise NativePdfError(
                            EXIT_INVALID_ARGS,
                            f"--subject {target_sid!r} does not match root state.json subject_id {state_sid!r}",
                        )
                    target_sid = state_sid

    registry: dict[str, Any] | None = None
    if paths.registry_path.exists() or paths.registry_path.is_symlink():
        registry = _load_registry_safe(paths, require_exists=True)

    # If --root pointed to a moved/deleted folder, match its path against registry entries.
    if target_sid is None and root is not None and registry is not None:
        lookup = str(Path(root).resolve(strict=False))
        matches = [
            str(sid)
            for sid, entry in registry["subjects"].items()
            if isinstance(entry, dict) and entry.get("root") == lookup
        ]
        if len(matches) == 1:
            target_sid = matches[0]

    if not target_sid or not is_valid_subject_id(target_sid):
        raise NativePdfError(EXIT_INVALID_ARGS, "Unable to determine a valid subject_id to unregister")

    removed = False
    previous_root: Path | None = None
    if registry is not None:
        subjects = dict(registry.get("subjects") or {})
        entry = subjects.pop(target_sid, None)
        if isinstance(entry, dict):
            removed = True
            if isinstance(entry.get("root"), str) and entry["root"]:
                previous_root = Path(entry["root"])
            registry["subjects"] = subjects
            _save_registry_safe(paths, registry)

    state_cleared = False
    for candidate_root in (resolved_root, previous_root):
        if candidate_root is not None:
            if _clear_subject_state_opt_in(candidate_root, target_sid):
                state_cleared = True
                break

    return {
        "ok": True,
        "subject_id": target_sid,
        "removed_from_registry": removed,
        "state_opt_in_cleared": state_cleared,
    }


def uninstall_native_pdf(*, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Remove only study-plan managed launcher, .desktop file, scheme entry, and registry."""
    eff = _effective_env(env)
    paths = resolve_host_paths(eff)

    removed_launcher = False
    launcher_exists, launcher_managed = _read_managed_marker(paths.launcher_path, MANAGED_LAUNCHER_MARKER)
    if launcher_exists and launcher_managed:
        paths.launcher_path.unlink()
        removed_launcher = True

    removed_desktop = False
    desktop_exists, desktop_managed = _read_managed_marker(paths.desktop_path, MANAGED_DESKTOP_MARKER)
    if desktop_exists and desktop_managed:
        paths.desktop_path.unlink()
        removed_desktop = True

    removed_mime = desktop_managed and _remove_managed_mimeapps_entry(
        paths.mimeapps_path, MIME_TYPE, DESKTOP_ID
    )
    db_updated = _refresh_desktop_database(paths.applications_dir, env=eff)

    removed_registry = False
    try:
        dir_st = os.lstat(paths.registry_dir)
    except OSError:
        dir_st = None
    if dir_st is not None and stat.S_ISDIR(dir_st.st_mode):
        try:
            reg_st = os.lstat(paths.registry_path)
        except OSError:
            reg_st = None
        if reg_st is not None and stat.S_ISREG(reg_st.st_mode):
            paths.registry_path.unlink()
            removed_registry = True
        try:
            if not any(paths.registry_dir.iterdir()):
                paths.registry_dir.rmdir()
        except OSError:
            pass

    return {
        "ok": True,
        "removed_launcher": removed_launcher,
        "removed_desktop": removed_desktop,
        "removed_mime_entry": removed_mime,
        "removed_registry": removed_registry,
        "desktop_database_updated": db_updated,
    }


def _check_registered_subject_entry(subject_id: str, entry: Any) -> dict[str, Any]:
    root_str = entry.get("root") if isinstance(entry, dict) else None
    if not isinstance(root_str, str) or not root_str or not Path(root_str).is_absolute():
        return {"subject_id": subject_id, "root": root_str, "valid": False, "status": "invalid_entry"}
    root_path = Path(root_str)
    if not root_path.exists() and not root_path.is_symlink():
        return {"subject_id": subject_id, "root": root_str, "valid": False, "status": "missing_or_moved"}
    try:
        _validate_registered_subject_root(root_path, expected_subject_id=subject_id, require_state_exists=True)
    except NativePdfError as exc:
        return {
            "subject_id": subject_id,
            "root": root_str,
            "valid": False,
            "status": "invalid_subject",
            "reason": exc.message,
        }
    return {
        "subject_id": subject_id,
        "root": root_str,
        "subject_name": entry.get("subject_name"),
        "valid": True,
        "status": "ok",
    }


def native_pdf_status(*, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Read-only diagnostic status of binaries, associations, managed files, and registered subjects."""
    eff = _effective_env(env)
    paths = resolve_host_paths(eff)
    launcher_exists, launcher_managed = _read_managed_marker(paths.launcher_path, MANAGED_LAUNCHER_MARKER)
    desktop_exists, desktop_managed = _read_managed_marker(paths.desktop_path, MANAGED_DESKTOP_MARKER)

    subjects_report: list[dict[str, Any]] = []
    registry_error: str | None = None
    if paths.registry_path.exists() or paths.registry_path.is_symlink():
        try:
            reg = _load_registry_safe(paths, require_exists=True)
            for sid, entry in sorted(reg["subjects"].items()):
                subjects_report.append(_check_registered_subject_entry(str(sid), entry))
        except NativePdfError as exc:
            registry_error = exc.message

    return {
        "ok": True,
        "platform": sys.platform,
        "okular_path": shutil.which("okular", path=eff.get("PATH")),
        "pdfinfo_path": shutil.which("pdfinfo", path=eff.get("PATH")),
        "launcher_path": str(paths.launcher_path),
        "launcher_exists": launcher_exists,
        "launcher_managed": launcher_managed,
        "desktop_path": str(paths.desktop_path),
        "desktop_exists": desktop_exists,
        "desktop_managed": desktop_managed,
        "scheme_handler": _query_mime_default(MIME_TYPE, paths=paths, env=eff),
        "pdf_default": _query_mime_default("application/pdf", paths=paths, env=eff),
        "okular_scheme_handler": _query_mime_default("x-scheme-handler/okular", paths=paths, env=eff),
        "registry_path": str(paths.registry_path),
        "registry_error": registry_error,
        "registered_subjects": subjects_report,
    }


def _read_pdf_page_count(pdf_path: Path, *, env: dict[str, str], timeout: float = 5.0) -> int:
    pdfinfo_bin = shutil.which("pdfinfo", path=env.get("PATH"))
    if not pdfinfo_bin:
        raise NativePdfError(
            EXIT_MISSING_TOOL,
            "Required tool 'pdfinfo' is not available to validate PDF page bounds.",
            notify_body="pdfinfo is unavailable. Cannot verify PDF page bounds.",
        )
    run_env = dict(env)
    run_env["LC_ALL"] = "C"
    try:
        proc = subprocess.run(
            [pdfinfo_bin, "--", str(pdf_path)],
            capture_output=True,
            text=True,
            env=run_env,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NativePdfError(
            EXIT_INVALID_PAGE,
            "pdfinfo failed or timed out while checking PDF page count.",
            notify_body="Unable to verify PDF page bounds.",
        ) from exc
    if proc.returncode != 0:
        raise NativePdfError(
            EXIT_INVALID_PAGE,
            f"pdfinfo returned exit code {proc.returncode} for target PDF.",
            notify_body="Unable to read PDF page count.",
        )
    match = _PDFINFO_PAGES_RE.search(proc.stdout or "")
    if not match:
        raise NativePdfError(
            EXIT_INVALID_PAGE,
            "pdfinfo did not report a valid positive page count.",
            notify_body="Unable to determine PDF page count.",
        )
    return int(match.group(1))


def resolve_native_pdf_target(
    uri: str,
    *,
    env: Mapping[str, str] | None = None,
    pdfinfo_timeout: float = 5.0,
) -> dict[str, Any]:
    """Validate URI, registry, subject root, inventory, symlinks, page bounds, and Okular presence."""
    # KDE may deliver %20 as ASCII spaces. Restore only the file value
    # before validation, leaving escapes intact for the parser's single decode.
    if isinstance(uri, str) and " " in uri:
        prefix, sep, query = uri.partition("?")
        uri = prefix + sep + "&".join(
            pair.replace(" ", "%20") if pair.startswith("file=") else pair
            for pair in query.split("&")
        )
    parsed = parse_native_pdf_uri(uri, strict_encoding=False)
    eff = _effective_env(env)
    paths = resolve_host_paths(eff)

    registry = _load_registry_safe(paths, require_exists=True)
    entry = registry["subjects"].get(parsed.subject_id)
    if not isinstance(entry, dict) or not isinstance(entry.get("root"), str) or not entry["root"].strip():
        raise NativePdfError(
            EXIT_UNAUTHORIZED,
            f"Unknown or unregistered subject_id: {parsed.subject_id}",
            notify_body="This study-plan subject is not authorized for native PDF navigation.",
        )

    reg_root = Path(entry["root"])
    if not reg_root.is_absolute():
        raise NativePdfError(EXIT_UNAUTHORIZED, "Registered subject root must be an absolute path")

    canonical_root, _, inv_doc = _validate_registered_subject_root(
        reg_root,
        expected_subject_id=parsed.subject_id,
        require_state_exists=True,
        error_code_on_missing=EXIT_UNAUTHORIZED,
    )

    inv_files = inv_doc["files"]
    if parsed.rel_file not in inv_files:
        raise NativePdfError(
            EXIT_UNAUTHORIZED,
            "Requested PDF is not listed in subject inventory.json",
            notify_body="Requested PDF is not authorized in this subject.",
        )

    # Walk every path segment inside canonical_root and reject any symlink.
    cur = canonical_root
    for part in parsed.rel_file.split("/"):
        cur = cur / part
        if cur.is_symlink():
            raise NativePdfError(
                EXIT_INVALID_TARGET,
                "Symlink component inside subject path is not allowed",
                notify_body="Refusing to open a symlinked PDF target.",
            )

    try:
        target_st = os.lstat(cur)
    except OSError as exc:
        raise NativePdfError(EXIT_INVALID_TARGET, "Target PDF file does not exist") from exc
    if not stat.S_ISREG(target_st.st_mode) or not os.access(cur, os.R_OK):
        raise NativePdfError(EXIT_INVALID_TARGET, "Target PDF is not a readable regular file")
    try:
        canonical_pdf = cur.resolve(strict=True)
    except OSError as exc:
        raise NativePdfError(EXIT_INVALID_TARGET, "Target PDF cannot be resolved") from exc
    if canonical_pdf != cur or not canonical_pdf.is_relative_to(canonical_root):
        raise NativePdfError(EXIT_INVALID_TARGET, "Target PDF escapes the registered subject root")

    actual_pages = _read_pdf_page_count(canonical_pdf, env=eff, timeout=pdfinfo_timeout)
    if not (1 <= parsed.page <= actual_pages):
        raise NativePdfError(
            EXIT_INVALID_PAGE,
            f"Requested page {parsed.page} is out of bounds (PDF has {actual_pages} pages).",
            notify_body="Requested PDF page is out of bounds.",
        )

    okular_bin = shutil.which("okular", path=eff.get("PATH"))
    if not okular_bin:
        raise NativePdfError(
            EXIT_MISSING_TOOL,
            "Required viewer 'okular' was not found in PATH. Portable PDF references remain usable.",
            notify_body="Okular is not installed. Use the portable PDF reference instead.",
        )

    argv = [okular_bin, "--page", str(parsed.page), str(canonical_pdf)]
    return {
        "ok": True,
        "subject_id": parsed.subject_id,
        "rel_file": parsed.rel_file,
        "page": parsed.page,
        "actual_pages": actual_pages,
        "canonical_root": str(canonical_root),
        "canonical_pdf": str(canonical_pdf),
        "okular_path": okular_bin,
        "argv": argv,
    }


def _notify_failure(body: str, *, env: dict[str, str]) -> None:
    notify_bin = shutil.which("notify-send", path=env.get("PATH"))
    if not notify_bin or env.get("STUDY_PLAN_DISABLE_NOTIFY") == "1":
        return
    try:
        subprocess.Popen(
            [notify_bin, "--", "study-plan PDF link", body],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def open_native_pdf(
    uri: str,
    *,
    env: Mapping[str, str] | None = None,
    notify_on_error: bool = True,
    pdfinfo_timeout: float = 5.0,
) -> dict[str, Any]:
    """Validate and exec Okular directly at the requested PDF page, failing closed on any error."""
    eff = _effective_env(env)
    try:
        resolved = resolve_native_pdf_target(uri, env=eff, pdfinfo_timeout=pdfinfo_timeout)
    except NativePdfError as exc:
        if notify_on_error:
            _notify_failure(exc.notify_body, env=eff)
        raise

    argv: list[str] = resolved["argv"]
    try:
        os.execve(argv[0], argv, eff)
    except OSError as exc:
        err = NativePdfError(EXIT_LAUNCH_FAILED, f"Failed to exec Okular: {exc}")
        if notify_on_error:
            _notify_failure(err.notify_body, env=eff)
        raise err from exc


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    _configure_stdio()
    args_list = list(sys.argv[1:] if argv is None else argv)
    eff = _effective_env(env)

    # Enforce strict single-URI argument handling for 'open' before argparse can interpret flags.
    if args_list and args_list[0] == "open":
        if len(args_list) != 2:
            msg = f"'open' requires exactly 1 URI argument (got {len(args_list) - 1})."
            print(msg, file=sys.stderr)
            _notify_failure("Invalid study-plan PDF link invocation.", env=eff)
            return EXIT_INVALID_ARGS
        try:
            open_native_pdf(args_list[1], env=eff, notify_on_error=True)
            return EXIT_OK
        except NativePdfError as exc:
            print(exc.message, file=sys.stderr)
            return exc.exit_code

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="Install managed per-user Linux/Zed/Okular study-plan-pdf:// handler.")
    p_reg = sub.add_parser("register", aliases=["relink"], help="Authorize or relink a subject folder.")
    p_reg.add_argument("--root", required=True, help="Subject root directory.")
    p_unreg = sub.add_parser("unregister", help="Revoke one subject from the native PDF registry.")
    p_unreg.add_argument("--root", default=None, help="Subject root directory.")
    p_unreg.add_argument("--subject", default=None, help="Subject identifier to revoke.")
    sub.add_parser("uninstall", help="Remove managed study-plan-pdf:// handler and subject registry.")
    sub.add_parser("status", help="Read-only diagnostics for native PDF handler and registered subjects.")
    p_open = sub.add_parser("open", help="Validate and open a study-plan-pdf:// URI in Okular.")
    p_open.add_argument("uri", help="study-plan-pdf:// URI.")

    ns = parser.parse_args(args_list)
    try:
        if ns.command == "setup":
            result = setup_native_pdf(env=eff)
        elif ns.command in {"register", "relink"}:
            result = register_subject(ns.root, env=eff)
        elif ns.command == "unregister":
            result = unregister_subject(root=ns.root, subject_id=ns.subject, env=eff)
        elif ns.command == "uninstall":
            result = uninstall_native_pdf(env=eff)
        elif ns.command == "status":
            result = native_pdf_status(env=eff)
        else:
            return EXIT_INVALID_ARGS
    except NativePdfError as exc:
        print(json.dumps({"ok": False, "error": exc.message, "exit_code": exc.exit_code}, ensure_ascii=False))
        return exc.exit_code

    print(json.dumps(result, ensure_ascii=False))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
