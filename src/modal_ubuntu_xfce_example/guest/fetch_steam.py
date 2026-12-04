#!/usr/bin/env python3
"""
Download a Steam client straight from Valve's client update CDN, without
running the 32-bit bootstrapper.

Usage:  python3 fetch_steam.py TARGET_DIR [MANIFEST]
  MANIFEST: steam_client_ubuntu12 for Linux (includes the 64-bit steamrt64
  client), or steam_client_win64 / steam_client_win32 for Windows.
  Default: the Windows client, 64-bit if available.

The packages are zips, which drop Unix permissions, so ELF binaries and
scripts are marked executable afterwards.
"""
import io
import lzma
import os
import re
import struct
import sys
import urllib.request
import zipfile

TARGET = sys.argv[1] if len(sys.argv) > 1 else "/config/steam-win"
CDNS = [
    "https://client-update.steamstatic.com/",
    "https://media.steampowered.com/client/",
]
MANIFESTS = [sys.argv[2]] if len(sys.argv) > 2 else ["steam_client_win64", "steam_client_win32"]


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Valve/Steam HTTP Client 1.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def parse_vdf(text):
    """Minimal Valve KeyValues parser: nested dicts of strings."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    stack, cur, key = [], {}, None
    for s, brace in tokens:
        if brace == "{":
            new = {}
            cur[key] = new
            stack.append(cur)
            cur, key = new, None
        elif brace == "}":
            cur = stack.pop()
        elif key is None:
            key = s
        else:
            cur[key] = s
            key = None
    return cur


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


def pe_arch(path):
    with open(path, "rb") as f:
        d = f.read(4096)
    off = struct.unpack("<I", d[0x3C:0x40])[0]
    m = struct.unpack("<H", d[off + 4:off + 6])[0]
    return {0x14C: "32-bit (i386)", 0x8664: "64-bit (x86_64)"}.get(m, hex(m))


def find_manifest():
    for cdn in CDNS:
        for name in MANIFESTS:
            try:
                text = get(cdn + name).decode("utf-8", "replace")
                print(f"manifest: {cdn}{name} ({len(text)} bytes)")
                return cdn, name, text
            except Exception as e:
                print(f"  no {cdn}{name}: {e}")
    sys.exit("No client manifest found.")


def main():
    cdn, name, text = find_manifest()
    print("\n".join(text.splitlines()[:15]), "\n...")
    vdf = parse_vdf(text)
    root = next(iter(vdf.values()))
    print(f"client version: {root.get('version', '?')}")

    packages = {k: v for k, v in root.items() if isinstance(v, dict) and "file" in v}
    print(f"{len(packages)} packages: {', '.join(packages)}")
    os.makedirs(TARGET, exist_ok=True)

    for pkg, info in packages.items():
        files = [info["file"]]
        if "zipvz" in info:  # compressed variant, when offered
            files.insert(0, info["zipvz"])
        for fname in files:
            try:
                raw = get(cdn + fname)
            except Exception as e:
                print(f"  {pkg}: {fname} failed ({e})")
                continue
            data = unvz(raw)
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                extract(z, TARGET)
            print(f"  {pkg}: {fname} ({len(raw) // 1024} KiB) extracted")
            break

    print(f"marked {mark_executables(TARGET)} files executable")
    for exe in ("steam.exe", "Steam.exe", "bin/steam.exe"):
        p = os.path.join(TARGET, exe)
        if os.path.exists(p):
            print(f"{exe}: {pe_arch(p)}")
    print("done")


if __name__ == "__main__":
    main()
