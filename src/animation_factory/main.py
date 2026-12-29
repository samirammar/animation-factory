"""Entry point for the Komaya desktop application."""

from __future__ import annotations

import argparse

import flet as ft

from .core.config import SettingsStore, get_app_version
from .ui.app import FactoryApp
from .ui.brand import ASSETS_DIR


def main(page: ft.Page) -> None:
    FactoryApp(page, settings_store=SettingsStore()).start()


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="animation-factory",
        description="Komaya: turn drawn animation frames into Godot 4 assets.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {get_app_version()}",
    )
    # Unknown arguments are left to Flet for developer-mode launches.
    parser.parse_known_args(argv)
    ft.run(main, assets_dir=str(ASSETS_DIR))


if __name__ == "__main__":
    cli()
