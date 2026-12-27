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
    monkeypatch.setattr(sandbox, "build_image", MagicMock(return_value="built"))
    monkeypatch.setattr(sandbox, "add_guest", MagicMock(return_value="saved disk"))
    monkeypatch.setattr(sandbox, "image_version", lambda: "v1")
    monkeypatch.setattr(sandbox, "copy_old_disk", MagicMock())
    monkeypatch.setattr(sandbox, "exit_snapshot", MagicMock(return_value=None))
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


def env_of(fake_modal):
    kw = fake_modal.create.call_args.kwargs
    return kw["image"], kw["env"]["STEAMBOX_RESTORE"], kw["env"]["STEAMBOX_RESTORE_GAMES"]


def test_restore_continues_from_the_last_sandboxs_disk(fake_modal):
    sandbox.create()
    assert fake_modal.store["last_sandbox"] == {"id": "sb-1", "version": "v1"}
    assert fake_modal.create.call_args.kwargs["experimental_options"] == {"enable_exit_snapshot": True}
    sandbox.exit_snapshot.return_value = MagicMock(object_id="im-9")
    sandbox.create(restore=True)
    assert env_of(fake_modal) == ("saved disk", "disk", "")  # uninstalled games stay uninstalled
    assert fake_modal.store["disk"]["id"] == "im-9"
    sandbox.create(restore=True, games=["10"])
    assert env_of(fake_modal) == ("saved disk", "disk", "10")


def test_unsaved_end_falls_back_to_the_disk_before_it_and_the_volume(fake_modal, monkeypatch):
    fake_modal.store.update(last_sandbox={"id": "sb-0", "version": "v1"},
                            disk={"id": "im-8", "version": "v1", "taken": 1000})
    sandbox.create(restore=True)
    assert env_of(fake_modal) == ("saved disk", "disk", "all")
    monkeypatch.setattr(sandbox, "auto_saved_at", lambda: 2000)
    fake_modal.store["last_sandbox"] = {"id": "sb-0", "version": "v1"}
    fake_modal.store.pop("snapshot_image_id")
    sandbox.create(restore=True)
    assert env_of(fake_modal) == ("built", "volume", "all")


def test_expired_disk_falls_back_to_the_volume(fake_modal, monkeypatch):
    monkeypatch.setattr(sandbox, "restore_steam", MagicMock())
    fake_modal.store["disk"] = {"id": "im-8", "version": "v1", "taken": 1000}
    fake_modal.create.side_effect = [modal.exception.NotFoundError("gone"), fake_modal.sb]
    sandbox.create(restore=True)
    assert env_of(fake_modal) == ("built", "1", "all")
    assert "disk" not in fake_modal.store


def test_disk_of_another_image_version_is_copied(fake_modal):
    fake_modal.store["last_sandbox"] = {"id": "sb-0", "version": "v0"}
    sandbox.exit_snapshot.return_value = MagicMock(object_id="im-9")
    sandbox.create(restore=True)
    assert env_of(fake_modal) == ("built", "1", "")
    sandbox.copy_old_disk.assert_called_once()


def test_second_up_says_one_is_running(fake_modal, monkeypatch):
    monkeypatch.setattr(modal.Sandbox, "from_name", MagicMock())
    fake_modal.create.side_effect = modal.exception.AlreadyExistsError("name taken")
    with pytest.raises(SteamboxError, match="already running"):
        sandbox.create()


@pytest.mark.parametrize("argv", [["status"], ["down"], ["get", "/a", "b"], ["up"]])
def test_a_sandbox_shutting_down_is_explained(fake_modal, monkeypatch, argv):
    fake_modal.create.side_effect = modal.exception.AlreadyExistsError("name taken")
    fake_modal.sb.exec.side_effect = modal.exception.ConflictError("already finished")
    monkeypatch.setattr(modal.Sandbox, "from_name", MagicMock(return_value=fake_modal.sb))
    with pytest.raises(SystemExit, match=r"shutting down.*up --restore"):
        cli.main(argv)


def test_a_sandbox_ending_during_a_command_is_explained(monkeypatch):
    monkeypatch.setattr(sandbox, "connect", MagicMock())
    monkeypatch.setattr(sandbox, "run", MagicMock(side_effect=modal.exception.ConflictError("shutting down")))
    with pytest.raises(SystemExit, match="up --restore"):
        cli.main(["status"])


def test_down_saves_the_disk_of_a_sandbox_that_doesnt_itself(fake_modal, monkeypatch):
    monkeypatch.setattr(sandbox, "guest", MagicMock())
    monkeypatch.setattr(sandbox, "run", MagicMock())
    sb = fake_modal.sb
    sb.snapshot_filesystem.side_effect = modal.exception.TimeoutError("slow")
    with pytest.raises(modal.exception.TimeoutError):
        sandbox.teardown(sb)
    sb.terminate.assert_not_called()
    sb.snapshot_filesystem = MagicMock(return_value=MagicMock(object_id="im-5"))
    sandbox.teardown(sb)
    assert fake_modal.store["disk"]["version"] == "unknown"
    sb.terminate.assert_called_once()
    fake_modal.store["last_sandbox"] = {"id": "sb-1", "version": "v1"}
    sandbox.teardown(sb)
    sb.snapshot_filesystem.assert_called_once()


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
