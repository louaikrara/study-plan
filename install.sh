#!/usr/bin/env bash
# Study Plan Skill Installer / Updater / Uninstaller (Linux & macOS)
# Source: https://github.com/louaikrara/study-plan
# SPDX-License-Identifier: MIT

set -euo pipefail

REPO_OWNER="louaikrara"
REPO_NAME="study-plan"
SKILL_NAME="study-plan"
DEFAULT_REF="v2.0.0"

ACTION="install"
AGENT="agents"
REF="$DEFAULT_REF"
TARGET=""
SKILLS_DIR=""
SOURCE_PATH=""
BACKUP_DIR=""
NO_BACKUP=0
FORCE=0
SKIP_CHECKSUM=0

SKILL_FILES=(
  "SKILL.md"
  "VERSION"
  "LICENSE"
  "agents/openai.yaml"
  "assets/STUDY_PLAN_GEMINI.md"
  "assets/STUDY_PLAN_BASIC_CHAT.md"
  "assets/web-skill/SKILL.md"
  "references/delegation.md"
  "references/intake.md"
  "references/outputs.md"
  "references/planning.md"
  "scripts/checklist.py"
  "scripts/checkpoints.py"
  "scripts/curriculum.py"
  "scripts/doc_prep.py"
  "scripts/evidence.py"
  "scripts/intake.py"
  "scripts/inventory.py"
  "scripts/markdown_lint.py"
  "scripts/mock_isolation.py"
  "scripts/native_pdf.py"
  "scripts/progress.py"
  "scripts/queue_manager.py"
  "scripts/review_flow.py"
  "scripts/schedule.py"
  "scripts/subject_state.py"
  "scripts/synthesis.py"
  "scripts/timer.py"
  "scripts/updates.py"
  "scripts/zed_preview.py"
)

usage() {
  cat <<'EOF'
Usage: install.sh [OPTIONS]

Install, update, or safely uninstall the study-plan agent skill without root.

Options:
  --agent NAME        Preset target agent directory:
                        agents       -> ~/.agents/skills/study-plan (default)
                        codex        -> ~/.codex/skills/study-plan
                        claude       -> ~/.claude/skills/study-plan
                        antigravity  -> ~/.gemini/antigravity/skills/study-plan
  --skills-dir DIR    Parent skills directory (installs to DIR/study-plan)
  --target DIR        Exact destination directory for the skill
  --ref REF           Git tag or branch to download (default: v2.0.0)
  --source PATH       Install from a local repo directory or portable .zip file
  --backup-dir DIR    Directory where backups of previous installs are stored
  --no-backup         Skip creating a backup before update or uninstall
  --skip-checksum     Skip SHA-256 verification when downloading a release zip
  --force             Overwrite an unrecognized target directory (still backed up unless --no-backup)
  --uninstall         Safely remove an existing study-plan installation
  -h, --help          Show this help message and exit

Examples:
  curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh | bash
  curl -fsSL https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.sh | bash -s -- --agent codex
  ./install.sh --source . --target "$HOME/.agents/skills/study-plan"
  ./install.sh --uninstall --agent agents
EOF
}

LAST_BACKUP_PATH=""
INSTALL_SUCCEEDED=0
TMP_DIR=""
PROGRESS_MODE="plain"
PROGRESS_MAX_PCT=-1
PROGRESS_LINE_ACTIVE=0
PROGRESS_LAST_LEN=0

init_progress_mode() {
  if [ ! -t 1 ] || [ -n "${NO_COLOR:-}" ] || [ "${TERM:-}" = "dumb" ]; then
    PROGRESS_MODE="plain"
    return
  fi
  local locale_hint="${LC_ALL:-${LC_CTYPE:-${LANG:-}}}"
  case "$locale_hint" in
    *UTF-8*|*utf-8*|*UTF8*|*utf8*)
      PROGRESS_MODE="unicode"
      ;;
    *)
      PROGRESS_MODE="ascii"
      ;;
  esac
}

end_progress_line() {
  if [ "$PROGRESS_LINE_ACTIVE" -eq 1 ]; then
    printf '\n'
    PROGRESS_LINE_ACTIVE=0
    PROGRESS_LAST_LEN=0
  fi
}

