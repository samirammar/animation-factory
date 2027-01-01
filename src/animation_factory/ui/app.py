"""Application shell: navigation, state, actions, and dialog orchestration."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path

import flet as ft

from ..core import character_service, generation_service
from ..core.config import SettingsStore
from ..core.events import AppEvent, EventBus
from ..core.frame_editor_service import FrameEditorSession
from ..core.models import Project
from ..core.project_manager import ProjectError, ProjectManager
from ..features.characters.dialogs import AnimationDialog, CharacterDialog
from ..features.characters.view import build_characters_view
from ..features.dashboard.view import build_dashboard
from ..features.feeling.view import FeelingView
from ..features.frame_editor.view import FrameEditorView
from ..features.frame_import.dialog import FrameImportDialog
from ..features.godot_export.view import GodotExportView
from ..features.new_clip.view import NewClipView
from ..features.make_game.view import MakeGameView
from ..features.new_map.view import NewMapView
from ..features.preview.state import PreviewPreferences
from ..features.preview.view import AnimationStudioView
from ..features.processing.batch_dialog import BatchProcessDialog
from ..features.processing.dialog import ProcessingDialog
from ..features.projects.dialogs import ConfirmDialog, DuplicateProjectDialog, NewProjectDialog
from ..features.quality_control.view import QualityControlView
from ..features.settings.view import build_settings_view
from ..features.sprite_sheets.view import SpriteSheetView
from ..processing.image_loader import FILE_PICKER_IMAGE_EXTENSIONS
from .components.planned import build_planned_section
from .components.primitives import badge, secondary_button
from .navigation import NAV_SECTIONS, NavSection, get_section
from .brand import wordmark
from .theme import COLORS, SIDEBAR_WIDTH, configure_page, version_label

logger = logging.getLogger(__name__)

_SECTION_IDS = {section.id for section in NAV_SECTIONS}

_SNACK_STYLES: dict[str, tuple[str, ft.IconData, str]] = {
    "info": (COLORS.surface_hover, ft.Icons.INFO_OUTLINED, COLORS.accent),
    "success": (COLORS.success_soft, ft.Icons.CHECK_CIRCLE_OUTLINE, COLORS.success),
    "error": (COLORS.error_soft, ft.Icons.ERROR_OUTLINE, COLORS.error),
    "warning": (COLORS.warning_soft, ft.Icons.WARNING_AMBER, COLORS.warning),
}


def _shorten(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


class FactoryApp:
    """Owns the Flet page, current selection, and open project."""

    def __init__(self, page: ft.Page, settings_store: SettingsStore | None = None) -> None:
        self.page = page
        self.settings_store = settings_store or SettingsStore()
        generation_service.use_saved_keys(self.settings_store.environment)  # keys typed in Settings
        self.event_bus = EventBus()
        self.manager = ProjectManager(self.settings_store, event_bus=self.event_bus)
        self.file_picker = ft.FilePicker()
        self.current_project: Project | None = None
        self.selected_section_id = "make_game"
        self.selected_character_id: str | None = None
        self.selected_animation_id: str | None = None
        self.startup_error: str | None = None
        self.preview_preferences: dict[str, PreviewPreferences] = {}
        self.frame_editor_sessions: dict[tuple[str, str, str], FrameEditorSession] = {}
        self._mounted = False
        self._view_cleanup: Callable[[], None] | None = None

        self._sidebar_holder = ft.Container(width=SIDEBAR_WIDTH)
        self._topbar_holder = ft.Container()
        self._content = ft.ListView(
            expand=True,
            spacing=0,
            padding=ft.Padding.only(left=28, right=28, top=24, bottom=30),
        )
        self._root = ft.Row(
            expand=True,
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.STRETCH,
            controls=[
                self._sidebar_holder,
                ft.Column(
                    expand=True,
                    spacing=0,
                    controls=[self._topbar_holder, self._content],
                ),
            ],
        )

    # -------------------------------------------------------------- lifecycle

    def start(self) -> None:
        configure_page(self.page)
        self.page.services.append(self.file_picker)

        self.settings_store.settings  # trigger load so load_error is populated
        settings_warning = self.settings_store.load_error
        self._restore_last_project()

        self._render()
        self.page.add(self._root)
        self._mounted = True
        self.page.update()

        if self.startup_error:
            self.show_snack(self.startup_error, kind="error")
        if settings_warning:
            self.show_snack(
                "Settings could not be read; defaults were restored. "
                "The unreadable file was kept in the data folder, ending in .corrupt.",
                kind="warning",
            )

    def _restore_last_project(self) -> None:
        settings = self.settings_store.settings
        if not settings.restore_last_project or settings.last_project_path is None:
            return
        try:
            self.current_project = self.manager.open_project(settings.last_project_path)
            self.selected_character_id = None
            self.selected_animation_id = None
        except ProjectError as exc:
            logger.info("Could not reopen last project: %s", exc)
            self.startup_error = f"Could not reopen the last project: {exc}"
            self.settings_store.set_last_project(None)

    # --------------------------------------------------------------- rendering

    def navigate(self, section_id: str) -> None:
        if section_id not in _SECTION_IDS or section_id == self.selected_section_id:
            return
        self.selected_section_id = section_id
        self.refresh()

    def refresh(self) -> None:
        self._render()
        if self._mounted:
            self.page.update()

    def _dispose_current_view(self) -> None:
        cleanup = self._view_cleanup
        self._view_cleanup = None
        if cleanup is not None:
            try:
                cleanup()
            except Exception:  # view cleanup must never break navigation
                logger.exception("View cleanup failed")

    def _render(self) -> None:
        self._dispose_current_view()
        self._sidebar_holder.content = self._build_sidebar()
        self._topbar_holder.content = self._build_topbar()
        self._content.controls = [self._build_current_view()]

    def _current_section(self) -> NavSection:
        return get_section(self.selected_section_id)

    def _build_current_view(self) -> ft.Control:
        self._view_cleanup = None
        if self.selected_section_id == "dashboard":
            return build_dashboard(self)
        if self.selected_section_id == "characters":
            return build_characters_view(self)
        if self.selected_section_id == "new_clip":
            view = NewClipView(self)
            self._view_cleanup = view.dispose
            return view.build()
        if self.selected_section_id == "make_game":
            view = MakeGameView(self)
            self._view_cleanup = view.dispose
            return view.build()
        if self.selected_section_id == "new_map":
            view = NewMapView(self)
            self._view_cleanup = view.dispose
            return view.build()
        if self.selected_section_id == "feeling":
            view = FeelingView(self)
            self._view_cleanup = view.dispose
            return view.build()
        if self.selected_section_id == "animation_studio":
            view = AnimationStudioView(self)
            self._view_cleanup = view.dispose
            return view.build()
        if self.selected_section_id == "frame_editor":
            view = FrameEditorView(self)
            self._view_cleanup = view.dispose
            return view.build()
        if self.selected_section_id == "quality_control":
            view = QualityControlView(self)
            self._view_cleanup = view.dispose
            return view.build()
        if self.selected_section_id == "spritesheets":
            view = SpriteSheetView(self)
            self._view_cleanup = view.dispose
            return view.build()
        if self.selected_section_id == "godot_export":
            view = GodotExportView(self)
            self._view_cleanup = view.dispose
            return view.build()
        if self.selected_section_id == "settings":
            return build_settings_view(self)
        return build_planned_section(self._current_section())

    def _build_sidebar(self) -> ft.Control:
        """Brand, project, and navigation drawn as the production pipeline.

        Characters → Studio → Frame Editor → Quality Control → Sprite Sheets
        → Godot Export is the order work actually flows, so those sections
        are joined by a rail; Dashboard and Settings sit outside it.
        """
        project = self.current_project

        brand = wordmark()

        if project is not None:
            project_lines: list[ft.Control] = [
                ft.Text(
                    project.name,
                    size=15,
                    weight=ft.FontWeight.W_600,
                    color=COLORS.text,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
                ft.Text(
                    f"{project.frame_width}×{project.frame_height} px, "
                    f"{project.default_fps} fps",
                    size=12,
                    color=COLORS.text_muted,
                    max_lines=1,
                ),
            ]
        else:
            project_lines = [
                ft.Text("No project open", size=14, weight=ft.FontWeight.W_600, color=COLORS.text),
                ft.Text("Create or open one on the dashboard.", size=12, color=COLORS.text_muted),
            ]
        project_block = ft.Container(
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            border_radius=10,
            on_click=partial(self.navigate, "dashboard"),
            ink=True,
            tooltip=(
                str(project.directory)
                if project is not None and project.directory is not None
                else "Open the dashboard"
            ),
            content=ft.Column(controls=project_lines, spacing=2, tight=True),
        )

        pipeline_ids = [
            "characters",
            "new_clip",
            "animation_studio",
            "frame_editor",
            "quality_control",
            "spritesheets",
            "godot_export",
            "new_map",
            "feeling",
        ]
        sections = {section.id: section for section in NAV_SECTIONS}

        def nav_item(section: NavSection, rail: str | None = None) -> ft.Control:
            selected = section.id == self.selected_section_id
            label = ft.Text(
                section.label,
                size=13,
                weight=ft.FontWeight.W_600 if selected else ft.FontWeight.W_400,
                color=COLORS.text if selected else COLORS.text_muted,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
                expand=True,
            )
            if rail is None:
                marker: ft.Control = ft.Icon(
                    section.selected_icon if selected else section.icon,
                    size=18,
                    color=COLORS.accent if selected else COLORS.text_muted,
                )
            else:
                line_color = COLORS.border_strong
                top = ft.Container(
                    width=2, height=15, bgcolor=None if rail == "first" else line_color
                )
                bottom = ft.Container(
                    width=2, height=15, bgcolor=None if rail == "last" else line_color
                )
                dot = ft.Container(
                    width=10,
                    height=10,
                    border_radius=5,
                    bgcolor=COLORS.accent if selected else COLORS.sidebar,
                    border=ft.Border.all(2, COLORS.accent if selected else COLORS.border_strong),
                    shadow=(
                        ft.BoxShadow(blur_radius=8, color="#804C8DFF")
                        if selected
                        else None
                    ),
                )
                marker = ft.Column(
                    controls=[top, dot, bottom],
                    spacing=0,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                )
            return ft.Container(
                height=40,
                padding=ft.Padding.only(left=10, right=10),
                border_radius=9,
                bgcolor=COLORS.accent_soft if selected else None,
                on_click=partial(self.navigate, section.id),
                ink=True,
                content=ft.Row(
                    controls=[
                        ft.Container(content=marker, width=18, alignment=ft.Alignment.CENTER),
                        label,
                    ],
                    spacing=12,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

        pipeline: list[ft.Control] = []
        for index, section_id in enumerate(pipeline_ids):
            if section_id not in sections:
                continue
            rail = "first" if index == 0 else "last" if index == len(pipeline_ids) - 1 else "mid"
            pipeline.append(nav_item(sections[section_id], rail))
        extras_top = [nav_item(sections[key]) for key in ("make_game", "dashboard") if key in sections]
        extras_bottom = [nav_item(sections["settings"])] if "settings" in sections else []

        footer = ft.Row(
            controls=[
                ft.Text(version_label(), size=11, color=COLORS.text_dim),
                ft.Container(expand=True),
                ft.Text("for Godot 4", size=11, color=COLORS.text_dim),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        return ft.Container(
            expand=True,
            bgcolor=COLORS.sidebar,
            border=ft.Border.only(right=ft.BorderSide(1, COLORS.border)),
            padding=ft.Padding.only(left=12, right=12, top=18, bottom=14),
            content=ft.Column(
                expand=True,
                spacing=6,
                controls=[
                    ft.Container(content=brand, padding=ft.Padding.only(left=6, bottom=10)),
                    project_block,
                    ft.Container(height=8),
                    *extras_top,
                    ft.Container(
                        content=ft.Text("Fine-tune", size=12, color=COLORS.text_dim),
                        padding=ft.Padding.only(left=12, top=12, bottom=2),
                    ),
                    ft.Column(controls=pipeline, spacing=0, tight=True),
                    ft.Container(expand=True),
                    *extras_bottom,
                    ft.Container(
                        content=footer,
                        padding=ft.Padding.only(left=10, right=6, top=8),
                    ),
                ],
            ),
        )

    def _build_topbar(self) -> ft.Control:
        """Slim location bar: project / section, with Save on the right."""
        section = self._current_section()
        project = self.current_project

        crumbs: list[ft.Control] = []
        if project is not None:
            crumbs += [
                ft.Text(_shorten(project.name, 30), size=13, color=COLORS.text_muted),
                ft.Icon(ft.Icons.CHEVRON_RIGHT_ROUNDED, size=16, color=COLORS.text_dim),
            ]
        crumbs.append(
            ft.Text(section.label, size=13, weight=ft.FontWeight.W_600, color=COLORS.text)
        )
        right_controls: list[ft.Control] = []
        if project is not None:
            right_controls.append(
                secondary_button(
                    "Save",
                    icon=ft.Icons.SAVE_OUTLINED,
                    on_click=self.request_save_project,
                    tooltip="Save project.json",
                )
            )
        return ft.Container(
            height=52,
            padding=ft.Padding.symmetric(horizontal=28, vertical=8),
            border=ft.Border.only(bottom=ft.BorderSide(1, COLORS.border)),
            content=ft.Row(
                controls=[
                    ft.Row(
                        controls=crumbs,
                        spacing=4,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Container(expand=True),
                    ft.Row(
                        controls=right_controls,
                        spacing=10,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    # ---------------------------------------------------------------- feedback

    def show_snack(self, message: str, *, kind: str = "info") -> None:
        bgcolor, icon, icon_color = _SNACK_STYLES.get(kind, _SNACK_STYLES["info"])
        snack = ft.SnackBar(
            content=ft.Row(
                controls=[
                    ft.Icon(icon, color=icon_color, size=18),
                    ft.Container(
                        content=ft.Text(message, size=13, color=COLORS.text),
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            behavior=ft.SnackBarBehavior.FLOATING,
            bgcolor=bgcolor,
            show_close_icon=True,
            close_icon_color=COLORS.text_muted,
            duration=5000,
            margin=16,
            shape=ft.RoundedRectangleBorder(radius=10),
        )
        self.page.show_dialog(snack)
        self.page.update()

    # -------------------------------------------------------------- file pickers

    async def pick_directory(self, *, dialog_title: str, initial: str | None = None) -> str | None:
        if initial:
            expanded = Path(initial).expanduser()
            initial_dir = str(expanded) if expanded.is_dir() else None
        else:
            initial_dir = None
        try:
            return await self.file_picker.get_directory_path(
                dialog_title=dialog_title,
                initial_directory=initial_dir,
            )
        except Exception as exc:  # native dialog boundary
            logger.exception("Directory picker failed")
            self.show_snack(f"Could not open the folder dialog: {exc}", kind="error")
            return None

    async def pick_files(
        self,
        *,
        dialog_title: str,
        allowed_extensions: Sequence[str] | None = None,
        allow_multiple: bool = False,
    ) -> list[ft.FilePickerFile]:
        extensions = list(allowed_extensions) if allowed_extensions else None
        try:
            files = await self.file_picker.pick_files(
                dialog_title=dialog_title,
                file_type=(
                    ft.FilePickerFileType.CUSTOM if extensions else ft.FilePickerFileType.ANY
                ),
                allowed_extensions=extensions,
                allow_multiple=allow_multiple,
            )
        except Exception as exc:  # native dialog boundary
            logger.exception("File picker failed")
            self.show_snack(f"Could not open the file dialog: {exc}", kind="error")
            return []
        return list(files or [])

    async def pick_save_file(
        self,
        *,
        dialog_title: str,
        file_name: str,
        allowed_extensions: Sequence[str] | None = None,
        initial: str | None = None,
        src_bytes: bytes | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> str | None:
        """Ask for a save location; returns the path, or ``None`` if cancelled.

        ``src_bytes`` makes the picker write the file itself, which is the
        only way to save in web/mobile mode (see :attr:`saves_need_bytes`).
        Callers inside a modal dialog pass ``on_error`` to show failures
        inline: a snackbar would stack under the dialog and go unseen.
        """
        if initial:
            expanded = Path(initial).expanduser()
            initial_dir = str(expanded) if expanded.is_dir() else None
        else:
            initial_dir = None
        extensions = list(allowed_extensions) if allowed_extensions else None
        try:
            return await self.file_picker.save_file(
                dialog_title=dialog_title,
                file_name=file_name,
                initial_directory=initial_dir,
                file_type=(
                    ft.FilePickerFileType.CUSTOM if extensions else ft.FilePickerFileType.ANY
                ),
                allowed_extensions=extensions,
                src_bytes=src_bytes,
            )
        except Exception as exc:  # native dialog boundary
            logger.exception("Save file picker failed")
            message = f"Could not open the save dialog: {exc}"
            if on_error is not None:
                on_error(message)
            else:
                self.show_snack(message, kind="error")
            return None

    @property
    def saves_need_bytes(self) -> bool:
        """True when files can only be saved by handing bytes to the picker.

        Web and mobile clients cannot return a writable local path, so
        exports must be encoded first and passed as ``src_bytes``.
        """
        page = self.page
        try:
            return bool(page.web) or page.platform.is_mobile()
        except Exception:  # unknown client: assume a desktop path is available
            return False

    async def pick_project_file(self) -> str | None:
        files = await self.pick_files(
            dialog_title="Import project.json",
            allowed_extensions=["json"],
            allow_multiple=False,
        )
        if not files:
            return None
        path = files[0].path
        if not path:
            self.show_snack("The selected file has no accessible path.", kind="error")
            return None
        return path

    # ----------------------------------------------------------- project actions

    def commit_project_change(
        self, *, message: str | None = None, close_dialog: bool = False
    ) -> bool:
        """Save ``project.json`` atomically, refresh the UI, and report the outcome."""
        project = self.current_project
        if project is None:
            return False
        try:
            self.manager.save_project(project)
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")
            return False
        if close_dialog:
            self.page.pop_dialog()
        self.refresh()
        if message:
            self.show_snack(message, kind="success")
        return True

    def select_character(self, character_id: str | None) -> None:
        if self.selected_character_id == character_id:
            return
        self.selected_character_id = character_id
        self.selected_animation_id = None
        self.refresh()

    def select_animation(self, character_id: str, animation_id: str) -> None:
        self.selected_character_id = character_id
        self.selected_animation_id = animation_id
        self.refresh()

    def get_preview_preferences(
        self, character_id: str, animation_id: str
    ) -> PreviewPreferences:
        project = self.current_project
        if project is None:
            raise ProjectError("Open or create a project first.")
        character = character_service.get_character(project, character_id)
        animation = character_service.get_animation(character, animation_id)
        key = f"{project.id}:{character_id}:{animation_id}"
        preferences = self.preview_preferences.get(key)
        if preferences is None:
            preferences = PreviewPreferences(
                fps=animation.fps,
                loop=animation.loop,
                animation_fps=animation.fps,
                animation_loop=animation.loop,
            )
            self.preview_preferences[key] = preferences
        else:
            preferences.sync_animation(fps=animation.fps, loop=animation.loop)
        return preferences

    def get_frame_editor_session(
        self, character_id: str, animation_id: str
    ) -> FrameEditorSession:
        project = self.current_project
        if project is None:
            raise ProjectError("Open or create a project first.")
        key = (project.id, character_id, animation_id)
        session = self.frame_editor_sessions.get(key)
        if session is None or not session.is_current():
            session = FrameEditorSession(project, character_id, animation_id)
            self.frame_editor_sessions[key] = session
        return session

    def activate_project(self, project: Project, *, message: str | None = None) -> None:
        self.current_project = project
        self.selected_section_id = "dashboard"
        self.selected_character_id = None
        self.selected_animation_id = None
        self.frame_editor_sessions.clear()
        self.refresh()
        if message:
            self.show_snack(message, kind="success")

    def open_project(self, path: str | Path, *, imported: bool = False) -> bool:
        try:
            project = (
                self.manager.import_project(path) if imported else self.manager.open_project(path)
            )
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")
            return False
        verb = "Imported" if imported else "Opened"
        self.activate_project(project, message=f"{verb} '{project.name}'")
        return True

    def request_new_project(self) -> None:
        NewProjectDialog(self).open()

    def request_duplicate_project(self) -> None:
        if self.current_project is None:
            return
        DuplicateProjectDialog(self).open()

    async def request_open_project(self) -> None:
        settings = self.settings_store.settings
        path = await self.pick_directory(
            dialog_title="Open a project folder",
            initial=str(settings.default_projects_root),
        )
        if path:
            self.open_project(path)

    async def request_import_project(self) -> None:
        path = await self.pick_project_file()
        if path:
            self.open_project(path, imported=True)

    def request_open_recent(self, path: str | Path) -> None:
        self.open_project(path)

    def request_remove_recent(self, path: str | Path) -> None:
        self.manager.remove_recent(path)
        self.refresh()
        self.show_snack("Removed from recent projects")

    def request_save_project(self) -> None:
        project = self.current_project
        if project is None:
            return
        self.commit_project_change(message=f"Saved '{project.name}'")

    def request_close_project(self) -> None:
        project = self.current_project
        if project is None:
            return
        self.current_project = None
        self.selected_character_id = None
        self.selected_animation_id = None
        self.frame_editor_sessions.clear()
        self.settings_store.set_last_project(None)
        self.event_bus.emit(AppEvent.PROJECT_CLOSED, project)
        self.refresh()
        self.show_snack(f"Closed '{project.name}'")

    # ---------------------------------------------------- character workspace

    def request_new_character(self) -> None:
        if self.current_project is None:
            return
        CharacterDialog(self).open()

    def request_edit_character(self, character_id: str) -> None:
        project = self.current_project
        if project is None:
            return
        try:
            character = character_service.get_character(project, character_id)
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")
            return
        CharacterDialog(self, character=character).open()

    def request_delete_character(self, character_id: str) -> None:
        project = self.current_project
        if project is None:
            return
        try:
            character = character_service.get_character(project, character_id)
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")
            return

        def delete() -> None:
            try:
                character_service.remove_character(project, character_id)
            except ProjectError as exc:
                self.show_snack(str(exc), kind="error")
                return
            if self.selected_character_id == character_id:
                self.selected_character_id = None
            self.commit_project_change(
                message=f"Deleted character '{character.name}' (source files kept)"
            )

        ConfirmDialog(
            self,
            title=f"Delete character '{character.name}'?",
            message=(
                "The character and its animation definitions are removed from the project. "
                "Reference images and working files stay on disk; files are never deleted."
            ),
            confirm_label="Delete character",
            on_confirm=delete,
            danger=True,
        ).open()

    async def request_add_reference_images(self, character_id: str) -> None:
        project = self.current_project
        if project is None:
            return
        files = await self.pick_files(
            dialog_title="Add reference images",
            allowed_extensions=list(FILE_PICKER_IMAGE_EXTENSIONS),
            allow_multiple=True,
        )
        if not files:
            return
        paths = [Path(item.path) for item in files if item.path]
        if len(paths) != len(files):
            self.show_snack(
                "Some selected files had no accessible path and were skipped.",
                kind="warning",
            )
        if not paths:
            return
        try:
            added = character_service.import_reference_images(project, character_id, paths)
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")
            return
        if added:
            self.commit_project_change(
                message=f"Added {len(added)} reference image{'s' if len(added) != 1 else ''}"
            )
        else:
            self.refresh()

    def request_remove_reference_image(self, character_id: str, relative_path: str) -> None:
        project = self.current_project
        if project is None:
            return
        try:
            character_service.remove_reference_image(project, character_id, relative_path)
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")
            return
        self.commit_project_change(
            message="Reference image removed from character (source file kept)"
        )

    # ---------------------------------------------------- animation workspace

    def request_new_animation(self, character_id: str) -> None:
        if self.current_project is None:
            return
        AnimationDialog(self, character_id).open()

    def request_edit_animation(self, character_id: str, animation_id: str) -> None:
        project = self.current_project
        if project is None:
            return
        try:
            character = character_service.get_character(project, character_id)
            animation = character_service.get_animation(character, animation_id)
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")
            return
        AnimationDialog(self, character_id, animation=animation).open()

    def request_duplicate_animation(self, character_id: str, animation_id: str) -> None:
        project = self.current_project
        if project is None:
            return
        try:
            character = character_service.get_character(project, character_id)
            source = character_service.get_animation(character, animation_id)
            duplicate = character_service.duplicate_animation(
                project, character_id, animation_id
            )
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")
            return
        self.commit_project_change(
            message=f"Duplicated '{source.name}' as '{duplicate.name}'"
        )

    def request_delete_animation(self, character_id: str, animation_id: str) -> None:
        project = self.current_project
        if project is None:
            return
        try:
            character = character_service.get_character(project, character_id)
            animation = character_service.get_animation(character, animation_id)
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")
            return

        def delete() -> None:
            try:
                character_service.remove_animation(project, character_id, animation_id)
            except ProjectError as exc:
                self.show_snack(str(exc), kind="error")
                return
            self.commit_project_change(
                message=f"Deleted animation '{animation.name}' (working files kept)"
            )

        ConfirmDialog(
            self,
            title=f"Delete animation '{animation.name}'?",
            message=(
                f"The animation is removed from '{character.name}'. Generated working files "
                "stay on disk; source images are never deleted."
            ),
            confirm_label="Delete animation",
            on_confirm=delete,
            danger=True,
        ).open()

    def request_process_frames(self, character_id: str, animation_id: str) -> None:
        project = self.current_project
        if project is None:
            self.show_snack("Open or create a project first.", kind="warning")
            return
        try:
            character = character_service.get_character(project, character_id)
            animation = character_service.get_animation(character, animation_id)
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")
            return
        if not animation.frames:
            self.show_snack(
                "Import frames for this animation before processing them.",
                kind="warning",
            )
            return
        try:
            ProcessingDialog(self, character.id, animation.id).open()
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")

    def request_batch_process(self, character_id: str) -> None:
        project = self.current_project
        if project is None:
            self.show_snack("Open or create a project first.", kind="warning")
            return
        try:
            character = character_service.get_character(project, character_id)
            if not any(animation.frames for animation in character.animations):
                self.show_snack(
                    "No animations in this character have extracted frames to process.",
                    kind="warning",
                )
                return
            BatchProcessDialog(self, character_id).open()
        except ProjectError as exc:
            self.show_snack(str(exc), kind="error")

    def request_import_frames(
        self, character_id: str | None = None, animation_id: str | None = None
    ) -> None:
        project = self.current_project
        if project is None:
            self.show_snack("Open or create a project first.", kind="warning")
            return
        if not project.characters:
            self.show_snack("Create a character before importing frames.", kind="warning")
            return
        FrameImportDialog(
            self, character_id=character_id, animation_id=animation_id
        ).open()

    def request_clear_recents(self) -> None:
        def clear() -> None:
            self.settings_store.clear_recent_projects()
            self.event_bus.emit(AppEvent.RECENTS_CHANGED)
            self.refresh()
            self.show_snack("Recent projects cleared")

        ConfirmDialog(
            self,
            title="Clear recent projects?",
            message=(
                "All entries are removed from the recent projects list. Project folders and "
                "project files on disk are not touched."
            ),
            confirm_label="Clear list",
            on_confirm=clear,
            danger=True,
        ).open()
