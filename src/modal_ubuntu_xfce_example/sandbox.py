"""
Sandbox lifecycle: create, find, run commands in, snapshot and tear down the
Steam sandbox. The CLI (cli.py) is a thin layer over these functions.
"""
import secrets
import sys
import time

import modal
import modal.exception

from . import config, screen
from .errors import SteamboxError
from .images import build_image


def get_app() -> modal.App:
    return modal.App.lookup(config.APP_NAME, create_if_missing=True)


def state() -> modal.Dict:
    """Small persistent store: last snapshot image id and the desktop password."""
    return modal.Dict.from_name(config.STATE_DICT, create_if_missing=True)


def volume() -> modal.Volume:
    return modal.Volume.from_name(config.VOLUME_NAME, create_if_missing=True, version=2)


def idle_minutes() -> float:
    try:
        minutes = float(config.IDLE_MINUTES)
    except ValueError:
        minutes = -1
    if not 0 <= minutes < float("inf"):
        raise SteamboxError(f"STEAMBOX_IDLE_MINUTES must be a number of minutes (0 = never), "
                            f"not {config.IDLE_MINUTES!r}.")
    return minutes


def auto_saved_at() -> float:
    """When an automatic stop last saved Steam to the Volume; 0 if never."""
    try:
        return max((f.mtime for f in volume().listdir("/steam") if f.path.endswith("steam.tar")), default=0)
    except modal.exception.NotFoundError:
        return 0


def newest_steam() -> modal.Image | None:
    """The `steambox snapshot` Image to restore, or None if the Volume has a newer automatic save."""
    s = state()
    image_id, taken = s.get("snapshot_image_id"), s.get("snapshot_time")
    snapshot_at = time.mktime(time.strptime(taken, "%Y-%m-%d %H:%M:%S")) if taken else 0
    saved_at = auto_saved_at()
    if saved_at and (not image_id or saved_at > snapshot_at):
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(saved_at))
        print(f"Restoring Steam as of the automatic stop at {when}")
        return None
    if not image_id:
        raise SteamboxError("No snapshot saved yet: run `steambox snapshot` after setting things up once.")
    return modal.Image.from_id(image_id)


def create(gpu: str = config.GPU, restore: bool = False, games: list[str] | None = None) -> tuple[modal.Sandbox, str]:
    """Start the sandbox. With restore=True, copy the last Steam snapshot in
    (Steam client, login, Proton prefixes) before Steam starts. `games` are the
    app IDs to unpack from the Volume: None for all saved games, [] for none."""
    idle = idle_minutes()
    snapshot = newest_steam() if restore else None
    restore_from = "0" if not restore else "volume" if snapshot is None else "1"

    password = secrets.token_urlsafe(12)
    size, source = screen.resolution()
    print(f"Desktop size: {size} ({source})")
    width, height = size.split("x")
    env: dict[str, str | None] = dict(
        config.SANDBOX_ENV,
        STEAMBOX_RESTORE=restore_from,
        STEAMBOX_RESTORE_GAMES="all" if games is None else " ".join(games),
        STEAMBOX_IDLE_MINUTES=f"{idle:g}",
        STEAMBOX_TIMEOUT_S=str(config.TIMEOUT_S),
        SELKIES_MANUAL_WIDTH=width,  # setting both locks Selkies to manual resolution
        SELKIES_MANUAL_HEIGHT=height,
    )
    try:
        with modal.enable_output():
            sb = modal.Sandbox.create(
                "bash", f"{config.GUEST_DIR}/prepare.sh",
                app=get_app(),
                name=config.SANDBOX_NAME,
                tags=config.TAGS,
                image=build_image(),
                gpu=gpu,
                region=config.REGION,
                cpu=config.CPU,
                memory=config.MEMORY_MB,
                env=env,
                secrets=[modal.Secret.from_dict({"CUSTOM_USER": "player", "PASSWORD": password})],
                volumes={"/data": volume()},
                encrypted_ports=[config.HTTP_PORT],
                timeout=config.TIMEOUT_S,
                readiness_probe=modal.Probe.with_tcp(config.HTTP_PORT),
            )
    except modal.exception.AlreadyExistsError:
        raise SteamboxError("A sandbox is already running: `steambox url` shows it, "
                            "`steambox down` stops it.") from None
    try:
        state()["password"] = password
        if snapshot is not None:
            restore_steam(sb, snapshot)
    except BaseException:  # Ctrl-C too: nobody would know about this sandbox, and it bills until its timeout
        print("Start-up failed; stopping the sandbox.", file=sys.stderr)
        sb.terminate()
        raise
    return sb, password