run_preserving_progress() {
  if [ "$PROGRESS_MODE" = "plain" ] || [ "$PROGRESS_LINE_ACTIVE" -eq 0 ] || [ -z "$TMP_DIR" ]; then
    "$@"
    return $?
  fi
  local err_file="$TMP_DIR/cmd.err"
  local rc=0
  "$@" 2>"$err_file" || rc=$?
  if [ -s "$err_file" ]; then
    end_progress_line
    cat "$err_file" >&2
  fi
  rm -f "$err_file"
  return "$rc"
}

progress_bar() {
  local pct="$1"
  local width=10
  local fill_char="#"
  local empty_char="-"
  if [ "$PROGRESS_MODE" = "unicode" ]; then
    width=20
    fill_char="█"
    empty_char="░"
  fi
  local filled=$(( (pct * width + 50) / 100 ))
  local bar=""
  local i=0
  while [ "$i" -lt "$filled" ]; do
    bar="${bar}${fill_char}"
    i=$((i + 1))
  done
  while [ "$i" -lt "$width" ]; do
    bar="${bar}${empty_char}"
    i=$((i + 1))
  done
  printf '%s' "$bar"
}

progress_update() {
  local pct="$1"
  local label="$2"
  if [ "$pct" -lt 0 ]; then
    pct=0
  elif [ "$pct" -gt 100 ]; then
    pct=100
  fi
  if [ "$pct" -lt "$PROGRESS_MAX_PCT" ]; then
    return
  fi
  # After a warning closes an active interactive bar (e.g. ZIP -> source fallback at 20%),
  # re-open the bar below the warning; in plain mode skip duplicate percentage lines.
  if [ "$pct" -eq "$PROGRESS_MAX_PCT" ]; then
    if [ "$PROGRESS_MODE" = "plain" ] || [ "$PROGRESS_LINE_ACTIVE" -eq 1 ]; then
      return
    fi
  fi
  PROGRESS_MAX_PCT="$pct"

  if [ "$PROGRESS_MODE" = "plain" ]; then
    printf '%d%%  %s\n' "$pct" "$label"
    PROGRESS_LINE_ACTIVE=0
    PROGRESS_LAST_LEN=0
    return
  fi

  local bar line
  bar="$(progress_bar "$pct")"
  line="$(printf '[%s] %d%%  %s' "$bar" "$pct" "$label")"

  local line_len="${#line}"
  local pad=""
  if [ "$PROGRESS_LAST_LEN" -gt "$line_len" ]; then
    local diff=$((PROGRESS_LAST_LEN - line_len))
    local j=0
    while [ "$j" -lt "$diff" ]; do
      pad="${pad} "
      j=$((j + 1))
    done
  fi

  if [ "$pct" -ge 100 ]; then
    printf '\r%s%s\n' "$line" "$pad"
    PROGRESS_LINE_ACTIVE=0
    PROGRESS_LAST_LEN=0
  else
    printf '\r%s%s' "$line" "$pad"
    PROGRESS_LINE_ACTIVE=1
    PROGRESS_LAST_LEN="$line_len"
  fi
}

die() {
  end_progress_line
  printf 'Error: %s\n' "$*" >&2
  exit 1
}

info() {
  end_progress_line
  printf '%s\n' "$*"
}

warn() {
  end_progress_line
  printf 'Warning: %s\n' "$*" >&2
}

require_value() {
  if [ "$#" -lt 2 ] || [ -z "${2:-}" ]; then
    die "Option $1 requires a non-empty value."
  fi
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --agent)
      require_value "$@"
      AGENT="$2"
      shift 2
      ;;
    --skills-dir)
      require_value "$@"
      SKILLS_DIR="$2"
      shift 2
      ;;
    --target)
      require_value "$@"
      TARGET="$2"
      shift 2
      ;;
    --ref)
      require_value "$@"
      REF="$2"
      shift 2
      ;;
    --source)
      require_value "$@"
      SOURCE_PATH="$2"
      shift 2
      ;;
    --backup-dir)
      require_value "$@"
      BACKUP_DIR="$2"
      shift 2
      ;;
    --no-backup)
      NO_BACKUP=1
      shift
      ;;
    --skip-checksum)
      SKIP_CHECKSUM=1
      shift
      ;;
    --force)
      FORCE=1
      shift
      ;;
    --uninstall)
      ACTION="uninstall"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "Unknown option: $1 (run with --help for usage)"
      ;;
  esac
