from __future__ import annotations

from pathlib import Path

import pytest

from animation_factory.core.config import SettingsStore
from animation_factory.core.events import EventBus
from animation_factory.core.project_manager import ProjectManager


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
