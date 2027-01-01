from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from animation_factory.core.config import SettingsStore
from animation_factory.core.constants import CONFIG_FILE_NAME


def test_missing_settings_file_uses_defaults(tmp_path: Path) -> None:
    store = SettingsStore(data_dir=tmp_path / "config")

    settings = store.settings

    assert store.load_error is None
    assert settings.recent_projects == []
    assert settings.restore_last_project is True
    assert not store.path.exists()


def test_settings_save_and_reload(tmp_path: Path) -> None:
    data_dir = tmp_path / "config"
    store = SettingsStore(data_dir=data_dir)
    store.settings.restore_last_project = False
    store.settings.default_projects_root = tmp_path / "workspaces"
    store.save()

    assert store.path == data_dir / "komaya.db"
    with sqlite3.connect(store.path) as db:
        stored = {name: json.loads(value) for name, value in db.execute("SELECT name, value FROM settings")}
    assert stored["restore_last_project"] is False
    assert stored["default_projects_root"] == str(tmp_path / "workspaces")
    assert "generation" in stored

    reloaded = SettingsStore(data_dir=data_dir)
    assert reloaded.settings.restore_last_project is False
    assert reloaded.settings.default_projects_root == tmp_path / "workspaces"


def test_old_settings_file_moves_into_the_database(tmp_path: Path) -> None:
    data_dir = tmp_path / "config"
    data_dir.mkdir(parents=True)
    (data_dir / CONFIG_FILE_NAME).write_text(json.dumps({"restore_last_project": False}), encoding="utf-8")

    store = SettingsStore(data_dir=data_dir)
    assert store.settings.restore_last_project is False
    assert not (data_dir / CONFIG_FILE_NAME).exists()
    assert (data_dir / f"{CONFIG_FILE_NAME}.migrated").exists()
    assert SettingsStore(data_dir=data_dir).settings.restore_last_project is False  # now read from SQLite


def test_corrupt_settings_file_is_quarantined(tmp_path: Path) -> None:
    data_dir = tmp_path / "config"
    data_dir.mkdir(parents=True)
    (data_dir / CONFIG_FILE_NAME).write_text("{not json", encoding="utf-8")

    store = SettingsStore(data_dir=data_dir)
    settings = store.settings

    assert settings.recent_projects == []
    assert store.load_error is not None
    assert not (data_dir / CONFIG_FILE_NAME).exists()
    quarantined = data_dir / f"{CONFIG_FILE_NAME}.corrupt"
    assert quarantined.read_text(encoding="utf-8") == "{not json"


def test_corrupt_database_is_quarantined(tmp_path: Path) -> None:
    data_dir = tmp_path / "config"
    data_dir.mkdir(parents=True)
    (data_dir / "komaya.db").write_bytes(b"this is not a database at all" * 10)

    store = SettingsStore(data_dir=data_dir)
    assert store.settings.recent_projects == [] and store.load_error is not None
    assert (data_dir / "komaya.db.corrupt").exists()
    store.save()  # a fresh database
    assert SettingsStore(data_dir=data_dir).settings.recent_projects == []


def test_non_object_settings_file_is_quarantined(tmp_path: Path) -> None:
    data_dir = tmp_path / "config"
    data_dir.mkdir(parents=True)
    (data_dir / CONFIG_FILE_NAME).write_text("[1, 2, 3]", encoding="utf-8")

    store = SettingsStore(data_dir=data_dir)

    assert store.settings.recent_projects == []
    assert store.load_error is not None
    assert (data_dir / f"{CONFIG_FILE_NAME}.corrupt").exists()


