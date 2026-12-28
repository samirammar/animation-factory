from __future__ import annotations

import json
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

    stored = json.loads((data_dir / CONFIG_FILE_NAME).read_text(encoding="utf-8"))
    assert stored["restore_last_project"] is False
    assert stored["default_projects_root"] == str(tmp_path / "workspaces")

    reloaded = SettingsStore(data_dir=data_dir)
    assert reloaded.settings.restore_last_project is False
    assert reloaded.settings.default_projects_root == tmp_path / "workspaces"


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


def test_non_object_settings_file_is_quarantined(tmp_path: Path) -> None:
    data_dir = tmp_path / "config"
    data_dir.mkdir(parents=True)
    (data_dir / CONFIG_FILE_NAME).write_text("[1, 2, 3]", encoding="utf-8")

    store = SettingsStore(data_dir=data_dir)

    assert store.settings.recent_projects == []
    assert store.load_error is not None
    assert (data_dir / f"{CONFIG_FILE_NAME}.corrupt").exists()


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
