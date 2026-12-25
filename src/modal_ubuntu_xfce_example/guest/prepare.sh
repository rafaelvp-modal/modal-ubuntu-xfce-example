#!/bin/bash
# Sandbox entrypoint (root): set up runtime dirs, unpack saved games from the
# Volume onto local disk in the background, then hand over to mini_s6, which
# starts the desktop. The desktop autostart runs steam_start.sh, which waits
# until /tmp/steambox/hold-steam is gone.
#   STEAMBOX_RESTORE=1        the host will copy a Steam snapshot in; it removes
#                             /tmp/steambox/restore-pending when done.
#   STEAMBOX_RESTORE_GAMES    app IDs to unpack, or "all"
mkdir -p /tmp/.XDG /tmp/steambox && chown 1000:1000 /tmp/.XDG && chmod 700 /tmp/.XDG && chmod 777 /tmp/steambox
chown 1000:1000 /data 2>/dev/null
[ "${STEAMBOX_RESTORE:-0}" = 1 ] && touch /tmp/steambox/restore-pending
touch /tmp/steambox/hold-steam  # last: the host waits for it before restoring

(
  exec >> /tmp/steambox/prepare.log 2>&1
  echo "== $(date +%T) prepare start"
  for _ in $(seq 1 1800); do [ -e /tmp/steambox/restore-pending ] || break; sleep 1; done
  python3 /opt/steambox/guest/games.py restore
  chown -R 1000:1000 /config/.local /games
  rm -f /tmp/steambox/hold-steam
  echo "== $(date +%T) prepare done, Steam may start"
) &

exec python3 /opt/steambox/guest/mini_s6.py
