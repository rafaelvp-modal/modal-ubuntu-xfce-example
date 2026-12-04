#!/bin/bash
# gVisor GPU sandbox: fresh 64-bit Windows Steam client under plain WoW64 Wine
# with the trapfix shim, in the prefix the test already set up (/config/wine-aom:
# DXVK, vkd3d-proton, VC runtime, overrides). The game is moved into Steam's
# library with a minimal manifest so Steam picks it up (it may verify/update).
# Needs: gvisor_aom_test.sh already run here, /tmp/fetch_steam_win64.py uploaded.
# Progress: /tmp/steamgv/run.log   Steam/game log: /tmp/wine-steam.log
set -u
OUT=/tmp/steamgv; mkdir -p $OUT; chmod 777 $OUT
exec >$OUT/run.log 2>&1
step() { echo; echo "== $(date +%T) $* =="; }

STEAM=/config/steam-win64
LIB=$STEAM/steamapps
GAME="$LIB/common/Age of Mythology Retold"
PFX=/config/wine-aom

step "stop leftover Wine processes"
pkill -9 -f '[w]ineserver|[.]exe '; sleep 1

step "download 64-bit Windows Steam client from Valve's CDN"
if [ ! -f $STEAM/steam.exe ]; then python3 /tmp/fetch_steam_win64.py $STEAM | tail -8; fi
ls -la $STEAM/steam.exe || { echo "steam.exe missing"; exit 1; }

step "move game into Steam's library + manifest"
mkdir -p "$LIB/common"
if [ ! -f "$GAME/AoMRT_s.exe" ] && [ -f "/config/games/Age of Mythology Retold/AoMRT_s.exe" ]; then
  mv "/config/games/Age of Mythology Retold" "$GAME"
fi
ls -la "$GAME/AoMRT_s.exe" || { echo "game missing"; exit 1; }
if [ ! -f $LIB/appmanifest_1934680.acf ]; then
  printf '"AppState"\n{\n\t"appid"\t\t"1934680"\n\t"Universe"\t\t"1"\n\t"name"\t\t"Age of Mythology: Retold"\n\t"StateFlags"\t\t"4"\n\t"installdir"\t\t"Age of Mythology Retold"\n\t"LastUpdated"\t\t"0"\n\t"SizeOnDisk"\t\t"0"\n\t"buildid"\t\t"0"\n}\n' > $LIB/appmanifest_1934680.acf
fi
chown -R 1000:1000 $STEAM

step "watchdog for the 32-bit helpers that spin on gVisor"
( while true; do
    pkill -9 -f 'Wow64[I]nstall'
    pkill -9 -f 'SteamService[.]exe.*/install'
    sleep 5
  done ) </dev/null >/dev/null 2>&1 &
echo "watchdog pid $!"

step "start Steam"
rm -f /tmp/wine-steam.log
setsid /command/s6-setuidgid abc bash -c "export HOME=/config DISPLAY=:1 XDG_RUNTIME_DIR=/tmp/.XDG WINEPREFIX=$PFX LD_PRELOAD=/opt/trapfix.so TRAPFIX_DEBUG=1 WINEDEBUG=err+all 'WINEDLLOVERRIDES=mscoree=;mshtml=;winemenubuilder.exe=d'; cd $STEAM; exec /opt/wine/bin/wine $STEAM/steam.exe -cef-disable-gpu -cef-disable-gpu-compositing -cef-disable-sandbox -no-cef-sandbox" >/tmp/wine-steam.log 2>&1 </dev/null &
sleep 30
pgrep -af '[s]team' | head -5
step "done - Steam should be on the desktop (it may self-update first)"