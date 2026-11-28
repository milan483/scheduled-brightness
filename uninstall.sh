#!/usr/bin/env bash
set -Eeuo pipefail

PATH=/usr/bin:/bin
export PATH

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PYTHON="/usr/bin/python3"
ASSUME_YES=0
DEACTIVATE=0

usage() {
    cat <<'EOF'
Usage: ./uninstall.sh [--deactivate] [--yes]

Preview and remove only files recorded in the installation manifest.
Configuration and unrelated files are preserved.

Options:
  --deactivate  Explicitly stop/disable active units before removing files.
  --yes         Skip the interactive removal confirmation after the preview.
  -h, --help    Show this help.
EOF
}

while (($#)); do
    case "$1" in
        --deactivate) DEACTIVATE=1 ;;
        --yes) ASSUME_YES=1 ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'Unknown option: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

if [[ "$(/usr/bin/id -u)" -eq 0 ]]; then
    printf '%s\n' "Do not run this uninstaller as root. Run it as your desktop user." >&2
    exit 2
fi

if [[ -z "${HOME:-}" || "$HOME" != /* ]]; then
    printf '%s\n' "HOME must be set to an absolute path." >&2
    exit 2
fi

if [[ ! -x "$PYTHON" ]]; then
    printf '%s\n' "Required interpreter not found: $PYTHON" >&2
    exit 1
fi

if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    printf '%s\n' "Python 3.11 or newer is required." >&2
    exit 1
fi

cd "$ROOT_DIR"
ARGS=(uninstall --dry-run)
if ((DEACTIVATE)); then
    ARGS+=(--deactivate)
fi

printf '%s\n' "Scheduled Brightness removal preview"
"$PYTHON" -m scheduled_brightness.deployment "${ARGS[@]}"

if ((ASSUME_YES == 0)); then
    if [[ ! -t 0 ]]; then
        printf '%s\n' "Non-interactive use requires --yes after reviewing this preview." >&2
        exit 2
    fi
    if ((DEACTIVATE)); then
        printf '%s' "This will stop/disable active Scheduled Brightness units. Continue? [y/N] "
    else
        printf '%s' "Remove the listed files? [y/N] "
    fi
    read -r answer
    case "$answer" in
        y|Y|yes|YES) ;;
        *) printf '%s\n' "Uninstallation cancelled; no files were changed."; exit 1 ;;
    esac
fi

ARGS=(uninstall)
if ((DEACTIVATE)); then
    ARGS+=(--deactivate)
fi
"$PYTHON" -m scheduled_brightness.deployment "${ARGS[@]}"
printf '%s\n' "Uninstallation complete. User configuration was preserved."
