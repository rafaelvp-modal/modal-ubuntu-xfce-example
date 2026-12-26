#!/bin/bash
# Sandbox entrypoint (root): set up runtime dirs, unpack saved games from the
# Volume onto local disk in the background, then hand over to mini_s6, which
# starts the desktop. The desktop autostart runs steam_start.sh, which waits
# until /tmp/steambox/hold-steam is gone.
#   STEAMBOX_RESTORE=disk     this is a saved disk: Steam and the games are already there
#   STEAMBOX_RESTORE=1        the host will copy Steam (and games) in; it removes
#                             /tmp/steambox/restore-pending when done.
#   STEAMBOX_RESTORE=volume   unpack the Steam folder idle.py saved on the Volume
#   STEAMBOX_RESTORE_GAMES    app IDs to unpack, or "all"
#   STEAMBOX_IDLE_MINUTES     save and stop after this long without use (0: never)
#   STEAMBOX_TIMEOUT_S        Modal's time limit for the sandbox
if [ "${STEAMBOX_RESTORE:-0}" = disk ]; then
  # Leftovers of the sandbox this disk is from: locks, sockets, logs, its environment (and password).
  find /tmp -mindepth 1 -maxdepth 1 ! -name '.__modal*' -exec rm -rf {} +
  rm -rf /config/.XDG /run/s6/container_environment /run/dbus/* /run/nginx.pid
fi
mkdir -p /tmp/.XDG /tmp/steambox && chown 1000:1000 /tmp/.XDG && chmod 700 /tmp/.XDG && chmod 777 /tmp/steambox
chown 1000:1000 /data 2>/dev/null
[ "${STEAMBOX_RESTORE:-0}" = 1 ] && touch /tmp/steambox/restore-pending
touch /tmp/steambox/hold-steam  # last: the host waits for it before restoring

(
  exec >> /tmp/steambox/prepare.log 2>&1
  echo "== $(date +%T) prepare start"
  for _ in $(seq 1 1800); do [ -e /tmp/steambox/restore-pending ] || break; sleep 1; done
  if [ "${STEAMBOX_RESTORE:-0}" = volume ]; then
    echo "$(date +%T) unpacking Steam"
    tar -xf /data/steam/steam.tar -C /config/.local/share/Steam || echo "$(date +%T) unpacking Steam FAILED; you may have to sign in"
  fi
  python3 /opt/steambox/guest/games.py restore
  # Only what's wrong: touching a file copies it out of the saved disk.
  find /config/.local /games ! -user 1000 -exec chown -h 1000:1000 {} +
  rm -f /tmp/steambox/hold-steam
  echo "== $(date +%T) prepare done, Steam may start"
) &

if [ "${STEAMBOX_IDLE_MINUTES:-0}" != 0 ]; then
  STEAMBOX_DEADLINE=$(($(date +%s) + STEAMBOX_TIMEOUT_S)) \
    setsid python3 /opt/steambox/guest/idle.py >> /tmp/steambox/idle.log 2>&1 < /dev/null &
fi

exec python3 /opt/steambox/guest/mini_s6.py
