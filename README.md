# Age of Mythology: Retold on Modal Sandboxes

Run Age of Mythology: Retold (Steam app 1934680) in a Modal GPU sandbox with
GE-Proton, streamed to your browser (video and sound) with Selkies.

Only the real Steam client is used, and nothing touches the game. Every fix
makes the gVisor sandbox behave more like Windows or a normal Linux kernel.

## Usage

```bash
uv run aom up                # start (prints the desktop URL and password)
uv run aom status            # game unpack + Steam progress
```

First time:

1. Open the URL and sign in to Steam.
2. `uv run aom setup` maps the game to GE-Proton and sets its launch options.
3. Press Play in Steam. Before the first launch Steam sets up the game's Wine
   prefix, which takes a minute or two.
4. `uv run aom snapshot` saves the Steam folder (client, login, prefix) as a
   Modal Image. It contains your Steam login, so treat it like a credential.
   Take it after the game has launched once, so it includes the prefix.

After that: `uv run aom up --restore`.

Other commands: `aom url`, `aom sh 'CMD'`, `aom exec -- PROG ARGS`,
`aom put/get`, `aom screenshot`, `aom logs [steam|prepare|save-game|game|present|svc-...]`,
`aom diag`, `aom down`. `AOM_GPU=L4 uv run aom up` picks another GPU
(it needs NVENC: not A100/H100/B200).

Every click and frame makes a round trip to the sandbox, so it runs in Modal's
`eu` region by default. Pick the region nearest you with `AOM_REGION=us-east
uv run aom up` (or `uk`, `us`, ...), or `AOM_REGION=any` to let Modal choose:
cheaper and more GPUs to pick from, but possibly on another continent.

The stream is set up for a game rather than a desktop (`config.py`): Selkies'
Turbo mode, constant bitrate starting at 20 Mbps, full-resolution colour
(4:4:4), and at most ~0.5 s of frames queued for a slow connection. The browser
sidebar can still change bitrate and mode.

`aom logs present` shows how fast the game draws, one line a second:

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
game's choice. `COPY_PRESENT_ASYNC=0` (in `guest/aom_launch.sh`) goes back to
the synchronous present (`[sync]`), where the game's thread waits for every
frame to be shown. See [docs/display-layer.md](docs/display-layer.md).

The desktop has a fixed size (default 2580x1080, 21:9; `AOM_RESOLUTION=WxH
uv run aom up` changes it), and the browser scales the stream to its window
or to fullscreen. The game launches at the desktop size and can't follow a
resize while it runs.

The game comes from the `aom-steam-library` Volume (`/data/aomrt_game.tar`)
and is unpacked to local disk at startup, with Steam's manifest for that build
(`/data/appmanifest_1934680.acf`) so Steam knows what's installed. Game updates
land on local disk only: after Steam updates the game, quit it and run
`uv run aom save-game` to write the game and its manifest back to the Volume.

On a Mac, right-click needs a secondary click turned on in macOS (Magic Mouse:
System Settings → Mouse → Secondary click → Click Right Side). Otherwise the
browser sends a left-click.

## Layout

```
src/modal_ubuntu_xfce_example/
  config.py     app, GPU, Volume, paths
  images.py     the image: linuxserver/steam + GE-Proton + Linux Steam + shims
  sandbox.py    create / connect / run / restore / snapshot / teardown
  cli.py        the `aom` command
  native/       C sources built into the image
  guest/        scripts and helpers that run inside the sandbox
  examples/     earlier stages: plain noVNC desktop, GPU check
  experiments/  probes and dead ends, kept for the record
```

## What works around what

| Piece | gVisor / environment gap |
|---|---|
| `guest/mini_s6.py` | s6-overlay's `/init` must be PID 1, which it can't be in a sandbox |
| `native/trapfix.c` | Signal frames report trap number and error code as 0; no syscall user dispatch (emulated with seccomp) |
| `native/pipefix.c` | Packet-mode pipes (`pipe2(O_DIRECT)`) are rejected |
| `native/reaper64.c` | Steam's `reaper` launcher is 32-bit; gVisor can't run 32-bit binaries. Steam restores its own at every start, so `guest/steam_start.sh` swaps it back after login |
| `native/copy_present.c` | NVIDIA Vulkan can't create X11 swapchains (no DRI3, no `/dev/dri`); presents via a CPU copy |
| Wine virtual desktop (`guest/aom_launch.sh`) | Selkies' screen modes crash Wine's monitor DPI code; the desktop is sized to the screen at each launch |
| Fixed desktop size (`config.py`) | A running game can't follow a screen resize, and live resizes upset Wine |
| `trapfix` etc. for all of Steam (`guest/steam_start.sh`) | Steam runs Proton itself (prefix setup, install scripts), outside the game's launch options |
| Install-script watchdog (`guest/steam_start.sh`) | Steam's `SteamService.exe /installscript` spins forever and blocks Play; it only registers a URL handler, firewall rules and Xbox-invite keys, so it's ended and the game launches |
| GE-Proton on the host | Steam's runtime container needs namespaces |
| `PROTON_NO_FSYNC=1` | No `futex_waitv` |

## Known issues

- Frame rate still drops in big battles, and there are occasional short
  hitches. The present no longer holds the game's thread, so in those scenes
  `game` is the limit (the game's own work and its D3D12 translation), not the
  frame copy. Over a 50-minute session the median was 42 fps, and the display
  path stayed at about 12 ms per frame. See
  [docs/display-layer.md](docs/display-layer.md).
- Setting shadow detail 4 and anti-aliasing 2 together ("mythical") can hang
  the game when the settings are applied. Raise them one at a time.
