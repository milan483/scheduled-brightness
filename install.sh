#!/usr/bin/env bash
set -Eeuo pipefail

PATH=/usr/bin:/bin
export PATH

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
PYTHON="/usr/bin/python3"
ASSUME_YES=0

usage() {
    cat <<'EOF'
Usage: ./install.sh [--yes]

Preview and install Scheduled Brightness for the current user.
The timer remains disabled. This script never uses sudo or installs packages.

Options:
  --yes       Skip the interactive install confirmation after showing the preview.
  -h, --help  Show this help.
EOF
}

while (($#)); do
    case "$1" in
        --yes) ASSUME_YES=1 ;;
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
printf '%s\n' "The timer is still disabled and no brightness was changed."
printf '\n%s\n' "Next steps:"
printf '  %q setup\n' "$COMMAND"
printf '  %q preview\n' "$COMMAND"
printf '  %q doctor\n' "$COMMAND"
printf '\n%s\n' "After reviewing the preview, enable explicitly with:"
printf '  %q enable\n' "$COMMAND"
