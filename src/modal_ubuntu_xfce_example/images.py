"""
The sandbox image: linuxserver/steam (desktop + Selkies streaming) plus
everything Steam games need on gVisor, built at image build time:

- GE-Proton, set to run on the host (Steam's runtime container needs namespaces)
- the 64-bit Linux Steam client (steamrt64), downloaded from Valve's CDN
- the gVisor shims (trapfix, pipefix, reaper64) and the copy_present Vulkan layer
- desktop autostart: guest/steam_start.sh

guest/ is added last and not copied into a layer, so editing those scripts
doesn't trigger a rebuild.
"""
from pathlib import Path

import modal

from . import config

HERE = Path(__file__).parent
GUEST = HERE / "guest"
NATIVE = HERE / "native"

_GE_PROTON = (
    "mkdir -p /opt/proton && "
    "URL=$(curl -fsSL https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/latest "
    # Releases also ship an aarch64 build; pick <tag>-x86_64.tar.gz.
    "| python3 -c \"import json,sys; r=json.load(sys.stdin); print([a['browser_download_url'] "
    "for a in r['assets'] if a['name'].endswith('-x86_64.tar.gz')][0])\") && "
    "echo \"GE-Proton: $URL\" && curl -fsSL \"$URL\" | tar -xz -C /opt/proton --strip-components=1"
)

_STEAM = config.STEAM_DIR


def build_image() -> modal.Image:
    return (
        modal.Image.from_registry("lscr.io/linuxserver/steam:latest", add_python="3.12")
        .entrypoint([])
        .run_commands(
            "apt-get update && apt-get install -y --no-install-recommends "
            # diagnostics and input/screenshot tools
            "vulkan-tools mesa-utils pciutils x11-apps xdotool xinput "
            # controllers in games: Wine reads them through SDL, which Steam's runtime would provide
            "libsdl2-2.0-0 "
            # to build the shims and the Vulkan layer
            "gcc libc6-dev libvulkan-dev libx11-dev libxext-dev "
            "&& rm -rf /var/lib/apt/lists/*"
        )
        .run_commands(
            _GE_PROTON,
            # Run Proton directly on the host instead of inside Steam's runtime container.
            "sed -i '/require_tool_appid/d' /opt/proton/toolmanifest.vdf",
            # Steam starts Proton through guest/proton_launch.sh, for every game.
            "sed -i 's#/proton %verb%#/steambox_launch %verb%#' /opt/proton/toolmanifest.vdf && "
            "grep -q '/steambox_launch %verb%' /opt/proton/toolmanifest.vdf",
            f"printf '#!/bin/sh\\nexec bash {config.GUEST_DIR}/proton_launch.sh \"$@\"\\n' > /opt/proton/steambox_launch && "
            "chmod +x /opt/proton/steambox_launch",
            # Proton writes a lock file into its own folder, so the desktop user (abc) owns it.
            "chown -R 1000:1000 /opt/proton",
        )
        .add_local_file(GUEST / "fetch_steam.py", "/opt/steambox/fetch_steam.py", copy=True)
        .run_commands(
            # The 64-bit Linux client ships in the steam_client_ubuntu12 manifest (steamrt64/).
            f"python3 /opt/steambox/fetch_steam.py {_STEAM} steam_client_ubuntu12 | tail -3",
            f"test -x {_STEAM}/steamrt64/steam",
            f"mkdir -p {_STEAM}/compatibilitytools.d && ln -sfn /opt/proton {_STEAM}/compatibilitytools.d/GE-Proton",
            "chown -R 1000:1000 /config/.local",
        )
        .add_local_dir(NATIVE, "/opt/steambox/native", copy=True)
        .run_commands(
            "cd /opt/steambox/native && "
            "gcc -O2 -shared -fPIC -o /opt/trapfix.so trapfix.c -ldl && "
            "gcc -O2 -shared -fPIC -o /opt/pipefix.so pipefix.c -ldl && "
            "gcc -O2 -o /opt/reaper64 reaper64.c && "
            "gcc -O2 -shared -fPIC -o /opt/copy_present.so copy_present.c -lX11 -lXext -lpthread",
            "mkdir -p /etc/vulkan/implicit_layer.d && "
            "cp /opt/steambox/native/copy_present.json /etc/vulkan/implicit_layer.d/",
            # The desktop session starts Linux Steam (the script waits for prepare.sh).
            f"echo 'bash {config.GUEST_DIR}/steam_start.sh &' > /defaults/autostart",
        )
        .add_local_dir(GUEST, config.GUEST_DIR)
    )
