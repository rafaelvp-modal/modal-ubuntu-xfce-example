"""
steambox: run Steam games in a Modal GPU sandbox, streamed to the browser.

  steambox up [--restore] [--gpu L4] [--game APPID | --no-games]
                                  start the sandbox (prints URL and password)
  steambox url                    print the desktop URL and password again
  steambox status                 what's running, unpacking saved games, Steam progress
  steambox games                  installed and saved games, with their app IDs
  steambox save-game [APPID]      save an installed game to the Volume for the next sandbox
  steambox force-proton APPID...  run a game's Windows build although it has a Linux build
  steambox snapshot               save the whole disk now (also happens whenever the sandbox ends)
  steambox restart-steam          restart the Steam client
  steambox sh 'CMD'               run a shell command in the sandbox (as root)
  steambox exec -- PROG ARGS...   run a program without a shell
  steambox put LOCAL REMOTE       copy a file into the sandbox
  steambox get REMOTE LOCAL       copy a file out of the sandbox
  steambox screenshot [OUT.png]   capture the desktop
  steambox logs [SERVICE]         service logs (mini_s6, svc-selkies, steam, prepare...)
  steambox diag                   GPU, X and Vulkan diagnostics
  steambox down [--force]         close Steam, save the disk and stop the sandbox
"""
import argparse
import sys

import modal.exception

from . import config
from . import sandbox as S
from .errors import SteamboxError

DIAG = r"""
export DISPLAY=:1 XDG_RUNTIME_DIR=/tmp/xdg-diag && mkdir -p -m 700 "$XDG_RUNTIME_DIR"
echo "===== services ====="; cat /tmp/svc/mini_s6.log 2>/dev/null | tail -15
echo; echo "===== X display ====="; xset q >/dev/null 2>&1 && echo "X is up" || echo "X is NOT up"
echo; echo "===== GPU ====="; nvidia-smi --query-gpu=name,driver_version,utilization.gpu,memory.used --format=csv
echo; echo "===== Vulkan (NVIDIA driver only) ====="
VK_ICD_FILENAMES=/etc/vulkan/icd.d/nvidia_icd.json vulkaninfo --summary 2>&1 \
  | grep -E "deviceName|driverName|driverInfo|apiVersion|rror" | head -10
echo; echo "===== copy_present layer ====="; ls -la /opt/copy_present.so /etc/vulkan/implicit_layer.d/
"""

STATUS = rf"""
echo "===== processes ====="
ps -eo pid,pcpu,etime,args | grep -E "[s]teamrt64/steam |[p]roton |common[/\\\\]" | grep -v grep | cut -c1-140
echo; echo "===== prepare (unpacking saved games) ====="; tail -5 {config.RUN_DIR}/prepare.log 2>/dev/null
[ -e {config.RUN_DIR}/hold-steam ] && echo "(Steam is waiting for prepare to finish)"
echo; echo "===== automatic stop ====="; cat {config.RUN_DIR}/idle.status 2>/dev/null || echo "off"
echo; echo "===== Steam connection ====="; tail -2 {config.STEAM_DIR}/logs/connection_log.txt 2>/dev/null | cut -c1-120
echo; echo "===== reaper ====="; file {config.STEAM_DIR}/steamrt64/reaper 2>/dev/null | cut -d, -f1
"""

LOGS = {
    "steam": f"{config.RUN_DIR}/steam.log",
    "prepare": f"{config.RUN_DIR}/prepare.log",
    "save-game": f"{config.RUN_DIR}/save-game.log",
    "idle": f"{config.RUN_DIR}/idle.log",  # automatic saves and stop
    "present": f"{config.RUN_DIR}/present.log",  # copy_present: game fps and per-frame timings
    "steam-console": f"{config.STEAM_DIR}/logs/console-linux.txt",
    "launch": f"{config.RUN_DIR}/launch.log",  # one line per Proton start
}


