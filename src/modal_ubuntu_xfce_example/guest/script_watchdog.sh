#!/bin/bash
# Ends Steam's install script runs, which hang on gVisor. Started by
# steam_start.sh, which replaces any earlier copy.
#
# Steam runs a game's install scripts (registry keys, firewall rules, and for
# some games redistributables such as vcredist) through Proton before launching
# it. The admin helper, SteamService.exe /installscript, spins, and the
# redistributable installers are 32-bit, even VC_redist.x64.exe. Steam waits on
# them, so end the script run as soon as the helper appears: Steam logs
# "Standalone evaluator returned error code" and launches the game. The
# installers must go too, or Proton waits for their wineserver. Proton has its
# own versions of most of what they install.
while true; do
  if pgrep -f 'SteamService.exe /installscript' > /dev/null; then
    sleep 3
    pkill -9 -f 'SteamService.exe /installscript|iscriptevaluator.exe'
    pkill -9 -i -f '_CommonRedist|vc_?redist|dxsetup'
    echo "$(date +%T) ended the install script run" >> /tmp/steambox/steam.log
  fi
  sleep 2
done
