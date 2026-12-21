#!/bin/bash
# Steam launch wrapper for AoM: Retold on gVisor.
# Launch options (set by game_setup.sh): bash /opt/aom/guest/aom_launch.sh %command%
# Editing this file changes the game's environment without restarting Steam
# (Steam rewrites its own config on exit, so launch options can only change while it is stopped).
export LD_PRELOAD="/opt/trapfix.so:/opt/pipefix.so${LD_PRELOAD:+:$LD_PRELOAD}"  # gVisor kernel gaps
export PROTON_NO_FSYNC=1      # no futex_waitv in gVisor
export PROTON_USE_XALIA=0     # accessibility helper, not needed
export COPY_PRESENT=1         # Vulkan layer: present via CPU copy (NVIDIA can't make X11 swapchains here)
# The layer presents on a worker thread so the game's CPU work overlaps the GPU
# (docs/display-layer.md). 0 = the synchronous present, the fallback if a frame
# ever freezes. Optional COPY_PRESENT_MODE=fifo|mailbox.
export COPY_PRESENT_ASYNC="${COPY_PRESENT_ASYNC:-1}"
# export COPY_PRESENT_DEBUG=1 PROTON_LOG=1 PROTON_LOG_DIR=/tmp/aom

# Run the game in a Wine virtual desktop the size of the X screen (so it fills
# the browser): Selkies' X screen has modes that crash Wine's monitor DPI code
# (current mode not listed, a 0 Hz mode, live resizes). The size is taken at
# each launch; AOM_DESKTOP=WxH overrides it. The prefix's wineserver isn't
# running yet at this point, so editing user.reg is safe.
PFX="${STEAM_COMPAT_DATA_PATH:-/config/.local/share/Steam/steamapps/compatdata/${SteamAppId:-1934680}}/pfx"
# Clean environment: Steam's runtime library path can break host X tools.
SIZE="${AOM_DESKTOP:-$(env -u LD_LIBRARY_PATH -u LD_PRELOAD /usr/bin/xdpyinfo -display "${DISPLAY:-:1}" 2>>/tmp/aom/launch.log | awk '/dimensions:/{print $2; exit}')}"
SIZE="${SIZE:-1600x900}"
echo "$(date +%T) desktop $SIZE (DISPLAY=$DISPLAY, xdpyinfo: $(command -v xdpyinfo || echo missing))" >> /tmp/aom/launch.log
if [ -f "$PFX/user.reg" ]; then
  if grep -q '"Desktop"="Default"' "$PFX/user.reg"; then
    # user.reg spells the key with doubled backslashes; match around them.
    sed -i "/^\[Software.*Wine.*Explorer.*Desktops\]/,/^\[/ s/^\"Default\"=\".*\"/\"Default\"=\"$SIZE\"/" "$PFX/user.reg"
  else
    printf '\n[Software\\\\Wine\\\\Explorer] %s\n"Desktop"="Default"\n\n[Software\\\\Wine\\\\Explorer\\\\Desktops] %s\n"Default"="%s"\n' \
      "$(date +%s)" "$(date +%s)" "$SIZE" >> "$PFX/user.reg"
  fi
fi
exec "$@"
