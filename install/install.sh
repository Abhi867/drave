#!/usr/bin/env bash
# Drave installer for macOS and Linux.
#
# Finds Python 3.12 or newer, asking before installing it if it is missing.
# Installs rclone and restic automatically when they are missing, since Drave
# cannot work without them. Then installs the drave package and hands off to the
# tool itself (`drave init-root`, `drave schedule install`, `drave doctor`),
# which owns scheduling, root creation and health checks.
#
# Works from a source checkout (installs that checkout) or as a single
# downloaded file (installs from GitHub, which needs git).
#
# Usage:  ./install/install.sh [--yes] [/path/to/folder-to-sync]
#         --yes installs a missing Python without asking.
set -euo pipefail

# Keep in step with requires-python in pyproject.toml and drave.MIN_PYTHON.
min_major=3
min_minor=12
repo_url="git+https://github.com/Abhi867/drave"

say() { printf '\033[36m==> %s\033[0m\n' "$1"; }
ok() { printf '\033[32m%s\033[0m\n' "$1"; }
warn() { printf '\033[33mwarning: %s\033[0m\n' "$1" >&2; }
die() {
  printf '\033[31mfailed: %s\033[0m\n' "$1" >&2
  exit "${2:-1}"
}

assume_yes=0
target_dir="$PWD"
for arg in "$@"; do
  case "$arg" in
    -y | --yes) assume_yes=1 ;;
    *) target_dir="$arg" ;;
  esac
done

# Ask a yes/no question on the terminal; Enter means yes.
confirm() {
  [ "$assume_yes" -eq 1 ] && return 0
  [ -r /dev/tty ] || return 1
  local answer
  read -r -p "$1 [Y/n] " answer </dev/tty || return 1
  case "$answer" in "" | y | Y | yes | YES) return 0 ;; *) return 1 ;; esac
}

# The first interpreter on PATH that is new enough. Versioned names come first,
# because plain `python3` is often an older system Python.
find_python() {
  local candidate path
  for candidate in python3.14 python3.13 python3.12 python3 python; do
    path="$(command -v "$candidate" 2>/dev/null)" || continue
    if "$path" -c "import sys; raise SystemExit(0 if sys.version_info >= ($min_major, $min_minor) else 1)" 2>/dev/null; then
      printf '%s\n' "$path"
      return 0
    fi
  done
  return 1
}

linux_python_hint() {
  echo "    Ubuntu 24.04+, Debian 13+:  sudo apt install python3 python3-venv"
  echo "    Older Ubuntu:               sudo add-apt-repository ppa:deadsnakes/ppa"
  echo "                                sudo apt install python3.12 python3.12-venv"
  echo "    Fedora:                     sudo dnf install python3.12"
  echo "    Arch:                       sudo pacman -S python"
  echo "    Anything else:              https://www.python.org/downloads/"
}

# --- 1. Python ---------------------------------------------------------------
say "Looking for Python $min_major.$min_minor or newer"

python_bin="$(find_python || true)"
if [ -z "$python_bin" ]; then
  if command -v python3 >/dev/null 2>&1; then
    warn "found only $(python3 --version 2>&1) at $(command -v python3)"
  else
    warn "Python is not installed"
  fi
  echo "Drave needs Python $min_major.$min_minor or newer."
  case "$(uname -s)" in
    Darwin)
      if command -v brew >/dev/null 2>&1; then
        if confirm "Install Python $min_major.$min_minor now with Homebrew?"; then
          brew install "python@$min_major.$min_minor"
          python_bin="$(find_python || true)"
        fi
      else
        echo "    Install Homebrew from https://brew.sh, then: brew install python@$min_major.$min_minor"
        echo "    Or download Python from https://www.python.org/downloads/"
      fi
      ;;
    *)
      # Distro package managers need sudo and the right package name differs by
      # release, so show the command rather than run it.
      echo "Install it with your package manager, then run this installer again:"
      linux_python_hint
      ;;
  esac
fi
[ -n "$python_bin" ] || die "Python $min_major.$min_minor or newer is required." 69
ok "python: $python_bin ($("$python_bin" -c 'import platform;print(platform.python_version())'))"

# --- 2. rclone and restic ---------------------------------------------------
# Part of Drave rather than separate choices: rclone moves every file and restic
# keeps the history. So they are installed without asking; Python, which is
# general-purpose, is asked about first.
say "Setting up rclone and restic (installed automatically when missing)"

