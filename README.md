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
3. Press Play in Steam. The game's first launch creates its Wine prefix; the
   fixed-size virtual desktop applies from the second launch.
4. `uv run aom snapshot` saves the Steam folder (client, login, prefix) as a
   Modal Image. It contains your Steam login, so treat it like a credential.

After that: `uv run aom up --restore`.

Other commands: `aom url`, `aom sh 'CMD'`, `aom exec -- PROG ARGS`,
`aom put/get`, `aom screenshot`, `aom logs [steam|prepare|game|svc-...]`,
`aom diag`, `aom down`. `AOM_GPU=L4 uv run aom up` picks another GPU
(it needs NVENC: not A100/H100/B200).

The desktop has a fixed size (default 2580x1080, 21:9; `AOM_RESOLUTION=WxH
uv run aom up` changes it), and the browser scales the stream to its window
or to fullscreen. The game launches at the desktop size and can't follow a
resize while it runs.

The game comes from the `aom-steam-library` Volume (`/data/aomrt_game.tar`)
and is unpacked to local disk at startup.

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
| `native/reaper64.c` | Steam's `reaper` launcher is 32-bit; gVisor can't run 32-bit binaries |
| `native/copy_present.c` | NVIDIA Vulkan can't create X11 swapchains (no DRI3, no `/dev/dri`); presents via a CPU copy |
| Wine virtual desktop (`guest/aom_launch.sh`) | Selkies' screen modes crash Wine's monitor DPI code |
| GE-Proton on the host | Steam's runtime container needs namespaces |
| `PROTON_NO_FSYNC=1` | No `futex_waitv` |

## Known issues

- Right-click move orders don't move units (the unit acknowledges the order).
- Steam restores its 32-bit `reaper` at every start; `guest/steam_start.sh` swaps it back after login.
