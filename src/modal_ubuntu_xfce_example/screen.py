"""Pick the desktop size for the stream from the screen of the machine running `steambox up`."""
import json
import re
import subprocess

from . import config
from .errors import SteamboxError

# The screen the user is on (the one with the active window), in points, and
# the height of the notch: a fullscreen browser stays below it.
_MACOS_SCREEN = """
ObjC.import("AppKit");
const s = $.NSScreen.mainScreen;
JSON.stringify([s.frame.size.width, s.frame.size.height - s.safeAreaInsets.top]);
"""


def fit(width: float, height: float) -> str:
    """WxH with the screen's shape at 1080 lines, which keeps the pixel count
    playable and the units the same size on any screen. The width is rounded
    to 16 pixels: X rounds odd sizes up itself, and video blocks are 16 wide."""
    return f"{round(width / height * 1080 / 16) * 16}x1080"


def detect() -> str | None:
    """Desktop size for the current screen, or None if it can't be read
    (not macOS, no display, or a portrait screen)."""
    try:
        out = subprocess.run(["osascript", "-l", "JavaScript", "-e", _MACOS_SCREEN],
                             capture_output=True, text=True, timeout=10, check=True).stdout
        width, height = json.loads(out)
        return fit(width, height) if width > height > 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return None


def resolution() -> tuple[str, str]:
    """(WxH, where it came from): STEAMBOX_RESOLUTION, else this screen, else the default."""
    if config.RESOLUTION:
        chosen = config.RESOLUTION.lower()
        if not re.fullmatch(r"[1-9]\d*x[1-9]\d*", chosen):
            raise SteamboxError(f"STEAMBOX_RESOLUTION must look like 1920x1080, not {config.RESOLUTION!r}.")
        return chosen, "STEAMBOX_RESOLUTION"
    if size := detect():
        return size, "from this screen"
    return config.DEFAULT_RESOLUTION, "default: couldn't read this screen"
