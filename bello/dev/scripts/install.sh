#!/bin/sh
# Install Bello on macOS or Linux without installing Python or pipx first:
#
#   curl -LsSf https://raw.githubusercontent.com/Makson179/Bello/main/bello/dev/scripts/install.sh | sh
#
# When uv is missing, this installs it with Astral's official installer. Then it runs
# `uv tool install bello`; uv downloads its own Python 3.11+ when this computer has none.
# Running it again upgrades Bello.
#
# BELLO_INSTALL_SPEC    what to install instead of "bello": a version ("bello==0.8.1") or a wheel file
# BELLO_INSTALL_DRY_RUN=1 (or --dry-run)   print each step instead of running it
# uv's own settings apply as usual, e.g. UV_INSTALL_DIR, UV_NO_MODIFY_PATH, UV_TOOL_DIR,
# UV_TOOL_BIN_DIR, UV_PYTHON_INSTALL_DIR, UV_CACHE_DIR.
set -eu

spec=${BELLO_INSTALL_SPEC:-bello}
# The Python versions Bello is tested on; uv uses one that is installed, or downloads the newest.
python_versions=">=3.11,<3.15"
dry_run=${BELLO_INSTALL_DRY_RUN:-}
for argument in "$@"; do
    case $argument in
        --dry-run) dry_run=1 ;;
        -h | --help) printf 'Usage: install.sh [--dry-run]   (BELLO_INSTALL_SPEC picks what to install)\n'; exit 0 ;;
        *) printf 'install.sh: unknown option %s (only --dry-run)\n' "$argument" >&2; exit 2 ;;
    esac
done

say() { printf '%s\n' "$*"; }
fail() { printf 'Bello install failed: %s\n' "$*" >&2; exit 1; }
run() {
    if [ -n "$dry_run" ]; then
        say "  would run: $*"
    else
        "$@"
    fi
}

system=$(uname -s)
case $system in
    Darwin | Linux) ;;
    *) fail "this installer is for macOS and Linux; on Windows run install.ps1 in PowerShell." ;;
esac

# uv on PATH, or where Astral's installer puts it.
find_uv() {
    if command -v uv >/dev/null 2>&1; then
        command -v uv
        return 0
    fi
    if [ -n "${UV_INSTALL_DIR:-}" ]; then
        set -- "$UV_INSTALL_DIR/uv" "$UV_INSTALL_DIR/bin/uv"
    else
        set -- "${XDG_BIN_HOME:-$HOME/.local/bin}/uv" "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"
    fi
    for candidate in "$@"; do
        if [ -x "$candidate" ] && [ ! -d "$candidate" ]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

if uv=$(find_uv); then
    say "Using uv: $uv"
else
    say "uv (Astral's Python tool installer) is not installed; installing it with Astral's official installer..."
    if command -v curl >/dev/null 2>&1; then
        run sh -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
    elif command -v wget >/dev/null 2>&1; then
        run sh -c 'wget -qO- https://astral.sh/uv/install.sh | sh'
    else
        fail "neither curl nor wget is available to download uv; install one of them and run this again."
    fi
    if [ -n "$dry_run" ]; then
        uv=uv
    elif ! uv=$(find_uv); then
        fail "uv was installed but cannot be found; open a new terminal and run this again."
    fi
fi

say "Installing $spec with uv (it brings Python 3.11+ if this computer has none)..."
run "$uv" tool install --upgrade --python "$python_versions" "$spec"

if [ "$system" = Linux ] && ! command -v bwrap >/dev/null 2>&1; then
    # The same suggestion `bello doctor` gives; this installer never runs sudo.
    families=""
    if [ -r /etc/os-release ]; then
        # shellcheck disable=SC1091
        families=$(. /etc/os-release && printf '%s %s' "${ID:-}" "${ID_LIKE:-}")
    fi
    command=""
    for family in $families; do
        case $family in
            debian | ubuntu) command="sudo apt install bubblewrap" ;;
            fedora | rhel) command="sudo dnf install bubblewrap" ;;
            arch) command="sudo pacman -S bubblewrap" ;;
            opensuse) command="sudo zypper install bubblewrap" ;;
            alpine) command="sudo apk add bubblewrap" ;;
        esac
        [ -n "$command" ] && break
    done
    say ""
    say "Bello runs agents in a sandbox, which on Linux needs bubblewrap; it is not installed."
    if [ -n "$command" ]; then
        say "Install it with:  $command"
    else
        say "Install the bubblewrap package with your distribution's package manager."
    fi
fi

bin_dir=${UV_TOOL_BIN_DIR:-}
if [ -z "$bin_dir" ] && [ -z "$dry_run" ]; then
    bin_dir=$("$uv" tool dir --bin 2>/dev/null) || bin_dir=""
fi
say ""
if [ -n "$dry_run" ]; then
    say "Dry run: nothing was installed."
else
    say "Bello is installed${bin_dir:+ in $bin_dir}."
fi
case ":$PATH:" in
    *":$bin_dir:"*) ;;
    *)
        if [ -n "$bin_dir" ]; then
            say "That folder is not on your PATH yet: open a new terminal, or run  export PATH=\"$bin_dir:\$PATH\""
        fi
        ;;
esac
say "Next, in your project's folder:  bello \"your task\""