def test_keys_are_encrypted_and_the_lock_key_is_in_the_keychain(tmp_path: Path, fake_keychain, monkeypatch) -> None:
    store = SettingsStore(data_dir=tmp_path / "config")
    store.save_key("OPENAI_API_KEY", "sk-secret-123")

    raw = store.path.read_bytes()
    assert b"sk-secret-123" not in raw  # not in the file in plain text
    with sqlite3.connect(store.path) as db:
        token = db.execute("SELECT value FROM secrets WHERE name = 'OPENAI_API_KEY'").fetchone()[0]
    assert b"sk-secret" not in bytes(token)
    [(service, _account)] = fake_keychain.items
    assert service == "Komaya"
    assert fake_keychain.items[(service, _account)].encode() not in raw  # the lock key is not in the file

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    fresh = SettingsStore(data_dir=tmp_path / "config")
    assert fresh.environment()["OPENAI_API_KEY"] == "sk-secret-123"
    assert fresh.saved_keys() == {"OPENAI_API_KEY"}
    monkeypatch.setenv("OPENAI_API_KEY", "from-env")
    assert fresh.environment()["OPENAI_API_KEY"] == "from-env"  # the environment wins
    fresh.remove_key("OPENAI_API_KEY")
    assert "OPENAI_API_KEY" not in SettingsStore(data_dir=tmp_path / "config").saved_keys()


def test_a_lost_lock_key_leaves_saved_keys_closed(tmp_path: Path, fake_keychain, monkeypatch) -> None:
    store = SettingsStore(data_dir=tmp_path / "config")
    store.save_key("XAI_API_KEY", "xai-1")
    fake_keychain.items.clear()
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    assert "XAI_API_KEY" not in SettingsStore(data_dir=tmp_path / "config").environment()


def test_saved_keys_reach_the_drawing_code(tmp_path: Path, monkeypatch) -> None:
    from animation_factory.core import generation_service as gs
    from animation_factory.core.models import ImageProvider

    monkeypatch.delenv("XAI_API_KEY", raising=False)
    store = SettingsStore(data_dir=tmp_path / "config")
    store.save_key("XAI_API_KEY", "xai-typed")
    gs.use_saved_keys(store.environment)
    assert gs.api_key_env(ImageProvider.XAI)[1] == "XAI_API_KEY"
    assert gs._api_key(ImageProvider.XAI, None) == "xai-typed"


def test_record_recent_deduplicates_orders_and_truncates(tmp_path: Path) -> None:
    store = SettingsStore(data_dir=tmp_path / "config")
    store.settings.max_recent_projects = 3
    for name in ("one", "two", "three", "four"):
        store.record_recent_project(tmp_path / name, name)

    assert [entry.name for entry in store.settings.recent_projects] == ["four", "three", "two"]
    assert store.settings.last_project_path == (tmp_path / "four").resolve()

    # Re-opening an older project moves it to the front without duplicating it.
    store.record_recent_project(tmp_path / "two", "Two Renamed")
    assert [entry.name for entry in store.settings.recent_projects] == [
        "Two Renamed",
        "four",
        "three",
    ]
    assert len(store.settings.recent_projects) == 3

    reloaded = SettingsStore(data_dir=tmp_path / "config")
    assert [entry.name for entry in reloaded.settings.recent_projects] == [
        "Two Renamed",
        "four",
        "three",
    ]


def test_remove_recent_clears_last_project(tmp_path: Path) -> None:
    store = SettingsStore(data_dir=tmp_path / "config")
    store.record_recent_project(tmp_path / "a", "A")
    store.record_recent_project(tmp_path / "b", "B")

    store.remove_recent_project(tmp_path / "a")
    assert [entry.name for entry in store.settings.recent_projects] == ["B"]
    assert store.settings.last_project_path == (tmp_path / "b").resolve()

    store.remove_recent_project(tmp_path / "b")
    assert store.settings.recent_projects == []
    assert store.settings.last_project_path is None


def test_clear_recent_projects(tmp_path: Path) -> None:
    store = SettingsStore(data_dir=tmp_path / "config")
    store.record_recent_project(tmp_path / "a", "A")
    store.clear_recent_projects()
    assert store.settings.recent_projects == []
    assert store.settings.last_project_path is None

    reloaded = SettingsStore(data_dir=tmp_path / "config")
    assert reloaded.settings.recent_projects == []


def test_set_last_project(tmp_path: Path) -> None:
    store = SettingsStore(data_dir=tmp_path / "config")
    store.set_last_project(tmp_path / "x")
    assert store.settings.last_project_path == (tmp_path / "x").resolve()
    store.set_last_project(None)
    assert store.settings.last_project_path is None
