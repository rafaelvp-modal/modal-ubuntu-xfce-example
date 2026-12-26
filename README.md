# Steam games on Modal Sandboxes

Run Steam games in a Modal GPU sandbox with GE-Proton, streamed to your browser
(video and sound) with Selkies. It started as a setup for Age of Mythology:
Retold; the fixes are for the sandbox, not for that game.

Only the real Steam client is used, and nothing touches the games. Every fix
makes the gVisor sandbox behave more like Windows or a normal Linux kernel.

## Usage

```bash
uv run steambox up                # start (prints the desktop URL and password)
uv run steambox status            # unpacking saved games + Steam progress
```

First time:

1. Open the URL and sign in to Steam.
2. Install a game and press Play. GE-Proton is already the default, and games
   need no launch options. The first launch sets up the game's Wine prefix,
   which takes a minute or two.
3. Stop with `uv run steambox down`, or leave it: it stops by itself.

After that: `uv run steambox up --restore` continues from the last sandbox's
disk, with its games, Steam login, prefixes and settings. Which games work:
[docs/other-games.md](docs/other-games.md).

### What is saved

Modal saves the sandbox's whole disk as an Image whenever it ends: `down`, the
automatic stop, the time limit or a crash (an "exit snapshot", a beta feature
of Modal). `up --restore` starts from that Image, so nothing is unpacked: files
are fetched when they're first read, and a game's first loading screens can be
slower for it. Saving takes minutes when a lot of the disk is new; `up --restore`
waits for it. The Image contains your Steam login, so treat it like a credential.
Modal keeps it for 30 days.

Two cases have no exit snapshot: Modal taking the GPU machine away
(preemption), and hardware failure. For those, and after the 30 days, there are
older saves, which `up --restore` falls back to by itself:

- Games on the `steambox-games` Volume, as `/data/games/<appid>.tar` with Steam's
  manifest. Unpacking these takes minutes.
- `steambox snapshot`, which saves the whole disk at once without ending the
  sandbox (it restarts Steam) and doesn't expire.
- The Steam folder on the Volume, from the last automatic stop.

A saved disk has the image it was started from. After a change to `images.py` or
`native/`, the next `up --restore` starts from the new image and copies Steam and
the games over from the saved disk, which takes minutes once.

`up` without `--restore` starts fresh, and later restores continue from that one.
`--game APPID` also unpacks that game from the Volume if it isn't on the disk.

### Automatic save and stop

`guest/idle.py` runs in the sandbox, so this works with your computer asleep:

- Each game is saved to the Volume once it's completely installed or updated,
  while no game is running. By hand: `steambox save-game APPID`.
- After 30 minutes without use, it closes Steam, saves the Steam folder to the
  Volume as `/data/steam/steam.tar` and stops the sandbox. The same happens 15
  minutes before Modal's time limit (`TIMEOUT_S`, 4 hours), even while you play.

In use means: Steam has unfinished downloads (stalled or paused ones too), a game is being saved, the
mouse or keyboard moved in the browser, or a game is running with the desktop
open in a browser. So close the tab when you're done: with a game left running
in an open tab, only the time limit stops the sandbox (a controller can't be
told from nobody playing). With the tab closed, a running game is closed after
the 30 minutes, and progress it hasn't saved is lost. Unfinished downloads
aren't kept.

`STEAMBOX_IDLE_MINUTES=60 uv run steambox up` changes the time and `0` turns all of
this off. `steambox status` shows the countdown, `steambox logs idle` what it did; the log
of the last automatic stop stays on the Volume as `/data/steam/last-shutdown.log`.

Other commands: `steambox url`, `steambox sh 'CMD'`, `steambox exec -- PROG ARGS`,
`steambox put/get`, `steambox screenshot`, `steambox logs [steam|prepare|save-game|idle|launch|present|svc-...]`,
`steambox diag`, `steambox down`. `STEAMBOX_GPU=L4 uv run steambox up` picks another GPU
(it needs NVENC: not A100/H100/B200).

Every click and frame makes a round trip to the sandbox, so it runs in Modal's
`eu` region by default. Pick the region nearest you with `STEAMBOX_REGION=us-east
uv run steambox up` (or `uk`, `us`, ...), or `STEAMBOX_REGION=any` to let Modal choose:
cheaper and more GPUs to pick from, but possibly on another continent.

The stream is set up for a game rather than a desktop (`config.py`): Selkies'
Turbo mode, constant bitrate starting at 20 Mbps, full-resolution colour
(4:4:4), and at most ~0.5 s of frames queued for a slow connection. The browser
sidebar can still change bitrate and mode.

`steambox logs present` shows how fast the game draws, one line a second:

```
17:42:03 2584x1080 fps 41.3 | game avg 24.2 max 32.2 ms | present avg 0.0 max 0.0 ms (gpu wait 8.3, copy 1.8, x 2.0) | latency avg 12.1 max 13.4 ms, shown 42, dropped 0 [async fifo]
```

`game` is the time the game spends on each frame itself (simulation and
rendering commands); `present` is the time `copy_present` holds the game's
thread. Then, per frame shown: waiting for the GPU to finish the frame and
copy it to CPU memory (`gpu wait`), copying it into the X image (`copy`), and
handing it to the X server (`x`); `latency` runs from the game's present to
the frame on screen. If fps drops and `game` grows, the game itself is the
limit; if `latency` (or, when synchronous, `present`) grows, the display path
is.

