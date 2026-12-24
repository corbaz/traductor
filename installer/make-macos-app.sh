#!/bin/bash
# Makes Traductor an app of this Mac: ~/Applications/Traductor.app, with a link to it on the Desktop.
# Opening it runs the copy of Traductor in the given folder, with no Terminal window.
#
#   bash make-macos-app.sh <Traductor's folder>
#
# The app is an AppleScript applet, built here with the Mac's own tools. A bundle around a bare
# script is taken for an Intel program, and Apple silicon asks for Rosetta to open it.
set -euo pipefail

folder="$(cd "$1" && pwd)"
app="$HOME/Applications/Traductor.app"
link="$HOME/Desktop/Traductor.app"
old_launcher="$HOME/Desktop/Traductor.command"

if [ -e "$app" ] && ! grep -qs "^# Written by make-macos-app.sh" "$app/Contents/Resources/launch.sh"; then
  echo "ERROR: $app was not made by Traductor. It was left as it is." >&2
  exit 1
fi

# Built beside its place, so that putting it there is only a change of name: an app is never left
# half written, or half removed, by a setup that is cut short.
mkdir -p "$HOME/Applications" "$HOME/Desktop"
work="$(mktemp -d "$HOME/Applications/.traductor.XXXXXX")"
trap 'rm -rf "$work"' EXIT
new="$work/Traductor.app"

# The applet stays open, out of sight, while Traductor runs: macOS asks for the permissions
# Traductor needs (controlling Chrome, the microphone) in the name of the app that opened it.
cat > "$work/traductor.applescript" <<'APPLESCRIPT'
on tell_user(problem)
	activate
	display alert "Traductor could not go on" message problem
end tell_user

on launcher(mode)
	return do shell script "/bin/bash " & quoted form of POSIX path of (path to resource "launch.sh") & mode
end launcher

on openTraductor()
	try
		launcher("")
	on error problem
		tell_user(problem)
	end try
end openTraductor

on run
	openTraductor()
end run

on reopen
	openTraductor()
end reopen

on idle
	try
		if launcher(" running") is "" then quit
	on error problem
		tell_user(problem)
		quit
	end try
	return 5
end idle
APPLESCRIPT
osacompile -s -o "$new" "$work/traductor.applescript"

resources="$new/Contents/Resources"
{
  printf '#!/bin/bash\n# Written by make-macos-app.sh.\nfolder=%q\n' "$folder"
  cat <<'LAUNCH'
log="$HOME/Library/Logs/Traductor.log"
state="${TMPDIR:-/tmp}/traductor-app"

# Says why a Traductor that is no longer there ended, unless it was closed on purpose: by the
# user (0) or asked to by a signal, as its installer and the end of the session do.
fail_unless_closed() {
  case "$1" in
    0 | 129 | 130 | 143) return 0 ;;
  esac
  tail -n 5 "$log" >&2
  echo "Traductor ended with code $1. The whole record is in $log" >&2
  return 1
}

# "running" says "yes" while Traductor is open, nothing once it was closed, and fails if it failed.
if [ "${1:-}" = "running" ]; then
  read -r pid run 2>/dev/null < "$state.pid" || exit 0
  if kill -0 "$pid" 2>/dev/null; then
    echo yes
    exit 0
  fi
  status="$(cat "$state.$run.status" 2>/dev/null || echo 0)"
  rm -f "$state.pid" "$state.$run.status"
  fail_unless_closed "$status"
  exit
fi

python="$folder/.venv/bin/python"
if [ ! -x "$python" ]; then
  echo "Traductor is no longer in $folder. Run its installer again." >&2
  exit 1
fi
# An app opened from the Finder does not get the Terminal's PATH: ffmpeg and brew are in Homebrew's.
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
mkdir -p "$HOME/Library/Logs"
cd "$folder" || exit 1
if [ -f "$log" ]; then
  mv -f "$log" "$HOME/Library/Logs/Traductor.previous.log"
fi
{
  "$python" -m traductor
  echo "$?" > "$state.$$.status"
} > "$log" 2>&1 < /dev/null &
pid=$!
sleep 2
if ! kill -0 "$pid" 2>/dev/null; then
  status="$(cat "$state.$$.status" 2>/dev/null || echo 0)"
  rm -f "$state.$$.status"
  fail_unless_closed "$status"
  exit
fi
echo "$pid $$" > "$state.pid"
LAUNCH
} > "$resources/launch.sh"

cp "$folder/assets/traductor.icns" "$resources/traductor.icns"
plist="$new/Contents/Info.plist"
# Where the applet brings a catalogue of icons, its own would be shown instead of Traductor's.
plutil -remove CFBundleIconName "$plist" >/dev/null 2>&1 || true
rm -f "$resources/Assets.car" "$resources/applet.icns"
plutil -replace CFBundleIconFile -string "traductor" "$plist"
plutil -replace CFBundleIdentifier -string "io.github.corbaz.traductor" "$plist"
plutil -replace CFBundleName -string "Traductor" "$plist"
plutil -replace LSUIElement -bool true "$plist"
plutil -replace NSAppleEventsUsageDescription -string "Traductor pauses and resumes the video you are dubbing." "$plist"
plutil -replace NSMicrophoneUsageDescription -string "Traductor listens to the computer's sound to translate it live." "$plist"
if ! codesign --force --sign - "$new" 2> "$work/codesign.log"; then
  cat "$work/codesign.log" >&2
  exit 1
fi

# One that is open is closed first, and the setup opens it again: left alone, it would go on from
# files that are no longer there. Traductor itself is not touched here. The folder's name is
# matched as written: pkill reads a pattern, so its special characters are escaped.
if command -v pkill >/dev/null 2>&1; then
  open_app="$(printf '%s' "$app/Contents/MacOS/" | sed 's/[][\\.*^$()+?{}|]/\\&/g')"
  pkill -f "$open_app" >/dev/null 2>&1 || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    pgrep -f "$open_app" >/dev/null 2>&1 || break
    sleep 0.2
  done
fi
# The same app is kept: macOS asks again for the permissions of one whose contents changed.
if ! diff -rq "$new" "$app" >/dev/null 2>&1; then
  if [ -e "$app" ]; then
    mv "$app" "$work/earlier.app"
  fi
  mv "$new" "$app"
fi

if [ ! -e "$link" ] && [ ! -L "$link" ]; then
  ln -s "$app" "$link"
elif [ "$(readlink "$link" 2>/dev/null)" != "$app" ]; then
  echo "The Desktop already has something else called Traductor.app. It was left as it is."
fi
# The Desktop file of earlier versions, which opened a Terminal window; one the user changed stays.
if [ "$(sed 's/^cd ".*"$/cd/' "$old_launcher" 2>/dev/null)" = "$(printf '#!/bin/bash\ncd\nexec uv run traductor')" ]; then
  rm -f "$old_launcher"
fi
