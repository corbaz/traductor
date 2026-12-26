#!/bin/bash
# Traductor for macOS, installed straight from its repository.
#
# Downloads the app, puts it in its own folder and runs the setup it brings (Python environment,
# BlackHole, Traductor.app with its link on the Desktop, launch). Run again, it brings the latest
# version and keeps the environment.
#
#   curl -fsSL https://raw.githubusercontent.com/corbaz/traductor/main/installer/install.sh | bash
#
# Settings, as environment variables: TRADUCTOR_DIR (the folder), TRADUCTOR_SOURCE (a zip or a
# URL), TRADUCTOR_SKIP_SETUP (anything: only put the files in place), TRADUCTOR_ADDRESS (where the
# Traductor that is open answers).
#
# Traductor itself runs it with TRADUCTOR_UPDATE=1 when it is opened and there is a newer version
# (see src/traductor/application/self_update.py): it is not closed here, it waits for this to end.
# The app of one version runs the installer of a later one: TRADUCTOR_DIR, TRADUCTOR_SOURCE and
# TRADUCTOR_UPDATE keep their meaning.
set -euo pipefail

stop_install() {
  echo "ERROR: $1" >&2
  exit 1
}

is_traductor_tree() {
  [ -f "$1/pyproject.toml" ] && grep -Eq '^name[[:space:]]*=[[:space:]]*"traductor"' "$1/pyproject.toml"
}

app_version() {
  local found
  found="$(sed -n 's/^APP_VERSION[[:space:]]*=[[:space:]]*"\(.*\)".*/\1/p' "$1/src/traductor/_version.py" 2>/dev/null | head -n 1 || true)"
  echo "${found:-unknown}"
}

# The app in folder $1, one name after another: not its environment, nor what this installer keeps
# there. The trailing slash makes a folder reached through a link be looked into too.
app_files() {
  find "$1/" -mindepth 1 -maxdepth 1 ! -name .venv ! -name .traductor-install \
    ! -name .previous ! -name .leaving ! -name .next ! -name .discarded -print0
}

# Moves the app in folder $1 to folder $2.
move_app() {
  local entry
  while IFS= read -r -d '' entry; do
    mv "$entry" "$2/" || return 1
  done < <(app_files "$1")
}

# Puts the version that was in folder $1 back in its place and says so; without one, says nothing.
# Also the one an installer that was cut short had set aside: whole, in .previous, or in .leaving,
# still on its way there.
put_back() {
  local entry lost=" Traductor could not be put back as it was: it is in $1, in .previous or .leaving."
  if [ -d "$1/.previous" ]; then
    while IFS= read -r -d '' entry; do
      rm -rf "$entry" || { echo "$lost"; return 0; }
    done < <(app_files "$1")
    mv "$1/.previous" "$1/.leaving" || { echo "$lost"; return 0; }
  fi
  [ -d "$1/.leaving" ] || return 0
  move_app "$1/.leaving" "$1" || { echo "$lost"; return 0; }
  rm -rf "$1/.leaving"
  echo " Traductor $(app_version "$1") is back."
}

# Throws the version that was in folder $1 away. Out of its place first: cut short, what is left of it
# is never taken for a whole version to go back to. What cannot be removed waits for the next time.
discard_previous() {
  if [ -d "$1/.previous" ]; then
    mkdir -p "$1/.discarded" && mv "$1/.previous" "$1/.discarded/$$-$RANDOM" || true
  fi
  rm -rf "$1/.discarded" || true
}

# Whether the versions in folders $1 and $2 need the same libraries.
same_libraries() {
  local name
  for name in uv.lock .python-version; do
    [ "$(cat "$1/$name" 2>/dev/null || true)" = "$(cat "$2/$name" 2>/dev/null || true)" ] || return 1
  done
}

