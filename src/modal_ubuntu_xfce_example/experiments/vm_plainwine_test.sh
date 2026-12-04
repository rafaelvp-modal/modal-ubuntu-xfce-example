#!/bin/bash
# A/B test in the VM sandbox: run AoM: Retold under the SAME plain WoW64 Wine
# stack used on gVisor (Kron4ek wine + DXVK + vkd3d-proton + MS VC runtime),
# without the trapfix shim (a real kernel doesn't need it).
# Pass/fail: does it crash at aomrt_s+0x38c60da like on gVisor, or get further?
# Run as root. Output summary at the end; full log in /tmp/vmtest/game.log
set -u
LOG=/tmp/vmtest; mkdir -p $LOG; chmod 777 $LOG

EXE=$(find /config /data -name AoMRT_s.exe -path '*Age of Mythology Retold*' 2>/dev/null | head -1)
[ -n "$EXE" ] || { echo "AoMRT_s.exe not found under /config or /data"; exit 1; }
G=$(dirname "$EXE"); echo "game: $G"

echo "== tools =="
(command -v zstd && command -v cabextract) >/dev/null 2>&1 || \
  (apt-get update -qq && apt-get install -y -qq zstd cabextract) >/dev/null 2>&1
command -v zstd cabextract

echo "== plain WoW64 Wine (same build family as gVisor run) =="
if [ ! -x /opt/wine/bin/wine ]; then
  URL=$(curl -fsSL https://api.github.com/repos/Kron4ek/Wine-Builds/releases/latest | python3 -c "import json,sys; a=[x['browser_download_url'] for x in json.load(sys.stdin)['assets'] if x['name'].endswith('amd64-wow64.tar.xz')]; print(sorted(a, key=lambda u: 'staging' not in u)[0])")
  echo "$URL"; mkdir -p /opt/wine && curl -fsSL "$URL" | tar -xJ -C /opt/wine --strip-components=1
fi
/opt/wine/bin/wine --version

echo "== DXVK + vkd3d-proton + MS VC runtime (downloads) =="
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

echo "== prefix + DLLs + overrides (as desktop user) =="
cat > $LOG/user.sh <<'EOF'
export HOME=/config DISPLAY=:1 XDG_RUNTIME_DIR=/tmp/.XDG WINEPREFIX=/config/wine-plain WINEDEBUG=-all
export WINEDLLOVERRIDES="mscoree=;mshtml=;winemenubuilder.exe=d"
W=/opt/wine/bin/wine
[ -d $WINEPREFIX/drive_c/windows/system32 ] || timeout 600 $W wineboot -u
S=$WINEPREFIX/drive_c/windows/system32
cp /tmp/vk/dxvk/x64/*.dll /tmp/vk/vkd3d/x64/*.dll $S/
for f in $(find /tmp/vc/dlls -type f -iname '*.dll*'); do
  n=$(basename "$f" | sed -E 's/(\.dll).*/\1/I' | tr A-Z a-z)
  case "$n" in msvcp140*.dll|vcruntime140*.dll|concrt140.dll|vccorlib140.dll|vcomp140.dll)
    python3 -c "import struct,sys; d=open(sys.argv[1],'rb').read(4096); o=struct.unpack('<I',d[0x3c:0x40])[0]; sys.exit(0 if struct.unpack('<H',d[o+4:o+6])[0]==0x8664 else 1)" "$f" && cp "$f" $S/$n;;
  esac
done
for d in d3d9 d3d10core d3d11 dxgi d3d12 d3d12core concrt140 msvcp140 msvcp140_1 msvcp140_2 vcruntime140 vcruntime140_1; do
  $W reg add 'HKCU\Software\Wine\DllOverrides' /v $d /d native,builtin /f >/dev/null
done
# print crash backtraces to the log instead of opening a dialog
$W reg add 'HKCU\Software\Wine\WineDbg' /v ShowCrashDialog /t REG_DWORD /d 0 /f >/dev/null
echo prefix ready
EOF
/command/s6-setuidgid abc bash $LOG/user.sh
# kill any leftover 32-bit setup spinner from wineboot (shouldn't happen on a real kernel)
pkill -9 -f 'Wow64[I]nstall' 2>/dev/null

echo "== run game directly, 120s =="
echo 1934680 > "$G/steam_appid.txt"; chown 1000:1000 "$G/steam_appid.txt"
/command/s6-setuidgid abc bash -c "export HOME=/config DISPLAY=:1 XDG_RUNTIME_DIR=/tmp/.XDG WINEPREFIX=/config/wine-plain WINEDEBUG=+seh,+msgbox,err+all; cd \"$G\"; timeout 120 /opt/wine/bin/wine ./AoMRT_s.exe > $LOG/game.log 2>&1"

echo
echo "================ RESULT ================"
echo -n "SUD warnings (expect 0 on a real kernel): "; grep -a -c 'could not enable syscall user dispatch' $LOG/game.log
echo -n "unexpected traps (expect 0): "; grep -a -c 'unexpected trap' $LOG/game.log
echo -n "SIGSYS dispatches (raw syscalls handled): "; grep -a -c 'SIGSYS, rax' $LOG/game.log
echo; echo "-- crashes --"
grep -a -E 'Unhandled exception|0x38c60da|=>0 ' $LOG/game.log | head -6 | cut -c1-160
echo; echo "-- message boxes --"
grep -a -i 'msgbox' $LOG/game.log | grep -a -iE 'text|caption|L"' | head -6 | cut -c1-200
echo; echo "-- last lines --"; grep -a -v fixme $LOG/game.log | tail -8 | cut -c1-180