#!/bin/bash
# Launch the Windows Steam client under GE-Proton.
# Runs as the desktop user from the Openbox autostart. Log: /tmp/steam_win.log
exec >>/tmp/steam_win.log 2>&1
set -x

PROTON=/opt/proton/proton

# Proton outside Steam: where the Wine prefix lives, plus a path Proton expects.
export STEAM_COMPAT_DATA_PATH=/config/proton-steam
export STEAM_COMPAT_CLIENT_INSTALL_PATH=/config/.steam-compat
mkdir -p "$STEAM_COMPAT_DATA_PATH" "$STEAM_COMPAT_CLIENT_INSTALL_PATH"

# gVisor here can't run 32-bit Linux code; GE-Proton11 uses Wine's WoW64 mode
# (32-bit Windows code on 64-bit Linux libraries). gVisor also lacks futex_waitv.
export PROTON_USE_WOW64=1
export PROTON_NO_FSYNC=1
export PROTON_NO_ESYNC=1

# Proton's own log, in /tmp/proton-logs
export PROTON_LOG=1
export PROTON_LOG_DIR=/tmp/proton-logs
mkdir -p "$PROTON_LOG_DIR"

# Steam lives outside the prefix in a writable folder (Wine sees it as
# Z:\config\steam-win). Seed it from the files extracted from SteamSetup.exe;
# steam.exe downloads and updates the rest of the client itself.
STEAM_DIR=/config/steam-win
if [ ! -f "$STEAM_DIR/steam.exe" ]; then
  echo "=== Seeding Steam from /opt/steam-win ==="
  mkdir -p "$STEAM_DIR"
  cp -a /opt/steam-win/. "$STEAM_DIR/"
fi
STEAM_EXE=$(find "$STEAM_DIR" -maxdepth 1 -iname steam.exe | head -1)

if [ -z "$STEAM_EXE" ]; then
  echo "=== steam.exe not found in $STEAM_DIR; contents: ==="
  ls -la "$STEAM_DIR"
  exit 1
fi

echo "=== Launching $STEAM_EXE ==="
# Steam's built-in browser (CEF) is the usual weak spot under Wine:
# software rendering and no sandbox make it far more likely to draw.
cd "$STEAM_DIR"
exec python3 "$PROTON" run "$STEAM_EXE" \
  -cef-disable-gpu -cef-disable-gpu-compositing -cef-disable-sandbox -no-cef-sandbox