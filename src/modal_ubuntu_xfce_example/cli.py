"""
aom: run Age of Mythology: Retold in a Modal GPU sandbox, streamed to the browser.

  aom up [--restore] [--gpu L4]   start the sandbox (prints URL and password)
  aom url                         print the desktop URL and password again
  aom status                      what's running, game unpack and Steam progress
  aom setup                       after the first Steam sign-in: map the game to GE-Proton
  aom snapshot                    save Steam (client, login, prefix) for `aom up --restore`
  aom restart-steam               restart the Steam client
  aom sh 'CMD'                    run a shell command in the sandbox (as root)
  aom exec -- PROG ARGS...        run a program without a shell
  aom put LOCAL REMOTE            copy a file into the sandbox
  aom get REMOTE LOCAL            copy a file out of the sandbox
  aom screenshot [OUT.png]        capture the desktop
  aom logs [SERVICE]              service logs (mini_s6, svc-selkies, steam, prepare...)
  aom diag                        GPU, X and Vulkan diagnostics
  aom down                        flush the Volume and stop the sandbox
"""
import argparse
import sys

from . import config
from . import sandbox as S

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
ps -eo pid,pcpu,etime,args | grep -E "[s]teamrt64/steam |[A]oMRT_s|[B]attleServer|[p]roton " | cut -c1-110
echo; echo "===== prepare (game unpack) ====="; tail -5 /tmp/aom/prepare.log 2>/dev/null
[ -e /tmp/aom/hold-steam ] && echo "(Steam is waiting for prepare to finish)"
echo; echo "===== Steam connection ====="; tail -2 {config.STEAM_DIR}/logs/connection_log.txt 2>/dev/null | cut -c1-120
echo; echo "===== reaper ====="; file {config.STEAM_DIR}/steamrt64/reaper 2>/dev/null | cut -d, -f1
"""

LOGS = {
    "steam": "/tmp/aom/steam.log",
    "prepare": "/tmp/aom/prepare.log",
    "save-game": "/tmp/aom/save-game.log",
    "present": "/tmp/aom/present.log",  # copy_present: game fps and per-frame timings
    "steam-console": f"{config.STEAM_DIR}/logs/console-linux.txt",
    "game": f"{config.STEAM_DIR}/steamapps/compatdata/1934680/pfx/drive_c/users/steamuser/Games/"
            "Age of Mythology Retold/temp/Logs/MythLog.txt",
}


def print_access(sb, password=None):
    password = password or S.state().get("password", "(unknown)")
    print(f"\n  {sb.tunnels()[config.HTTP_PORT].url}\n  user: player   password: {password}\n")


def cmd_up(a):
    print(f"Starting {a.gpu} sandbox{' from snapshot' if a.restore else ''} (first run builds a large image)...")
    sb, password = S.create(gpu=a.gpu, restore=a.restore)
    print(f"Sandbox {sb.object_id}; waiting for the desktop...")
    sb.wait_until_ready(timeout=600)
    print("Desktop is up:")
    print_access(sb, password)
    print("The game unpacks from the Volume in the background (`aom status`); Steam starts after that.")
    if not a.restore:
        print("First time: sign in to Steam in the browser, then run `aom setup`, then `aom snapshot`.")
    print("Stop with `aom down` (it also stops by itself after the timeout).")


def cmd_url(a):
    print_access(S.connect())


def cmd_status(a):
    sb = S.connect()
    print(f"(sandbox {sb.object_id})")
    S.run(sb, "bash", "-c", STATUS)


def cmd_setup(a):
    sys.exit(S.guest(S.connect(), "game_setup.sh")[0])


def cmd_snapshot(a):
    image_id = S.snapshot(S.connect())
    print(f"Saved Steam snapshot {image_id}. Next time: `aom up --restore`.")


def cmd_save_game(a):
    sys.exit(S.guest(S.connect(), "save_game.sh")[0])


def cmd_restart_steam(a):
    S.guest(S.connect(), "steam_start.sh")
    print("Steam restarting (log: `aom logs steam`).")


def cmd_sh(a):
    sys.exit(S.run(S.connect(), "bash", "-c", a.command)[0])


def cmd_exec(a):
    argv = a.argv[1:] if a.argv[:1] == ["--"] else a.argv
    if not argv:
        sys.exit("usage: aom exec -- PROG ARGS...")
    sys.exit(S.run(S.connect(), *argv)[0])


def cmd_put(a):
    S.connect().filesystem.copy_from_local(a.local, a.remote)


def cmd_get(a):
    S.connect().filesystem.copy_to_local(a.remote, a.local)


def cmd_screenshot(a):
    sb = S.connect()
    remote = "/tmp/aom/screenshot.png"
    code, _ = S.guest(sb, "screenshot.py", remote, str(a.scale))
    if code == 0:
        sb.filesystem.copy_to_local(remote, a.out)
        print(f"saved {a.out}")


def cmd_logs(a):
    path = LOGS.get(a.service, f"/tmp/svc/{a.service}.log")
    S.run(S.connect(), "tail", "-n", str(a.lines), path)


def cmd_diag(a):
    S.run(S.connect(), "bash", "-c", DIAG)


def cmd_down(a):
    sb = S.connect()
    print(f"Stopping {sb.object_id}...")
    S.teardown(sb)


def main(argv=None):
    p = argparse.ArgumentParser(prog="aom", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    up = sub.add_parser("up", help="start the sandbox")
    up.add_argument("--restore", action="store_true", help="restore Steam from the last snapshot")
    up.add_argument("--gpu", default=config.GPU, help=f"GPU type (default {config.GPU}; needs NVENC)")
    up.set_defaults(fn=cmd_up)

    for name, fn, help_ in [
        ("url", cmd_url, "print the desktop URL and password"),
        ("status", cmd_status, "show what's running"),
        ("setup", cmd_setup, "map the game to GE-Proton (after the first sign-in)"),
        ("snapshot", cmd_snapshot, "save the Steam folder for --restore"),
        ("save-game", cmd_save_game, "write the updated game and its manifest back to the Volume"),
        ("restart-steam", cmd_restart_steam, "restart the Steam client"),
        ("diag", cmd_diag, "GPU, X and Vulkan diagnostics"),
        ("down", cmd_down, "stop the sandbox"),
    ]:
        sub.add_parser(name, help=help_).set_defaults(fn=fn)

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

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