def connect() -> modal.Sandbox:
    """Find the running sandbox."""
    try:
        return modal.Sandbox.from_name(config.APP_NAME, config.SANDBOX_NAME)
    except modal.exception.NotFoundError:
        pass
    found = list(modal.Sandbox.list(app_id=get_app().app_id, tags=config.TAGS))
    if not found:
        raise SteamboxError("No sandbox is running: start one with `steambox up`.")
    return found[0]


def run(sb: modal.Sandbox, *argv: str, env: dict | None = None, echo: bool = True) -> tuple[int, str]:
    """Run a command (as root) and return (exit code, stdout + stderr). Pass argv
    as a list so nothing goes through an extra layer of shell quoting."""
    p = sb.exec(*argv, env=env)
    out = []
    for line in p.stdout:
        out.append(line)
        if echo:
            print(line, end="", flush=True)
    err = p.stderr.read()
    if err and echo:
        print(err, end="", file=sys.stderr, flush=True)
    return p.wait(), "".join(out) + err


def guest(sb: modal.Sandbox, script: str, *args: str, echo: bool = True) -> tuple[int, str]:
    """Run one of the guest/ scripts (or Python helpers) inside the sandbox."""
    path = f"{config.GUEST_DIR}/{script}"
    interpreter = "python3" if script.endswith(".py") else "bash"
    return run(sb, interpreter, path, *args, echo=echo)


def restore_steam(sb: modal.Sandbox, snapshot: modal.Image) -> None:
    # prepare.sh creates /tmp/steambox/hold-steam first thing; wait for it so we don't
    # clear restore-pending before prepare.sh has set it.
    for _ in range(120):
        if run(sb, "test", "-e", f"{config.RUN_DIR}/hold-steam", echo=False)[0] == 0:
            break
        time.sleep(1)
    else:
        raise SteamboxError("The sandbox started, but prepare.sh didn't.")
    print("Restoring Steam from snapshot...")
    sb.mount_image(config.SNAPSHOT_MOUNT, snapshot)
    code, _ = run(sb, "bash", "-c",
                  f"cp -a {config.SNAPSHOT_MOUNT}/. {config.STEAM_DIR}/ && "
                  f"chown -R 1000:1000 /config/.local && rm -f {config.RUN_DIR}/restore-pending")
    if code != 0:
        print("warning: restore failed; continuing with a fresh Steam install", file=sys.stderr)
        run(sb, "rm", "-f", f"{config.RUN_DIR}/restore-pending", echo=False)


def snapshot(sb: modal.Sandbox) -> str:
    """Save the Steam folder (client, login, config, Proton prefixes) as an Image.
    The games live in /games, outside the folder, so they aren't included.
    The snapshot contains your Steam login: treat it like a credential."""
    guest(sb, "steam_stop.sh")
    try:
        image = sb.snapshot_directory(config.STEAM_DIR, timeout=900)
    finally:
        guest(sb, "steam_start.sh")
    s = state()
    s["snapshot_image_id"] = image.object_id
    s["snapshot_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return image.object_id


def is_saving(sb: modal.Sandbox) -> bool:
    """Whether `steambox save-game` is still writing to the Volume."""
    return run(sb, "pgrep", "-f", "games.py [s]ave-worker", echo=False)[0] == 0


def teardown(sb: modal.Sandbox) -> None:
    try:
        run(sb, "sync", "/data", echo=False)
    except Exception as e:  # best effort
        print(f"volume sync skipped: {e}", file=sys.stderr)
    sb.terminate()
    sb.wait(raise_on_termination=False)  # its name is taken until it's gone, and `up` needs it
