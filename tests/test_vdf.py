import pytest

import vdf

CONFIG = '"Root"\n{\n\t"Software"\n\t{\n\t\t"valve"\n\t\t{\n\t\t\t"Path"\t\t"C:\\\\Games \\"x\\""\n\t\t}\n\t}\n}\n'


def test_dump_gives_back_what_parse_read():
    assert vdf.dump(vdf.parse(CONFIG)) == CONFIG


def test_set_value_matches_keys_in_any_case_and_keeps_the_rest(tmp_path):
    path = tmp_path / "config.vdf"
    path.write_text(CONFIG)
    vdf.set_value(path, "Root/Software/Valve/Steam/0/name", "GE")
    valve = vdf.parse(path.read_text())["Root"]["Software"]["valve"]
    assert valve == {"Path": 'C:\\\\Games \\"x\\"', "Steam": {"0": {"name": "GE"}}}


def test_failed_write_leaves_the_file_alone(tmp_path, monkeypatch):
    path = tmp_path / "config.vdf"
    path.write_text(CONFIG)

    def fail(_):
        raise OSError("disk full")

    monkeypatch.setattr(vdf, "dump", fail)
    with pytest.raises(OSError, match="disk full"):
        vdf.set_value(path, "Root/x", "1")
    assert path.read_text() == CONFIG