# Everything runs from one function called on the last line, so a download cut short runs nothing.
main() {
  local install_dir="${TRADUCTOR_DIR:-$HOME/Traductor}"
  install_dir="${install_dir%/}"
  # The root of the disk, left empty by the line above, is never a folder to install into.
  [ -n "$install_dir" ] || stop_install "The folder given is not one Traductor can be installed in. Nothing was changed."
  local source="${TRADUCTOR_SOURCE:-https://github.com/corbaz/traductor/archive/refs/heads/main.zip}"
  local skip_setup="${TRADUCTOR_SKIP_SETUP:-}"
  local update="${TRADUCTOR_UPDATE:-}"
  # Written before anything is removed, so an install stopped half way is still known as ours.
  local marker="$install_dir/.traductor-install"

  echo "============================================================"
  echo "  Traductor - installer for macOS"
  echo "============================================================"

  # Only an empty folder or an earlier install (a folder holding the marker) is written over.
  if [ -d "$install_dir" ] && [ -n "$(ls -A "$install_dir")" ]; then
    if [ -e "$install_dir/.git" ]; then
      stop_install "$install_dir is a git checkout. Run install-macos.command inside it instead."
    fi
    if [ ! -e "$marker" ]; then
      stop_install "$install_dir is not empty and is not a Traductor install. Nothing was changed."
    fi
  fi

  work="$(mktemp -d)"
  trap 'rm -rf "$work"' EXIT

  case "$source" in
    http://* | https://*)
      echo "[1/3] Downloading Traductor..."
      # Bounded: gives up on a connection that does not open or stops delivering, after three tries.
      curl -fsSL --connect-timeout 20 --retry 3 --speed-limit 1024 --speed-time 60 "$source" -o "$work/traductor.zip" \
        || stop_install "The download failed. Check the Internet connection and run the installer again. Nothing was changed."
      ;;
    *)
      echo "[1/3] Reading Traductor from a local file..."
      cp "$source" "$work/traductor.zip" || stop_install "The file could not be read. Nothing was changed."
      ;;
  esac

  mkdir -p "$work/tree"
  unzip -q "$work/traductor.zip" -d "$work/tree" \
    || stop_install "The download is not Traductor (it could not be opened). Nothing was changed."

  local root="" candidate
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

  echo "[2/3] Installing into $install_dir ..."
  # The Traductor that is open is closed before its files are replaced; the setup opens the new one.
  # It is asked at its own local address: with some Pythons (Homebrew's) its process does not carry
  # this folder's name, and is not found below.
  local address="${TRADUCTOR_ADDRESS:-http://127.0.0.1:18765}" patience=50
  if [ -z "$skip_setup$update" ] && curl -fs --noproxy '*' -m 3 -X POST -d '{}' "$address/shutdown" >/dev/null 2>&1; then
    while [ "$patience" -gt 0 ] && curl -fs --noproxy '*' -m 1 "$address/health" >/dev/null 2>&1; do
      patience=$((patience - 1))
      sleep 0.2
    done
  fi
  # So is a copy of the app that runs from this folder and does not answer there.
  # The folder's name is matched as written: pkill reads a pattern, so its special characters are escaped.
  if [ -z "$update" ] && command -v pkill >/dev/null 2>&1; then
    local running
    running="$(printf '%s' "$install_dir/.venv/" | sed 's/[][\\.*^$()+?{}|]/\\&/g')"
    pkill -f "$running" >/dev/null 2>&1 || true
    # It gives the Mac's sound back before it ends, so it is waited for; ended if it does not.
    patience=50
    while pgrep -f "$running" >/dev/null 2>&1; do
      patience=$((patience - 1))
      if [ "$patience" -eq 0 ]; then
        pkill -9 -f "$running" >/dev/null 2>&1 || true
        break
      fi
      sleep 0.2
    done
  fi

  mkdir -p "$install_dir"
  echo "Traductor is installed in this folder by its installer." > "$marker"
  # The new version is copied beside the earlier one first, so that taking its place is only a change
  # of names. The earlier one goes aside until the new one is set up, except the environment, which
  # takes long to build.
  local previous="$install_dir/.previous" leaving="$install_dir/.leaving" next="$install_dir/.next" back
  put_back "$install_dir" >/dev/null
  rm -rf "$next"
  rm -rf "$install_dir/.discarded" || true
  if ! { mkdir "$next" && cp -R "$root"/. "$next"/; }; then
    rm -rf "$next"
    stop_install "The files could not all be copied into $install_dir. Free some space, then run the installer again."
  fi
  local moved=1
  if [ -n "$(app_files "$install_dir" | tr -d '\0')" ]; then
    { mkdir "$leaving" && move_app "$install_dir" "$leaving" && mv "$leaving" "$previous"; } || moved=0
  fi
  if [ "$moved" -eq 0 ] || ! move_app "$next" "$install_dir"; then
    back="$(put_back "$install_dir")"
    rm -rf "$next"
    stop_install "The files in $install_dir could not all be replaced.$back Close Traductor and run the installer again."
  fi
  rm -rf "$next"

  local version code=0 same=1
  version="$(app_version "$install_dir")"
  echo "Traductor $version is in $install_dir"

  if [ -z "$skip_setup" ]; then
    echo "[3/3] Setting up (the first time this downloads Python and the libraries; it takes a few minutes)..."
    bash "$install_dir/install-macos.command" || code=$?
  fi
  if [ "$code" -ne 0 ]; then
    [ ! -d "$previous" ] || same_libraries "$previous" "$install_dir" || same=0
    back="$(put_back "$install_dir")"
    if [ "$same" -eq 0 ]; then
      (export PATH="$PATH:$HOME/.local/bin" && cd "$install_dir" && uv sync --python 3.12) \
        || echo "Its libraries could not be put back."
    fi
    echo "ERROR: Traductor $version could not be set up.$back" >&2
    exit "$code"
  fi
  discard_previous "$install_dir"
}

main "$@"
