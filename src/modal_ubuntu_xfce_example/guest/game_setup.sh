#!/bin/bash
# One-time Steam configuration after the first sign-in (run as root by `aom setup`):
# map AoM: Retold to GE-Proton and set its launch options. Steam rewrites its
# .vdf files on exit, so it is shut down first and restarted afterwards.
set -u
S=/config/.local/share/Steam
APPID=1934680
GE=/opt/proton
VDF="python3 /opt/aom/guest/vdf_set.py"
GENAME=$(grep -oE '"GE-Proton[^"]*"' $GE/compatibilitytool.vdf | head -1 | tr -d '"')
USERDIR=$(ls -d $S/userdata/*/ 2>/dev/null | grep -v '/0/$' | head -1)
[ -n "$USERDIR" ] || { echo "Not signed in yet: sign in to Steam in the browser first."; exit 1; }

bash /opt/aom/guest/steam_stop.sh

echo "== Steam config ($GENAME)"
[ -f $S/config/config.vdf ] || { echo "no config.vdf"; exit 1; }
$VDF $S/config/config.vdf "InstallConfigStore/Software/Valve/Steam/CompatToolMapping/$APPID/name" "$GENAME"
$VDF $S/config/config.vdf "InstallConfigStore/Software/Valve/Steam/CompatToolMapping/$APPID/config" ""
$VDF $S/config/config.vdf "InstallConfigStore/Software/Valve/Steam/CompatToolMapping/$APPID/priority" "250"
$VDF ${USERDIR}config/localconfig.vdf \
  "UserLocalConfigStore/Software/Valve/Steam/apps/$APPID/LaunchOptions" "bash /opt/aom/guest/aom_launch.sh %command%"
chown -R 1000:1000 $S/config "$USERDIR"

echo "== restarting Steam"
bash /opt/aom/guest/steam_start.sh
echo "done: press Play in Steam"