def print_access(sb, password=None):
    password = password or S.state().get("password", "(unknown)")
    print(f"\n  {sb.tunnels()[config.HTTP_PORT].url}\n  user: player   password: {password}\n")


def cmd_up(a):
    print(f"Starting {a.gpu} sandbox{' from the saved disk' if a.restore else ''} (first run builds a large image)...")
    if not a.restore and S.state().get("last_sandbox"):
        print("Starting fresh: from now on `--restore` continues from this sandbox, not the previous one.\n"
              "Games saved on the Volume are unpacked.")
    sb, password = S.create(gpu=a.gpu, restore=a.restore, games=[] if a.no_games else a.game)
    print(f"Sandbox {sb.object_id}; waiting for the desktop...")
    try:
        sb.wait_until_ready(timeout=600)
    except modal.exception.TimeoutError:
        raise SteamboxError("The desktop didn't come up in 10 minutes. The sandbox is still running: "
                            "see `steambox logs`, then stop it with `steambox down`.") from None
    print("Desktop is up:")
    print_access(sb, password)
    print("Steam starts once saved games are in place (`steambox status`).")
    if not a.restore:
        print("First time: sign in to Steam in the browser, install a game and play. Everything on\n"
              "the disk is saved when the sandbox ends; `steambox up --restore` continues from there.")
    print("Stop with `steambox down`.")
    if S.idle_minutes():
        print(f"After {S.idle_minutes():g} minutes without use it saves everything and stops by itself.")


def cmd_url(a):
    print_access(S.connect())


def cmd_status(a):
    sb = S.connect()
    print(f"(sandbox {sb.object_id})")
    S.run(sb, "bash", "-c", STATUS)


def cmd_games(a):
    sys.exit(S.guest(S.connect(), "games.py", "list")[0])


def cmd_force_proton(a):
    sys.exit(S.guest(S.connect(), "force_proton.sh", *a.appid)[0])


def cmd_snapshot(a):
    image_id = S.snapshot(S.connect())
    print(f"Saved the disk as {image_id}. `steambox up --restore` uses it if the sandbox's end isn't saved.")


def cmd_save_game(a):
    sys.exit(S.guest(S.connect(), "games.py", "save", *([a.appid] if a.appid else []))[0])


def cmd_restart_steam(a):
    S.guest(S.connect(), "steam_start.sh")
    print("Steam restarting (log: `steambox logs steam`).")


def cmd_sh(a):
    sys.exit(S.run(S.connect(), "bash", "-c", a.command)[0])


def cmd_exec(a):
    argv = a.argv[1:] if a.argv[:1] == ["--"] else a.argv
    if not argv:
        sys.exit("usage: steambox exec -- PROG ARGS...")
    sys.exit(S.run(S.connect(), *argv)[0])


def cmd_put(a):
    S.connect().filesystem.copy_from_local(a.local, a.remote)


def cmd_get(a):
    S.connect().filesystem.copy_to_local(a.remote, a.local)


def cmd_screenshot(a):
    sb = S.connect()
    remote = f"{config.RUN_DIR}/screenshot.png"
    code, _ = S.guest(sb, "screenshot.py", remote, str(a.scale))
    if code:
        sys.exit(code)
    sb.filesystem.copy_to_local(remote, a.out)
    print(f"saved {a.out}")


def cmd_logs(a):
    path = LOGS.get(a.service, f"{config.SERVICE_LOG_DIR}/{a.service}.log")
    sys.exit(S.run(S.connect(), "tail", "-n", str(a.lines), path)[0])


def cmd_diag(a):
    S.run(S.connect(), "bash", "-c", DIAG)


def cmd_down(a):
    sb = S.connect()
    if not a.force and S.is_saving(sb):
        raise SteamboxError("A game is still being saved (`steambox logs save-game`). "
                            "Wait for it, or lose that save with `steambox down --force`.")
    print(f"Stopping {sb.object_id} and saving its disk (minutes if a lot is new)...")
    S.teardown(sb, stop_steam=not a.force)


