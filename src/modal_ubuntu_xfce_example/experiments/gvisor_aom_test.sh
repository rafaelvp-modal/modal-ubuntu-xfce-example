#!/bin/bash
# gVisor GPU sandbox: rebuild today's Wine stack and run AoM: Retold directly
# (no Steam client needed), with the trapfix shim incl. seccomp SUD emulation.
# Expects /tmp/trapfix.c (uploaded alongside) and /data/aomrt_game.tar (Volume).
# Runs in the background; progress in /tmp/gvtest/run.log, summary in result.txt
set -u
OUT=/tmp/gvtest; mkdir -p $OUT; chmod 777 $OUT
exec >$OUT/run.log 2>&1
step() { echo; echo "== $(date +%T) $* =="; }

step "stop the image's GE-Proton autostart"
pkill -f '[s]team_win.sh'; pkill -9 -f '[.]exe|[w]ineserver'; sleep 1

step "restore game from Volume"
GAMES=/config/games; G="$GAMES/Age of Mythology Retold"
if [ ! -f "$G/AoMRT_s.exe" ]; then
  mkdir -p $GAMES && tar -xf /data/aomrt_game.tar -C $GAMES && chown -R 1000:1000 $GAMES
fi
ls -la "$G/AoMRT_s.exe" || { echo "game restore failed"; exit 1; }

step "tools"
(command -v gcc && command -v zstd && command -v cabextract) >/dev/null 2>&1 || \
  (apt-get update -qq && apt-get install -y -qq gcc libc6-dev zstd cabextract) >/dev/null 2>&1
command -v gcc zstd cabextract

step "trapfix shim"
gcc -O2 -shared -fPIC -o /opt/trapfix.so /tmp/trapfix.c -ldl && echo built

