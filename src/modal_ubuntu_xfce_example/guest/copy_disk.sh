#!/bin/bash
# copy_disk.sh OLD: copy Steam and the games from another sandbox's disk, mounted at OLD.
# In parallel: files of a mounted snapshot are fetched when first read.
set -eo pipefail
copy() {  # copy FROM TO
  [ -d "$1" ] || return 0
  mkdir -p "$2"; cd "$1"
  find . -type d -print0 | (cd "$2" && xargs -0 -r mkdir -p)
  find . ! -type d -print0 | xargs -0 -r -n 16 -P 16 cp -a --parents -t "$2"
}
copy "$1/games" /games
copy "$1/config/.local/share/Steam" /config/.local/share/Steam
