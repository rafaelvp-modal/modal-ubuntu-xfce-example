#!/bin/bash
# gVisor A/B: same game launch, but with GE-Proton's Wine instead of plain
# Wine 11.22. The only run that got past AoMRT_s.exe+0x370ca40 so far used
# GE-Proton (VM, via Steam). This tells whether the Wine build is the factor.
# Shim (trapfix) loaded, SteamGameId set so Proton's per-game settings apply.
# Progress: /tmp/protontest/run.log   summary: /tmp/protontest/result.txt
set -u
OUT=/tmp/protontest; mkdir -p $OUT; chmod 777 $OUT
exec >$OUT/run.log 2>&1
step() { echo; echo "== $(date +%T) $* =="; }

G=$(dirname "$(find /config/steam-win64/steamapps/common /config/games -maxdepth 2 -name AoMRT_s.exe 2>/dev/null | head -1)")
echo "game: $G"; [ -f "$G/AoMRT_s.exe" ] || { echo "game not found"; exit 1; }

step "stop Steam / other Wine processes"
pkill -9 -f '[w]ineserver|[.]exe '; sleep 2

step "GE-Proton prefix"
( for i in $(seq 1 60); do pkill -9 -f 'Wow64[I]nstall'; sleep 5; done ) </dev/null >/dev/null 2>&1 &
KILLER=$!
cat > $OUT/user.sh <<'USER_END'
export HOME=/config DISPLAY=:1 XDG_RUNTIME_DIR=/tmp/.XDG
export STEAM_COMPAT_DATA_PATH=/config/proton-aom STEAM_COMPAT_CLIENT_INSTALL_PATH=/config/steam-win64
export SteamGameId=1934680 SteamAppId=1934680
export PROTON_NO_FSYNC=1 PROTON_NO_ESYNC=1 WINEDEBUG=-all
export LD_PRELOAD=/opt/trapfix.so
mkdir -p $STEAM_COMPAT_DATA_PATH
[ -d $STEAM_COMPAT_DATA_PATH/pfx/drive_c/windows ] || timeout 600 /opt/proton/proton run cmd.exe /c exit
ls $STEAM_COMPAT_DATA_PATH/pfx/drive_c/windows/system32/d3d12.dll && echo prefix ready
USER_END
/command/s6-setuidgid abc bash $OUT/user.sh
kill $KILLER 2>/dev/null; pkill -9 -f 'Wow64[I]nstall'; pkill -9 -f '[w]ineserver|[.]exe '; sleep 1

step "run game directly with GE-Proton, 120s"
echo 1934680 > "$G/steam_appid.txt"; chown 1000:1000 "$G/steam_appid.txt"
/command/s6-setuidgid abc bash -c "export HOME=/config DISPLAY=:1 XDG_RUNTIME_DIR=/tmp/.XDG STEAM_COMPAT_DATA_PATH=/config/proton-aom STEAM_COMPAT_CLIENT_INSTALL_PATH=/config/steam-win64 SteamGameId=1934680 SteamAppId=1934680 PROTON_NO_FSYNC=1 PROTON_NO_ESYNC=1 LD_PRELOAD=/opt/trapfix.so TRAPFIX_DEBUG=1 WINEDEBUG=+seh,+msgbox,err+all; cd \"$G\"; timeout 120 /opt/proton/proton run ./AoMRT_s.exe > $OUT/game.log 2>&1"
pkill -9 -f '[w]ineserver|[.]exe '

L=$OUT/game.log
{
echo "================ RESULT (gVisor, GE-Proton) ================"
grep -a 'trapfix: pid' $L | sed -E 's/pid [0-9]+ //' | sort | uniq -c
echo -n "SUD filters on: "; grep -ac 'seccomp SUD emulation on' $L
echo -n "SIGSYS dispatches: "; grep -ac 'SIGSYS, rax' $L
echo -n "crash at 370ca40 (same as plain Wine): "; grep -ac 'Unhandled.*CA40\|AoMRT_s.exe+0370ca40' $L
echo -n "crash at 38c60da (old blocker): "; grep -aci '38c60da' $L
echo; echo "-- crashes --"; grep -a -E 'Unhandled|EXCEPTION_' $L | head -6 | cut -c1-180
echo; echo "-- message boxes --"; grep -a -i 'msgbox' $L | head -6 | cut -c1-200
echo; echo "-- last lines --"; grep -a -vE 'fixme|trace:seh:RtlUnwind|trace:seh:RtlRestore|sigsys_handler' $L | tail -12 | cut -c1-180
} > $OUT/result.txt
step "done"