#!/bin/bash
set -e
cd "$(dirname "$0")"

echo "============================================================"
echo "  Traductor — One-Click macOS Installer (100% Offline AI)"
echo "============================================================"

if ! command -v uv >/dev/null 2>&1; then
  echo "[1/4] Installing uv package manager..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
else
  echo "[1/4] uv is already installed."
fi

if [ -n "${TRADUCTOR_UPDATE:-}" ]; then
  # The app updates itself: nobody is there to give the Mac's password, which BlackHole asks for.
  echo "[2/4] BlackHole 2ch is left as it is."
elif command -v brew >/dev/null 2>&1; then
  if ! brew list --cask blackhole-2ch >/dev/null 2>&1; then
    echo "[2/4] Installing BlackHole 2ch (silent virtual audio bridge for macOS)..."
    brew install --cask blackhole-2ch || true
  else
    echo "[2/4] BlackHole 2ch is already installed."
  fi
else
  echo "[2/4] Tip: Install Homebrew + 'brew install --cask blackhole-2ch' for automatic muting."
fi

echo "[3/4] Installing Python 3.12 environment and local AI libraries..."
uv sync --python 3.12

if [ -d ".git" ]; then
  git config core.hooksPath .githooks || true
fi

echo "[4/4] Making Traductor.app, with a link to it on the Desktop..."
bash installer/make-macos-app.sh "$(pwd)" --open
echo
echo "Done! Open Traductor from the Desktop, the Apps menu, or by its name in Spotlight (Command + Space)."
echo "This window can be closed."
