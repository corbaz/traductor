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

if [ -e "$app" ] && [ ! -f "$app/Contents/Resources/launch.sh" ]; then
  echo "ERROR: $app was not made by Traductor. It was left as it is." >&2
  exit 1
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
new="$work/Traductor.app"

# The applet stays open, out of sight, while Traductor runs: macOS asks for the permissions
# Traductor needs (controlling Chrome, the microphone) in the name of the app that opened it.
cat > "$work/traductor.applescript" <<'APPLESCRIPT'
on launcher(mode)
	do shell script "/bin/bash " & quoted form of POSIX path of (path to resource "launch.sh") & mode
end launcher

on openTraductor()
	try
		launcher("")
	on error problem
		activate
		display alert "Traductor could not be opened" message problem
		quit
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
		launcher(" running")
	on error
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
pid_file="${TMPDIR:-/tmp}/traductor-app.pid"
if [ "${1:-}" = "running" ]; then
  kill -0 "$(cat "$pid_file" 2>/dev/null)" 2>/dev/null
  exit
fi

python="$folder/.venv/bin/python"
if [ ! -x "$python" ]; then
  echo "Traductor is no longer in $folder. Run its installer again." >&2
  exit 1
fi
# An app opened from the Finder does not get the Terminal's PATH: ffmpeg and brew are in Homebrew's.
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
log="$HOME/Library/Logs/Traductor.log"
mkdir -p "$HOME/Library/Logs"
cd "$folder" || exit 1
"$python" -m traductor > "$log" 2>&1 < /dev/null &
pid=$!
echo "$pid" > "$pid_file"
sleep 2
if ! kill -0 "$pid" 2>/dev/null && ! wait "$pid"; then
  tail -n 5 "$log" >&2
  exit 1
fi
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

mkdir -p "$HOME/Applications" "$HOME/Desktop"
# The same app is kept: macOS asks again for the permissions of one whose contents changed.
if ! diff -rq "$new" "$app" >/dev/null 2>&1; then
  rm -rf "$app"
  mv "$new" "$app"
fi

if [ -L "$link" ] || [ ! -e "$link" ]; then
  ln -sfn "$app" "$link"
fi
# The Desktop file of earlier versions, which opened a Terminal window.
if grep -qx "exec uv run traductor" "$old_launcher" 2>/dev/null; then
  rm -f "$old_launcher"
fi
