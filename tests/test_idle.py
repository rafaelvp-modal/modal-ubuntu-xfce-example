import tarfile
from types import SimpleNamespace

import pytest
from test_games import dirs, install  # noqa: F401 (dirs is a fixture)

import games
import idle


@pytest.fixture
def quiet(dirs, monkeypatch):  # noqa: F811
    """A sandbox nobody uses."""
    use = SimpleNamespace(viewer=False, game=False, input_age=9999, saving=False, progress=0)
    monkeypatch.setattr(idle, "has_viewer", lambda: use.viewer)
    monkeypatch.setattr(idle, "game_running", lambda: use.game)
    monkeypatch.setattr(idle, "input_age", lambda: use.input_age)
    monkeypatch.setattr(idle, "is_saving", lambda: use.saving)
    monkeypatch.setattr(idle, "steam_progress", lambda: use.progress)
    monkeypatch.setattr(idle, "STEAM_SAVE", dirs / "steam-save")
    return use


@pytest.mark.parametrize("change, rate, in_use", [
    ({}, 0, False),
    ({}, 50e6, True),  # downloading
    ({"progress": 9990}, 0, True),  # unpacking an update
    ({"saving": True}, 0, True),
    ({"viewer": True}, 0, False),  # a forgotten tab
    ({"viewer": True, "input_age": 5}, 0, True),
    ({"viewer": True, "input_age": None}, 0, False),
    ({"viewer": True, "game": True}, 0, True),  # maybe with a controller
    ({"game": True}, 0, False),  # the tab was closed
])
def test_what_counts_as_use(quiet, change, rate, in_use):
    vars(quiet).update(change)
    assert bool(idle.activity(rate, now=10_000)) == in_use


def test_a_stalled_download_counts_as_use(quiet):
    install("10", "Ten")
    assert not idle.activity(0, now=10_000)
    install("20", "Twenty", state="1026")
    assert idle.activity(0, now=10_000) == "downloads not finished"


def test_viewer_is_an_established_connection_to_the_desktop(tmp_path):
    table = tmp_path / "tcp"
    head = "  sl  local_address rem_address   st tx_queue\n"
    for line, expected in [
        ("   0: 00000000:0BB8 00000000:0000 0A 0:0\n", False),  # listening
        ("   1: 2B0314AC:0BB8 010014AC:CB22 01 0:0\n", True),
        ("   2: 2B0314AC:96B9 1BC5FEA2:01BB 01 0:0\n", False),  # Steam's own
    ]:
        table.write_text(head + line)
        assert idle.has_viewer([table]) == expected


def test_only_complete_games_with_changes_are_saved(quiet):
    install("10", "Ten")
    install("20", "Twenty", state="1026")
    assert list(idle.unsaved()) == ["10"]
    games.save_worker("10")
    assert idle.unsaved() == {}
    acf = games.APPS / "appmanifest_10.acf"
    acf.write_text(acf.read_text().replace('"buildid"\t\t"1"', '"buildid"\t\t"2"'))
    assert list(idle.unsaved()) == ["10"]


def test_stop_after_a_game_waits_for_its_save_and_other_downloads(quiet):
    assert not idle.all_done("10")
    install("10", "Ten", state="1026")
    assert not idle.all_done("10")
    (games.APPS / "appmanifest_10.acf").write_text(
        (games.APPS / "appmanifest_10.acf").read_text().replace("1026", "4"))
    assert not idle.all_done("10")  # not saved yet
    games.save_worker("10")
    assert idle.all_done("10")
    install("20", "Twenty", state="1026")
    assert not idle.all_done("10")


def test_a_failing_save_isnt_retried_forever(quiet, monkeypatch):
    install("10", "Ten")
    tries = []
    monkeypatch.setattr(games, "save", tries.append)
    attempts = {}
    for _ in range(5):
        idle.save_next(attempts)
    assert tries == ["10"] * idle.SAVE_ATTEMPTS


def sign_in():
    (games.STEAM / "config").mkdir(exist_ok=True)
    (games.STEAM / "config/loginusers.vdf").write_text('"users" { "1" { "AccountName" "me" } }')


def test_steam_save_leaves_out_downloads(quiet):
    sign_in()
    (games.APPS / "downloading").mkdir()
    (games.APPS / "downloading/part").write_text("x")
    idle.save_steam()
    with tarfile.open(idle.STEAM_SAVE / "steam.tar") as tar:
        names = tar.getnames()
    assert "./config/loginusers.vdf" in names
    assert not any("downloading" in n for n in names)


def test_signed_out_steam_doesnt_replace_the_save(quiet):
    idle.STEAM_SAVE.mkdir()
    (idle.STEAM_SAVE / "steam.tar").write_text("good")
    idle.save_steam()
    assert (idle.STEAM_SAVE / "steam.tar").read_text() == "good"


def test_sandbox_ends_even_if_saving_fails(quiet, monkeypatch):
    calls = []
    monkeypatch.setattr(idle, "save_everything", lambda: 1 / 0)
    monkeypatch.setattr(idle.subprocess, "run", lambda argv, **kw: calls.append(argv))
    idle.stop("test")
    assert calls == [["pkill", "-9", "-f", "guest/[m]ini_s6.py"]]
