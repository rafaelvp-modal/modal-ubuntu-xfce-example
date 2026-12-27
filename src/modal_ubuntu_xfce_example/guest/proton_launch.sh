#!/bin/bash
# Runs GE-Proton with what every game needs on gVisor. Steam calls it in place
# of Proton (images.py points Proton's toolmanifest.vdf here), so games need no
# launch options. Variables set in a game's launch options win, e.g.
#   COPY_PRESENT_ASYNC=0 PROTON_LOG=1 %command%
# $1 is Proton's verb: waitforexitandrun for the game itself, run for helpers.

# 32-bit Windows programs hang on gVisor (docs/other-games.md), so say so
# instead of starting one. 32-bit .NET files are let through: most run as 64-bit.
is_32bit() {
  env -u LD_LIBRARY_PATH -u LD_PRELOAD python3 -I - "$1" <<'PY'
import struct, sys
try:
    with open(sys.argv[1], "rb") as f:
        head = f.read(65536)
    pe, = struct.unpack_from("<I", head, 0x3C)
    machine, = struct.unpack_from("<H", head, pe + 4)
    dotnet, = struct.unpack_from("<I", head, pe + 24 + 208)
    sys.exit(0 if head[pe:pe + 4] == b"PE\0\0" and machine == 0x14C and not dotnet else 1)
except (OSError, struct.error):
    sys.exit(1)
PY
}
if [ "$1" = waitforexitandrun ] && is_32bit "$2"; then
  echo "$(date +%T) app ${SteamAppId:-?} not started: 32-bit ($2)" >> /tmp/steambox/launch.log
  env -u LD_LIBRARY_PATH -u LD_PRELOAD zenity --error --timeout=120 --width=420 --no-markup --title="Can't run this game" \
    --text="$(basename "$2") is a 32-bit program. 32-bit games aren't supported in this sandbox: they would hang." 2>>/tmp/steambox/launch.log
  exit 1
fi

SHIMS=$(bash "$(dirname "$0")/shims.sh")
INHERITED="${LD_PRELOAD//\/opt\/trapfix.so:/}"  # Steam's own; shims.sh decides about trapfix
export LD_PRELOAD="$SHIMS${INHERITED:+:$INHERITED}"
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
