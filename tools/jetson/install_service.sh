#!/usr/bin/env bash
# ==============================================================================
# BOX2 stream service installer (reproducible and non-destructive)
#
#   tools/jetson/install_service.sh [options]
#
# Installs the complete runtime into one folder, ~/box2-stream:
#   box2_stream.py and every module it imports, the stage_director package,
#   reference templates, and the systemd user unit.
#
# Safeguards
#   * Never overwrites config.json, state.json, ticker.json or jokes.json.
#   * Backs up every program file it replaces to ~/box2-stream/.backup/<UTC>/.
#   * Does NOT start or restart the running stream unless --restart is given.
#   * Writes INSTALLED_FROM.txt (git commit + file hashes) for drift checks.
#
# Options
#   --prefix DIR             install under DIR instead of $HOME (sandbox tests)
#   --no-systemd             skip the systemd unit, daemon-reload, enable and linger
#   --restart                restart box2-stream.service after installing (deployment step)
#   --install-system-deps    apt-get install missing ffmpeg/python3-opencv/python3-pil/python3-numpy
#   --dry-run                print what would happen; change nothing
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PREFIX="${HOME}"
SYSTEMD=1
RESTART=0
INSTALL_DEPS=0
DRY_RUN=0

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix) PREFIX="$2"; shift 2 ;;
        --no-systemd) SYSTEMD=0; shift ;;
        --restart) RESTART=1; shift ;;
        --install-system-deps) INSTALL_DEPS=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done

TARGET_DIR="${PREFIX}/box2-stream"
UNIT_DIR="${PREFIX}/.config/systemd/user"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="${TARGET_DIR}/.backup/${STAMP}"

# Program files the service needs at runtime (box2_stream.py and the modules it imports first).
RUNTIME_FILES=(
    box2_stream.py
    box2_authority.py
    box2_radio.py
    box2_chessheat.py
    box2_captions.py
    box2_control.py
    box2_sessions.py
    box2_capture.py
    box2_showstart.py
    box2_transcribe.py
    box2_archive.py
    box2_session_cli.py
    box2_acceptance.py
    box2_standby.py
    box2_standby_cli.py
    box2_camera_probe.py
    box2_gateway.py
    box2_gateway_cli.py
    box2_link.py
    box2_presentation.py
    box2_profiles.py
    box2_profile_cli.py
    box2_reading.py
    box2_audio_diag.py
    box2_chessfeed.py
    box2_layouts.py
    box2_layout_model.py
    box2_layout_cli.py
    box2_message_cli.py
    box2_stage.py
    box2_stage_cli.py
    box2_promo.py
    box2_twitch.py
    box2_console.py
    console/console.css
    console/console.js
    sync_yurrmom_previews.py
    generate_stage_beds.py
    generate_warmup_tracks.py
)
# Owner-editable files: installed from a template only when absent.
TEMPLATES=("config.json.example:config.json:600" "ticker.json.example:ticker.json:644" "jokes.json:jokes.json:644")

run() {
    if [ "${DRY_RUN}" -eq 1 ]; then
        printf '+ %s\n' "$*"
    else
        "$@"
    fi
}

echo "=== BOX2 stream installer (target ${TARGET_DIR}) ==="

# ---- 1. Dependencies ----------------------------------------------------------
echo "[1/6] Checking dependencies..."
missing=()
command -v ffmpeg  >/dev/null 2>&1 || missing+=(ffmpeg)
command -v ffprobe >/dev/null 2>&1 || missing+=(ffmpeg)
command -v python3 >/dev/null 2>&1 || missing+=(python3)
if command -v python3 >/dev/null 2>&1; then
    python3 - <<'PY' || missing+=(python3-modules)
import sys
ok = sys.version_info >= (3, 10)
try:
    import numpy, PIL, cv2
    ok = ok and int(cv2.__version__.split(".")[0]) < 5 and hasattr(cv2, "CascadeClassifier")
except Exception:
    ok = False
