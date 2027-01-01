"""Application-level configuration, platform paths, and settings persistence."""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
from collections import ChainMap
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path

from pydantic import ValidationError

from ..utils.files import read_json
from .constants import APP_NAME, CONFIG_FILE_NAME, DISTRIBUTION_NAME
from .models import AppSettings, RecentProject, utcnow
from .settings_db import DB_NAME, Keychain, SecretsUnavailable, SettingsDatabase

logger = logging.getLogger(__name__)

__all__ = [
    "APP_NAME",
    "APP_VERSION",
    "SettingsStore",
    "get_app_data_dir",
    "get_app_version",
]


def get_app_version() -> str:
    try:
        return metadata.version(DISTRIBUTION_NAME)
    except metadata.PackageNotFoundError:
        return "0.1.0"


APP_VERSION = get_app_version()


def get_app_data_dir() -> Path:
    """Directory holding application settings.

    ``ANIMATION_FACTORY_DATA_DIR`` overrides the platform default, which is useful
    for portable installs and tests.
    """
    override = os.environ.get("ANIMATION_FACTORY_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "animation-factory"


class SettingsStore:
    """Loads and saves :class:`AppSettings` in ``komaya.db`` (SQLite), and keeps API keys encrypted there.

    An older ``settings.json`` is moved into the database the first time and
    kept as ``settings.json.migrated``. A broken database is moved aside
    (``komaya.db.corrupt``) and defaults are used, so bad state can never
    prevent the application from starting.
    """

    def __init__(self, data_dir: str | Path | None = None, *, keychain: Keychain | None = None) -> None:
        self._data_dir = Path(data_dir).expanduser() if data_dir is not None else get_app_data_dir()
        self._path = self._data_dir / DB_NAME
        self._json_path = self._data_dir / CONFIG_FILE_NAME
        self.db = SettingsDatabase(self._path, keychain=keychain)
        self._settings: AppSettings | None = None
        self.load_error: str | None = None

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    @property
    def path(self) -> Path:
        return self._path

    @property
    def settings(self) -> AppSettings:
        if self._settings is None:
            self._settings = self._load()
        return self._settings

    def reload(self) -> AppSettings:
        self._settings = self._load()
        return self._settings

    def _load(self) -> AppSettings:
        self.load_error = None
        try:
            saved = self.db.read_settings()
            if saved is not None:
                return AppSettings.model_validate(saved)
        except (sqlite3.DatabaseError, ValueError, ValidationError) as exc:
            self.load_error = f"Could not read settings from {self._path}: {exc}"
            logger.warning("%s. Using defaults.", self.load_error)
            self._quarantine(self._path)
            return AppSettings()
        return self._migrate_json()

    def _migrate_json(self) -> AppSettings:
        """Bring settings from the old settings.json into the database, once."""
        if not self._json_path.exists():
            return AppSettings()
        try:
            raw = read_json(self._json_path)
            if not isinstance(raw, dict):
                raise ValueError("settings root must be a JSON object")
            settings = AppSettings.model_validate(raw)
        except (OSError, ValueError) as exc:
            self.load_error = f"Could not read settings from {self._json_path}: {exc}"
            logger.warning("%s. Using defaults.", self.load_error)
            self._quarantine(self._json_path)
            return AppSettings()
        self._write(settings)
        try:
            os.replace(self._json_path, self._json_path.with_name(f"{self._json_path.name}.migrated"))
        except OSError:
            logger.debug("Could not rename the old settings file", exc_info=True)
        return settings

    @staticmethod
    def _quarantine(path: Path) -> None:
        try:
            os.replace(path, path.with_name(f"{path.name}.corrupt"))
        except OSError:
            logger.debug("Could not move broken settings aside", exc_info=True)

    def _write(self, settings: AppSettings) -> None:
        self.db.write_settings(settings.model_dump(mode="json"))

    def save(self) -> None:
        self._write(self.settings)
        self.load_error = None

    # ------------------------------------------------------------- keys

    def environment(self) -> Mapping[str, str]:
        """Environment variables first, then the keys saved (encrypted) in Komaya."""
        try:
            saved = self.db.secrets()
        except (SecretsUnavailable, sqlite3.DatabaseError):
            logger.warning("Saved keys could not be opened; using environment variables only.", exc_info=True)
            saved = {}
        return ChainMap(dict(os.environ), saved)

    def save_key(self, name: str, value: str) -> None:
        self.db.save_secret(name, value)

    def remove_key(self, name: str) -> None:
        self.db.remove_secret(name)

    def saved_keys(self) -> set[str]:
        try:
            return self.db.secret_names()
        except sqlite3.DatabaseError:
            return set()

    def record_recent_project(self, directory: str | Path, name: str) -> None:
        """Move ``directory`` to the front of the recent list and remember it."""
        settings = self.settings
        resolved = Path(directory).expanduser().resolve()
        remaining = [
            entry
            for entry in settings.recent_projects
            if not self._same_path(entry.path, resolved)
        ]
        remaining.insert(
            0,
            RecentProject(path=resolved, name=name.strip() or resolved.name, last_opened=utcnow()),
        )
        settings.recent_projects = remaining[: settings.max_recent_projects]
        settings.last_project_path = resolved
        self.save()

    def remove_recent_project(self, directory: str | Path) -> None:
        settings = self.settings
        resolved = Path(directory).expanduser().resolve()
        remaining = [
            entry
            for entry in settings.recent_projects
            if not self._same_path(entry.path, resolved)
        ]
        changed = len(remaining) != len(settings.recent_projects)
        if changed:
            settings.recent_projects = remaining
        if settings.last_project_path is not None and self._same_path(
            settings.last_project_path, resolved
        ):
            settings.last_project_path = None
            changed = True
        if changed:
            self.save()

    def clear_recent_projects(self) -> None:
        settings = self.settings
        settings.recent_projects = []
        settings.last_project_path = None
        self.save()

    def set_last_project(self, directory: str | Path | None) -> None:
        settings = self.settings
        resolved = Path(directory).expanduser().resolve() if directory is not None else None
        if resolved != settings.last_project_path:
            settings.last_project_path = resolved
            self.save()

    @staticmethod
    def _same_path(left: Path, right: Path) -> bool:
        return Path(left).expanduser().resolve() == Path(right).expanduser().resolve()