The present is asynchronous (`[async fifo]`): it only queues the copy, and a
worker thread waits for the GPU and hands the frame to X, so `present` is about
0 ms and the game's CPU work overlaps the GPU. `latency` is the time a frame
takes to reach the screen, including any wait in the queue; it stays around
12 ms in game. With the game's FIFO mode every frame is shown; MAILBOX skips
stale ones (`dropped`), and `COPY_PRESENT_MODE=fifo|mailbox` overrides the
game's choice. `COPY_PRESENT_ASYNC=0` (in the game's launch options:
`COPY_PRESENT_ASYNC=0 %command%`) goes back to
the synchronous present (`[sync]`), where the game's thread waits for every
frame to be shown. See [docs/display-layer.md](docs/display-layer.md).

`steambox up` sizes the desktop to the screen you run it on: the screen's shape at
1080 lines, e.g. 1728x1080 on a 16" MacBook Pro or 2576x1080 on a 3440x1440
ultrawide. With several screens it uses the one with the active window. This
works on macOS; elsewhere the size is 1920x1080. `STEAMBOX_RESOLUTION=WxH uv run steambox
up` sets it yourself. The size then stays fixed: the browser scales the stream
to its window or to fullscreen, but the game launches at the desktop size and
can't follow a resize while it runs. After moving to another screen, run
`steambox down` and `steambox up --restore` again.

`STEAMBOX_VOLUME` picks another Volume. `steambox down` refuses to stop while a
game is still being saved to the Volume; `--force` stops anyway, without closing
Steam first.

Controllers go through the browser: pair one with your computer, click into the
stream and press a button. Whatever its make, games see an Xbox 360 controller.

On a Mac, right-click needs a secondary click turned on in macOS (Magic Mouse:
System Settings → Mouse → Secondary click → Click Right Side). Otherwise the
browser sends a left-click.

## Layout

```
src/modal_ubuntu_xfce_example/
  config.py     app, GPU, Volume, paths
  images.py     the image: linuxserver/steam + GE-Proton + Linux Steam + shims
  sandbox.py    create / connect / run / restore / snapshot / teardown
  cli.py        the `steambox` command
  screen.py     picks the desktop size from your screen
  errors.py     errors shown as one line instead of a traceback
  native/       C sources built into the image
  guest/        scripts and helpers that run inside the sandbox
```

## What works around what

| Piece | gVisor / environment gap |
|---|---|
| `guest/mini_s6.py` | s6-overlay's `/init` must be PID 1, which it can't be in a sandbox |
| `native/trapfix.c` | Signal frames report trap number and error code as 0; no syscall user dispatch (emulated with seccomp) |
| `native/pipefix.c` | Packet-mode pipes (`pipe2(O_DIRECT)`) are rejected |
| `native/reaper64.c` | Steam's `reaper` launcher is 32-bit; gVisor can't run 32-bit binaries. Steam restores its own at every start, so `guest/steam_start.sh` swaps it back after login |
| `native/copy_present.c` | NVIDIA Vulkan can't create X11 swapchains (no DRI3, no `/dev/dri`); presents via a CPU copy |
| Wine virtual desktop (`guest/proton_launch.sh`) | Selkies' screen modes crash Wine's monitor DPI code; the desktop is sized to the screen at each launch |
| Fixed desktop size (`screen.py`) | A running game can't follow a screen resize, and live resizes upset Wine |
| `guest/proton_launch.sh` in Proton's `toolmanifest.vdf` | Every game needs the shims and settings below, without per-game launch options |
| `trapfix` etc. for all of Steam (`guest/steam_start.sh`) | Steam runs Proton itself (prefix setup, install scripts), outside the game's launch options |
| Install-script watchdog (`guest/script_watchdog.sh`) | Steam's `SteamService.exe /installscript` spins forever and blocks Play, and redistributable installers (vcredist, DirectX) are 32-bit and hang; both are ended and the game launches |
| GE-Proton on the host | Steam's runtime container needs namespaces |
| Selkies input libraries for Steam (`guest/steam_start.sh`), `libsdl2` | No `/dev/uinput` or `/sys/class/input`, so controllers only exist through Selkies' preloaded libraries, and Wine finds them only through SDL |
| `PROTON_NO_FSYNC=1` | No `futex_waitv` |

## Development

```bash
uv run ruff check
uv run mypy
uv run shellcheck src/modal_ubuntu_xfce_example/guest/*.sh
uv run pytest
```

CI runs these and compiles `native/` on every pull request. They don't start a
sandbox, so after changing the image or a guest script, try it for real next to
your own setup: `STEAMBOX_NAME=test uv run steambox up` uses its own sandbox,
Volume and snapshot. Set the same `STEAMBOX_NAME` for the other commands,
`down` included.

The base image and GE-Proton are pinned in `images.py`. Steam isn't: Valve only
serves the current client, whose packages are checked against its manifest.

## Known issues

Age of Mythology: Retold:

- Frame rate still drops in big battles, and there are occasional short
  hitches. The present no longer holds the game's thread, so in those scenes
  `game` is the limit (the game's own work and its D3D12 translation), not the
  frame copy. Over a 50-minute session the median was 42 fps, and the display
  path stayed at about 12 ms per frame. See
  [docs/display-layer.md](docs/display-layer.md).
- Setting shadow detail 4 and anti-aliasing 2 together ("mythical") can hang
  the game when the settings are applied. Raise them one at a time.
