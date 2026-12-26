import subprocess

import pytest

import games


def manifest(appid, folder, build="1", state="4"):
    return (f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n\t"name"\t\t"Game {appid}"\n'
            f'\t"installdir"\t\t"{folder}"\n\t"StateFlags"\t\t"{state}"\n\t"buildid"\t\t"{build}"\n}}\n')


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    for name in ("STEAM", "GAMES", "SAVED", "RUN", "PROTON"):
        monkeypatch.setattr(games, name, tmp_path / name.lower())
    monkeypatch.setattr(games, "APPS", tmp_path / "steam/steamapps")
    for d in (games.APPS, games.GAMES, games.SAVED, games.RUN, games.PROTON):
        d.mkdir(parents=True)
    monkeypatch.setattr(games.os, "sync", lambda: None)
    monkeypatch.delenv("STEAMBOX_RESTORE_GAMES", raising=False)
    return tmp_path


def install(appid, folder, **kw):
    (games.GAMES / folder).mkdir()
    (games.GAMES / folder / "game.exe").write_text(f"build of {appid}")
    (games.APPS / f"appmanifest_{appid}.acf").write_text(manifest(appid, folder, **kw))


def lose_local_disk(appid, folder):
    (games.GAMES / folder / "game.exe").unlink()
    (games.GAMES / folder).rmdir()
    (games.APPS / f"appmanifest_{appid}.acf").unlink()


def test_saved_game_comes_back(dirs):
    install("10", "Ten")
    games.save_worker("10")
    lose_local_disk("10", "Ten")
    games.restore()
    assert (games.APPS / "common/Ten/game.exe").read_text() == "build of 10"
    assert games.installed()["10"]["buildid"] == "1"


def test_restore_only_unpacks_the_games_asked_for(dirs, monkeypatch):
    for appid, folder in [("10", "Ten"), ("20", "Twenty")]:
        install(appid, folder)
        games.save_worker(appid)
        lose_local_disk(appid, folder)
    monkeypatch.setenv("STEAMBOX_RESTORE_GAMES", "20")
    games.restore()
    assert list(games.installed()) == ["20"]


def test_restore_leaves_games_on_the_disk_alone(dirs):
    install("10", "Ten")
    games.save_worker("10")
    (games.GAMES / "Ten/game.exe").write_text("newer")
    games.restore()
    assert (games.APPS / "common/Ten/game.exe").read_text() == "newer"


def test_restore_drops_manifests_without_files(dirs):
    (games.APPS / "appmanifest_30.acf").write_text(manifest("30", "Gone"))
    games.restore()
    assert games.installed() == {}


def test_corrupt_save_is_not_offered_as_installed(dirs):
    (games.SAVED / "10.tar").write_text("not a tar")
    (games.SAVED / "10.acf").write_text(manifest("10", "Ten"))
    games.restore()
    assert games.installed() == {}


def test_failed_save_keeps_the_old_one(dirs, monkeypatch):
    install("10", "Ten")
    games.save_worker("10")
    before = (games.SAVED / "10.tar").read_bytes()

    def fail(*args, **kw):
        raise subprocess.CalledProcessError(2, "tar")

    monkeypatch.setattr(games.subprocess, "run", fail)
    with pytest.raises(SystemExit):
        games.save_worker("10")
    assert (games.SAVED / "10.tar").read_bytes() == before
    assert sorted(p.name for p in games.SAVED.iterdir()) == ["10.acf", "10.tar"]


def test_save_refuses_a_half_installed_game(dirs):
    install("10", "Ten", state="1026")
    with pytest.raises(SystemExit, match="still installing"):
        games.save("10")


@pytest.mark.parametrize("folder", ["..", ".", "", "a/b"])
def test_unsafe_install_folders_are_ignored(dirs, folder):
    (games.APPS / "appmanifest_10.acf").write_text(manifest("10", folder))
    assert games.installed() == {}


def test_proton_becomes_the_default(dirs):
    (games.PROTON / "compatibilitytool.vdf").write_text('"GE-Proton11-19-x86_64" // Internal name\n{}')
    games.map_to_proton("0", "75")
    config = games.parse((games.STEAM / "config/config.vdf").read_text())
    mapping = config["InstallConfigStore"]["Software"]["Valve"]["Steam"]["CompatToolMapping"]
    assert mapping == {"0": {"name": "GE-Proton11-19-x86_64", "config": "", "priority": "75"}}
