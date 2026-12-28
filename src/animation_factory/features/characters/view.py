"""Characters workspace: character list, reference art, and animation definitions."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft

from ...core.models import Animation, Character, Project
from ...ui.components.primitives import (
    badge,
    card,
    card_header,
    divider,
    empty_state,
    icon_button,
    icon_chip,
    info_pair,
    page_header,
    primary_button,
    secondary_button,
)
from ...ui.components.thumbnails import thumbnail_from_file
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

CHARACTER_LIST_WIDTH = 280
REFERENCE_THUMB_SIZE = 120


def _total_frames(character: Character) -> int:
    return sum(len(animation.frames) for animation in character.animations)


def build_characters_view(app: "FactoryApp") -> ft.Control:
    project = app.current_project
    header = page_header(
        "Characters",
        "Character workspaces, reference art, and animation definitions.",
        actions=(
            [
                primary_button(
                    "New Character",
                    icon=ft.Icons.ADD,
                    on_click=app.request_new_character,
                )
            ]
            if project is not None
            else []
        ),
    )

    if project is None:
        onboarding = card(
            empty_state(
                icon=ft.Icons.GROUPS_OUTLINED,
                title="No project open",
                message=(
                    "Create or open a project to organize characters, reference images, "
                    "and animations."
                ),
                actions=[
                    primary_button(
                        "New Project", icon=ft.Icons.ADD, on_click=app.request_new_project
                    ),
                    secondary_button(
                        "Open Project",
                        icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                        on_click=app.request_open_project,
                    ),
                ],
            ),
            padding=24,
        )
        return ft.Column(controls=[header, onboarding], spacing=18, tight=True)

    if not project.characters:
        onboarding = card(
            empty_state(
                icon=ft.Icons.GROUPS_OUTLINED,
                title="No characters yet",
                message=(
                    "Create a character workspace to organize reference art and animation "
                    "presets such as Idle, Walk, Run, and Attack."
                ),
                actions=[
                    primary_button(
                        "New Character",
                        icon=ft.Icons.ADD,
                        on_click=app.request_new_character,
                    )
                ],
            ),
            padding=24,
        )
        return ft.Column(controls=[header, onboarding], spacing=18, tight=True)

    selected = next(
        (
            character
            for character in project.characters
            if character.id == app.selected_character_id
        ),
        project.characters[0],
    )

    body = ft.Row(
        controls=[
            _character_list_card(app, project, selected),
            ft.Column(
                controls=[
                    _character_header_card(app, project, selected),
                    _references_card(app, project, selected),
                    _animations_card(app, selected),
                ],
                spacing=16,
                tight=True,
                expand=True,
            ),
        ],
        spacing=16,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )
    return ft.Column(controls=[header, body], spacing=18, tight=True)


def _character_list_card(
    app: "FactoryApp", project: Project, selected: Character
) -> ft.Control:
    rows: list[ft.Control] = []
    for index, character in enumerate(project.characters):
        if index:
            rows.append(divider())
        rows.append(_character_list_row(app, character, character.id == selected.id))

    return card(
        ft.Column(
            controls=[
                card_header(
                    "Characters",
                    f"{len(project.characters)} in this project",
                ),
                ft.Column(controls=rows, spacing=4, tight=True),
            ],
            spacing=12,
            tight=True,
        ),
        padding=14,
        width=CHARACTER_LIST_WIDTH,
    )


def _character_list_row(
    app: "FactoryApp", character: Character, is_selected: bool
) -> ft.Control:
    return ft.Container(
        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
        border_radius=8,
        bgcolor=COLORS.accent_soft if is_selected else None,
        ink=True,
        on_click=partial(app.select_character, character.id),
        content=ft.Row(
            controls=[
                icon_chip(
                    ft.Icons.PERSON_OUTLINE,
                    color=COLORS.accent if is_selected else COLORS.text_muted,
                    bgcolor=COLORS.surface_alt,
                    size=32,
                    icon_size=17,
                ),
                ft.Column(
                    controls=[
                        ft.Text(
                            character.name,
                            size=13,
                            weight=ft.FontWeight.W_600 if is_selected else ft.FontWeight.W_500,
                            color=COLORS.text,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Text(
                            f"{len(character.animations)} animations · {_total_frames(character)} frames",
                            size=11,
                            color=COLORS.text_muted if is_selected else COLORS.text_dim,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                    spacing=1,
                    tight=True,
                    expand=True,
                ),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


def _character_header_card(
    app: "FactoryApp", project: Project, character: Character
) -> ft.Control:
    attr_controls: list[ft.Control] = []
    if character.art_style:
        attr_controls.append(
            badge(character.art_style, color=COLORS.purple, bgcolor=COLORS.purple_soft)
        )
    attr_controls.append(
        badge(
            f"{len(character.animations)} animations",
            color=COLORS.info,
            bgcolor=COLORS.info_soft,
        )
    )

    header = ft.Row(
        controls=[
            icon_chip(
                ft.Icons.PERSON_OUTLINE,
                color=COLORS.accent,
                bgcolor=COLORS.accent_soft,
                size=44,
                icon_size=23,
            ),
            ft.Column(
                controls=[
                    ft.Text(
                        character.name,
                        size=20,
                        weight=ft.FontWeight.BOLD,
                        color=COLORS.text,
                    ),
                    ft.Text(
                        character.description or "No description provided.",
                        size=12,
                        color=COLORS.text_muted,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.Row(controls=attr_controls, spacing=6, wrap=True, run_spacing=6),
                ],
                spacing=4,
                tight=True,
                expand=True,
            ),
            ft.Row(
                controls=[
                    secondary_button(
                        "Edit",
                        icon=ft.Icons.EDIT_OUTLINED,
                        on_click=partial(app.request_edit_character, character.id),
                    ),
                    icon_button(
                        ft.Icons.DELETE_OUTLINE,
                        tooltip="Delete character",
                        color=COLORS.error,
                        on_click=partial(app.request_delete_character, character.id),
                    ),
                ],
                spacing=6,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ],
        spacing=14,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )

    width = character.frame_width if character.frame_width is not None else project.frame_width
    height = (
        character.frame_height if character.frame_height is not None else project.frame_height
    )
    size_source = "custom" if character.frame_width is not None else "project default"
    pivot = character.pivot
    pivot_label = pivot.mode.label
    if pivot.mode.value == "custom" and pivot.x is not None and pivot.y is not None:
        pivot_label = f"Custom ({pivot.x:g}, {pivot.y:g})"

    facts = ft.Row(
        controls=[
            info_pair("Frame size", f"{width} × {height} px ({size_source})"),
            info_pair("Pivot", pivot_label),
            info_pair("Animations", str(len(character.animations))),
            info_pair("Frames", str(_total_frames(character))),
            info_pair("Character ID", character.id[:12]),
        ],
        spacing=16,
        run_spacing=12,
        wrap=True,
    )

    return card(
        ft.Column(controls=[header, facts], spacing=14, tight=True),
        padding=18,
    )


def _references_card(
    app: "FactoryApp", project: Project, character: Character
) -> ft.Control:
    header = card_header(
        "Reference images",
        "Originals are copied into the project's sources folder and never modified.",
        trailing=secondary_button(
            "Add Images",
            icon=ft.Icons.ADD,
            on_click=partial(app.request_add_reference_images, character.id),
        ),
    )

    if not character.reference_images:
        body: ft.Control = empty_state(
            icon=ft.Icons.IMAGE_OUTLINED,
            title="No reference images",
            message=(
                "Add character reference art so it stays visible while building "
                "animations."
            ),
            compact=True,
        )
    else:
        tiles = [
            _reference_tile(app, project, character, relative_path)
            for relative_path in character.reference_images
        ]
        body = ft.Row(controls=tiles, spacing=10, run_spacing=10, wrap=True)

    return card(
        ft.Column(controls=[header, body], spacing=12, tight=True),
        padding=18,
    )


def _reference_tile(
    app: "FactoryApp", project: Project, character: Character, relative_path: str
) -> ft.Control:
    thumbnail: bytes | None = None
    if project.directory is not None:
        thumbnail = thumbnail_from_file(
            project.directory / relative_path,
            size=REFERENCE_THUMB_SIZE,
            checkerboard=True,
        )

    if thumbnail:
        preview: ft.Control = ft.Image(
            src=thumbnail,
            width=REFERENCE_THUMB_SIZE,
            height=REFERENCE_THUMB_SIZE,
            fit=ft.BoxFit.CONTAIN,
            border_radius=6,
        )
    else:
        preview = ft.Icon(ft.Icons.IMAGE_OUTLINED, color=COLORS.text_dim, size=32)

    name = Path(relative_path).name
    return ft.Container(
        width=REFERENCE_THUMB_SIZE + 32,
        padding=8,
        bgcolor=COLORS.surface_alt,
        border=ft.Border.all(1, COLORS.border),
        border_radius=10,
        content=ft.Column(
            controls=[
                ft.Container(
                    width=REFERENCE_THUMB_SIZE,
                    height=REFERENCE_THUMB_SIZE,
                    alignment=ft.Alignment.CENTER,
                    content=preview,
                ),
                ft.Row(
                    controls=[
                        ft.Container(
                            tooltip=relative_path,
                            expand=True,
                            content=ft.Text(
                                name,
                                size=11,
                                color=COLORS.text,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                        ),
                        icon_button(
                            ft.Icons.CLOSE,
                            tooltip="Remove from character (source file stays)",
                            color=COLORS.text_dim,
                            on_click=partial(
                                app.request_remove_reference_image,
                                character.id,
                                relative_path,
                            ),
                        ),
                    ],
                    spacing=2,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=4,
            tight=True,
        ),
    )


def _animations_card(app: "FactoryApp", character: Character) -> ft.Control:
    header_actions: list[ft.Control] = []
    if any(animation.frames for animation in character.animations):
        header_actions.append(
            secondary_button(
                "Batch Process",
                icon=ft.Icons.TUNE,
                on_click=partial(app.request_batch_process, character.id),
                tooltip="Run all processing stages for several animations at once",
            )
        )
    header_actions.extend(
        [
            secondary_button(
                "New Animation",
                icon=ft.Icons.ADD,
                on_click=partial(app.request_new_animation, character.id),
            ),
            primary_button(
                "Import Frames",
                icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                # Bind all optional parameters: Flet passes an Event to any
                # callback whose signature still has one unbound parameter.
                on_click=partial(app.request_import_frames, character.id, None),
            ),
        ]
    )
    header = card_header(
        "Animations",
        "Each animation owns its FPS, loop setting, playback direction, and frame order.",
        trailing=ft.Row(
            controls=header_actions,
            spacing=8,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    if not character.animations:
        body: ft.Control = empty_state(
            icon=ft.Icons.MOVIE_OUTLINED,
            title="No animations yet",
            message=(
                "Create an animation (Idle, Walk, Run, Attack, …) or import a sprite sheet "
                "to create one while importing frames."
            ),
            compact=True,
        )
    else:
        rows: list[ft.Control] = []
        for index, animation in enumerate(character.animations):
            if index:
                rows.append(ft.Container(height=2))
            rows.append(_animation_row(app, character, animation))
        body = ft.Column(controls=rows, spacing=8, tight=True)

    return card(
        ft.Column(controls=[header, body], spacing=12, tight=True),
        padding=18,
    )


def _animation_row(
    app: "FactoryApp", character: Character, animation: Animation
) -> ft.Control:
    frame_badge = badge(
        f"{len(animation.frames)} frame{'s' if len(animation.frames) != 1 else ''}",
        color=COLORS.success if animation.frames else COLORS.text_muted,
        bgcolor=COLORS.success_soft if animation.frames else COLORS.surface,
    )
    config_text = (
        f"{animation.fps} FPS · {'Loop' if animation.loop else 'Play once'} · "
        f"{animation.playback_direction.label}"
    )
    return ft.Container(
        padding=12,
        bgcolor=COLORS.surface_alt,
        border=ft.Border.all(1, COLORS.border),
        border_radius=10,
        content=ft.Row(
            controls=[
                icon_chip(
                    ft.Icons.MOVIE_OUTLINED,
                    color=COLORS.purple,
                    bgcolor=COLORS.purple_soft,
                    size=36,
                    icon_size=19,
                ),
                ft.Column(
                    controls=[
                        ft.Row(
                            controls=[
                                ft.Text(
                                    animation.name,
                                    size=14,
                                    weight=ft.FontWeight.W_600,
                                    color=COLORS.text,
                                    max_lines=1,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                frame_badge,
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Text(config_text, size=12, color=COLORS.text_muted),
                    ],
                    spacing=3,
                    tight=True,
                    expand=True,
                ),
                ft.Row(
                    controls=[
                        icon_button(
                            ft.Icons.TUNE,
                            tooltip="Process frames (background, normalize, align)",
                            color=COLORS.accent,
                            on_click=partial(
                                app.request_process_frames,
                                character.id,
                                animation.id,
                            ),
                        ),
                        icon_button(
                            ft.Icons.EDIT_OUTLINED,
                            tooltip="Edit animation",
                            on_click=partial(
                                app.request_edit_animation,
                                character.id,
                                animation.id,
                            ),
                        ),
                        icon_button(
                            ft.Icons.CONTENT_COPY_OUTLINED,
                            tooltip="Duplicate animation",
                            on_click=partial(
                                app.request_duplicate_animation,
                                character.id,
                                animation.id,
                            ),
                        ),
                        icon_button(
                            ft.Icons.DELETE_OUTLINE,
                            tooltip="Delete animation",
                            color=COLORS.error,
                            on_click=partial(
                                app.request_delete_animation,
                                character.id,
                                animation.id,
                            ),
                        ),
                    ],
                    spacing=2,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


__all__ = ["build_characters_view"]
