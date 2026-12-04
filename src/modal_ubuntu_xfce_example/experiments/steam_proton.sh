#!/bin/bash
# gVisor GPU sandbox: 64-bit Windows Steam under GE-Proton's Wine (whose
# exception handling the game's own handler accepts), with the trapfix shim.
# Uses GE-Proton's wine binary directly, NOT the proton script, so the script's
# Steam integration (steam.exe redirect, fake Steam registry keys, lsteamclient)
# is never set up, and Steam's own DLLs are forced native.
# Reuses the Steam install + login in /config/steam-win64 and the game in its library.
# Progress: /tmp/steamge/run.log   Steam/game log: /tmp/wine-steam-ge.log
set -u
OUT=/tmp/steamge; mkdir -p $OUT; chmod 777 $OUT
exec >$OUT/run.log 2>&1
step() { echo; echo "== $(date +%T) $* =="; }

GE=/opt/proton/files
PFX=/config/wine-ge
STEAM=/config/steam-win64
ls -la $STEAM/steam.exe "$STEAM/steamapps/common/Age of Mythology Retold/AoMRT_s.exe" || exit 1

step "stop other Wine processes"
pkill -9 -f '[w]ineserver|[.]exe '; sleep 2

step "watchdog for the 32-bit helpers that spin on gVisor"
pgrep -f 'SteamService[.]exe.*/install' >/dev/null || true
( while true; do
    pkill -9 -f 'Wow64[I]nstall'
    pkill -9 -f 'SteamService[.]exe.*/install'
    sleep 5
  done ) </dev/null >/dev/null 2>&1 &
echo "watchdog pid $!"

cat > $OUT/env.sh <<'ENV_END'
GE=/opt/proton/files
export HOME=/config DISPLAY=:1 XDG_RUNTIME_DIR=/tmp/.XDG WINEPREFIX=/config/wine-ge
export PATH=$GE/bin:$PATH
export LD_LIBRARY_PATH=$GE/lib/x86_64-linux-gnu:$GE/lib
export WINEDLLOVERRIDES="mscoree=;mshtml=;winemenubuilder.exe=d;lsteamclient=d;steam.exe=n;steamclient=n;steamclient64=n;tier0_s=n;tier0_s64=n;vstdlib_s=n;vstdlib_s64=n"
export SteamGameId=1934680 SteamAppId=1934680
export LD_PRELOAD=/opt/trapfix.so
ENV_END

step "GE-Proton prefix (plain wineboot, no proton script)"
cat > $OUT/user.sh <<'USER_END'
. /tmp/steamge/env.sh
export WINEDEBUG=-all
W=$GE/bin/wine
[ -d $WINEPREFIX/drive_c/windows/system32 ] || timeout 600 $W wineboot -u
$GE/bin/wineserver -w
S=$WINEPREFIX/drive_c/windows/system32
cp /tmp/vk/dxvk/x64/*.dll /tmp/vk/vkd3d/x64/*.dll $S/
for n in msvcp140.dll msvcp140_1.dll msvcp140_2.dll concrt140.dll; do
  [ -f /config/wine-aom/drive_c/windows/system32/$n ] && cp /config/wine-aom/drive_c/windows/system32/$n $S/$n
done
for d in d3d9 d3d10core d3d11 dxgi d3d12 d3d12core concrt140 msvcp140 msvcp140_1 msvcp140_2; do
  $W reg add 'HKCU\Software\Wine\DllOverrides' /v $d /d native,builtin /f >/dev/null
done
for d in vcruntime140 vcruntime140_1; do
  $W reg add 'HKCU\Software\Wine\DllOverrides' /v $d /d builtin /f >/dev/null
done
$W reg add 'HKCU\Software\Wine\WineDbg' /v ShowCrashDialog /t REG_DWORD /d 0 /f >/dev/null
$GE/bin/wineserver -w
ls $S/steam.exe 2>/dev/null && echo "note: prefix has a builtin steam.exe (forced native by override)"
echo prefix ready
USER_END
/command/s6-setuidgid abc bash $OUT/user.sh
pkill -9 -f 'Wow64[I]nstall'

step "start Steam with GE-Proton's Wine"
rm -f /tmp/wine-steam-ge.log
setsid /command/s6-setuidgid abc bash -c ". /tmp/steamge/env.sh; export TRAPFIX_DEBUG=1 WINEDEBUG=err+all,+loaddll; cd $STEAM; exec $GE/bin/wine $STEAM/steam.exe -cef-disable-gpu -cef-disable-gpu-compositing -cef-disable-sandbox -no-cef-sandbox" >/tmp/wine-steam-ge.log 2>&1 </dev/null &
sleep 45
echo "--- Steam's core DLLs (should be native, from $STEAM) ---"
grep -a -iE 'Loaded .*(steamclient64|tier0_s64|vstdlib_s64|lsteamclient|steam\.exe)' /tmp/wine-steam-ge.log | head -8 | cut -c1-200
pgrep -af '[s]team' | head -4
step "done - Steam should be on the desktop"