done

if [ -n "$TARGET" ] && [ -n "$SKILLS_DIR" ]; then
  die "Use either --target or --skills-dir, not both."
fi

resolve_target() {
  if [ -n "$TARGET" ]; then
    printf '%s' "$TARGET"
    return
  fi
  if [ -n "$SKILLS_DIR" ]; then
    printf '%s/%s' "${SKILLS_DIR%/}" "$SKILL_NAME"
    return
  fi
  if [ -z "${HOME:-}" ]; then
    die "HOME is not set; pass --target DIR or --skills-dir DIR explicitly."
  fi
  case "$AGENT" in
    agents)
      printf '%s/.agents/skills/%s' "$HOME" "$SKILL_NAME"
      ;;
    codex)
      printf '%s/.codex/skills/%s' "$HOME" "$SKILL_NAME"
      ;;
    claude)
      printf '%s/.claude/skills/%s' "$HOME" "$SKILL_NAME"
      ;;
    antigravity)
      printf '%s/.gemini/antigravity/skills/%s' "$HOME" "$SKILL_NAME"
      ;;
    *)
      die "Unsupported --agent preset '$AGENT'. Choose agents, codex, claude, or antigravity, or pass --target DIR."
      ;;
  esac
}

TARGET_DIR="$(resolve_target)"
# Strip trailing slashes unless root
while [ "$TARGET_DIR" != "/" ] && [ "${TARGET_DIR%/}" != "$TARGET_DIR" ]; do
  TARGET_DIR="${TARGET_DIR%/}"
done

validate_target_safety() {
  local dir="$1"
  if [ -z "$dir" ] || [ "$dir" = "/" ] || [ "$dir" = "." ] || [ "$dir" = ".." ]; then
    die "Refusing unsafe target path: '$dir'"
  fi
  if [ -n "${HOME:-}" ] && [ "$dir" = "${HOME%/}" ]; then
    die "Refusing to target HOME directory directly: '$dir'"
  fi
}

validate_target_safety "$TARGET_DIR"

PARENT_DIR="$(dirname "$TARGET_DIR")"
TARGET_BASE="$(basename "$TARGET_DIR")"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
if [ -z "$BACKUP_DIR" ]; then
  BACKUP_ROOT="${PARENT_DIR}/.study-plan-backups"
else
  BACKUP_ROOT="${BACKUP_DIR%/}"
fi

is_study_plan_install() {
  local dir="$1"
  if [ -f "$dir/.study-plan-install.json" ]; then
    return 0
  fi
  if [ -f "$dir/SKILL.md" ] && grep -Eq '^name:[[:space:]]*study-plan[[:space:]]*$' "$dir/SKILL.md"; then
    return 0
  fi
  return 1
}

backup_existing() {
  local src="$1"
  local label="$2"
  if [ "$NO_BACKUP" -eq 1 ]; then
    return 0
  fi
  local dest="${BACKUP_ROOT}/${TARGET_BASE}-${label}-${TIMESTAMP}"
  local suffix=1
  while [ -e "$dest" ]; do
    dest="${BACKUP_ROOT}/${TARGET_BASE}-${label}-${TIMESTAMP}-${suffix}"
    suffix=$((suffix + 1))
  done
  run_preserving_progress mkdir -p "$BACKUP_ROOT"
  run_preserving_progress cp -R "$src" "$dest"
  LAST_BACKUP_PATH="$dest"
  if [ "$ACTION" = "uninstall" ]; then
    info "Backup saved to: $dest"
  fi
}

