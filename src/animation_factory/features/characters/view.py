"""Characters workspace: character list, reference art, and animation definitions."""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import flet as ft

from ...core.models import Animation, Character, PivotMode, Project
from ...ui.components.primitives import (
    big_number,
    card,
    compact_text_button,
    empty_state,
    icon_button,
    page_header,
    primary_button,
    secondary_button,
    stage,
)
from ...core import processing_service
from ...processing.image_loader import load_rgba
from ...ui.components.thumbnails import render_thumbnail, thumbnail_from_file
from ...ui.theme import COLORS
from .art_dialog import open_character_art_dialog

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

CHARACTER_LIST_WIDTH = 264
HERO_STAGE_SIZE = 232
HERO_THUMB_SIZE = 184
STRIP_THUMB_SIZE = 64
FILMSTRIP_LIMIT = 10
FILMSTRIP_THUMB = 36

logger = logging.getLogger(__name__)
# (path, mtime_ns) -> PNG bytes, so refreshes never decode the same frame twice.
_FILMSTRIP_CACHE: dict[tuple[str, int], bytes] = {}
_FILMSTRIP_CACHE_MAX = 600


def _total_frames(character: Character) -> int:
    return sum(len(animation.frames) for animation in character.animations)


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _frame_size_text(project: Project, character: Character) -> str:
    width = character.frame_width if character.frame_width is not None else project.frame_width
    height = (
        character.frame_height if character.frame_height is not None else project.frame_height
    )
    source = "" if character.frame_width is not None else " (project default)"
    return f"{width}×{height} px{source}"


def _pivot_text(character: Character) -> str:
    pivot = character.pivot
    if pivot.mode is PivotMode.CUSTOM:
        if pivot.x is not None and pivot.y is not None:
            return f"custom pivot at ({pivot.x:g}, {pivot.y:g})"
        return "custom pivot"
    return f"{pivot.mode.label.lower()} pivot"


def _playback_text(animation: Animation) -> str:
    return (
        f"{animation.fps} fps, {'loops' if animation.loop else 'plays once'}, "
        f"{animation.playback_direction.label.lower()}"
    )


def _open_in_studio(app: "FactoryApp", character_id: str, animation_id: str) -> None:
    app.selected_character_id = character_id
    app.selected_animation_id = animation_id
    app.navigate("animation_studio")


