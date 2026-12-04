#!/bin/bash
# Shut Steam down cleanly (it saves its config and login on exit), then make sure it's gone.
S=/config/.local/share/Steam
as_abc() { if [ "$(id -u)" = 0 ]; then /command/s6-setuidgid abc "$@"; else "$@"; fi; }
echo "== stopping Steam"
as_abc env HOME=/config DISPLAY=:1 bash -c "cd $S && ./steamrt64/steam -shutdown" > /dev/null 2>&1 &
for i in $(seq 1 30); do pgrep -x steam > /dev/null || break; sleep 2; done
pkill -9 -x steam; pkill -9 -x steamwebhelper; sleep 1
pgrep -x steam > /dev/null && echo "warning: Steam is still running" || echo "Steam stopped"
