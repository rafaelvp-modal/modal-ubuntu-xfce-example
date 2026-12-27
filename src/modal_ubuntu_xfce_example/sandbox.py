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
from .images import add_guest, build_image, image_version

ALREADY_RUNNING = "A sandbox is already running: `steambox url` shows it, `steambox down` stops it."


def get_app() -> modal.App:
    return modal.App.lookup(config.APP_NAME, create_if_missing=True)


def state() -> modal.Dict:
    """Small persistent store: the last sandbox, the saved disk and the desktop password."""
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


def exit_snapshot(sandbox_id: str) -> modal.Image | None:
    """The disk of a sandbox that ended, which Modal saves on any exit; None if there isn't one."""
    try:
        sb = modal.Sandbox.from_id(sandbox_id)
        if sb.poll() is None:
            try:
                run(sb, "true", echo=False)
            except modal.exception.Error:
                pass  # shutting down
            else:
                raise SteamboxError(ALREADY_RUNNING)
        try:
            return sb._experimental_get_exit_snapshot(timeout=0)
        except modal.exception.TimeoutError:
            print("Waiting for the last sandbox's disk to be saved...")
            return sb._experimental_get_exit_snapshot(timeout=config.SNAPSHOT_TIMEOUT_S)
    except modal.exception.Error as e:
        print(f"The last sandbox's disk wasn't saved ({type(e).__name__}).", file=sys.stderr)
        return None


def saved_disk() -> tuple[dict | None, bool]:
    """The disk to continue from, {"id", "version", "taken"}, and whether it's
    the last sandbox's. None: use the older saves of Steam and the games."""
    s = state()
    last = s.get("last_sandbox")
    if last:
        image = exit_snapshot(last["id"])
        if image is not None:
            disk = {"id": image.object_id, "version": last["version"], "taken": time.time()}
            s["disk"] = disk
            return disk, True
    disk = s.get("disk")
    if disk and disk["taken"] > auto_saved_at():
        return disk, False
    return None, False


def newest_steam() -> modal.Image | None:
    """Without a saved disk: the Steam folder Image from an older version's
    `steambox snapshot`, or None if the Volume has a newer save."""
    s = state()
    image_id, taken = s.get("snapshot_image_id"), s.get("snapshot_time")
    snapshot_at = time.mktime(time.strptime(taken, "%Y-%m-%d %H:%M:%S")) if taken else 0
    saved_at = auto_saved_at()
    if saved_at and (not image_id or saved_at > snapshot_at):
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(saved_at))
        print(f"Restoring Steam as of the automatic stop at {when}")
        return None
    if not image_id:
        raise SteamboxError("Nothing saved yet: run `steambox up` without --restore and set things up once.")
    return modal.Image.from_id(image_id)


def create(gpu: str = config.GPU, restore: bool = False, games: list[str] | None = None) -> tuple[modal.Sandbox, str]:
    """Start the sandbox. With restore=True, continue from the last one's disk;
    if that wasn't saved, from the saves on the Volume. `games` are the app IDs
    to unpack from the Volume if they aren't on the disk: None for all saved
    games (none if the disk is the last sandbox's: what's missing was
    uninstalled), [] for none."""
    try:
        return start(gpu, restore, games)
    except modal.exception.NotFoundError:
        if not restore or not state().get("disk"):
            raise
        print("The saved disk has expired; using older saves.", file=sys.stderr)
        state().pop("disk")
        return start(gpu, restore, games)


def start(gpu: str, restore: bool, games: list[str] | None) -> tuple[modal.Sandbox, str]:
    idle = idle_minutes()
    image = build_image()
    restore_from, snapshot, old_disk = "0", None, None
    if restore:
        disk, is_last = saved_disk()
        if disk is None:
            snapshot = newest_steam()
            restore_from = "volume" if snapshot is None else "1"
        else:
            if is_last and games is None:
                games = []
            saved = modal.Image.from_id(disk["id"])
            if disk["version"] == image_version():
                restore_from, image = "disk", add_guest(saved)
            else:  # its system files are outdated: take only Steam and the games from it
                restore_from, old_disk = "1", saved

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
                image=image,
                gpu=gpu,
                region=config.REGION,
                cpu=config.CPU,
                memory=config.MEMORY_MB,
                env=env,
                secrets=[modal.Secret.from_dict({"CUSTOM_USER": "player", "PASSWORD": password})],
                volumes={"/data": volume()},
                encrypted_ports=[config.HTTP_PORT],
                timeout=config.TIMEOUT_S,
                # Modal saves the disk however the sandbox ends (beta); see exit_snapshot().
                experimental_options={"enable_exit_snapshot": True},
                readiness_probe=modal.Probe.with_tcp(config.HTTP_PORT),
            )
    except modal.exception.AlreadyExistsError:
        connect()  # says so if it's shutting down
        raise SteamboxError(ALREADY_RUNNING) from None
    try:
        state()["password"] = password
        if snapshot is not None:
            restore_steam(sb, snapshot)
        if old_disk is not None:
            copy_old_disk(sb, old_disk)
        state()["last_sandbox"] = {"id": sb.object_id, "version": image_version()}
    except BaseException:  # Ctrl-C too: nobody would know about this sandbox, and it bills until its timeout
        print("Start-up failed; stopping the sandbox.", file=sys.stderr)
        sb.terminate()
        raise
    return sb, password


