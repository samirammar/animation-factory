"""Entry point for the Animation Factory desktop application."""

from __future__ import annotations

import flet as ft

from .core.config import SettingsStore
from .ui.app import FactoryApp


def main(page: ft.Page) -> None:
    FactoryApp(page, settings_store=SettingsStore()).start()


def cli() -> None:
    ft.run(main)


if __name__ == "__main__":
    cli()
