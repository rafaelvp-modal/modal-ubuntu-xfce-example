#!/usr/bin/env python3
"""
Stops the sandbox when nobody uses it, after saving what the next one needs.

- Installed games go to the Volume as soon as they're complete (games.py save).
- After STEAMBOX_IDLE_MINUTES without activity, or shortly before Modal's time
  limit (STEAMBOX_DEADLINE, epoch seconds): stop Steam, save its folder to
  /data/steam/steam.tar for `steambox up --restore`, and end the sandbox.

With STEAMBOX_STOP_AFTER=APPID it stops as soon as that game is saved and no
other download is left, without waiting for the idle time.

It runs in the sandbox, so it works with your computer asleep, and needs no
Modal credentials. A failed save never keeps the sandbox (and its bill) alive.

Log: /tmp/steambox/idle.log, copied to /data/steam/last-shutdown.log at the end.
"""
import ctypes
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import games

GUEST = Path(__file__).parent
STEAM_SAVE = Path(os.environ.get("STEAMBOX_STEAM_SAVE_DIR", "/data/steam"))
TICK_S = 30
DOWNLOAD_BYTES_S = 1_000_000  # Steam and a watched desktop receive far less when nothing downloads
DEADLINE_MARGIN_S = 15 * 60
HTTP_PORTS = {3000, 3001}
SAVE_ATTEMPTS = 2
UPDATE_STARTED = 1024  # in StateFlags, from a download's start (also queued or paused) to its end
# Unfinished downloads: large, and useless without the partial files in /games.
NOT_SAVED = ["./steamapps/downloading", "./steamapps/temp", "./steamapps/common"]


class ScreenSaverInfo(ctypes.Structure):
    _fields_ = [("window", ctypes.c_ulong), ("state", ctypes.c_int), ("kind", ctypes.c_int),
                ("since", ctypes.c_ulong), ("idle", ctypes.c_ulong), ("mask", ctypes.c_ulong)]


def input_age():
    """Seconds since the last mouse or keyboard input; None if X can't tell."""
    try:
        x11, xss = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXss.so.1")
    except OSError:
        return None
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    xss.XScreenSaverQueryInfo.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ScreenSaverInfo)]
    display = x11.XOpenDisplay(b":1")
    if not display:
        return None
    try:
        info = ScreenSaverInfo()
        if not xss.XScreenSaverQueryInfo(display, x11.XDefaultRootWindow(display), ctypes.byref(info)):
            return None
        return info.idle / 1000
    finally:
        x11.XCloseDisplay(display)


def has_viewer(tables=("/proc/net/tcp", "/proc/net/tcp6")):
    """Whether a browser is connected to the desktop."""
    for table in tables:
        try:
            lines = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            _, local, _, state = line.split()[:4]
            if state == "01" and int(local.rsplit(":", 1)[1], 16) in HTTP_PORTS:  # 01: established
                return True
    return False


def received_bytes():
    try:
        return int(Path("/sys/class/net/eth0/statistics/rx_bytes").read_text())
    except (OSError, ValueError):
        return 0


def steam_progress():
    """When Steam last recorded install progress; it also unpacks without downloading."""
    newest = 0.0
    for pattern in ("appmanifest_*.acf", "downloading/*"):
        for path in games.APPS.glob(pattern):
            try:
                newest = max(newest, path.stat().st_mtime)
            except OSError:  # finished and removed meanwhile
                continue
    return newest


def unfinished_downloads():
    return [m.get("name", appid) for appid, m in games.installed().items()
            if m.get("StateFlags", "").isdigit() and int(m["StateFlags"]) & UPDATE_STARTED]


def is_saving():
    return subprocess.run(["pgrep", "-f", "games.py [s]ave-worker"], stdout=subprocess.DEVNULL,
                          check=False).returncode == 0


def playable():
    return {a: m for a, m in games.installed().items() if not games.TOOLS.match(m.get("name", ""))}


def game_running():
    return any(games.is_running(m["installdir"]) for m in playable().values())


def build(m):
    """What's installed: DLC changes the depots but not the build."""
    return m.get("buildid"), repr(m.get("InstalledDepots"))


def unsaved():
    there = games.saved()
    return {a: m for a, m in playable().items()
            if m.get("StateFlags") == games.FULLY_INSTALLED and (a not in there or build(there[a]) != build(m))}


def all_done(appid):
    """Whether this game is installed and saved, and nothing else is downloading, saving or running."""
    m = games.installed().get(appid)
    return (m is not None and m.get("StateFlags") == games.FULLY_INSTALLED and appid not in unsaved()
            and not unfinished_downloads() and not is_saving() and not game_running())