def build_characters_view(app: "FactoryApp") -> ft.Control:
    project = app.current_project
    header = page_header(
        "Characters",
        "Reference art and the animations each character owns.",
        actions=(
            [
                primary_button(
                    "New character",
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
                        "New project", icon=ft.Icons.ADD, on_click=app.request_new_project
                    ),
                    secondary_button(
                        "Open project",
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
                    "Create a character to hold its reference art and animations "
                    "such as Idle, Walk, Run, and Attack."
                ),
                actions=[
                    primary_button(
                        "New character",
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
            _character_list(app, project, selected),
            ft.Column(
                controls=[
                    _character_card(app, project, selected),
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


# ------------------------------------------------------------ character list


def _character_list(
    app: "FactoryApp", project: Project, selected: Character
) -> ft.Control:
    rows = [
        _character_list_row(app, character, character.id == selected.id)
        for character in project.characters
    ]
    return ft.Container(
        width=CHARACTER_LIST_WIDTH,
        bgcolor=COLORS.surface,
        border=ft.Border.all(1, COLORS.border),
        border_radius=14,
        padding=10,
        content=ft.Column(
            controls=[
                ft.Container(
                    padding=ft.Padding.only(left=8, right=8, top=6, bottom=4),
                    content=ft.Row(
                        controls=[
                            ft.Text(
                                "All characters",
                                size=13,
                                weight=ft.FontWeight.W_600,
                                color=COLORS.text,
                                expand=True,
                            ),
                            ft.Text(
                                str(len(project.characters)),
                                size=12,
                                color=COLORS.text_dim,
                            ),
                        ],
                    ),
                ),
                *rows,
            ],
            spacing=2,
            tight=True,
        ),
    )


def _character_list_row(
    app: "FactoryApp", character: Character, is_selected: bool
) -> ft.Control:
    initial = (character.name.strip()[:1] or "?").upper()
    return ft.Container(
        padding=ft.Padding.symmetric(horizontal=8, vertical=8),
        border_radius=10,
        bgcolor=COLORS.accent_soft if is_selected else None,
        ink=True,
        on_click=partial(app.select_character, character.id),
        tooltip=None if is_selected else f"Show {character.name}",
        content=ft.Row(
            controls=[
                stage(
                    ft.Text(
                        initial,
                        size=15,
                        weight=ft.FontWeight.W_600,
                        color=COLORS.text if is_selected else COLORS.text_muted,
                    ),
                    width=36,
                    height=36,
                    radius=9,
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
                            f"{_plural(len(character.animations), 'animation')}, "
                            f"{_plural(_total_frames(character), 'frame')}",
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


# ------------------------------------------------------------ character card


def _reference_thumbnail(project: Project, relative_path: str, size: int) -> bytes | None:
    if project.directory is None:
        return None
    return thumbnail_from_file(project.directory / relative_path, size=size, checkerboard=True)


def _character_card(
    app: "FactoryApp", project: Project, character: Character
) -> ft.Control:
    # Each reference image is decoded once: the first at hero size (also reused,
    # scaled down, in the strip), the rest at strip size.
    references = list(character.reference_images)
    thumbs: list[bytes | None] = []
    for index, relative_path in enumerate(references):
        size = HERO_THUMB_SIZE if index == 0 else STRIP_THUMB_SIZE
        thumbs.append(_reference_thumbnail(project, relative_path, size))

    hero = _hero_stage(app, character, thumbs[0] if thumbs else None, bool(references))

    title_row = ft.Row(
        controls=[
            ft.Container(
                expand=True,
                tooltip=f"Character ID {character.id}",
                content=ft.Text(
                    character.name,
                    size=24,
                    weight=ft.FontWeight.W_600,
                    color=COLORS.text,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ),
            secondary_button(
                "Edit",
                icon=ft.Icons.EDIT_OUTLINED,
                on_click=partial(app.request_edit_character, character.id),
                tooltip="Edit name, frame size, and pivot",
            ),
            icon_button(
                ft.Icons.DELETE_OUTLINE,
                tooltip="Delete character",
                color=COLORS.error,
                on_click=partial(app.request_delete_character, character.id),
            ),
        ],
        spacing=6,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    details: list[ft.Control] = [title_row]
    if character.art_style:
        details.append(ft.Text(character.art_style, size=13, color=COLORS.text_muted))
    details.append(
        ft.Text(
            character.description or "No description yet.",
            size=13,
            color=COLORS.text_muted if character.description else COLORS.text_dim,
            max_lines=3,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
    )
    animation_count = len(character.animations)
    frame_count = _total_frames(character)
    details.append(
        ft.Container(
            padding=ft.Padding.only(top=6),
            content=ft.Row(
                controls=[
                    big_number(
                        animation_count, "animation" if animation_count == 1 else "animations"
                    ),
                    big_number(frame_count, "frame" if frame_count == 1 else "frames"),
                ],
                spacing=28,
            ),
        )
    )
    details.append(
        ft.Text(
            f"{_frame_size_text(project, character)}, {_pivot_text(character)}",
            size=12,
            color=COLORS.text_muted,
        )
    )
    if references:
        details.append(ft.Container(height=4))
        details.append(_reference_strip(app, character, references, thumbs))

    return card(
        ft.Row(
            controls=[
                hero,
                ft.Column(controls=details, spacing=6, tight=True, expand=True),
            ],
            spacing=22,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        padding=18,
    )


def _hero_stage(
    app: "FactoryApp",
    character: Character,
    thumbnail: bytes | None,
    has_references: bool,
) -> ft.Control:
    if thumbnail:
        content: ft.Control = ft.Image(
            src=thumbnail,
            width=HERO_THUMB_SIZE,
            height=HERO_THUMB_SIZE,
            fit=ft.BoxFit.CONTAIN,
            border_radius=8,
        )
    elif has_references:
        content = ft.Column(
            controls=[
                ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED, color=COLORS.text_dim, size=34),
                ft.Text(
                    "Reference image could not be read",
                    size=12,
                    color=COLORS.text_dim,
                    text_align=ft.TextAlign.CENTER,
                ),
            ],
            spacing=8,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
    else:
        content = ft.Column(
            controls=[
                ft.Icon(ft.Icons.IMAGE_OUTLINED, color=COLORS.text_dim, size=34),
                ft.Text(
                    "No reference art yet",
                    size=12,
                    color=COLORS.text_muted,
                    text_align=ft.TextAlign.CENTER,
                ),
                compact_text_button(
                    "Add images",
                    icon=ft.Icons.ADD,
                    on_click=partial(app.request_add_reference_images, character.id),
                    tooltip="Copy reference art into the project (originals stay untouched)",
                ),
                compact_text_button(
                    "Design with AI",
                    icon=ft.Icons.AUTO_AWESOME,
                    on_click=partial(open_character_art_dialog, app, character.id),
                    tooltip="Describe the character and have it drawn",
                ),
            ],
            spacing=6,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
    return stage(content, width=HERO_STAGE_SIZE, height=HERO_STAGE_SIZE)


def _reference_strip(
    app: "FactoryApp",
    character: Character,
    references: list[str],
    thumbs: list[bytes | None],
) -> ft.Control:
    tiles = [
        _reference_tile(app, character, relative_path, thumbnail)
        for relative_path, thumbnail in zip(references, thumbs, strict=True)
    ]
    return ft.Column(
        controls=[
            ft.Row(
                controls=[
                    ft.Text(
                        "Reference art",
                        size=13,
                        weight=ft.FontWeight.W_600,
                        color=COLORS.text,
                        expand=True,
                    ),
                    compact_text_button(
                        "Design with AI",
                        icon=ft.Icons.AUTO_AWESOME,
                        on_click=partial(open_character_art_dialog, app, character.id),
                        tooltip="Describe the character and have a new reference drawn",
                    ),
                    compact_text_button(
                        "Add images",
                        icon=ft.Icons.ADD,
                        on_click=partial(app.request_add_reference_images, character.id),
                        tooltip="Copy more reference art into the project",
                    ),
                ],
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            ft.Row(controls=tiles, spacing=10, run_spacing=10, wrap=True),
            ft.Text(
                "Originals are copied into the project and never changed.",
                size=11,
                color=COLORS.text_dim,
            ),
        ],
        spacing=8,
        tight=True,
    )


def _reference_tile(
    app: "FactoryApp",
    character: Character,
    relative_path: str,
    thumbnail: bytes | None,
) -> ft.Control:
    if thumbnail:
        preview: ft.Control = ft.Image(
            src=thumbnail,
            width=STRIP_THUMB_SIZE - 8,
            height=STRIP_THUMB_SIZE - 8,
            fit=ft.BoxFit.CONTAIN,
            border_radius=5,
        )
    else:
        preview = ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED, color=COLORS.text_dim, size=22)

    name = Path(relative_path).name
    return ft.Container(
        width=STRIP_THUMB_SIZE + 24,
        content=ft.Column(
            controls=[
                ft.Container(
                    tooltip=relative_path,
                    content=stage(
                        preview,
                        width=STRIP_THUMB_SIZE + 24,
                        height=STRIP_THUMB_SIZE + 8,
                        radius=10,
                    ),
                ),
                ft.Row(
                    controls=[
                        ft.Text(
                            name,
                            size=11,
                            color=COLORS.text_muted,
                            max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            expand=True,
                        ),
                        ft.IconButton(
                            icon=ft.Icons.CLOSE,
                            tooltip="Remove from character (source file stays)",
                            icon_color=COLORS.text_dim,
                            icon_size=14,
                            width=24,
                            height=24,
                            padding=0,
                            on_click=partial(
                                app.request_remove_reference_image,
                                character.id,
                                relative_path,
                            ),
                        ),
                    ],
                    spacing=0,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=2,
            tight=True,
        ),
    )


# ------------------------------------------------------------ animations


def _animations_card(app: "FactoryApp", character: Character) -> ft.Control:
    header_actions: list[ft.Control] = []
    if any(animation.frames for animation in character.animations):
        header_actions.append(
            secondary_button(
                "Batch process",
                icon=ft.Icons.TUNE,
                on_click=partial(app.request_batch_process, character.id),
                tooltip="Run all processing stages for several animations at once",
            )
        )
    header_actions.extend(
        [
            secondary_button(
                "New animation",
                icon=ft.Icons.ADD,
                on_click=partial(app.request_new_animation, character.id),
            ),
            primary_button(
                "Import frames",
                icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                # Bind all optional parameters: Flet passes an Event to any
                # callback whose signature still has one unbound parameter.
                on_click=partial(app.request_import_frames, character.id, None),
                tooltip="Import a sprite sheet or frames into a new or existing animation",
            ),
        ]
    )
    header = ft.Row(
        controls=[
            ft.Column(
                controls=[
                    ft.Text(
                        "Animations",
                        size=15,
                        weight=ft.FontWeight.W_600,
                        color=COLORS.text,
                    ),
                    ft.Text(
                        "Each one keeps its own frame rate, looping, direction, and frame order.",
                        size=12,
                        color=COLORS.text_muted,
                    ),
                ],
                spacing=2,
                tight=True,
                expand=True,
            ),
            ft.Row(
                controls=header_actions,
                spacing=8,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ],
        spacing=12,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    if not character.animations:
        body: ft.Control = empty_state(
            icon=ft.Icons.MOVIE_OUTLINED,
            title="No animations yet",
            message=(
                "Create an animation such as Idle, Walk, Run, or Attack, or import a "
                "sprite sheet and create one while importing."
            ),
            compact=True,
        )
    else:
        body = ft.Column(
            controls=[
                _animation_row(app, character, animation)
                for animation in character.animations
            ],
            spacing=8,
            tight=True,
        )

    return card(
        ft.Column(controls=[header, body], spacing=14, tight=True),
        padding=18,
    )


def filmstrip_indices(count: int, limit: int = FILMSTRIP_LIMIT) -> list[int]:
    """Evenly spaced frame indices (always first and last) for a short strip."""
    if count <= 0:
        return []
    if count <= limit:
        return list(range(count))
    step = (count - 1) / (limit - 1)
    return sorted({round(i * step) for i in range(limit)})


def _filmstrip_thumb(path: Path) -> bytes:
    key = (str(path), path.stat().st_mtime_ns)
    cached = _FILMSTRIP_CACHE.get(key)
    if cached is None:
        cached = render_thumbnail(
            load_rgba(path), size=FILMSTRIP_THUMB, checkerboard=False, transparent=True
        )
        if len(_FILMSTRIP_CACHE) >= _FILMSTRIP_CACHE_MAX:
            _FILMSTRIP_CACHE.clear()
        _FILMSTRIP_CACHE[key] = cached
    return cached


def _load_filmstrip(
    project: Project, character_id: str, animation_id: str, indices: list[int]
) -> list[bytes]:
    bundle = processing_service.load_source_bundle(project, character_id, animation_id)
    return [_filmstrip_thumb(bundle.frames[i].path) for i in indices if i < len(bundle.frames)]


async def _fill_filmstrip(
    app: "FactoryApp",
    project: Project,
    character_id: str,
    animation_id: str,
    indices: list[int],
    images: list[ft.Image],
) -> None:
    try:
        thumbs = await asyncio.to_thread(
            _load_filmstrip, project, character_id, animation_id, indices
        )
    except Exception:  # missing files etc.: keep the placeholders
        logger.debug("Filmstrip load failed for %s/%s", character_id, animation_id, exc_info=True)
        return
    if app.current_project is not project or app.selected_section_id != "characters":
        return
    for image, data in zip(images, thumbs):
        image.src = data
        image.visible = True
    try:
        for image in images:
            image.update()
    except Exception:  # the row was rebuilt or removed meanwhile
        return


def _filmstrip(app: "FactoryApp", character: Character, animation: Animation) -> ft.Control:
    """A dark strip with sampled frames, so each row reads like a piece of film."""
    count = len(animation.frames)
    if count == 0:
        content: ft.Control = ft.Row(
            controls=[
                ft.Text("No frames yet", size=12, color=COLORS.text_dim),
                compact_text_button(
                    "Import frames",
                    icon=ft.Icons.FILE_UPLOAD_OUTLINED,
                    on_click=partial(
                        app.request_import_frames, character.id, animation.id
                    ),
                    tooltip=f"Import frames into {animation.name}",
                ),
            ],
            spacing=6,
            alignment=ft.MainAxisAlignment.CENTER,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
    else:
        indices = filmstrip_indices(count)
        images = [
            ft.Image(
                src=b"",
                width=FILMSTRIP_THUMB,
                height=FILMSTRIP_THUMB,
                fit=ft.BoxFit.CONTAIN,
                visible=False,
            )
            for _ in indices
        ]
        cells: list[ft.Control] = [
            ft.Container(
                width=FILMSTRIP_THUMB,
                height=FILMSTRIP_THUMB,
                border_radius=4,
                bgcolor=COLORS.stage_glow,
                content=image,
                tooltip=f"Frame {index + 1}",
            )
            for index, image in zip(indices, images)
        ]
        content = ft.Row(
            controls=cells,
            spacing=4,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        project = app.current_project
        if project is not None:
            app.page.run_task(
                _fill_filmstrip, app, project, character.id, animation.id, indices, images
            )
    return stage(
        ft.Container(content=content, padding=ft.Padding.symmetric(horizontal=8)),
        height=48,
        expand=True,
        radius=10,
    )


def _animation_menu(
    app: "FactoryApp", character: Character, animation: Animation
) -> ft.Control:
    def item(
        label: str, icon: ft.IconData, handler: object, *, color: str = COLORS.text
    ) -> ft.PopupMenuItem:
        return ft.PopupMenuItem(
            content=ft.Row(
                controls=[
                    ft.Icon(icon, size=17, color=color),
                    ft.Text(label, size=13, color=color),
                ],
                spacing=10,
                tight=True,
            ),
            height=40,
            on_click=handler,
        )

    return ft.PopupMenuButton(
        icon=ft.Icons.MORE_HORIZ,
        icon_color=COLORS.text_muted,
        icon_size=18,
        tooltip="More actions",
        bgcolor=COLORS.surface_alt,
        menu_position=ft.PopupMenuPosition.UNDER,
        items=[
            item(
                "Import frames",
                ft.Icons.FILE_UPLOAD_OUTLINED,
                partial(app.request_import_frames, character.id, animation.id),
            ),
            item(
                "Edit animation",
                ft.Icons.EDIT_OUTLINED,
                partial(app.request_edit_animation, character.id, animation.id),
            ),
            item(
                "Duplicate animation",
                ft.Icons.CONTENT_COPY_OUTLINED,
                partial(app.request_duplicate_animation, character.id, animation.id),
            ),
            ft.PopupMenuItem(),
            item(
                "Delete animation",
                ft.Icons.DELETE_OUTLINE,
                partial(app.request_delete_animation, character.id, animation.id),
                color=COLORS.error,
            ),
        ],
    )


def _animation_row(
    app: "FactoryApp", character: Character, animation: Animation
) -> ft.Control:
    frame_count = len(animation.frames)
    name_block = ft.Container(
        width=190,
        content=ft.Column(
            controls=[
                ft.Text(
                    animation.name,
                    size=14,
                    weight=ft.FontWeight.W_600,
                    color=COLORS.text,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                ft.Text(
                    _playback_text(animation),
                    size=12,
                    color=COLORS.text_muted,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ],
            spacing=2,
            tight=True,
        ),
    )
    readout = ft.Container(
        width=92,
        alignment=ft.Alignment.CENTER_RIGHT,
        content=big_number(
            frame_count, "frame" if frame_count == 1 else "frames", size=24
        ),
    )
    actions = ft.Row(
        controls=[
            icon_button(
                ft.Icons.TUNE,
                tooltip="Process frames (background, normalize, align)",
                color=COLORS.accent,
                on_click=partial(app.request_process_frames, character.id, animation.id),
            ),
            icon_button(
                ft.Icons.PLAY_CIRCLE_OUTLINE,
                tooltip="Open in Animation Studio",
                color=COLORS.accent,
                on_click=partial(_open_in_studio, app, character.id, animation.id),
            ),
            _animation_menu(app, character, animation),
        ],
        spacing=2,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    return ft.Container(
        padding=ft.Padding.only(left=14, right=8, top=10, bottom=10),
        bgcolor=COLORS.surface_alt,
        border=ft.Border.all(1, COLORS.border),
        border_radius=12,
        content=ft.Row(
            controls=[
                name_block,
                _filmstrip(app, character, animation),
                readout,
                actions,
            ],
            spacing=14,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )


__all__ = ["build_characters_view"]
