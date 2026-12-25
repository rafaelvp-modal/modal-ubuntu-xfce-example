# The display layer: a pipelined present

The game draws through Vulkan, but the sandbox has no display GPU path: no
`/dev/dri`, no DRI3, no NvFBC. `native/copy_present.c` is a Vulkan layer that
gives the game a swapchain of its own and shows each frame by copying it to
the CPU and putting it into the X window with MIT-SHM. Selkies then captures
the window and encodes it with NVENC.

With a synchronous present it held 60 fps in most of the game, but big
battles dropped to about 42 fps. The timing log (`steambox logs present`) showed
why, and the pipelined present below is the fix.

## Status

Steps 1, 2, 3 and 5 below are implemented and on by default
(`COPY_PRESENT_ASYNC=0` in `guest/proton_launch.sh` restores the synchronous
present). The swapchain's present mode is honoured too: FIFO shows every
frame; MAILBOX/IMMEDIATE skip stale ones. Tested with `vkcube` at 2584x1080 on
the A10G:

| mode | presents/s | present (game thread) | latency |
| --- | --- | --- | --- |
| sync | ~330 | 2.9 ms | 2.9 ms |
| async FIFO | ~460 | ~0.0 ms | ~6.5 ms (queue full: vkcube outruns the display) |
| async MAILBOX | ~1100 (≈280 shown) | ~0.0 ms | ~4.3 ms |

Swapchain recreation retires the old swapchain and stops its worker cleanly.

In the game (async FIFO, a 50-minute session of normal play and big battles,
about 3,000 one-second samples):

| | sync (battle, before) | async (whole session) |
| --- | --- | --- |
| present on the game thread | 12.4 ms | ~0.0 ms |
| display work per frame | 8.6 + 1.7 + 2.1 ms on the game thread | 8.3 + 1.6 + 1.9 ms on the worker |
| latency to screen | 12.4 ms | 11.8 ms average, 0 frames dropped |
| fps | 38–42 | median 42; 29% of seconds ≥ 50, 13% ≥ 58 |

It played noticeably better. The remaining slow seconds (about 13% below
30 fps) have `game` at 33–40 ms while the display side stays at 12 ms, so
the game's own frame work is now the limit, not the copy. The two runs were
different scenes, so this is not a same-scene before/after. Occasional
single-frame hitches of 50–270 ms look like shader compiles or loading.
Step 4, zero-copy, comes next; it saves the ~1.6 ms copy on the worker.

## What the log shows

Before the change, a heavy battle scene at 2584x1080 on an A10G:

```
fps 38.0 | game avg 14.0 max 64.6 ms | present avg 12.4 max 13.8 ms (gpu wait 8.6, copy 1.7, x 2.1)
```

- **game**: time between presents spent in the game's own code (CPU work, and
  recording and submitting GPU work).
- **present**: time the game thread spends inside `vkQueuePresentKHR`, in our
  layer. It breaks down into:
  - **gpu wait**: waiting on a fence until the GPU has finished the frame and
    our image-to-buffer copy;
  - **copy**: `memcpy` from the staging buffer into the X shared-memory image;
  - **x**: `XShmPutImage` + `XSync`.

The synchronous present (now `COPY_PRESENT_ASYNC=0`) does it all inline. The
game thread submits the copy, blocks until the GPU is done, copies the pixels,
and waits for the X server. Only then does it return to the game. In a busy scene that adds about 12 ms
of game-thread time to every frame. The CPU and GPU then take turns working
instead of overlapping: about 14 ms of game + 12 ms of present ≈ 26 ms, or
roughly 38–42 fps.

For comparison, `vkcube` at the same size spends only 2.8 ms per present
(gpu wait 0.7, copy 1.1, x 1.1). The display path itself is cheap. What costs
time in battles is the synchronous wait for the game's own GPU work.

## The change

1. **Return from present immediately.** Give each swapchain image its own
   fence. `QueuePresentKHR` submits the copy, signalled on that image's
   fence, and hands the image index to a worker thread. The game goes on to
   record the next frame while the GPU is still finishing this one.
2. **Move the CPU side to a worker thread.** The worker waits on the fence,
   copies the pixels and does `XShmPutImage`/`XSync`. It uses its own X
   connection, or `XInitThreads` with a lock.
3. **Make acquire honest.** `AcquireNextImageKHR` currently round-robins
   without waiting. It must return only an image the worker has finished
   with, signalling the game's semaphore/fence when that happens. Otherwise
   the game could overwrite an image that is still being copied. With the
   game's usual 2–3 images this allows at most one frame in flight, so
   latency grows by at most one frame, and only when the CPU and GPU really
   are overlapping.
4. **Drop the extra memcpy (zero-copy).** Import the MIT-SHM segment into
   Vulkan with `VK_EXT_external_memory_host`, so that
   `vkCmdCopyImageToBuffer` writes straight into the memory the X server
   reads. That removes the `copy` step, about 1.6 ms per frame. It needs two
   shm images, so the GPU never writes the one X is reading, and the segment
   must meet the driver's import alignment.
5. **Retire old swapchains.** Once presents are asynchronous, an old
   swapchain can still have a copy in flight when the game recreates it. That
   happens on resize and, as it turned out, when graphics settings are
   applied. `CreateSwapchainKHR` must drain the old one's worker before
   freeing it. The comment there ("No retire step needed: presents are
   synchronous") stops being true.

## What to expect

On the game thread, present should fall from about 12 ms to under 1 ms in
busy scenes. Each frame then costs roughly the larger of the CPU and GPU
time, instead of their sum. The log puts the game's CPU time at around
12–14 ms, so heavy battles should reach about **55–60 fps**, up from about
42. Quiet scenes already run at 60 and will stay there.

How to check: the same `present.log` line before and after. Look at a quiet
menu (`vkcube` works too) and a big battle. `game` should stay about the
same, `present` should drop to around 1 ms, and `fps` should rise.

## Related: the "mythical" settings hang

Raising shadow detail to 4 and anti-aliasing to 2 together froze the game
right as it applied the settings: presents stopped, and every thread slept
with the GPU idle. Which of the two settings causes it is still unknown. If it
is anti-aliasing, the likely trigger is the game recreating its swapchain
while our layer still holds the old one. Step 5 has to get that path right
anyway, so test it there: change settings mid-game with
`COPY_PRESENT_DEBUG=1`.

## Why it's worth showing

A Windows D3D12 game, running through Proton and vkd3d-proton on a datacenter
GPU with no display, inside a gVisor sandbox. It is streamed to a browser at
60 fps, and the whole display path is one small Vulkan layer we own. The
timing log makes each change measurable, so the before/after story writes
itself.
