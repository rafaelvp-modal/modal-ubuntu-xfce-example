#!/bin/bash
# Runs GE-Proton with what every game needs on gVisor. Steam calls it in place
# of Proton (images.py points Proton's toolmanifest.vdf here), so games need no
# launch options. Variables set in a game's launch options win, e.g.
#   COPY_PRESENT_ASYNC=0 PROTON_LOG=1 %command%
# $1 is Proton's verb: waitforexitandrun for the game itself, run for helpers.
export LD_PRELOAD="/opt/trapfix.so:/opt/pipefix.so${LD_PRELOAD:+:$LD_PRELOAD}"  # gVisor kernel gaps
export PROTON_NO_FSYNC="${PROTON_NO_FSYNC:-1}"    # no futex_waitv in gVisor
export PROTON_NO_ESYNC="${PROTON_NO_ESYNC:-1}"
export PROTON_USE_XALIA="${PROTON_USE_XALIA:-0}"  # accessibility helper, not needed
export PROTON_LOG_DIR="${PROTON_LOG_DIR:-/tmp/steambox}"
export COPY_PRESENT="${COPY_PRESENT:-1}"          # Vulkan layer: present via CPU copy (NVIDIA can't make X11 swapchains here)
# The layer presents on a worker thread so the game's CPU work overlaps the GPU
# (docs/display-layer.md). 0 = the synchronous present, the fallback if a frame
# ever freezes. Optional COPY_PRESENT_MODE=fifo|mailbox.
export COPY_PRESENT_ASYNC="${COPY_PRESENT_ASYNC:-1}"

# Run the game in a Wine virtual desktop the size of the X screen (so it fills
# the browser): Selkies' X screen has modes that crash Wine's monitor DPI code
# (current mode not listed, a 0 Hz mode, live resizes). The size is taken at
# each launch; STEAMBOX_DESKTOP=WxH overrides it.
set_desktop() {  # set_desktop USER_REG WxH
  [ -f "$1" ] || return
  if grep -q '^"Desktop"="Default"' "$1"; then
    # user.reg spells the key with doubled backslashes; match around them.
    sed -i "/^\[Software.*Wine.*Explorer.*Desktops\]/,/^\[/ s/^\"Default\"=\".*\"/\"Default\"=\"$2\"/" "$1"
  else
    printf '\n[Software\\\\Wine\\\\Explorer] %s\n"Desktop"="Default"\n\n[Software\\\\Wine\\\\Explorer\\\\Desktops] %s\n"Default"="%s"\n' \
      "$(date +%s)" "$(date +%s)" "$2" >> "$1"
  fi
}
# Clean environment: Steam's runtime library path can break host X tools.
SIZE="${STEAMBOX_DESKTOP:-$(env -u LD_LIBRARY_PATH -u LD_PRELOAD /usr/bin/xdpyinfo -display "${DISPLAY:-:1}" 2>>/tmp/steambox/launch.log | awk '/dimensions:/{print $2; exit}')}"
SIZE="${SIZE:-1600x900}"
echo "$(date +%T) app ${SteamAppId:-?} $1, desktop $SIZE" >> /tmp/steambox/launch.log
# New prefixes are copied from this template, so a game's first launch has it too.
set_desktop /opt/proton/files/share/default_pfx/user.reg "$SIZE"
# The game's own prefix: only before the game starts, when its wineserver (which
# would write its own copy back) isn't running yet.
[ "$1" = waitforexitandrun ] && set_desktop "${STEAM_COMPAT_DATA_PATH:-/nonexistent}/pfx/user.reg" "$SIZE"

exec /opt/proton/proton "$@"
