#!/bin/bash
# Makes Traductor an app of this Mac: Traductor.app in the Applications folder, with a link to it
# on the Desktop. Opening it runs the copy of Traductor in the given folder, with no Terminal window.
#
#   bash make-macos-app.sh <Traductor's folder> [--open]
#
# The app is an AppleScript applet, built here with the Mac's own tools. A bundle around a bare
# script is taken for an Intel program, and Apple silicon asks for Rosetta to open it.
set -euo pipefail

folder="$(cd "$1" && pwd)"
made_here() {
  grep -qs "^# Written by make-macos-app.sh" "$1/Contents/Resources/launch.sh"
}

# The Mac's own Applications folder is the one its Apps menu and its Finder show. An account that
# may not write there, or not on another account's Traductor, gets the app in its own; so does one
# where another app has that name there.
shared="${TRADUCTOR_APPLICATIONS:-/Applications}"
own="$HOME/Applications"
place="$shared"
if [ ! -w "$shared" ]; then
  place="$own"
elif [ -e "$shared/Traductor.app" ] && { [ ! -w "$shared/Traductor.app" ] || ! made_here "$shared/Traductor.app"; }; then
  place="$own"
fi
app="$place/Traductor.app"
earlier_app="$own/Traductor.app"
link="$HOME/Desktop/Traductor.app"
old_launcher="$HOME/Desktop/Traductor.command"

if [ -e "$app" ] && ! made_here "$app"; then
  echo "ERROR: $app was not made by Traductor. It was left as it is." >&2
  exit 1
fi

# Built beside its place, so that putting it there is only a change of name: an app is never left
# half written, or half removed, by a setup that is cut short.
mkdir -p "$place" "$HOME/Desktop"
work="$(mktemp -d "$place/.traductor.XXXXXX")"
trap 'rm -rf "$work"' EXIT
new="$work/Traductor.app"

# The applet stays open while Traductor runs. It is the one with an icon in the Dock: Traductor is a
# Python program, and the Dock would keep Python's icon for it once closed. Its icon shows
# Traductor's window, closing it closes Traductor, and macOS asks in its name for the permissions
# Traductor needs (controlling Chrome, the microphone).
cat > "$work/traductor.applescript" <<'APPLESCRIPT'
on tell_user(problem)
	activate
	display alert "Traductor could not go on" message problem
end tell_user

on launcher(mode)
	return do shell script "/bin/bash " & quoted form of POSIX path of (path to resource "launch.sh") & " " & mode
end launcher

on openTraductor(mode)
	try
		launcher(mode)
	on error problem
		tell_user(problem)
	end try
end openTraductor

on run
	openTraductor("start")
end run

on reopen
	openTraductor("show")
end reopen

on quit
	try
		launcher("quit")
	end try
	continue quit
end quit

on idle
	try
		if launcher("running") is "" then quit
	on error problem
		tell_user(problem)
		quit
	end try
	return 2
end idle
APPLESCRIPT
if ! osacompile -s -o "$new" "$work/traductor.applescript" > "$work/osacompile.log" 2>&1; then
  cat "$work/osacompile.log" >&2
  exit 1
fi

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

# The Traductor opened last: `pid` is there until its end was noted, `traductor` is Traductor itself.
pid="" run="" traductor=""
read -r pid run traductor 2>/dev/null < "$state.pid" || true
is_open() {
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}
# Its note goes once it ended, unless it is already the one of a Traductor opened after it.
forget() {
  local noted=""
  read -r noted _ 2>/dev/null < "$state.pid" || true
  [ "$noted" != "$pid" ] || rm -f "$state.pid"
  rm -f "$state.$run.status"
}