if [ "$ACTION" = "uninstall" ]; then
  if [ ! -e "$TARGET_DIR" ]; then
    info "Nothing to uninstall: '$TARGET_DIR' does not exist."
    exit 0
  fi
  if [ ! -d "$TARGET_DIR" ] || [ -L "$TARGET_DIR" ]; then
    die "Target '$TARGET_DIR' is not a regular directory; refusing to remove."
  fi
  if ! is_study_plan_install "$TARGET_DIR"; then
    die "Refusing to uninstall '$TARGET_DIR': it does not appear to be a study-plan installation. Check --target or remove the directory manually if intended."
  fi
  backup_existing "$TARGET_DIR" "uninstall"
  rm -rf "$TARGET_DIR"
  info "Uninstalled study-plan from: $TARGET_DIR"
  exit 0
fi

cleanup() {
  local rc=$?
  end_progress_line
  if [ "$rc" -ne 0 ] && [ "$INSTALL_SUCCEEDED" -eq 0 ] && [ -n "$LAST_BACKUP_PATH" ]; then
    printf 'Backup saved to: %s\n' "$LAST_BACKUP_PATH" >&2
  fi
  if [ -n "$TMP_DIR" ]; then
    rm -rf "$TMP_DIR"
  fi
}
trap cleanup EXIT

init_progress_mode
HEADER_LABEL="$REF"
if [ -n "$SOURCE_PATH" ]; then
  HEADER_LABEL="local"
fi
info "study-plan installer (${HEADER_LABEL})"
progress_update 0 "Starting..."

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/study-plan-install.XXXXXX")"

