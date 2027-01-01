"""Komaya's settings in one SQLite file, with API keys encrypted.

``komaya.db`` in the app's data folder holds two tables:

* ``settings``: one row per setting (the fields of :class:`AppSettings`), the
  value as JSON;
* ``secrets``: API keys and tokens, each encrypted with Fernet
  (AES-128 in CBC mode with an HMAC, from the ``cryptography`` package).

The key that unlocks the secrets is never in the file. It lives in the
system's keychain (the macOS Keychain, Windows Credential Manager or the
Secret Service on Linux, through ``keyring``), one per data folder, and is
made the first time a secret is saved. A copied ``komaya.db`` therefore
shows the settings but not the keys.

No Flet imports.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

DB_NAME = "komaya.db"
KEYCHAIN_SERVICE = "Komaya"
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS secrets (
    name TEXT PRIMARY KEY,
    value BLOB NOT NULL,
    updated_at TEXT NOT NULL
);
"""
# The environment variable names Komaya reads keys from; saved keys use the same names.
SECRET_NAMES: dict[str, str] = {
    "OPENAI_API_KEY": "OpenAI",
    "GEMINI_API_KEY": "Google Gemini",
    "XAI_API_KEY": "xAI",
    "OPENAI_COMPATIBLE_API_KEY": "Other service",
    "ELEVENLABS_API_KEY": "ElevenLabs",
    "FAL_KEY": "fal.ai",
    "KOMAYA_MCP_TOKEN": "MCP server token",
}


class Keychain(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def delete_password(self, service: str, username: str) -> None: ...


class SecretsUnavailable(RuntimeError):
    """The system keychain can't be used, so keys can't be saved (environment variables still work)."""


def _system_keychain() -> Keychain:
    import keyring

    return keyring


class SettingsDatabase:
    """Reads and writes ``komaya.db``. Each call opens and closes its own connection."""

    def __init__(self, path: Path, *, keychain: Keychain | None = None) -> None:
        self.path = Path(path)
        self._keychain = keychain
        self._fernet = None

    # ---------------------------------------------------------- connection

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5)
        connection.executescript(SCHEMA)
        return connection

    # ------------------------------------------------------------ settings

    def read_settings(self) -> dict | None:
        """Every saved setting as a dict, or None when nothing is saved yet."""
        if not self.path.exists():
            return None
        with closing(self._connect()) as db:
            rows = db.execute("SELECT name, value FROM settings").fetchall()
        return {name: json.loads(value) for name, value in rows} if rows else None

    def write_settings(self, values: Mapping[str, object]) -> None:
        """Replace all settings in one transaction: a crash leaves the old ones whole."""
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM settings")
            db.executemany(
                "INSERT INTO settings (name, value) VALUES (?, ?)",
                [(name, json.dumps(value)) for name, value in values.items()],
            )

    # ------------------------------------------------------------- secrets

    @property
    def _account(self) -> str:
        # One lock key per data folder, so a test or portable folder never shares keys.
        digest = hashlib.sha256(str(self.path.resolve()).encode()).hexdigest()[:16]
        return f"settings-key {digest}"

    def _cipher(self, *, create: bool):
        if self._fernet is not None:
            return self._fernet
        from cryptography.fernet import Fernet

        try:
            keychain = self._keychain or _system_keychain()
            key = keychain.get_password(KEYCHAIN_SERVICE, self._account)
            if key is None:
                if not create:
                    return None
                key = Fernet.generate_key().decode()
                keychain.set_password(KEYCHAIN_SERVICE, self._account, key)
        except Exception as exc:  # any keychain backend problem  # noqa: BLE001
            raise SecretsUnavailable(
                f"The system keychain could not be used ({exc}). Keys can still come from environment variables."
            ) from exc
        self._fernet = Fernet(key.encode())
        return self._fernet

    def save_secret(self, name: str, value: str) -> None:
        value = value.strip()
        if not value:
            raise ValueError("The key is empty.")
        token = self._cipher(create=True).encrypt(value.encode())
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO secrets (name, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (name, token, datetime.now(UTC).isoformat()),
            )

    def remove_secret(self, name: str) -> None:
        if not self.path.exists():
            return
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM secrets WHERE name = ?", (name,))

    def secret_names(self) -> set[str]:
        """Which secrets are saved (no keychain needed)."""
        if not self.path.exists():
            return set()
        with closing(self._connect()) as db:
            return {row[0] for row in db.execute("SELECT name FROM secrets")}

    def secrets(self) -> dict[str, str]:
        """Every saved secret, decrypted. A secret that no longer opens (lost lock key) is left out."""
        if not self.path.exists():
            return {}
        with closing(self._connect()) as db:
            rows = db.execute("SELECT name, value FROM secrets").fetchall()
        if not rows:
            return {}
        cipher = self._cipher(create=False)
        if cipher is None:
            return {}
        from cryptography.fernet import InvalidToken

        opened: dict[str, str] = {}
        for name, token in rows:
            try:
                opened[name] = cipher.decrypt(bytes(token)).decode()
            except InvalidToken:
                continue
        return opened


__all__ = ["DB_NAME", "SECRET_NAMES", "Keychain", "SecretsUnavailable", "SettingsDatabase"]