step "plain WoW64 Wine"
if [ ! -x /opt/wine/bin/wine ]; then
  URL=$(curl -fsSL https://api.github.com/repos/Kron4ek/Wine-Builds/releases/latest | python3 -c "import json,sys; a=[x['browser_download_url'] for x in json.load(sys.stdin)['assets'] if x['name'].endswith('amd64-wow64.tar.xz')]; print(sorted(a, key=lambda u: 'staging' not in u)[0])")
  echo "$URL"; mkdir -p /opt/wine && curl -fsSL "$URL" | tar -xJ -C /opt/wine --strip-components=1
fi
/opt/wine/bin/wine --version

step "DXVK + vkd3d-proton + MS VC runtime"
mkdir -p /tmp/vk && cd /tmp/vk
for repo in doitsujin/dxvk HansKristian-Work/vkd3d-proton; do
  U=$(curl -fsSL https://api.github.com/repos/$repo/releases/latest | python3 -c "import json,sys; print([a['browser_download_url'] for a in json.load(sys.stdin)['assets'] if a['name'].endswith(('.tar.gz','.tar.zst')) and 'native' not in a['name'] and 'steamrt' not in a['name']][0])")
  [ -f "$(basename "$U")" ] || curl -fsSL -o "$(basename "$U")" "$U"
done
mkdir -p dxvk vkd3d && tar -xzf dxvk-*.tar.gz -C dxvk --strip-components=1 && tar --zstd -xf vkd3d-proton-*.tar.zst -C vkd3d --strip-components=1
mkdir -p /tmp/vc/outer /tmp/vc/dlls && cd /tmp/vc
[ -f vc_redist.x64.exe ] || curl -fsSL -o vc_redist.x64.exe https://aka.ms/vs/17/release/vc_redist.x64.exe
cabextract -q -d outer vc_redist.x64.exe >/dev/null 2>&1; for f in outer/*; do cabextract -q -d dlls "$f" >/dev/null 2>&1; done
chmod -R a+rX /tmp/vk /tmp/vc

step "prefix (32-bit setup step killed if it spins)"
( for i in $(seq 1 120); do pkill -9 -f 'Wow64[I]nstall'; sleep 5; done ) &
KILLER=$!
cat > $OUT/user.sh <<'USER_END'
export HOME=/config DISPLAY=:1 XDG_RUNTIME_DIR=/tmp/.XDG WINEPREFIX=/config/wine-aom WINEDEBUG=-all
export LD_PRELOAD=/opt/trapfix.so
export WINEDLLOVERRIDES="mscoree=;mshtml=;winemenubuilder.exe=d"
W=/opt/wine/bin/wine
[ -d $WINEPREFIX/drive_c/windows/system32 ] || timeout 600 $W wineboot -u
S=$WINEPREFIX/drive_c/windows/system32
cp /tmp/vk/dxvk/x64/*.dll /tmp/vk/vkd3d/x64/*.dll $S/
for f in $(find /tmp/vc/dlls -type f -iname '*.dll*'); do
  n=$(basename "$f" | sed -E 's/(\.dll).*/\1/I' | tr A-Z a-z)
  case "$n" in msvcp140*.dll|concrt140.dll)
    python3 -c "import struct,sys; d=open(sys.argv[1],'rb').read(4096); o=struct.unpack('<I',d[0x3c:0x40])[0]; sys.exit(0 if struct.unpack('<H',d[o+4:o+6])[0]==0x8664 else 1)" "$f" && cp "$f" $S/$n;;
  esac
done
for d in d3d9 d3d10core d3d11 dxgi d3d12 d3d12core concrt140 msvcp140 msvcp140_1 msvcp140_2; do
  $W reg add 'HKCU\Software\Wine\DllOverrides' /v $d /d native,builtin /f >/dev/null
done
for d in vcruntime140 vcruntime140_1; do
  $W reg add 'HKCU\Software\Wine\DllOverrides' /v $d /d builtin /f >/dev/null
done
$W reg add 'HKCU\Software\Wine\WineDbg' /v ShowCrashDialog /t REG_DWORD /d 0 /f >/dev/null
echo prefix ready
USER_END
/command/s6-setuidgid abc bash $OUT/user.sh
kill $KILLER 2>/dev/null; pkill -9 -f 'Wow64[I]nstall'
pkill -9 -f '[.]exe|[w]ineserver'; sleep 1

step "run game directly, 120s"
echo 1934680 > "$G/steam_appid.txt"; chown 1000:1000 "$G/steam_appid.txt"
/command/s6-setuidgid abc bash -c "export HOME=/config DISPLAY=:1 XDG_RUNTIME_DIR=/tmp/.XDG WINEPREFIX=/config/wine-aom LD_PRELOAD=/opt/trapfix.so TRAPFIX_DEBUG=1 WINEDEBUG=+seh,+msgbox,err+all; cd \"$G\"; timeout 120 /opt/wine/bin/wine ./AoMRT_s.exe > $OUT/game.log 2>&1"

L=$OUT/game.log
{
echo "================ RESULT (gVisor) ================"
echo "-- shim per process (exe -> decision) --"
grep -a 'trapfix: pid' $L | sed -E 's/pid [0-9]+ //' | sort | uniq -c
echo -n "SUD filter installed in processes: "; grep -a -c 'seccomp SUD emulation on' $L
echo -n "SUD filter FAILED: "; grep -a -c 'SUD emulation FAILED' $L
echo -n "linux code outside ranges warnings: "; grep -a -c 'outside SUD ranges' $L
grep -a 'outside SUD ranges' $L | head -3
echo -n "SIGSYS dispatches (VM had 38): "; grep -a -c 'SIGSYS, rax' $L
echo -n "unexpected traps (expect 0): "; grep -a -c 'unexpected trap' $L
echo; echo "-- crashes --"
grep -a -E 'Unhandled|38c60da|=>0 |failed to initialize' $L | head -6 | cut -c1-160
echo; echo "-- message boxes --"
grep -a -i 'msgbox' $L | head -6 | cut -c1-200
echo; echo "-- last lines --"
grep -a -vE 'fixme|trace:seh:RtlUnwind|trace:seh:RtlRestore' $L | tail -10 | cut -c1-180
} > $OUT/result.txt
step "done"