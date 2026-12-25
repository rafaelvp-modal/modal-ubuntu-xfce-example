#!/bin/bash
# `steambox force-proton APPID...`: run these games' Windows builds in GE-Proton
# even though they have Linux builds. Steam rewrites its config on exit, so it is
# stopped first and started again afterwards.
G=/opt/steambox/guest
bash $G/steam_stop.sh
python3 $G/games.py force-proton "$@"; code=$?
chown -R 1000:1000 /config/.local/share/Steam/config
bash $G/steam_start.sh
exit $code
