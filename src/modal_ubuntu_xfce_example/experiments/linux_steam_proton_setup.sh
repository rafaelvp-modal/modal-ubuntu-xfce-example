#!/bin/bash
# gVisor GPU sandbox: wire AoM: Retold into the native 64-bit Linux Steam client
# (steamrt64) with GE-Proton, running Proton on the host (no Steam Linux Runtime
# container: pressure-vessel's bwrap needs namespaces gVisor lacks).
# Needs: Linux Steam in /config/.local/share/Steam, logged in once; the game
# already installed by the Windows client in /config/steam-win64; /opt/trapfix.so.
# Run as root while Steam is NOT running (Steam rewrites its .vdf files on exit).
# Needs /tmp/vdf_set.py (vdf_set.py from this repo).
set -eu
S=/config/.local/share/Steam
LIB=$S/steamapps
WIN=/config/steam-win64/steamapps
GAME="Age of Mythology Retold"
APPID=1934680
GE=/opt/proton
GENAME=$(grep -oE '"GE-Proton[^"]*"' $GE/compatibilitytool.vdf | head -1 | tr -d '"')
UID_DIR=$(ls $S/userdata | head -1)

echo "== game files"
if [ -f "$WIN/common/$GAME/AoMRT_s.exe" ]; then
  rmdir "$LIB/common/$GAME" 2>/dev/null || true
  mv "$WIN/common/$GAME" "$LIB/common/$GAME"
  ln -s "$LIB/common/$GAME" "$WIN/common/$GAME"   # keep the Windows-client path working
fi
ls -la "$LIB/common/$GAME/AoMRT_s.exe"
grep -v LauncherPath "$WIN/appmanifest_$APPID.acf" > "$LIB/appmanifest_$APPID.acf"
rm -rf "$LIB/downloading/$APPID"

echo "== GE-Proton as a host-run compatibility tool ($GENAME)"
# Real Proton must redirect steamclient64.dll to lsteamclient: undo the ntdll patch
# made for the Windows-client experiment.
N=$GE/files/lib/wine/x86_64-windows/ntdll.dll
[ -f $N.orig ] && cp $N.orig $N
[ -f $GE/toolmanifest.vdf.orig ] || cp $GE/toolmanifest.vdf $GE/toolmanifest.vdf.orig
grep -v require_tool_appid $GE/toolmanifest.vdf.orig > $GE/toolmanifest.vdf
mkdir -p $S/compatibilitytools.d
ln -sfn $GE "$S/compatibilitytools.d/$GENAME"

echo "== Steam config"
python3 /tmp/vdf_set.py $S/config/config.vdf \
  "InstallConfigStore/Software/Valve/Steam/CompatToolMapping/$APPID/name" "$GENAME"
python3 /tmp/vdf_set.py $S/config/config.vdf \
  "InstallConfigStore/Software/Valve/Steam/CompatToolMapping/$APPID/config" ""
python3 /tmp/vdf_set.py $S/config/config.vdf \
  "InstallConfigStore/Software/Valve/Steam/CompatToolMapping/$APPID/priority" "250"
python3 /tmp/vdf_set.py $S/userdata/$UID_DIR/config/localconfig.vdf \
  "UserLocalConfigStore/Software/Valve/Steam/apps/$APPID/LaunchOptions" \
  'LD_PRELOAD=/opt/trapfix.so:/opt/pipefix.so PROTON_NO_FSYNC=1 PROTON_LOG=1 PROTON_LOG_DIR=/tmp/lsteam TRAPFIX_DEBUG=1 %command%'
chown -R 1000:1000 $S "$LIB/common/$GAME" $GE/toolmanifest.vdf
echo done
