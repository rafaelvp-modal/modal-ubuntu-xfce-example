"""Settings shared by the image, the sandbox and the CLI."""
import os

APP_NAME = "aom-cloud-gaming"
SANDBOX_NAME = "aom"
TAGS = {"project": "aom"}
STATE_DICT = "aom-state"  # Modal Dict: snapshot image id, desktop password

# The GPU needs graphics and an NVENC encoder: L4, A10G, L40S or T4 work.
# A100, H100 and B200 have no NVENC. Override with AOM_GPU.
GPU = os.environ.get("AOM_GPU", "A10G")
CPU = 8
MEMORY_MB = 32768
TIMEOUT_S = 4 * 60 * 60
HTTP_PORT = 3000  # linuxserver nginx (plain HTTP); Modal's tunnel adds TLS

# Volume with the game: /data/aomrt_game.tar, unpacked to local disk at startup.
VOLUME_NAME = "aom-steam-library"

# Paths inside the sandbox.
STEAM_DIR = "/config/.local/share/Steam"
GUEST_DIR = "/opt/aom/guest"
SNAPSHOT_MOUNT = "/opt/aom/state"

# Environment for the sandbox's services (the desktop password goes in a Secret).
# Fixed desktop size (WxH). Selkies would otherwise resize the X screen to the
# browser window, but a running game keeps the size it launched at, and live
# resizes upset Wine. With a fixed size the browser just scales the video.
# Default: 21:9 at 0.75x of a 3440x1440 fullscreen. AOM_RESOLUTION=WxH overrides.
RESOLUTION = os.environ.get("AOM_RESOLUTION", "2580x1080")
_W, _H = RESOLUTION.lower().split("x")

SANDBOX_ENV = {
    "PUID": "1000",
    "PGID": "1000",
    "TZ": "Europe/London",
    "NVIDIA_VISIBLE_DEVICES": "all",
    "NVIDIA_DRIVER_CAPABILITIES": "all",
    "PIXELFLUX_WAYLAND": "false",  # X11 mode: Xvfb display that Proton and NVIDIA Vulkan can use
    "XDG_RUNTIME_DIR": "/tmp/.XDG",  # runtime sockets must live on local disk
    "PROTON_NO_FSYNC": "1",  # gVisor lacks futex_waitv
    "PROTON_NO_ESYNC": "1",
    "SELKIES_MANUAL_WIDTH": _W,  # setting both locks Selkies to manual resolution
    "SELKIES_MANUAL_HEIGHT": _H,
}
