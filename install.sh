#!/usr/bin/env bash
set -Eeuo pipefail

PATH=/usr/bin:/bin
export PATH

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PYTHON="/usr/bin/python3"
ASSUME_YES=0
GUIDED_SETUP=1

usage() {
    cat <<'EOF'
Usage: ./install.sh [--yes] [--no-guided-setup]

Preview and install Scheduled Brightness for the current user.
Guided onboarding offers setup and activation; activation always requires confirmation.
This script never uses root privileges or installs packages.

Options:
  --yes               Skip the install confirmation after reviewing the preview.
                       This does not skip setup or authorize activation.
  --no-guided-setup   Install files only; configure and activate later.
  -h, --help          Show this help.
EOF
}

while (($#)); do
    case "$1" in
        --yes) ASSUME_YES=1 ;;
        --no-guided-setup) GUIDED_SETUP=0 ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'Unknown option: %s\n' "$1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

if [[ "$(/usr/bin/id -u)" -eq 0 ]]; then
    printf '%s\n' "Do not run this installer as root. Run it as your desktop user." >&2
    exit 2
fi

if [[ -z "${HOME:-}" || "$HOME" != /* ]]; then
    printf '%s\n' "HOME must be set to an absolute path." >&2
    exit 2
fi
HOME_DIR="$(CDPATH= cd -- "$HOME" && pwd -P)"

if [[ ! -x "$PYTHON" ]]; then
    printf '%s\n' "Required interpreter not found: $PYTHON" >&2
    exit 1
fi

if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    printf '%s\n' "Python 3.11 or newer is required." >&2
    exit 1
fi

cd "$ROOT_DIR"
printf '%s\n' "Scheduled Brightness installation preview"
"$PYTHON" -m scheduled_brightness.deployment install --dry-run

if ((ASSUME_YES == 0)); then
    if [[ ! -t 0 ]]; then
        printf '%s\n' "Non-interactive use requires --yes after reviewing this preview." >&2
        exit 2
    fi
    printf '\n%s' "Install these files for the current user? [y/N] "
    read -r answer
    case "$answer" in
        y|Y|yes|YES) ;;
        *) printf '%s\n' "Installation cancelled; no files were changed."; exit 1 ;;
    esac
fi

printf '\n%s\n' "Installing..."
"$PYTHON" -m scheduled_brightness.deployment install

COMMAND="$HOME_DIR/.local/bin/scheduled-brightness"
printf '\n%s\n' "Installation complete."
if ((GUIDED_SETUP == 1)); then
    "$PYTHON" -m scheduled_brightness.onboarding
else
    printf '%s\n' "Guided setup skipped; the timer remains disabled."
    printf '\n%s\n' "Next steps:"
    printf '  %q setup\n' "$COMMAND"
    printf '  %q preview\n' "$COMMAND"
    printf '  %q doctor\n' "$COMMAND"
    printf '\n%s\n' "After reviewing the preview, enable explicitly with:"
    printf '  %q enable\n' "$COMMAND"
fi