missing_tools=()
command -v rclone >/dev/null 2>&1 || missing_tools+=("rclone")
command -v restic >/dev/null 2>&1 || missing_tools+=("restic")

if [ ${#missing_tools[@]} -gt 0 ]; then
  install_cmd=""
  case "$(uname -s)" in
    Darwin) command -v brew >/dev/null 2>&1 && install_cmd="brew install" ;;
    Linux)
      if command -v apt-get >/dev/null 2>&1; then
        install_cmd="sudo apt-get install -y"
      elif command -v dnf >/dev/null 2>&1; then
        install_cmd="sudo dnf install -y"
      elif command -v pacman >/dev/null 2>&1; then
        install_cmd="sudo pacman -S --needed --noconfirm"
      fi
      ;;
  esac
  if [ -n "$install_cmd" ]; then
    say "Installing ${missing_tools[*]} with: $install_cmd"
    case "$install_cmd" in sudo*) echo "    (your password is needed to install system packages)" ;; esac
    # Word splitting of $install_cmd is intended: it is a command plus flags.
    # shellcheck disable=SC2086
    $install_cmd "${missing_tools[@]}" || warn "the install command failed"
  fi
fi

# rclone is required for any transfer; restic only for revision history.
if ! command -v rclone >/dev/null 2>&1; then
  case "$(uname -s)" in
    Darwin) echo "    Install Homebrew from https://brew.sh and re-run, or see https://rclone.org/install/" ;;
    *) echo "    Install it with your package manager, or see https://rclone.org/install/" ;;
  esac
  die "rclone could not be installed." 69
fi
ok "rclone: ready"
if command -v restic >/dev/null 2>&1; then
  ok "restic: ready"
else
  warn "restic could not be installed, so revision history is unavailable"
  echo "    Install it later: https://restic.readthedocs.io/en/stable/020_installation.html"
fi

# --- 3. install the package -------------------------------------------------
# From the checkout this script sits in, when there is one; otherwise from GitHub.
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$script_dir/../pyproject.toml" ]; then
  source_spec="$(cd "$script_dir/.." && pwd)"
else
  source_spec="$repo_url"
  command -v git >/dev/null 2>&1 || die "git is needed to download Drave from GitHub. Install git, then re-run." 69
fi

say "Installing the drave package from $source_spec"
# --user keeps this out of a system site-packages without needing a virtualenv.
# PEP 668 marks some distro Pythons as externally managed; fall back to a venv
# rather than telling the user to override their distro's protection.
if "$python_bin" -m pip install --user --upgrade "$source_spec" 2>/dev/null; then
  ok "installed into the user site"
  bin_dir="$("$python_bin" -c 'import sysconfig;print(sysconfig.get_path("scripts", "posix_user"))')"
else
  warn "the user site is unavailable (PEP 668?); using a virtualenv instead"
  venv="$HOME/.local/share/drave/venv"
  "$python_bin" -m venv "$venv" || die "could not create a virtualenv; install the venv package for Python $min_major.$min_minor"
  "$venv/bin/python" -m pip install --upgrade pip >/dev/null
  "$venv/bin/python" -m pip install --upgrade "$source_spec"
  bin_dir="$venv/bin"
  ok "installed into $venv"
fi

drave_bin="$bin_dir/drave"
[ -x "$drave_bin" ] || die "the drave command was not installed at $drave_bin"

case ":$PATH:" in
  *":$bin_dir:"*) ok "$bin_dir is already on PATH" ;;
  *)
    warn "$bin_dir is not on your PATH. Add this to your shell profile:"
    echo "    export PATH=\"$bin_dir:\$PATH\""
    ;;
esac

# --- 4. hand off to the tool ------------------------------------------------
say "Creating the Drave root at $target_dir"
"$drave_bin" init-root "$target_dir"

if ! rclone listremotes 2>/dev/null | grep -q .; then
  warn "no rclone remote is configured yet"
  echo "    Run 'rclone config' and create a remote, then set 'remote' in:"
  echo "    $target_dir/.drave/settings/settings.json"
  echo "    Finally: drave schedule install && drave doctor"
  exit 0
fi

say "Registering the daily push"
(cd "$target_dir" && "$drave_bin" schedule install) || warn "could not register the schedule"

say "Checking the installation"
(cd "$target_dir" && "$drave_bin" doctor) || warn "doctor reported problems (see above)"

ok "Done. Open a new terminal so 'drave' is found, then try: drave status"
