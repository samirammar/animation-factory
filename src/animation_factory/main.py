"""Entry point for the Animation Factory desktop application."""

from __future__ import annotations

import argparse

import flet as ft

from .core.config import SettingsStore, get_app_version
from .ui.app import FactoryApp


def main(page: ft.Page) -> None:
    FactoryApp(page, settings_store=SettingsStore()).start()


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="animation-factory",
        description="Desktop production tool for Godot 4 animation assets.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {get_app_version()}",
    )
    # Unknown arguments are left to Flet for developer-mode launches.
    parser.parse_known_args(argv)
    ft.run(main)


if __name__ == "__main__":
    cli()
