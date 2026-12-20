"""Settings shared by the image, the sandbox and the CLI."""
import os

APP_NAME = "aom-cloud-gaming"
SANDBOX_NAME = "aom"
TAGS = {"project": "aom"}
STATE_DICT = "aom-state"  # Modal Dict: snapshot image id, desktop password

# The GPU needs graphics and an NVENC encoder: L4, A10G, L40S or T4 work.
# A100, H100 and B200 have no NVENC. Override with AOM_GPU.
GPU = os.environ.get("AOM_GPU", "A10G")
# Where the sandbox runs. Every click and frame makes a round trip to it, so
# keep it near you: a Modal region ("eu", "uk", "us-east", ...). AOM_REGION=any
# lets Modal pick (cheapest and most GPUs, but possibly another continent).
_REGION = os.environ.get("AOM_REGION", "eu")
REGION = None if _REGION.lower() in ("", "any") else _REGION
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
    # Streaming tuned for a game rather than a desktop (Selkies 2.2 settings;
    # these are initial values, the browser's sidebar can still change them):
    # Turbo encodes every frame as plain video instead of tracking changed
    # areas and sending high-quality "paint-over" bursts when the screen stops.
    "SELKIES_VIDEO_STREAMING_MODE": "true",
    # Constant bitrate keeps frame sizes, and so frame times, even; CRF lets
    # busy scenes spike. 20 Mbps suits ~2.8 MP at 60 fps; congestion control
    # still lowers it if the link can't carry it.
    "SELKIES_RATE_CONTROL_MODE": "cbr,crf",
    "SELKIES_VIDEO_BITRATE": "20000,100-1000000",
    # Frames queued for a slow client before dropping: 120 (2 s at 60 fps) by
    # default, which turns a network hiccup into lasting lag. 30 is ~0.5 s.
    "SELKIES_BACKPRESSURE_QUEUE_SIZE": "30",
    # Full-resolution colour (4:4:4) instead of 4:2:0, which blurs small
    # coloured detail and leaves colours flatter. NVENC encodes it; a browser
    # that can't decode 4:4:4 is sent 4:2:0 instead.
    "SELKIES_VIDEO_FULLCOLOR": "true",
}
