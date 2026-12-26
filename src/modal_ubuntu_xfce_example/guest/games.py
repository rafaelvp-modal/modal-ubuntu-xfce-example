#!/usr/bin/env python3
"""
Installed and saved games.

  games.py restore            at startup: unpack saved games and make Steam's library match the disk
  games.py list               installed and saved games, with their app IDs
  games.py save [APPID]       write an installed game to the Volume (in the background)
  games.py force-proton APPID...   use GE-Proton even if the game has a Linux build

Steam installs games into steamapps/common, which is a link to /games: outside
the Steam folder, so Steam snapshots stay small, and on local disk, which is
faster than the Volume. A saved game is two files on the Volume:
/data/games/<appid>.tar and <appid>.acf, Steam's manifest for exactly that build.
"""
import fcntl
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from vdf import parse, set_value

STEAM = Path(os.environ.get("STEAMBOX_STEAM_DIR", "/config/.local/share/Steam"))
GAMES = Path(os.environ.get("STEAMBOX_GAMES_DIR", "/games"))
SAVED = Path(os.environ.get("STEAMBOX_SAVED_DIR", "/data/games"))
RUN = Path(os.environ.get("STEAMBOX_RUN_DIR", "/tmp/steambox"))
PROTON = Path("/opt/proton")
APPS = STEAM / "steamapps"
FULLY_INSTALLED = "4"
# Steam installs these next to games; they aren't games.
TOOLS = re.compile(r"^(Proton|Steam Linux Runtime|Steamworks Common)", re.I)


def log(msg):
    print(f"{time.strftime('%T')} {msg}", flush=True)


def read_manifest(path):
    """A manifest's AppState, or None if it's unreadable or its folder name is unsafe."""
    try:
        state = next(iter(parse(path.read_text(encoding="utf-8")).values()))
        folder = state["installdir"]
        if state["appid"].isdigit() and folder not in ("", ".", "..") and "/" not in folder:
            return state
    except (OSError, ValueError, KeyError, StopIteration, IndexError, AttributeError, TypeError):
        pass
    return None


def installed():
    found = (read_manifest(p) for p in APPS.glob("appmanifest_*.acf"))
    return {m["appid"]: m for m in found if m}


def saved():
    found = (read_manifest(p) for p in SAVED.glob("*.acf"))
    return {m["appid"]: m for m in found if m and (SAVED / f"{m['appid']}.tar").exists()}


def link_library():
    """Point steamapps/common at /games, moving anything already installed there."""
    GAMES.mkdir(parents=True, exist_ok=True)
    APPS.mkdir(parents=True, exist_ok=True)
    common = APPS / "common"
    if common.is_symlink():
        common.unlink()
    elif common.is_dir():
        for item in common.iterdir():
            target = GAMES / item.name
            if not target.exists():
                shutil.move(item, target)
        shutil.rmtree(common)
    common.symlink_to(GAMES)


def restore():
    link_library()
    wanted = os.environ.get("STEAMBOX_RESTORE_GAMES", "all").split()
    games = saved()
    for appid in wanted:
        if appid != "all" and appid not in games:
            log(f"{appid} isn't saved on the Volume; install it from Steam")
    for appid, m in games.items():
        if "all" not in wanted and appid not in wanted:
            continue
        here = installed().get(appid)
        if here and here.get("StateFlags") == FULLY_INSTALLED and (GAMES / here["installdir"]).is_dir():
            log(f"{m['name']} ({appid}) is already on disk")
            continue
        log(f"unpacking {m['name']} ({appid})")
        if subprocess.run(["tar", "-xf", SAVED / f"{appid}.tar", "-C", GAMES], check=False).returncode:
            log(f"unpacking {appid} FAILED; install it from Steam")
            shutil.rmtree(GAMES / m["installdir"], ignore_errors=True)
            continue
        # The manifest saved with the tar describes that build, so it wins over
        # one from a Steam snapshot.
        shutil.copyfile(SAVED / f"{appid}.acf", APPS / f"appmanifest_{appid}.acf")
    # A Steam snapshot also has manifests of games that weren't saved. Drop
    # them, or Steam shows a Play button for files that aren't there.
    for appid, m in installed().items():
        if not (GAMES / m["installdir"]).is_dir():
            (APPS / f"appmanifest_{appid}.acf").unlink()
            log(f"{m.get('name', appid)} ({appid}) isn't on disk; Steam will offer to install it")


def proton_name():
    text = (PROTON / "compatibilitytool.vdf").read_text(encoding="utf-8")
    return re.search(r'"(GE-Proton[^"]*)"', text).group(1)