sys.exit(0 if ok else 1)
PY
fi
if [ ${#missing[@]} -gt 0 ]; then
    echo "Missing or unsuitable: ${missing[*]} (need Python >= 3.10 with numpy, Pillow and OpenCV 4.x)."
    if [ "${INSTALL_DEPS}" -eq 1 ]; then
        run sudo apt-get update -qq
        run sudo apt-get install -y -qq ffmpeg python3 python3-numpy python3-opencv python3-pil python3-pip
    else
        echo "Re-run with --install-system-deps, or install them and run this script again."
        [ "${DRY_RUN}" -eq 1 ] || exit 1
    fi
fi
for opt in faster_whisper chess; do
    python3 -c "import ${opt}" >/dev/null 2>&1 || echo "  optional: ${opt} not installed (see tools/jetson/requirements-optional.txt)"
done

# ---- 2. Back up what will be replaced -------------------------------------------
echo "[2/6] Backing up existing program files..."
run mkdir -p "${TARGET_DIR}"
backed_up=0
# ROLLBACK.sh restores exactly the files this run replaces (and removes the ones it adds).
rollback_lines=()
for f in "${RUNTIME_FILES[@]}"; do
    if [ -f "${TARGET_DIR}/${f}" ]; then
        run mkdir -p "$(dirname "${BACKUP_DIR}/${f}")"
        run cp -p "${TARGET_DIR}/${f}" "${BACKUP_DIR}/${f}"
        rollback_lines+=("cp -p \"\${B}/${f}\" \"\${T}/${f}\"")
        backed_up=1
    else
        rollback_lines+=("rm -f \"\${T}/${f}\"")
    fi
done
if [ -d "${TARGET_DIR}/stage_director" ]; then
    run mkdir -p "${BACKUP_DIR}"
    run cp -rp "${TARGET_DIR}/stage_director" "${BACKUP_DIR}/stage_director"
    rollback_lines+=("rm -rf \"\${T}/stage_director\" && cp -rp \"\${B}/stage_director\" \"\${T}/stage_director\"")
    backed_up=1
else
    rollback_lines+=("rm -rf \"\${T}/stage_director\"")
fi
if [ -f "${UNIT_DIR}/box2-stream.service" ]; then
    run mkdir -p "${BACKUP_DIR}"
    run cp -p "${UNIT_DIR}/box2-stream.service" "${BACKUP_DIR}/box2-stream.service"
    rollback_lines+=("cp -p \"\${B}/box2-stream.service\" \"${UNIT_DIR}/box2-stream.service\"")
    backed_up=1
fi
if [ "${backed_up}" -eq 1 ]; then
    echo "  backup: ${BACKUP_DIR}"
    if [ "${DRY_RUN}" -eq 0 ]; then
        {
            echo "#!/usr/bin/env bash"
            echo "# Restore the program files replaced by the install of ${STAMP}. Owner files are untouched."
            echo "# Does not restart the service: run 'systemctl --user restart box2-stream.service' when authorized."
            echo "set -euo pipefail"
            echo "B=\"${BACKUP_DIR}\""
            echo "T=\"${TARGET_DIR}\""
            printf '%s\n' "${rollback_lines[@]}"
            echo "echo \"Restored program files from \${B}\""
        } > "${BACKUP_DIR}/ROLLBACK.sh"
        chmod 0755 "${BACKUP_DIR}/ROLLBACK.sh"
    fi
else
    echo "  nothing to back up (fresh install)"
fi

# ---- 3. Program files and the stage_director package -----------------------------
echo "[3/6] Installing program files..."
for f in "${RUNTIME_FILES[@]}"; do
    run install -D -m 0644 "${SCRIPT_DIR}/${f}" "${TARGET_DIR}/${f}"
done
run chmod 0755 "${TARGET_DIR}/box2_stream.py"
# box2-console.service, box2-link.service and box2-twitch.service are copied for reference only; the installer
# never enables or starts any of them.
for f in config.json.example ticker.json.example requirements.txt requirements-optional.txt box2-stream.service \
         box2-console.service box2-link.service box2-twitch.service; do
    run install -m 0644 "${SCRIPT_DIR}/${f}" "${TARGET_DIR}/${f}"
done
run rm -rf "${TARGET_DIR}/stage_director.new"
while IFS= read -r rel; do
    run install -D -m 0644 "${REPO_ROOT}/${rel}" "${TARGET_DIR}/stage_director.new/${rel#stage_director/}"
done < <(cd "${REPO_ROOT}" && find stage_director -name '*.py' -not -path '*/tests/*' -not -path '*/__pycache__/*' | sort)
run rm -rf "${TARGET_DIR}/stage_director"
run mv "${TARGET_DIR}/stage_director.new" "${TARGET_DIR}/stage_director"

# ---- 4. Owner-editable files (only when absent) -----------------------------------
echo "[4/6] Owner files (never overwritten)..."
for spec in "${TEMPLATES[@]}"; do
    IFS=: read -r src dst mode <<<"${spec}"
    if [ -e "${TARGET_DIR}/${dst}" ]; then
        echo "  kept existing ${dst}"
    else
        run install -m "0${mode}" "${SCRIPT_DIR}/${src}" "${TARGET_DIR}/${dst}"
        echo "  created ${dst} from ${src}"
        [ "${dst}" = "config.json" ] && echo "  ACTION REQUIRED: edit ${TARGET_DIR}/config.json (NVR MAC/user/password, Twitch key)"
    fi
done

# Provenance for drift checks (tools/m0/drift_compare.py reads the same format).
if [ "${DRY_RUN}" -eq 0 ]; then
    {
        echo "# Installed ${STAMP} from $(git -C "${REPO_ROOT}" --no-optional-locks rev-parse HEAD 2>/dev/null || echo 'unknown commit')"
        (cd "${TARGET_DIR}" && for f in "${RUNTIME_FILES[@]}"; do sha256sum "${f}" | sed 's#  #  tools/jetson/#'; done)
        (cd "${TARGET_DIR}" && find stage_director -name '*.py' | sort | xargs sha256sum)
    } > "${TARGET_DIR}/INSTALLED_FROM.txt"
fi

# ---- 5. systemd user unit ---------------------------------------------------------
if [ "${SYSTEMD}" -eq 1 ]; then
    echo "[5/6] Installing systemd user unit..."
    run mkdir -p "${UNIT_DIR}"
    run install -m 0644 "${SCRIPT_DIR}/box2-stream.service" "${UNIT_DIR}/box2-stream.service"
    run loginctl enable-linger "${USER}" || true
    run systemctl --user daemon-reload
    run systemctl --user enable box2-stream.service
else
    echo "[5/6] Skipping systemd (--no-systemd)."
fi

# ---- 6. Read-only preflight, optional restart ----------------------------------------
echo "[6/6] Preflight (read-only)..."
if [ "${DRY_RUN}" -eq 0 ]; then
    BOX2_HOME="${TARGET_DIR}" python3 "${TARGET_DIR}/box2_stream.py" preflight || echo "  preflight reported problems (see above)"
fi
if [ "${RESTART}" -eq 1 ]; then
    echo "Restarting box2-stream.service (requested with --restart)..."
    run systemctl --user restart box2-stream.service
else
    echo ""
    echo "Installed. The running stream was NOT restarted."
    echo "When authorized, apply it with:  systemctl --user restart box2-stream.service"
fi
if [ "${backed_up}" -eq 1 ]; then
    echo "Roll back the program files with: bash ${BACKUP_DIR}/ROLLBACK.sh"
fi
