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
import hashlib
from pathlib import Path

import modal

from . import config

HERE = Path(__file__).parent
GUEST = HERE / "guest"
NATIVE = HERE / "native"

# Pinned, so a rebuild gives the image that was tested. To update: change these,
# then start a game (`STEAMBOX_NAME=test uv run steambox up` leaves yours alone).
# Steam itself can't be pinned: Valve only serves the current client.
# The base image is 3590ed9a-ls49 (2026-11-19, Selkies 2.2.1). 03b0ec81-ls55
# (2026-12-24, Selkies 2.3.1) doesn't work here: it has other services and an X
# server that needs an Xauthority file, so Steam and the tools can't open the display.
BASE_IMAGE = "lscr.io/linuxserver/steam@sha256:79cf5f7992ca39b62dc5f8969d9cea12502a030b6d6e3bb82eb7d89f5552444d"
GE_PROTON = "GE-Proton11-19"
GE_PROTON_SHA256 = "84f8a906b3bf0597489050ddc709f205ba13668debeb412e26c921675b877f9f"

_GE_PROTON_URL = (
    "https://github.com/GloriousEggroll/proton-ge-custom/releases/download/"
    f"{GE_PROTON}/{GE_PROTON}-x86_64.tar.gz"
)
_INSTALL_GE_PROTON = (
    f"curl -fsSL --retry 3 -o /tmp/proton.tar.gz {_GE_PROTON_URL} && "
    f"echo '{GE_PROTON_SHA256}  /tmp/proton.tar.gz' | sha256sum -c - && "
    "mkdir -p /opt/proton && tar -xzf /tmp/proton.tar.gz -C /opt/proton --strip-components=1 && "
    "rm /tmp/proton.tar.gz"
)

_STEAM = config.STEAM_DIR


def image_version() -> str:
    """Changes with anything baked into the image. A saved disk has the image it
    started from, so after a change it can't be used as is."""
    digest = hashlib.sha256()
    for path in [Path(__file__), GUEST / "fetch_steam.py", GUEST / "vdf.py", *sorted(NATIVE.iterdir())]:
        digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:16]


def add_guest(image: modal.Image) -> modal.Image:
    return image.add_local_dir(GUEST, config.GUEST_DIR)


def build_image() -> modal.Image:
    image = (
        modal.Image.from_registry(BASE_IMAGE, add_python="3.12")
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
            _INSTALL_GE_PROTON,
            # Run Proton directly on the host instead of inside Steam's runtime container.
            "sed -i '/require_tool_appid/d' /opt/proton/toolmanifest.vdf",
            # Steam starts Proton through guest/proton_launch.sh, for every game.
            "sed -i 's#/proton %verb%#/steambox_launch %verb%#' /opt/proton/toolmanifest.vdf && "
            "grep -q '/steambox_launch %verb%' /opt/proton/toolmanifest.vdf",
            f"printf '#!/bin/sh\\nexec bash {config.GUEST_DIR}/proton_launch.sh \"$@\"\\n' "
            "> /opt/proton/steambox_launch && "
            "chmod +x /opt/proton/steambox_launch",
            # Proton writes a lock file into its own folder, so the desktop user (abc) owns it.
            "chown -R 1000:1000 /opt/proton",
        )
        .add_local_file(GUEST / "fetch_steam.py", "/opt/steambox/fetch_steam.py", copy=True)
        .add_local_file(GUEST / "vdf.py", "/opt/steambox/vdf.py", copy=True)
        .run_commands(
            # The 64-bit Linux client ships in the steam_client_ubuntu12 manifest (steamrt64/).
            f"python3 /opt/steambox/fetch_steam.py {_STEAM}",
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
    )
    return add_guest(image)
