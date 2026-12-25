#!/bin/bash
# (Re)start the native 64-bit Linux Steam client (steamrt64) in the sandbox.
# Runs from the desktop autostart as the desktop user (abc), or as root via
# `steambox restart-steam`. Waits while prepare.sh is still restoring a snapshot or
# unpacking the game (/tmp/steambox/hold-steam), so Steam sees a complete library.
# Log: /tmp/steambox/steam.log, plus Steam's own logs in $S/logs.
S=/config/.local/share/Steam
mkdir -p /tmp/steambox 2>/dev/null; chmod 777 /tmp/steambox 2>/dev/null

as_abc() { if [ "$(id -u)" = 0 ]; then /command/s6-setuidgid abc "$@"; else "$@"; fi; }

for i in $(seq 1 1800); do [ -e /tmp/steambox/hold-steam ] || break; sleep 1; done

pkill -9 -f "[w]ineserver|[.]exe( |$)"; sleep 1
pkill -9 -x steam; pkill -9 -x steamwebhelper; pkill -9 -x zenity; sleep 1
[ "$(id -u)" = 0 ] && chown -R 1000:1000 /config/.local /config/.steam 2>/dev/null

# The symlinks steam.sh would create; we start steamrt64/steam directly because
# steam.sh stops at its 32-bit libc check first.
as_abc bash -c "mkdir -p /config/.steam && cd /config/.steam && ln -sfn $S root && ln -sfn $S steam &&
  ln -sfn $S/ubuntu12_32 bin32 && ln -sfn $S/ubuntu12_64 bin64 && ln -sfn /config/.steam/bin32 bin &&
  ln -sfn $S/linux32 sdk32 && ln -sfn $S/linux64 sdk64"

LOG=$S/logs/connection_log.txt
START_LINES=$(wc -l < "$LOG" 2>/dev/null || echo 0)

# pipefix: gVisor rejects packet-mode pipes, which Steam needs.
# trapfix and the Proton settings are set for all of Steam, not only in the
# game's launch options: Steam also runs Proton itself (prefix creation and
# install scripts before the first launch), and without trapfix that spins
# forever in syswow64 rundll32. trapfix only turns on SUD emulation in Wine
# processes; elsewhere it just fills in the trap fields of fault signals.
# The Selkies libraries show the browser's controllers as /dev/input devices, to
# Steam and to the games it starts. They look for Selkies' sockets in
# XDG_RUNTIME_DIR, which is a different folder for Steam, so name it.
PADS=/usr/lib/selkies_input_interposer.so:/opt/lib/libudev.so.1.0.0-fake
setsid bash -c "$(declare -f as_abc); as_abc env HOME=/config USER=abc DISPLAY=:1 XDG_RUNTIME_DIR=/tmp/.XDG \
  LD_PRELOAD=/opt/trapfix.so:/opt/pipefix.so:$PADS SELKIES_JS_SOCKET_PATH=/config/.XDG PROTON_USE_XALIA=0 PROTON_NO_FSYNC=1 bash -c 'cd $S && unset STEAM_RUNTIME STEAM_RUNTIME_LIBRARY_PATH &&
  exec ./steamrt64/steam -no-cef-sandbox -cef-disable-gpu -cef-disable-gpu-compositing'" \
  > /tmp/steambox/steam.log 2>&1 < /dev/null &

# Steam restores its 32-bit reaper (which gVisor cannot run) at startup; swap
# the 64-bit build back in once this run has logged on.
( for i in $(seq 1 300); do
    tail -n +$((START_LINES + 1)) "$LOG" 2>/dev/null | grep -q "Logged On" && break; sleep 2
  done
  sleep 5
  cp /opt/reaper64 $S/steamrt64/reaper && echo "reaper64 installed" >> /tmp/steambox/steam.log
) < /dev/null > /dev/null 2>&1 &

# Steam runs a game's install scripts (registry keys, firewall rules, and for
# some games redistributables such as vcredist) through Proton before launching
# it. On gVisor they hang: the admin helper, SteamService.exe /installscript,
# spins, and the redistributable installers are 32-bit, even VC_redist.x64.exe.
# Steam waits on them, so end the script run as soon as the helper appears:
# Steam logs "Standalone evaluator returned error code" and launches the game.
# The installers must go too, or Proton waits for their wineserver. Proton has
# its own versions of most of what they install.
( while pgrep -x steam > /dev/null || sleep 30; do
    if pgrep -f 'SteamService.exe /installscript' > /dev/null; then
      sleep 3
      pkill -9 -f 'SteamService.exe /installscript|iscriptevaluator.exe'
      pkill -9 -i -f '_CommonRedist|vc_?redist|dxsetup'
      echo "$(date +%T) ended the install script run" >> /tmp/steambox/steam.log
    fi
    sleep 2
  done
) < /dev/null > /dev/null 2>&1 &
