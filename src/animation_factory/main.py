"""Entry point for the Komaya desktop application."""

from __future__ import annotations

import argparse

import flet as ft

from .core import generation_service
from .core.config import SettingsStore, get_app_version
from .ui.app import FactoryApp
from .ui.brand import ASSETS_DIR


def main(page: ft.Page) -> None:
    FactoryApp(page, settings_store=SettingsStore()).start()


def build_command(argv: list[str]) -> int:
    """``komaya build RECIPE --project DIR``: run one clip without the window."""
    import logging
    import sys
    from pathlib import Path

    from .core import pipeline_service
    from .core.generation_service import GenerationError, make_generator, make_video_generator
    from .core.project_manager import ProjectError, ProjectManager
    from .utils.files import slugify

    parser = argparse.ArgumentParser(
        prog="komaya build",
        description=(
            "Make, process, check and export one animation clip from a recipe. Video recipes "
            "cut their frames from a video (made with the route chosen in Settings, or the "
            "recipe's own file); sheet recipes cut them from a sprite sheet drawn by the image "
            "route (or the recipe's own sheet); frame recipes draw each frame. Never approves "
            "the result."
        ),
    )
    parser.add_argument("recipe", help="clip recipe (.json)")
    parser.add_argument(
        "--project", required=True,
        help="project folder; created (with the recipe's character) if it does not exist",
    )
    parser.add_argument("--no-generate", action="store_true", help="only use frames, a video or a sheet already on disk")
    parser.add_argument("--regenerate", action="store_true", help="generate every frame again")
    parser.add_argument("--no-export", action="store_true", help="stop after the quality check")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    def say(message: str) -> None:
        print(message, flush=True)

    store = SettingsStore()
    generation_service.use_saved_keys(store.environment)  # keys typed in Settings
    manager = ProjectManager(store)
    try:
        recipe, base = pipeline_service.load_recipe(args.recipe)
        folder = Path(args.project).expanduser().resolve()
        # New projects get a slugged folder name, so look there too on a rerun.
        existing = [
            path for path in (folder, folder.parent / slugify(folder.name))
            if (path / "project.json").is_file()
        ]
        if existing:
            project = manager.open_project(existing[0])
        else:
            project = manager.create_project(folder.name, parent_dir=folder.parent)
        say(f"Project: {project.directory}")
        generation = store.settings.generation
        generator = video_generator = None
        if not args.no_generate:
            if recipe.sheet is not None:
                if not recipe.sheet.file:
                    generator = make_generator(generation, store.data_dir)
            elif recipe.video is None:
                generator = make_generator(generation, store.data_dir)
            elif not recipe.video.file:
                video_generator = make_video_generator(generation, store.data_dir)
        result = pipeline_service.run_pipeline(
            manager, project, recipe, base, generator,
            video_generator=video_generator,
            attempts=generation.max_attempts,
            regenerate=args.regenerate,
            export=not args.no_export,
            log=say,
        )
    except (GenerationError, ProjectError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1
    say(result.summary())
    return 0


def cli(argv: list[str] | None = None) -> None:
    import sys

    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["build"]:
        raise SystemExit(build_command(args[1:]))
    parser = argparse.ArgumentParser(
        prog="animation-factory",
        description=(
            "Komaya: turn drawn animation frames into Godot 4 assets. "
            "Run 'komaya build --help' to process a clip without the window."
        ),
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