def connect() -> modal.Sandbox:
    """Find the running sandbox. Raises ConflictError if it's shutting down: it
    keeps its name until its disk is saved."""
    try:
        sb = modal.Sandbox.from_name(config.APP_NAME, config.SANDBOX_NAME)
        sb.exec("true")  # fails if it's shutting down; tunnels and file copies don't say so
        return sb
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


def wait_for_prepare(sb: modal.Sandbox) -> None:
    # prepare.sh creates /tmp/steambox/hold-steam first thing; wait for it so we don't
    # clear restore-pending before prepare.sh has set it.
    for _ in range(120):
        if run(sb, "test", "-e", f"{config.RUN_DIR}/hold-steam", echo=False)[0] == 0:
            return
        time.sleep(1)
    raise SteamboxError("The sandbox started, but prepare.sh didn't.")


def restore_steam(sb: modal.Sandbox, snapshot: modal.Image) -> None:
    wait_for_prepare(sb)
    print("Restoring Steam from snapshot...")
    sb.mount_image(config.SNAPSHOT_MOUNT, snapshot)
    code, _ = run(sb, "bash", "-c",
                  f"cp -a {config.SNAPSHOT_MOUNT}/. {config.STEAM_DIR}/ && "
                  f"chown -R 1000:1000 /config/.local && rm -f {config.RUN_DIR}/restore-pending")
    if code != 0:
        print("warning: restore failed; continuing with a fresh Steam install", file=sys.stderr)
        run(sb, "rm", "-f", f"{config.RUN_DIR}/restore-pending", echo=False)


def copy_old_disk(sb: modal.Sandbox, disk: modal.Image) -> None:
    wait_for_prepare(sb)
    print("The sandbox image changed: copying Steam and the games from the saved disk. "
          "This takes minutes, but only this once...")
    sb.mount_image(config.SNAPSHOT_MOUNT, disk)
    if guest(sb, "copy_disk.sh", config.SNAPSHOT_MOUNT)[0] != 0:  # the saved disk is still intact
        raise SteamboxError("Copying from the saved disk failed.")
    sb.unmount_image(config.SNAPSHOT_MOUNT)
    run(sb, "rm", "-f", f"{config.RUN_DIR}/restore-pending", echo=False)


def saves_its_disk(sb: modal.Sandbox) -> bool:
    """False for sandboxes started by versions without exit snapshots."""
    return (state().get("last_sandbox") or {}).get("id") == sb.object_id


def snapshot(sb: modal.Sandbox) -> str:
    """Save the whole disk now, without stopping the sandbox: a fallback for when
    its end isn't saved. Contains your Steam login: treat it like a credential."""
    version = state()["last_sandbox"]["version"] if saves_its_disk(sb) else "unknown"
    guest(sb, "steam_stop.sh")
    try:
        image = sb.snapshot_filesystem(timeout=config.SNAPSHOT_TIMEOUT_S, ttl=None)
    finally:
        guest(sb, "steam_start.sh")
    state()["disk"] = {"id": image.object_id, "version": version, "taken": time.time()}
    return image.object_id


def is_saving(sb: modal.Sandbox) -> bool:
    """Whether `steambox save-game` is still writing to the Volume."""
    return run(sb, "pgrep", "-f", "games.py [s]ave-worker", echo=False)[0] == 0


def teardown(sb: modal.Sandbox, stop_steam: bool = True) -> None:
    if stop_steam and not saves_its_disk(sb):
        snapshot(sb)  # if this fails, don't stop: Steam's changes would be lost
    try:
        if stop_steam:  # so its files are complete on the saved disk
            guest(sb, "steam_stop.sh")
        run(sb, "sync", "/data", echo=False)
    except Exception as e:  # best effort
        print(f"clean shutdown skipped: {e}", file=sys.stderr)
    sb.terminate()
    sb.wait(raise_on_termination=False)  # its name is taken until it's gone, and `up` needs it
