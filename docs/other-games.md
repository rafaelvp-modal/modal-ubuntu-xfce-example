# Which games work

Nothing in the setup is tied to one game: Steam starts every Windows game
through `guest/proton_launch.sh`, which adds the gVisor fixes, the display
layer and a virtual desktop the size of the screen.

| Game | Works? |
|---|---|
| 64-bit, Direct3D 9–12 or Vulkan | Yes, through DXVK/vkd3d-proton and `copy_present`. This is most games of the last ten years. |
| Has a Linux build | Use the Windows build: `steambox force-proton APPID`. Linux builds don't get the display layer. |
| OpenGL | Draws, but on the CPU (llvmpipe): fine for simple 2D, too slow for 3D. If the game has a Direct3D or Vulkan option, use it. |
| **32-bit** | **No.** They would hang (see below), so the launcher shows a message and stops. |
| Kernel-level anti-cheat (EasyAntiCheat, BattlEye, ...) | Not expected to work. |

Also check the game on ProtonDB, and its size: the GPU is an A10G (24 GB) by
default, with 8 CPUs and 32 GB of memory.

What was tried: Age of Mythology: Retold (D3D12) runs at 60 fps at 2576x1080. On the general version, HoloCure (2420510)
starts and holds 60 fps with no settings; D3D11, D3D9 and OpenGL were also
checked with small 64-bit test programs. Alan Wake (108710) is 32-bit and
doesn't run.

## Settings for one game

Put variables in the game's launch options in Steam (Properties → General);
they win over the defaults in `guest/proton_launch.sh`:

```
COPY_PRESENT_ASYNC=0 %command%              synchronous present
PROTON_LOG=1 %command%                      log to /tmp/steambox (can grow to 1 GB in minutes)
STEAMBOX_DESKTOP=1280x720 %command%         smaller virtual desktop
```

If a 64-bit game stays at "Installing Game-Specific fixes", GE-Proton's fix for
it is probably running a 32-bit installer, which hangs. `PROTONFIXES_DISABLE=1
%command%` skips the fix; the game may then have the problem it was for.

`steambox logs launch` shows each start of Proton, `steambox logs present` the
frame rate. If `present` stays empty, the game isn't presenting through Vulkan.

## Why 32-bit games don't run

Any 32-bit Windows program hangs, even `syswow64\cmd.exe /c ver`. gVisor can
run 32-bit instructions, but it refuses `modify_ldt` (`EPERM`), and has no
`set_thread_area` either. Wine needs one of them to point the `fs` register at
a 32-bit thread's data, so the first access faults, again and again. A
preloaded shim can't fix that: only the kernel can create the descriptor.

Modal's VM runtime has a real kernel where `modify_ldt` works, but it rejects
GPUs ("GPUs are not supported with the VM runtime", December 2026). If either
changes, 32-bit games are worth another try.

On 27 December 2026 a GPU sandbox did run on a VM with a real kernel (Linux
7.3.4) without asking for it. `guest/shims.sh` checks for that and leaves out
`trapfix`, which kills Wine there. 32-bit games haven't been tried on it, and
the launcher still refuses them.

## What didn't work

Dead ends from the first version. The probes and scripts are in git history,
under `src/modal_ubuntu_xfce_example/experiments` up to commit `d1fbc72`.

- **Plain Wine 11.22 instead of GE-Proton:** Age of Mythology: Retold stops at
  a deliberate illegal instruction. It does the same on a real kernel (a VM
  sandbox), so that is the Wine build, not gVisor. GE-Proton gets past it.
- **The Windows Steam client under GE-Proton's Wine:** `steamwebhelper` recurses
  until its stack overflows. The 64-bit Linux client works.

## Moving from the `aom` version

This version has its own app, Volume (`steambox-games`) and state, so the `aom`
sandbox, its Volume and its snapshot are untouched, and also not used. Sign in
once, install Age of Mythology: Retold (1934680) from Steam, then stop
with `steambox down`, which saves everything. To keep local save games, copy them from
the old prefix first if Steam Cloud doesn't have them.