def map_to_proton(appid, priority):
    """Steam must be stopped. App 0 is the default for games without a Linux build."""
    path = STEAM / "config/config.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text('"InstallConfigStore"\n{\n}\n', encoding="utf-8")
    base = f"InstallConfigStore/Software/Valve/Steam/CompatToolMapping/{appid}"
    for key, value in [("name", proton_name()), ("config", ""), ("priority", priority)]:
        set_value(path, f"{base}/{key}", value)


def list_games():
    here, there = installed(), saved()
    rows = {**there, **here}
    if not rows:
        print("No games yet: install one from Steam in the browser.")
    for appid, m in sorted(rows.items(), key=lambda r: r[1].get("name", "")):
        if TOOLS.match(m.get("name", "")):
            continue
        where = []
        if appid in here:
            where.append("installed" if here[appid].get("StateFlags") == FULLY_INSTALLED else "installing/updating")
        if appid in there:
            same = appid not in here or here[appid].get("buildid") == there[appid].get("buildid")
            where.append("saved" if same else "saved (older build)")
        print(f"{appid:>10}  {m.get('name', '?'):40}  {', '.join(where)}")


def is_running(folder):
    needles = [f"/common/{folder}/".lower(), f"{GAMES}/{folder}/".lower()]
    for proc in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            cmd = proc.read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        cmd = cmd.replace("\\", "/").lower()  # Wine shows Windows paths
        if any(n in cmd for n in needles):
            return True
    return False


def save(appid=None):
    games = {a: m for a, m in installed().items() if not TOOLS.match(m.get("name", ""))}
    if appid is None:
        if len(games) != 1:
            list_games()
            sys.exit("Say which game to save: steambox save-game APPID")
        appid = next(iter(games))
    m = games.get(appid)
    if not m:
        sys.exit(f"{appid} isn't installed (see `steambox games`).")
    if m.get("StateFlags") != FULLY_INSTALLED:
        sys.exit(f"Steam is still installing or updating {m['name']}; wait for it to finish.")
    if is_running(m["installdir"]):
        sys.exit(f"{m['name']} is running; quit it first.")
    lock = open(RUN / f"save-{appid}.lock", "w")  # noqa: SIM115 (the worker inherits it)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(f"{m['name']} is already being saved.")
    # The worker inherits the lock and holds it until it's done.
    with open(RUN / "save-game.log", "a") as out:
        subprocess.Popen([sys.executable, __file__, "save-worker", appid], stdin=subprocess.DEVNULL,
                         stdout=out, stderr=out, start_new_session=True, pass_fds=[lock.fileno()])
    print(f"Saving {m['name']} in the background; follow it with: steambox logs save-game")


def save_worker(appid):
    manifest = (APPS / f"appmanifest_{appid}.acf").read_bytes()
    m = installed()[appid]
    log(f"saving {m['name']} ({appid}), build {m.get('buildid')}")
    SAVED.mkdir(parents=True, exist_ok=True)
    # Write next to the old copy and swap at the end, so a failed save leaves
    # the old one intact.
    tar, acf = SAVED / f"{appid}.tar", SAVED / f"{appid}.acf"
    tmp_tar, tmp_acf = SAVED / f"{appid}.tar.tmp", SAVED / f"{appid}.acf.tmp"
    try:
        subprocess.run(["tar", "-cf", tmp_tar, "-C", GAMES, "--", m["installdir"]], check=True)
        tmp_acf.write_bytes(manifest)
        os.sync()
        tmp_tar.replace(tar)
        tmp_acf.replace(acf)
        os.sync()
        log(f"saved {m['name']}: {tar.stat().st_size / 1e9:.1f} GB")
    except (OSError, subprocess.SubprocessError) as e:
        tmp_tar.unlink(missing_ok=True)
        tmp_acf.unlink(missing_ok=True)
        log(f"save FAILED: {e}")
        sys.exit(1)


def main():
    cmd, args = sys.argv[1], sys.argv[2:]
    if not all(a.isdigit() for a in args):
        sys.exit("App IDs are numbers: the one in the game's store.steampowered.com/app/... address.")
    if cmd == "restore":
        try:
            restore()
        finally:
            map_to_proton("0", "75")
    elif cmd == "force-proton":
        for appid in args:
            map_to_proton(appid, "250")
    else:
        {"list": list_games, "save": save, "save-worker": save_worker}[cmd](*args)


if __name__ == "__main__":
    main()
