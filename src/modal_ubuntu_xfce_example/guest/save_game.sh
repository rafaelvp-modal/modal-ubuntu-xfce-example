#!/bin/bash
# `aom save-game`: write the game as installed now (after a Steam update) back
# to the Volume, with Steam's manifest for it, so the next sandbox starts with
# the current build and Steam has nothing to download.
# Runs detached; progress goes to /tmp/aom/save-game.log (`aom logs save-game`).
S=/config/.local/share/Steam
APPID=1934680
GAME_DIR="Age of Mythology Retold"
GAMES=/games
TAR=/data/aomrt_game.tar
MANIFEST=$S/steamapps/appmanifest_$APPID.acf
LOG=/tmp/aom/save-game.log

flags=$(awk -F'"' '$2=="StateFlags"{print $4}' "$MANIFEST" 2>/dev/null)
if [ "$flags" != 4 ]; then
  echo "Steam doesn't report the game as fully installed (StateFlags=${flags:-missing}); wait for the update to finish." >&2
  exit 1
fi
if pgrep -f 'AoMRT|Age of Mythology' >/dev/null; then
  echo "The game is running; quit it first." >&2
  exit 1
fi
if [ -e "$TAR.tmp" ] && pgrep -f "tar -cf $TAR.tmp" >/dev/null; then
  echo "A save is already running; see $LOG." >&2
  exit 1
fi

(
  exec >> "$LOG" 2>&1
  echo "== $(date +%T) save start: $(du -sh "$GAMES/$GAME_DIR" | cut -f1), build $(awk -F'"' '$2=="buildid"{print $4}' "$MANIFEST")"
  cp "$MANIFEST" /tmp/aom/manifest.save
  # Write next to the old tar and swap at the end, so a failed save leaves
  # the old copy intact.
  if tar -cf "$TAR.tmp" -C "$GAMES" "$GAME_DIR" && sync; then
    mv -f "$TAR.tmp" "$TAR"
    cp /tmp/aom/manifest.save "/data/appmanifest_$APPID.acf"
    sync
    echo "== $(date +%T) saved $(du -h "$TAR" | cut -f1) and the manifest to /data"
  else
    rm -f "$TAR.tmp"
    echo "== $(date +%T) save FAILED; the old tar is unchanged"
  fi
) </dev/null &
disown
echo "Saving in the background; follow it with: aom logs save-game"
