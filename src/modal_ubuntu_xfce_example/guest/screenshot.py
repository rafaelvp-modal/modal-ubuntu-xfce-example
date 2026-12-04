#!/usr/bin/env python3
"""
Screenshot the X display as a PNG, without ImageMagick or PIL.

Usage:  python3 screenshot.py OUT.png [SCALE]     (SCALE 1 = full size, 2 = half)
Reads `xwd -root` output and decodes it using the header's bits per pixel and
byte order: the Selkies X server returns 24 bpp here, not 32.
"""
import os
import struct
import subprocess
import sys
import zlib


def main():
    out = sys.argv[1]
    step = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    env = dict(os.environ, DISPLAY=os.environ.get("DISPLAY", ":1"))
    d = subprocess.run(["xwd", "-root", "-silent"], env=env, check=True, capture_output=True).stdout
    f = struct.unpack(">25I", d[:100])
    header_size, w, h, byte_order, bpp, bpl, ncolors = f[0], f[4], f[5], f[7], f[11], f[12], f[19]
    px = d[header_size + ncolors * 12:]
    bytes_pp = bpp // 8
    if bytes_pp not in (3, 4):
        sys.exit(f"unsupported bits per pixel: {bpp}")

    W, H = w // step, h // step
    raw = bytearray()
    for y in range(H):
        raw.append(0)  # PNG filter: none
        row = (y * step) * bpl
        for x in range(W):
            i = row + x * step * bytes_pp
            p = px[i:i + bytes_pp]
            if byte_order == 1:  # MSBFirst: X,R,G,B -> reverse to B,G,R,X
                p = p[::-1]
            raw += bytes((p[2], p[1], p[0]))

    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))
    with open(out, "wb") as fh:
        fh.write(png)
    print(f"{out}: {W}x{H} (source {w}x{h}, {bpp} bpp)")


if __name__ == "__main__":
    main()