def activity(download_rate, now):
    """Why the sandbox is in use, or None."""
    if (games.RUN / "hold-steam").exists():
        return "unpacking saved games"
    if is_saving():
        return "saving a game"
    if download_rate >= DOWNLOAD_BYTES_S or now - steam_progress() < 2 * TICK_S:
        return "downloading or installing"
    if unfinished_downloads():  # stalled, queued or paused: stopping would lose what's there
        return "downloads not finished"
    if has_viewer():
        if game_running():  # controllers don't count as X input, so don't ask for any
            return "game running with the desktop open"
        age = input_age()
        if age is not None and age < 2 * TICK_S:
            return "mouse or keyboard in use"
    return None


def save_next(attempts):
    """Start saving one complete, unsaved game."""
    for appid, m in unsaved().items():
        key = (appid, build(m))
        if attempts.get(key, 0) < SAVE_ATTEMPTS:
            attempts[key] = attempts.get(key, 0) + 1
            try:
                games.save(appid)
            except SystemExit as e:
                games.log(f"not saving {appid} yet: {e}")
            return


def save_steam():
    """Save the Steam folder (client, login, Proton prefixes). Contains the Steam login."""
    users = games.STEAM / "config/loginusers.vdf"
    if not users.exists() or "AccountName" not in users.read_text(errors="replace"):
        games.log("nobody is signed in to Steam; keeping the previous Steam save")
        return
    STEAM_SAVE.mkdir(parents=True, exist_ok=True)
    tar, tmp = STEAM_SAVE / "steam.tar", STEAM_SAVE / "steam.tar.tmp"
    try:
        tmp.touch(mode=0o600)
        subprocess.run(["tar", "-cf", tmp, "-C", games.STEAM, *(f"--exclude={p}" for p in NOT_SAVED), "."],
                       check=True)
        os.sync()
        tmp.replace(tar)
        os.sync()
        games.log(f"saved Steam: {tar.stat().st_size / 1e9:.1f} GB")
    except (OSError, subprocess.SubprocessError) as e:
        tmp.unlink(missing_ok=True)
        games.log(f"saving Steam FAILED, keeping the previous save: {e}")


def save_everything():
    subprocess.run(["bash", GUEST / "steam_stop.sh"], check=False)
    subprocess.run(["pkill", "-9", "-f", r"[w]ineserver|[.]exe( |$)"], check=False)
    save_steam()  # first: it's quick, and the time limit may be near
    while is_saving():
        time.sleep(5)
    for appid in unsaved():
        try:
            games.save(appid)
        except SystemExit as e:
            games.log(f"{appid} isn't saved: {e}")
        while is_saving():
            time.sleep(5)


def stop(reason):
    games.log(f"stopping the sandbox: {reason}")
    try:
        save_everything()
    except Exception as e:  # whatever went wrong, don't keep billing
        games.log(f"saving FAILED: {e!r}")
    games.log("done, ending the sandbox")
    try:
        STEAM_SAVE.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(games.RUN / "idle.log", STEAM_SAVE / "last-shutdown.log")
    except OSError as e:
        games.log(f"couldn't keep the log: {e}")
    os.sync()
    # The sandbox lives as long as its entrypoint, which prepare.sh turned into mini_s6.
    subprocess.run(["pkill", "-9", "-f", "guest/[m]ini_s6.py"], check=False)


def watch(idle_s, deadline, stop_after=None):
    attempts: dict = {}
    last_active, last_reason = time.time(), ""
    received, checked = received_bytes(), time.time()
    games.log(f"watching: stops after {idle_s / 60:g} idle minutes")
    while True:
        time.sleep(TICK_S)
        now, total = time.time(), received_bytes()
        rate, received, checked = (total - received) / (now - checked), total, now
        if deadline and now > deadline - DEADLINE_MARGIN_S:
            return stop("Modal's time limit is near")
        try:
            reason = activity(rate, now)
            if not is_saving() and not game_running() and not (games.RUN / "hold-steam").exists():
                save_next(attempts)
            if stop_after and all_done(stop_after):
                return stop(f"{stop_after} is installed and saved")
        except Exception as e:  # keep watching: this is what stops the sandbox
            games.log(f"check failed: {e!r}")
            reason = None
        if reason:
            last_active = now
        if (reason or "idle") != last_reason:
            last_reason = reason or "idle"
            games.log(last_reason)
        idle = now - last_active
        (games.RUN / "idle.status").write_text(
            f"in use: {reason}\n" if reason else f"idle for {idle / 60:.0f} of {idle_s / 60:g} minutes\n")
        if idle >= idle_s and not is_saving():
            return stop(f"idle for {idle / 60:.0f} minutes")


if __name__ == "__main__":
    minutes = float(os.environ.get("STEAMBOX_IDLE_MINUTES") or 0)
    if minutes <= 0:
        sys.exit("STEAMBOX_IDLE_MINUTES is 0: not watching")
    watch(minutes * 60, float(os.environ.get("STEAMBOX_DEADLINE") or 0),
          os.environ.get("STEAMBOX_STOP_AFTER"))
