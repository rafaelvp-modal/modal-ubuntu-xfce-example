"""The code that runs on your machine, with Modal faked."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import modal
import pytest

from modal_ubuntu_xfce_example import cli, config, sandbox, screen
from modal_ubuntu_xfce_example.errors import SteamboxError


@pytest.fixture
def fake_modal(monkeypatch):
    sb = MagicMock(object_id="sb-1")
    store = {"snapshot_image_id": "im-1"}
    create = MagicMock(return_value=sb)
    monkeypatch.setattr(modal.Sandbox, "create", create)
    monkeypatch.setattr(modal.Image, "from_id", MagicMock())
    monkeypatch.setattr(sandbox, "get_app", MagicMock())
    monkeypatch.setattr(sandbox, "build_image", MagicMock())
    monkeypatch.setattr(sandbox, "state", lambda: store)
    monkeypatch.setattr(sandbox, "volume", MagicMock())
    monkeypatch.setattr(sandbox, "auto_saved_at", lambda: 0)
    monkeypatch.setattr(config, "RESOLUTION", "1280x720")
    return SimpleNamespace(sb=sb, create=create, store=store)


def test_create_returns_the_password_it_stored(fake_modal):
    sb, password = sandbox.create()
    assert sb is fake_modal.sb
    assert fake_modal.store["password"] == password
    sb.terminate.assert_not_called()


@pytest.mark.parametrize("games, expected", [(None, "all"), ([], ""), (["10", "20"], "10 20")])
def test_create_passes_on_which_games_to_unpack(fake_modal, games, expected):
    sandbox.create(games=games)
    assert fake_modal.create.call_args.kwargs["env"]["STEAMBOX_RESTORE_GAMES"] == expected


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_failed_start_doesnt_leave_a_gpu_running(fake_modal, monkeypatch, error):
    monkeypatch.setattr(sandbox, "restore_steam", MagicMock(side_effect=error))
    with pytest.raises(error):
        sandbox.create(restore=True)
    fake_modal.sb.terminate.assert_called_once()


@pytest.mark.parametrize("taken, saved_at, source", [
    ("2026-01-02 00:00:00", 0, "1"),
    ("2026-01-02 00:00:00", 1e9, "1"),  # the automatic save is older
    ("2026-01-02 00:00:00", 2e9, "volume"),
    (None, 2e9, "volume"),
])
def test_restore_uses_the_newest_steam(fake_modal, monkeypatch, taken, saved_at, source):
    monkeypatch.setattr(sandbox, "restore_steam", MagicMock())
    monkeypatch.setattr(sandbox, "auto_saved_at", lambda: saved_at)
    fake_modal.store.clear()
    if taken:
        fake_modal.store.update(snapshot_image_id="im-1", snapshot_time=taken)
    sandbox.create(restore=True)
    assert fake_modal.create.call_args.kwargs["env"]["STEAMBOX_RESTORE"] == source
    assert sandbox.restore_steam.called == (source == "1")


@pytest.mark.parametrize("value", ["soon", "-1", "nan", "inf"])
def test_bad_idle_minutes_are_refused(fake_modal, monkeypatch, value):
    monkeypatch.setattr(config, "IDLE_MINUTES", value)
    with pytest.raises(SteamboxError, match="STEAMBOX_IDLE_MINUTES"):
        sandbox.create()
    fake_modal.create.assert_not_called()


def test_second_up_says_one_is_running(fake_modal):
    fake_modal.create.side_effect = modal.exception.AlreadyExistsError("name taken")
    with pytest.raises(SteamboxError, match="already running"):
        sandbox.create()


@pytest.mark.parametrize("argv, saving, stopped", [
    (["down"], True, False),
    (["down", "--force"], True, True),
    (["down"], False, True),
])
def test_down_waits_for_a_save(monkeypatch, argv, saving, stopped):
    teardown = MagicMock()
    monkeypatch.setattr(sandbox, "connect", MagicMock())
    monkeypatch.setattr(sandbox, "is_saving", lambda sb: saving)
    monkeypatch.setattr(sandbox, "teardown", teardown)
    if stopped:
        cli.main(argv)
    else:
        with pytest.raises(SystemExit, match="still being saved"):
            cli.main(argv)
    assert teardown.called == stopped


def test_app_ids_must_be_numbers():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["save-game", "10; rm -rf /"])


@pytest.mark.parametrize("width, height, expected", [(1728, 1080, "1728x1080"), (3440, 1440, "2576x1080")])
def test_desktop_keeps_the_screens_shape(width, height, expected):
    assert screen.fit(width, height) == expected


@pytest.mark.parametrize("value", ["1080p", "1920x", "0x1080", "1920x1080x2"])
def test_bad_resolution_is_refused(monkeypatch, value):
    monkeypatch.setattr(config, "RESOLUTION", value)
    with pytest.raises(SteamboxError, match="1920x1080"):
        screen.resolution()
