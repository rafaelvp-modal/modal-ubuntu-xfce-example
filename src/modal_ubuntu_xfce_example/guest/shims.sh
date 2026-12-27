#!/bin/bash
# Prints the LD_PRELOAD libraries this sandbox's kernel needs, for steam_start.sh
# and proton_launch.sh.
# Modal runs sandboxes on gVisor or on a VM with a real Linux kernel. trapfix
# fills gaps in gVisor; on a real kernel it kills Wine at startup ("Bad system
# call"). A kernel that has syscall user dispatch (prctl 59, here turned "off",
# which changes nothing) doesn't need it. pipefix only acts where a call fails.
if env -u LD_LIBRARY_PATH -u LD_PRELOAD python3 -I -c \
  'import ctypes, sys; sys.exit(ctypes.CDLL(None).prctl(59, 0, 0, 0, 0) != 0)' 2>/dev/null; then
  echo /opt/pipefix.so
else
  echo /opt/trapfix.so:/opt/pipefix.so
fi
