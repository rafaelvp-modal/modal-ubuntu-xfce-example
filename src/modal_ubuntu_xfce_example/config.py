"""Settings shared by the image, the sandbox and the CLI."""
import os

# Prefix for everything created on Modal. STEAMBOX_NAME=test gives a separate
# sandbox, Volume and snapshot next to your usual ones.
NAME = os.environ.get("STEAMBOX_NAME", "steambox")
APP_NAME = NAME
SANDBOX_NAME = NAME
TAGS = {"project": NAME}
STATE_DICT = f"{NAME}-state"  # Modal Dict: last sandbox, saved disk, desktop password

# The GPU needs graphics and an NVENC encoder: L4, A10G, L40S or T4 work.
# A100, H100 and B200 have no NVENC. Override with STEAMBOX_GPU.
GPU = os.environ.get("STEAMBOX_GPU", "A10G")
# Where the sandbox runs. Every click and frame makes a round trip to it, so
# keep it near you: a Modal region ("eu", "uk", "us-east", ...). STEAMBOX_REGION=any
# lets Modal pick (cheapest and most GPUs, but possibly another continent).
_REGION = os.environ.get("STEAMBOX_REGION", "eu")
REGION = None if _REGION.lower() in ("", "any") else _REGION
CPU = 8
MEMORY_MB = 32768
TIMEOUT_S = 4 * 60 * 60
# Saving the disk takes minutes when a lot of it is new.
SNAPSHOT_TIMEOUT_S = 30 * 60
# Save everything and stop after this many minutes without use (guest/idle.py). 0 = never.
IDLE_MINUTES = os.environ.get("STEAMBOX_IDLE_MINUTES", "30")
HTTP_PORT = 3000  # linuxserver nginx (plain HTTP); Modal's tunnel adds TLS

# Volume with the saved games (guest/games.py): /data/games/<appid>.tar and .acf,
# and the Steam folder saved by an automatic stop (guest/idle.py): /data/steam/steam.tar.
VOLUME_NAME = os.environ.get("STEAMBOX_VOLUME", f"{NAME}-games")

# Paths inside the sandbox.
STEAM_DIR = "/config/.local/share/Steam"
GUEST_DIR = "/opt/steambox/guest"
SNAPSHOT_MOUNT = "/opt/steambox/state"
RUN_DIR = "/tmp/steambox"  # logs and start-up flags; the guest scripts use the same path
SERVICE_LOG_DIR = "/tmp/svc"  # written by guest/mini_s6.py

# Fixed desktop size (WxH). Selkies would otherwise resize the X screen to the
# browser window, but a running game keeps the size it launched at, and live
# resizes upset Wine. With a fixed size the browser just scales the video.
# `steambox up` picks it from your screen (screen.py); STEAMBOX_RESOLUTION=WxH overrides.
RESOLUTION = os.environ.get("STEAMBOX_RESOLUTION")
DEFAULT_RESOLUTION = "1920x1080"  # when the screen can't be read

# Environment for the sandbox's services (the desktop password goes in a Secret).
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