find_python() {
  local first_found=""
  local first_versioned=""
  local candidate ver
  for candidate in python3 python; do
    if ! command -v "$candidate" >/dev/null 2>&1; then
      continue
    fi
    if [ -z "$first_found" ]; then
      first_found="$candidate"
    fi
    if ver="$("$candidate" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3]); sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null)"; then
      if [[ "$ver" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        printf '%s' "$candidate"
        return 0
      fi
    elif [ -z "$first_versioned" ] && [[ "$ver" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
      first_versioned="$candidate"
    fi
  done
  if [ -n "$first_versioned" ]; then
    printf '%s' "$first_versioned"
    return 0
  fi
  if [ -n "$first_found" ]; then
    printf '%s' "$first_found"
    return 0
  fi
  return 1
}

sha256_file() {
  local file="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$file" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$file" | awk '{print $1}'
  elif PY="$(find_python)"; then
    "$PY" - "$file" <<'PYEOF'
import hashlib, sys
h = hashlib.sha256()
with open(sys.argv[1], "rb") as f:
    for chunk in iter(lambda: f.read(1048576), b""):
        h.update(chunk)
print(h.hexdigest())
PYEOF
  else
    return 1
  fi
}

extract_zip() {
  local zip_file="$1"
  local dest_dir="$2"
  run_preserving_progress mkdir -p "$dest_dir"
  if command -v unzip >/dev/null 2>&1; then
    run_preserving_progress unzip -q "$zip_file" -d "$dest_dir" \
      || die "Failed to extract '$zip_file' with unzip. Re-download the archive or extract it manually and re-run with --source <extracted-dir>."
  elif PY="$(find_python)"; then
    if ! run_preserving_progress "$PY" - "$zip_file" "$dest_dir" <<'PYEOF'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1], "r") as zf:
    zf.extractall(sys.argv[2])
PYEOF
    then
      die "Failed to extract '$zip_file' with Python. Re-download the archive or extract it manually and re-run with --source <extracted-dir>."
    fi
  else
    die "Cannot extract '$zip_file': neither 'unzip' nor 'python3' (or 'python') is installed. Install unzip or Python 3, or extract the archive manually and re-run with --source <extracted-dir>."
  fi
}

extract_tar() {
  local tar_file="$1"
  local dest_dir="$2"
  local hint="$3"
  if ! command -v tar >/dev/null 2>&1; then
    die "Cannot extract '$tar_file': 'tar' is not installed. Install tar, or $hint"
  fi
  run_preserving_progress mkdir -p "$dest_dir"
  run_preserving_progress tar -xzf "$tar_file" -C "$dest_dir" \
    || die "Failed to extract '$tar_file'. Check that the archive is intact, or $hint"
}

extract_last_error_line() {
  local input="$1"
  local prefer_prefix="${2:-}"
  if [ -z "$input" ]; then
    return 0
  fi
  if ! command -v awk >/dev/null 2>&1; then
    local single="${input//$'\r'/}"
    single="${single//$'\n'/ }"
    while [[ "$single" == *. ]]; do
      single="${single%.}"
    done
    printf '%s' "$single"
    return 0
  fi
  printf '%s\n' "$input" | awk -v pfx="$prefer_prefix" '
    {
      gsub(/\r/, "")
      gsub(/^[[:space:]]+|[[:space:]]+$/, "")
      if (length($0) == 0) next
      if (pfx != "") {
        last = $0
        if (index($0, pfx) == 1) matched = $0
      } else {
        combined = (combined == "") ? $0 : (combined " " $0)
      }
    }
    END {
      out = (pfx != "") ? ((matched != "") ? matched : last) : combined
      gsub(/[[:space:]]+/, " ", out)
      sub(/\.+$/, "", out)
      print out
    }
  ' 2>/dev/null || true
}

LAST_CURL_ERR=""

curl_fetch() {
  local url="$1"
  local dest="$2"
  local err_file="$TMP_DIR/curl.err"
  local rc=0
  LAST_CURL_ERR=""
  rm -f "$err_file"
  curl -fsSL --retry 2 --connect-timeout 15 "$url" -o "$dest" 2>"$err_file" || rc=$?
  if [ "$rc" -eq 0 ]; then
    rm -f "$err_file"
    return 0
  fi
  if [ -s "$err_file" ]; then
    LAST_CURL_ERR="$(extract_last_error_line "$(cat "$err_file")" "curl:")"
  fi
  rm -f "$err_file"
  return "$rc"
}

locate_skill_root() {
  local search_dir="$1"
  if [ -f "$search_dir/SKILL.md" ]; then
    printf '%s' "$search_dir"
    return 0
  fi
  if [ -f "$search_dir/$SKILL_NAME/SKILL.md" ]; then
    printf '%s' "$search_dir/$SKILL_NAME"
    return 0
  fi
  local found=""
  local count=0
  for entry in "$search_dir"/*; do
    if [ -d "$entry" ] && [ -f "$entry/SKILL.md" ]; then
      found="$entry"
      count=$((count + 1))
    fi
  done
  if [ "$count" -eq 1 ]; then
    printf '%s' "$found"
    return 0
  fi
  return 1
}

PAYLOAD_SOURCE=""
if [ -n "$SOURCE_PATH" ]; then
  progress_update 20 "Locating local source..."
  if [ -d "$SOURCE_PATH" ]; then
    PAYLOAD_SOURCE="$(locate_skill_root "$SOURCE_PATH" || true)"
    if [ -z "$PAYLOAD_SOURCE" ]; then
      die "Source directory '$SOURCE_PATH' does not contain a valid study-plan skill (missing SKILL.md)."
    fi
  elif [ -f "$SOURCE_PATH" ]; then
    case "$SOURCE_PATH" in
      *.zip)
        progress_update 60 "Extracting & staging..."
        extract_zip "$SOURCE_PATH" "$TMP_DIR/extracted"
        ;;
      *.tar.gz|*.tgz)
        progress_update 60 "Extracting & staging..."
        extract_tar "$SOURCE_PATH" "$TMP_DIR/extracted" "extract it manually and re-run with --source <extracted-dir>."
        ;;
      *)
        die "Unsupported archive format: '$SOURCE_PATH' (expected directory, .zip, or .tar.gz)"
        ;;
    esac
    PAYLOAD_SOURCE="$(locate_skill_root "$TMP_DIR/extracted" || true)"
    if [ -z "$PAYLOAD_SOURCE" ]; then
      die "Archive '$SOURCE_PATH' does not contain a valid study-plan skill."
    fi
  else
    die "Source path does not exist: '$SOURCE_PATH'"
  fi
else
  if ! command -v curl >/dev/null 2>&1; then
    die "'curl' is required for remote installation, but was not found on PATH. Install curl, or download the release ZIP manually and re-run with --source <path-to-zip>."
  fi
  DOWNLOADED=0
  if [[ "$REF" == v* ]]; then
    ZIP_NAME="${SKILL_NAME}-${REF}.zip"
    ZIP_URL="https://github.com/${REPO_OWNER}/${REPO_NAME}/releases/download/${REF}/${ZIP_NAME}"
    SUMS_URL="https://github.com/${REPO_OWNER}/${REPO_NAME}/releases/download/${REF}/SHA256SUMS.txt"
    progress_update 20 "Downloading release archive..."
    if curl_fetch "$ZIP_URL" "$TMP_DIR/$ZIP_NAME"; then
      if [ "$SKIP_CHECKSUM" -eq 0 ]; then
        progress_update 40 "Verifying SHA-256..."
        if curl_fetch "$SUMS_URL" "$TMP_DIR/SHA256SUMS.txt"; then
          EXPECTED="$(awk -v f="$ZIP_NAME" '$2 == f || $2 == ("*" f) {print $1; exit}' "$TMP_DIR/SHA256SUMS.txt")"
          if [ -z "$EXPECTED" ]; then
            die "Checksum entry for $ZIP_NAME is missing from SHA256SUMS.txt. Verify --ref '$REF' or retry later, or pass --skip-checksum only if you accept unverified downloads."
          fi
          EXPECTED="$(printf '%s' "$EXPECTED" | tr '[:upper:]' '[:lower:]')"
          SHA_ERR_FILE="$TMP_DIR/sha.err"
          SHA_ERR_TEXT=""
          SHA_RC=0
          ACTUAL="$(sha256_file "$TMP_DIR/$ZIP_NAME" 2>"$SHA_ERR_FILE")" || SHA_RC=$?
          if [ -s "$SHA_ERR_FILE" ]; then
            SHA_ERR_TEXT="$(extract_last_error_line "$(cat "$SHA_ERR_FILE")")"
          fi
          rm -f "$SHA_ERR_FILE"
          if [ "$SHA_RC" -ne 0 ]; then
            if [ -n "$SHA_ERR_TEXT" ]; then
              die "Failed to compute SHA-256 checksum for $ZIP_NAME ($SHA_ERR_TEXT). Retry the download or check file permissions."
            fi
            die "No SHA-256 verification tool available (tried sha256sum, shasum, python3, python). Install one of them, or pass --skip-checksum only if you accept unverified downloads."
          fi
          ACTUAL="$(printf '%s' "$ACTUAL" | tr '[:upper:]' '[:lower:]')"
          if [ "$ACTUAL" != "$EXPECTED" ]; then
            die "SHA-256 checksum mismatch for $ZIP_NAME (expected $EXPECTED, got $ACTUAL). The download may be corrupted or tampered with; retry or download a verified release manually."
          fi
        else
          die "Failed to download SHA256SUMS.txt from $SUMS_URL${LAST_CURL_ERR:+ ($LAST_CURL_ERR)}. Check your network connection and --ref '$REF', or pass --skip-checksum only if you accept unverified downloads."
        fi
      fi
      progress_update 60 "Extracting & staging..."
      extract_zip "$TMP_DIR/$ZIP_NAME" "$TMP_DIR/extracted"
      DOWNLOADED=1
    else
      warn "Release ZIP unavailable at $ZIP_URL; falling back to source tag archive."
    fi
  fi

  if [ "$DOWNLOADED" -eq 0 ]; then
    TAR_URL="https://github.com/${REPO_OWNER}/${REPO_NAME}/archive/refs/tags/${REF}.tar.gz"
    if [[ "$REF" != v* ]]; then
      TAR_URL="https://github.com/${REPO_OWNER}/${REPO_NAME}/archive/refs/heads/${REF}.tar.gz"
    fi
    progress_update 20 "Downloading source archive..."
    if ! curl_fetch "$TAR_URL" "$TMP_DIR/source.tar.gz"; then
      die "Failed to download archive from $TAR_URL${LAST_CURL_ERR:+ ($LAST_CURL_ERR)}. Check your network connection and --ref '$REF', or download the release ZIP manually and re-run with --source <path-to-zip>."
    fi
    progress_update 60 "Extracting & staging..."
    extract_tar "$TMP_DIR/source.tar.gz" "$TMP_DIR/extracted" "download the release ZIP manually and re-run with --source <path-to-zip>."
  fi

  PAYLOAD_SOURCE="$(locate_skill_root "$TMP_DIR/extracted" || true)"
  if [ -z "$PAYLOAD_SOURCE" ]; then
    die "Downloaded archive did not contain a valid study-plan skill."
  fi
fi

progress_update 60 "Extracting & staging..."
STAGE_DIR="$TMP_DIR/stage"
run_preserving_progress mkdir -p "$STAGE_DIR"

for rel in "${SKILL_FILES[@]}"; do
  if [ ! -f "$PAYLOAD_SOURCE/$rel" ]; then
    die "Missing required skill file in source: $rel"
  fi
  dest_parent="$STAGE_DIR/$(dirname "$rel")"
  run_preserving_progress mkdir -p "$dest_parent"
  run_preserving_progress cp "$PAYLOAD_SOURCE/$rel" "$STAGE_DIR/$rel"
done

INSTALLED_VERSION="$(tr -d '\r\n' < "$STAGE_DIR/VERSION")"
cat > "$STAGE_DIR/.study-plan-install.json" <<EOF
{
  "skill": "study-plan",
  "version": "${INSTALLED_VERSION}",
  "ref": "${REF}",
  "source": "https://github.com/${REPO_OWNER}/${REPO_NAME}",
  "installed_at_utc": "${TIMESTAMP}"
}
EOF

progress_update 80 "Checking Python 3.10+..."
if PY="$(find_python)"; then
  if PY_VER="$("$PY" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3]); sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null)"; then
    PY_HELPERS=()
    for rel in "${SKILL_FILES[@]}"; do
      if [[ "$rel" == *.py ]]; then
        PY_HELPERS+=("$STAGE_DIR/$rel")
      fi
    done
    if [ "${#PY_HELPERS[@]}" -gt 0 ]; then
      PY_CHECK_ERR=""
      if ! PY_CHECK_ERR="$("$PY" - "$STAGE_DIR" "${PY_HELPERS[@]}" 2>&1 <<'PYEOF'
import os, pathlib, sys, warnings
stage_dir = sys.argv[1]
for path in sys.argv[2:]:
    rel = os.path.relpath(path, stage_dir).replace(os.sep, "/")
    try:
        src = pathlib.Path(path).read_bytes()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(src, rel, "exec")
    except SyntaxError as exc:
        loc = f" (line {exc.lineno})" if exc.lineno else ""
        msg = exc.msg or str(exc)
        print(f"Syntax error in {rel}{loc}: {msg}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Failed to validate {rel}: {exc}", file=sys.stderr)
        sys.exit(1)
PYEOF
      )"; then
        PY_CHECK_ERR="$(extract_last_error_line "$PY_CHECK_ERR")"
        die "Helper syntax check failed: ${PY_CHECK_ERR:-unknown error}. No existing installation was modified; retry with a valid release or check your source files."
      fi
    fi
  elif [[ "$PY_VER" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    warn "Found Python ${PY_VER}, but Python 3.10+ is required for local helper scripts."
  else
    warn "Python 3.10+ not found. Install Python 3.10+ to run local helper scripts."
  fi
else
  warn "Python 3.10+ not found. Install Python 3.10+ to run local helper scripts."
fi

progress_update 90 "Installing..."
if [ -e "$TARGET_DIR" ]; then
  if [ ! -d "$TARGET_DIR" ] || [ -L "$TARGET_DIR" ]; then
    die "Target '$TARGET_DIR' exists and is not a regular directory."
  fi
  if ! is_study_plan_install "$TARGET_DIR" && [ "$FORCE" -ne 1 ]; then
    die "Target '$TARGET_DIR' exists and does not look like a study-plan installation. Pass --force to back it up and replace it, or choose another --target."
  fi
  backup_existing "$TARGET_DIR" "backup"
  run_preserving_progress rm -rf "$TARGET_DIR"
fi

run_preserving_progress mkdir -p "$PARENT_DIR"
run_preserving_progress mv "$STAGE_DIR" "$TARGET_DIR"
INSTALL_SUCCEEDED=1

progress_update 100 "Installed v${INSTALLED_VERSION}"
info "Done! Open your subject folder in your agent and run: \$study-plan"
if [ -n "$LAST_BACKUP_PATH" ]; then
  info "Backup saved to: $LAST_BACKUP_PATH"
fi