def app_id(text):
    if not text.isdigit():
        raise argparse.ArgumentTypeError("app IDs are numbers: the one in store.steampowered.com/app/<id>")
    return text


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="steambox", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    up = sub.add_parser("up", help="start the sandbox")
    up.add_argument("--restore", action="store_true", help="continue from the last sandbox's disk")
    up.add_argument("--gpu", default=config.GPU, help=f"GPU type (default {config.GPU}; needs NVENC)")
    which = up.add_mutually_exclusive_group()
    which.add_argument("--game", action="append", type=app_id, metavar="APPID",
                       help="unpack this game from the Volume if it isn't on the disk (repeatable)")
    which.add_argument("--no-games", action="store_true", help="don't unpack games from the Volume")
    up.set_defaults(fn=cmd_up)

    for name, fn, help_ in [
        ("url", cmd_url, "print the desktop URL and password"),
        ("status", cmd_status, "show what's running"),
        ("games", cmd_games, "list installed and saved games"),
        ("snapshot", cmd_snapshot, "save the whole disk now"),
        ("restart-steam", cmd_restart_steam, "restart the Steam client"),
        ("diag", cmd_diag, "GPU, X and Vulkan diagnostics"),
    ]:
        sub.add_parser(name, help=help_).set_defaults(fn=fn)

    down = sub.add_parser("down", help="stop the sandbox")
    down.add_argument("--force", action="store_true", help="even while a game is being saved")
    down.set_defaults(fn=cmd_down)

    save = sub.add_parser("save-game", help="save an installed game to the Volume")
    save.add_argument("appid", nargs="?", type=app_id, help="needed if several games are installed")
    save.set_defaults(fn=cmd_save_game)

    force = sub.add_parser("force-proton", help="use GE-Proton for games that have a Linux build")
    force.add_argument("appid", nargs="+", type=app_id)
    force.set_defaults(fn=cmd_force_proton)

    sh = sub.add_parser("sh", help="run a shell command in the sandbox")
    sh.add_argument("command")
    sh.set_defaults(fn=cmd_sh)

    ex = sub.add_parser("exec", help="run a program in the sandbox without a shell")
    ex.add_argument("argv", nargs=argparse.REMAINDER)
    ex.set_defaults(fn=cmd_exec)

    put = sub.add_parser("put", help="copy a local file into the sandbox")
    put.add_argument("local")
    put.add_argument("remote")
    put.set_defaults(fn=cmd_put)

    get = sub.add_parser("get", help="copy a file out of the sandbox")
    get.add_argument("remote")
    get.add_argument("local")
    get.set_defaults(fn=cmd_get)

    shot = sub.add_parser("screenshot", help="capture the desktop as PNG")
    shot.add_argument("out", nargs="?", default="screenshot.png")
    shot.add_argument("--scale", type=int, default=1, help="2 = half size")
    shot.set_defaults(fn=cmd_screenshot)

    logs = sub.add_parser("logs", help="show a log")
    logs.add_argument("service", nargs="?", default="mini_s6", help=f"{', '.join(LOGS)} or an svc-* name")
    logs.add_argument("-n", "--lines", type=int, default=40)
    logs.set_defaults(fn=cmd_logs)

    return p


def main(argv: list[str] | None = None) -> None:
    a = build_parser().parse_args(argv)
    try:
        a.fn(a)
    except SteamboxError as e:
        sys.exit(f"error: {e}")
    except modal.exception.ConflictError as e:
        sys.exit("error: The sandbox has stopped or is shutting down. Saving its disk can take minutes; "
                 f"`steambox up --restore` waits for that and continues from it. ({e})")
    except modal.exception.AuthError as e:
        sys.exit(f"error: Modal rejected the credentials; run `modal setup`. ({e})")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
