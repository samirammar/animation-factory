from __future__ import annotations

from pathlib import Path

import pytest

from animation_factory.core.config import SettingsStore
from animation_factory.core.events import EventBus
from animation_factory.core.project_manager import ProjectManager


class FakeKeychain:
    """Stands in for the system keychain: tests never touch the real one."""

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.items.pop((service, username), None)


@pytest.fixture(autouse=True)
def fake_keychain(monkeypatch) -> FakeKeychain:
    from animation_factory.core import generation_service, settings_db

    keychain = FakeKeychain()
    monkeypatch.setattr(settings_db, "_system_keychain", lambda: keychain)
    monkeypatch.setattr(generation_service, "_saved_keys", None)
    return keychain


@pytest.fixture
def settings_store(tmp_path: Path) -> SettingsStore:
    store = SettingsStore(data_dir=tmp_path / "app-config")
    store.settings.default_projects_root = tmp_path / "projects"
    return store


@pytest.fixture
def event_bus() -> EventBus:
    return EventBus()


@pytest.fixture
def manager(settings_store: SettingsStore, event_bus: EventBus) -> ProjectManager:
    return ProjectManager(settings_store, event_bus=event_bus)
