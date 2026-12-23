#!/bin/bash
# Traductor for macOS, installed straight from its repository.
#
# Downloads the app, puts it in its own folder and runs the setup it brings (Python environment,
# BlackHole, Desktop launcher, launch). Run again, it brings the latest version and keeps the
# environment.
#
#   curl -fsSL https://raw.githubusercontent.com/corbaz/traductor/main/installer/install.sh | bash
#
# Settings, as environment variables: TRADUCTOR_DIR (the folder), TRADUCTOR_SOURCE (a zip or a
# URL), TRADUCTOR_SKIP_SETUP (anything: only put the files in place).
set -euo pipefail

INSTALL_DIR="${TRADUCTOR_DIR:-$HOME/Traductor}"
SOURCE="${TRADUCTOR_SOURCE:-https://github.com/corbaz/traductor/archive/refs/heads/main.zip}"
SKIP_SETUP="${TRADUCTOR_SKIP_SETUP:-}"

stop_install() {
  echo "ERROR: $1" >&2
  exit 1
}

is_traductor_tree() {
  [ -f "$1/pyproject.toml" ] && grep -Eq '^name[[:space:]]*=[[:space:]]*"traductor"' "$1/pyproject.toml"
}

echo "============================================================"
echo "  Traductor - installer for macOS"
echo "============================================================"

# Only an empty folder or an earlier install is written over.
if [ -d "$INSTALL_DIR" ] && [ -n "$(ls -A "$INSTALL_DIR")" ]; then
  if [ -e "$INSTALL_DIR/.git" ]; then
    stop_install "$INSTALL_DIR is a git checkout. Run install-macos.command inside it instead."
  fi
  if ! is_traductor_tree "$INSTALL_DIR"; then
    stop_install "$INSTALL_DIR is not empty and is not a Traductor install. Nothing was changed."
  fi
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

case "$SOURCE" in
  http://* | https://*)
    echo "[1/3] Downloading Traductor..."
    curl -fsSL "$SOURCE" -o "$work/traductor.zip" || stop_install "The download failed. Nothing was changed."
    ;;
  *)
    echo "[1/3] Reading Traductor from a local file..."
    cp "$SOURCE" "$work/traductor.zip"
    ;;
esac

mkdir -p "$work/tree"
unzip -q "$work/traductor.zip" -d "$work/tree" \
  || stop_install "The download is not Traductor (it could not be opened). Nothing was changed."

root=""
if is_traductor_tree "$work/tree"; then
  root="$work/tree"
else
  for candidate in "$work/tree"/*/; do
    if is_traductor_tree "${candidate%/}"; then
      root="${candidate%/}"
      break
    fi
  done
fi
[ -n "$root" ] || stop_install "The download is not Traductor. Nothing was changed."

echo "[2/3] Installing into $INSTALL_DIR ..."
# A copy of the app running from this folder is stopped before its files are replaced.
if command -v pkill >/dev/null 2>&1; then
  pkill -f "$INSTALL_DIR/.venv/" >/dev/null 2>&1 || true
fi

mkdir -p "$INSTALL_DIR"
# Everything of the earlier version goes, except the environment, which takes long to build.
find "$INSTALL_DIR" -mindepth 1 -maxdepth 1 ! -name .venv -exec rm -rf {} +
cp -R "$root"/. "$INSTALL_DIR"/

version="$(sed -n 's/^APP_VERSION[[:space:]]*=[[:space:]]*"\(.*\)".*/\1/p' "$INSTALL_DIR/src/traductor/_version.py" 2>/dev/null | head -n 1 || true)"
echo "Traductor ${version:-unknown} is in $INSTALL_DIR"

if [ -n "$SKIP_SETUP" ]; then
  exit 0
fi

echo "[3/3] Setting up (the first time this downloads Python and the libraries; it takes a few minutes)..."
exec bash "$INSTALL_DIR/install-macos.command"
