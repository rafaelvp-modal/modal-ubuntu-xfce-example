#!/usr/bin/env python3
"""
Download the Linux Steam client (including the 64-bit steamrt64 client) straight
from Valve's client update CDN, without running the 32-bit bootstrapper.

Usage:  python3 fetch_steam.py TARGET_DIR

The packages are zips, which drop Unix permissions, so ELF binaries and
scripts are marked executable afterwards.
"""
import hashlib
import http.client
import io
import lzma
import os
import struct
import sys
import time
import urllib.request
import zipfile

from vdf import parse

CDNS = [
    "https://client-update.steamstatic.com/",
    "https://media.steampowered.com/client/",
]
MANIFEST = "steam_client_ubuntu12"
ATTEMPTS = 3


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Valve/Steam HTTP Client 1.0"})
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except (OSError, http.client.HTTPException):
            if attempt == ATTEMPTS:
                raise
            time.sleep(2 * attempt)


def unvz(data):
    """Decode Valve's VZip ('VZa' + LZMA1 + 'zv' footer) into raw bytes."""
    if data[:2] != b"VZ":
        return data
    props = data[7:12]
    lc_lp_pb = props[0]
    lc, rem = lc_lp_pb % 9, lc_lp_pb // 9
    lp, pb = rem % 5, rem // 5
    dict_size = struct.unpack("<I", props[1:5])[0]
    size = struct.unpack("<I", data[-6:-2])[0]
    dec = lzma.LZMADecompressor(
        format=lzma.FORMAT_RAW,
        filters=[{"id": lzma.FILTER_LZMA1, "dict_size": dict_size, "lc": lc, "lp": lp, "pb": pb}],
    )
    return dec.decompress(data[12:-10], max_length=size)


def extract(z, target):
    """Extract a zip whose entries may use Windows '\\' separators."""
    root = os.path.realpath(target)
    for info in z.infolist():
        name = info.filename.replace("\\", "/").lstrip("/")
        dest = os.path.realpath(os.path.join(root, name))
        if not dest.startswith(root + os.sep):
            continue  # skip anything that would escape the target folder
        if name.endswith("/"):
            os.makedirs(dest, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with z.open(info) as src, open(dest, "wb") as out:
            out.write(src.read())


def mark_executables(root):
    """Zips drop Unix permissions: restore +x on ELF binaries and #! scripts."""
    n = 0
    for dirpath, _, files in os.walk(root):
        for f in files:
            p = os.path.join(dirpath, f)
            if os.path.islink(p):
                continue
            with open(p, "rb") as fh:
                head = fh.read(4)
            if head == b"\x7fELF" or head[:2] == b"#!":
                mode = os.stat(p).st_mode
                if not mode & 0o100:
                    os.chmod(p, mode | 0o111)
                    n += 1
    return n


def find_manifest():
    for cdn in CDNS:
        try:
            return cdn, get(cdn + MANIFEST).decode("utf-8")
        except OSError as e:
            print(f"no manifest at {cdn}: {e}")
    sys.exit("No client manifest found.")


def fetch_package(cdn, info):
    """The package as zip bytes, checked against the manifest's SHA-256."""
    name, digest = (info["zipvz"], info["sha2vz"]) if "zipvz" in info else (info["file"], info["sha2"])
    raw = get(cdn + name)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"{name}: SHA-256 doesn't match the manifest")
    return unvz(raw)


def main():
    target = sys.argv[1]
    cdn, text = find_manifest()
    root = next(iter(parse(text).values()))
    packages = {k: v for k, v in root.items() if isinstance(v, dict) and "file" in v}
    if not packages:
        sys.exit("The client manifest lists no packages.")
    print(f"client version {root.get('version', '?')}, {len(packages)} packages from {cdn}")
    os.makedirs(target, exist_ok=True)
    # Any failure stops the image build: a client with a package missing would be cached.
    for package, info in packages.items():
        with zipfile.ZipFile(io.BytesIO(fetch_package(cdn, info))) as z:
            extract(z, target)
        print(f"  {package}")
    print(f"marked {mark_executables(target)} files executable")


if __name__ == "__main__":
    main()
