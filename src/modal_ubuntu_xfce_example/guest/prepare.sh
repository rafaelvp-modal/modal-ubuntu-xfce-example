#!/bin/bash
# Sandbox entrypoint (root): set up runtime dirs, unpack the game from the
# Volume onto local disk in the background, then hand over to mini_s6, which
# starts the desktop. The desktop autostart runs steam_start.sh, which waits
# until /tmp/aom/hold-steam is gone.
#   AOM_RESTORE=1  the host will copy a Steam snapshot in; it removes
#                  /tmp/aom/restore-pending when done.
S=/config/.local/share/Steam
GAME_TAR=/data/aomrt_game.tar
GAME_MANIFEST=/data/appmanifest_1934680.acf
GAMES=/games
GAME_DIR="Age of Mythology Retold"
APPID=1934680

mkdir -p /tmp/.XDG /tmp/aom && chown 1000:1000 /tmp/.XDG && chmod 700 /tmp/.XDG && chmod 777 /tmp/aom
chown 1000:1000 /data 2>/dev/null
touch /tmp/aom/hold-steam
[ "${AOM_RESTORE:-0}" = 1 ] && touch /tmp/aom/restore-pending

(
  exec >> /tmp/aom/prepare.log 2>&1
  echo "== $(date +%T) prepare start"
  if [ ! -f "$GAMES/$GAME_DIR/AoMRT_s.exe" ] && [ -f "$GAME_TAR" ]; then
    echo "unpacking $GAME_TAR to $GAMES"
    mkdir -p $GAMES && tar -xf "$GAME_TAR" -C $GAMES && chown -R 1000:1000 $GAMES
    echo "== $(date +%T) unpacked"
  fi
  for i in $(seq 1 1800); do [ -e /tmp/aom/restore-pending ] || break; sleep 1; done

  # Keep the game outside the Steam folder (so a Steam snapshot stays small)
  # and link it into Steam's library.
  mkdir -p "$S/steamapps/common"
  [ -L "$S/steamapps/common/$GAME_DIR" ] || { rm -rf "$S/steamapps/common/$GAME_DIR"; ln -s "$GAMES/$GAME_DIR" "$S/steamapps/common/$GAME_DIR"; }
  # The manifest saved next to the tar (`aom save-game`) describes exactly the
  # build in the tar, so it wins. Without one, keep a manifest from a restored
  # snapshot; failing that, write a minimal one (Steam then treats the build as
  # unknown and may download the whole game again).
  if [ -f "$GAME_MANIFEST" ] && [ -f "$GAMES/$GAME_DIR/AoMRT_s.exe" ]; then
    cp "$GAME_MANIFEST" "$S/steamapps/appmanifest_$APPID.acf"
    echo "using saved appmanifest from $GAME_MANIFEST"
  elif [ ! -f "$S/steamapps/appmanifest_$APPID.acf" ] && [ -f "$GAMES/$GAME_DIR/AoMRT_s.exe" ]; then
    printf '"AppState"\n{\n\t"appid"\t\t"%s"\n\t"Universe"\t\t"1"\n\t"name"\t\t"Age of Mythology: Retold"\n\t"StateFlags"\t\t"4"\n\t"installdir"\t\t"%s"\n}\n' \
      "$APPID" "$GAME_DIR" > "$S/steamapps/appmanifest_$APPID.acf"
    echo "wrote minimal appmanifest"
  fi
  chown -R 1000:1000 /config/.local
  rm -f /tmp/aom/hold-steam
  echo "== $(date +%T) prepare done, Steam may start"
) &

exec python3 /opt/aom/guest/mini_s6.py
