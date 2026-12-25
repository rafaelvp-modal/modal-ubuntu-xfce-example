import hashlib
import io
import lzma
import os
import struct
import zipfile

import pytest

import fetch_steam


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def make_vz(data):
    filters = [{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 16, "lc": 3, "lp": 0, "pb": 2}]
    body = lzma.compress(data, format=lzma.FORMAT_RAW, filters=filters)
    props = bytes([(2 * 5 + 0) * 9 + 3]) + struct.pack("<I", 1 << 16)
    return b"VZa" + bytes(4) + props + body + struct.pack("<II", 0, len(data)) + b"zv"


@pytest.fixture
def cdn(monkeypatch):
    """Serve a manifest with one compressed package."""
    raw = make_vz(make_zip({"steamrt64\\steam": b"\x7fELF...", "readme.txt": b"hi"}))
    digest = hashlib.sha256(raw).hexdigest()
    manifest = f'"ubuntu12" {{ "bins" {{ "file" "b.zip" "sha2" "0" "zipvz" "b.vz" "sha2vz" "{digest}" }} }}'
    files = {fetch_steam.MANIFEST: manifest.encode(), "b.vz": raw}

    def get(url):
        try:
            return files[url.rsplit("/", 1)[1]]
        except KeyError:
            raise OSError("404") from None

    monkeypatch.setattr(fetch_steam, "get", get)
    return files


def run(monkeypatch, target):
    monkeypatch.setattr("sys.argv", ["fetch_steam.py", str(target)])
    fetch_steam.main()


def test_unpacks_and_marks_binaries_executable(cdn, monkeypatch, tmp_path):
    run(monkeypatch, tmp_path)
    assert os.access(tmp_path / "steamrt64/steam", os.X_OK)
    assert not os.access(tmp_path / "readme.txt", os.X_OK)


def test_corrupt_package_fails_the_build(cdn, monkeypatch, tmp_path):
    cdn["b.vz"] += b"x"
    with pytest.raises(ValueError, match="SHA-256"):
        run(monkeypatch, tmp_path)


def test_missing_package_fails_the_build(cdn, monkeypatch, tmp_path):
    del cdn["b.vz"]
    with pytest.raises(OSError, match="404"):
        run(monkeypatch, tmp_path)


def test_extract_stays_inside_the_target(tmp_path):
    target = tmp_path / "steam"
    target.mkdir()
    with zipfile.ZipFile(io.BytesIO(make_zip({"..\\evil": b"x", "ok": b"y"}))) as z:
        fetch_steam.extract(z, target)
    assert [p.name for p in tmp_path.rglob("*")] == ["steam", "ok"]