case "${1:-start}" in
  running) # Says "yes" while Traductor is open, nothing once it was closed, and fails if it failed.
    [ -n "$pid" ] || exit 0
    if is_open; then
      echo yes
      exit 0
    fi
    status="$(cat "$state.$run.status" 2>/dev/null || echo 0)"
    forget
    fail_unless_closed "$status"
    exit
    ;;
  quit) # Asks Traductor to close, which gives the Mac's sound back as it was; ends it if it does not.
    is_open || exit 0
    patience=50
    kill -TERM "$traductor" 2>/dev/null || true
    while is_open; do
      patience=$((patience - 1))
      if [ "$patience" -eq 0 ]; then
        kill -KILL "$traductor" 2>/dev/null || true
      elif [ "$patience" -lt -10 ]; then
        break
      fi
      sleep 0.2
    done
    forget
    exit 0
    ;;
  show) # Shows the window of the one that is open; with none, one is started.
    if is_open; then
      kill -USR1 "$traductor" 2>/dev/null || true
      exit 0
    fi
    ;;
esac

# What was noted of an earlier one goes: its number may be another program's by now.
rm -f "$state.pid" "$state".*.status "$state".*.started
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
run=$$
{
  # Asked to show its window before it listens, Traductor lets it pass: unheard, that would end it.
  trap '' USR1
  TRADUCTOR_APP=1 "$python" -m traductor &
  echo "$!" > "$state.$run.started"
  wait "$!"
  echo "$?" > "$state.$run.status"
} > "$log" 2>&1 < /dev/null &
pid=$!
# Noted at once, so that it can be closed while it is still starting.
for _ in 1 2 3 4 5 6 7 8 9 10; do
  [ ! -s "$state.$run.started" ] || break
  sleep 0.1
done
traductor="$(cat "$state.$run.started" 2>/dev/null || true)"
rm -f "$state.$run.started"
echo "$pid $run $traductor" > "$state.pid"
# One that cannot start ends within moments, and that is told.
sleep 2
if ! is_open; then
  status="$(cat "$state.$run.status" 2>/dev/null || echo 0)"
  forget
  fail_unless_closed "$status"
  exit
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
plutil -replace LSApplicationCategoryType -string "public.app-category.video" "$plist"
plutil -replace NSAppleEventsUsageDescription -string "Traductor pauses and resumes the video you are dubbing." "$plist"
plutil -replace NSMicrophoneUsageDescription -string "Traductor listens to the computer's sound to translate it live." "$plist"
if ! codesign --force --sign - "$new" 2> "$work/codesign.log"; then
  cat "$work/codesign.log" >&2
  exit 1
fi

# One that is open is closed first, and the setup opens it again: left alone, it would go on from
# files that are no longer there. Traductor itself is not touched here. The folder's name is
# matched as written: pkill reads a pattern, so its special characters are escaped.
close_app() {
  command -v pkill >/dev/null 2>&1 || return 0
  local open_app
  open_app="$(printf '%s' "$1/Contents/MacOS/" | sed 's/[][\\.*^$()+?{}|]/\\&/g')"
  pkill -f "$open_app" >/dev/null 2>&1 || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    pgrep -f "$open_app" >/dev/null 2>&1 || break
    sleep 0.2
  done
}
close_app "$app"
# The same app is kept: macOS asks again for the permissions of one whose contents changed.
if ! diff -rq "$new" "$app" >/dev/null 2>&1; then
  if [ -e "$app" ]; then
    mv "$app" "$work/earlier.app"
  fi
  mv "$new" "$app"
fi
# Told to the Mac at once: its Apps menu and Spotlight would find the app by themselves only later.
register="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
if [ -x "$register" ]; then
  "$register" -f "$app" >/dev/null 2>&1 || true
fi

# Earlier versions put the app in the user's own Applications folder: there is only one.
if [ "$earlier_app" != "$app" ] && made_here "$earlier_app"; then
  close_app "$earlier_app"
  mv "$earlier_app" "$work/moved.app"
  rmdir "$own" 2>/dev/null || true
fi
if [ "$earlier_app" != "$app" ] && [ ! -e "$earlier_app" ] && [ "$(readlink "$link" 2>/dev/null)" = "$earlier_app" ]; then
  rm -f "$link"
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

if [ "${2:-}" = "--open" ]; then
  echo "Opening Traductor..."
  open "$app"
fi
