"""Dialog for editing project-level quality check thresholds."""

from __future__ import annotations

from typing import TYPE_CHECKING

import flet as ft

from ...core.models import QualityThresholds
from ...core.project_manager import ProjectError, format_validation_error
from ...ui.components.dialog import dialog_shell
from ...ui.components.primitives import (
    form_error_text,
    ghost_button,
    primary_button,
    secondary_button,
    section,
    set_form_error,
    styled_text_field,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

# (attribute, label, kind, minimum, maximum, helper)
THRESHOLD_FIELDS: tuple[tuple[str, str, str, float, float, str], ...] = (
    ("alpha_content_threshold", "Visible alpha level", "int", 1, 254, "Pixels with alpha at or above this count as visible."),
    ("min_opaque_ratio", "Minimum visible share", "float", 0.0, 1.0, "0.005 means 0.5% of the canvas."),
    ("duplicate_max_hash_distance", "Near-duplicate distance", "int", 0, 64, "Lower is stricter, from 0 to 64."),
    ("edge_touch_margin_px", "Edge margin in px", "int", 0, 256, "Flag content this close to a canvas edge."),
    ("max_interior_transparency", "Interior transparency limit", "float", 0.0, 1.0, "Transparent share inside the content box."),
    ("position_drift_px", "Position drift limit in px", "float", 0.0, 4096.0, "Centre and foot line, compared with the median."),
    ("scale_height_tolerance", "Height change allowed", "float", 0.0, 10.0, "0.25 means 25%."),
    ("scale_area_tolerance", "Area change allowed", "float", 0.0, 10.0, "0.35 means 35%."),
    ("bbox_variation_tolerance", "Bounding box width change", "float", 0.0, 10.0, "0.45 means 45%."),
    ("bbox_aspect_tolerance", "Bounding box aspect change", "float", 0.0, 10.0, "0.35 means 35%."),
    ("motion_outlier_factor", "Sudden jump factor", "float", 1.0, 100.0, "Higher flags fewer jumps between frames."),
    ("motion_min_difference", "Smallest jump to flag", "float", 0.0, 1.0, "Changes below this are never flagged."),
)

# Dialog groups: (section title, attributes in order).
THRESHOLD_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Visibility", ("alpha_content_threshold", "min_opaque_ratio", "max_interior_transparency")),
    ("Duplicates and edges", ("duplicate_max_hash_distance", "edge_touch_margin_px")),
    (
        "Position and size",
        (
            "position_drift_px",
            "scale_height_tolerance",
            "scale_area_tolerance",
            "bbox_variation_tolerance",
            "bbox_aspect_tolerance",
        ),
    ),
    ("Motion", ("motion_outlier_factor", "motion_min_difference")),
)


class QualityThresholdsDialog:
    def __init__(self, app: "FactoryApp") -> None:
        self.app = app
        self.project = app.current_project
        if self.project is None:
            raise ProjectError("Open or create a project first.")
        self.fields: dict[str, ft.TextField] = {}
        self._build()
        self._load_values(self.project.quality_thresholds)

    def _build(self) -> None:
        for attr, label, _kind, _minimum, _maximum, helper in THRESHOLD_FIELDS:
            self.fields[attr] = styled_text_field(label=label, helper=helper, expand=True)
        controls: list[ft.Control] = [ft.Container(height=12)]
        for title, attrs in THRESHOLD_GROUPS:
            rows: list[ft.Control] = []
            for index in range(0, len(attrs), 2):
                pair: list[ft.Control] = [self.fields[attr] for attr in attrs[index : index + 2]]
                if len(pair) == 1:
                    pair.append(ft.Container(expand=True))
                rows.append(ft.Row(controls=pair, spacing=10))
            controls.append(section(title, *rows))
            controls.append(ft.Container(height=4))
        controls.append(
            ft.Text(
                "Changing thresholds marks existing quality reports as out of date. "
                "Run checks again to refresh them.",
                size=12,
                color=COLORS.text_muted,
            )
        )
        self.error_text = form_error_text()
        controls.append(self.error_text)

        self.reset_button = ghost_button(
            "Restore defaults", on_click=self._on_reset_defaults
        )
        self.cancel_button = secondary_button("Cancel", on_click=self._on_cancel)
        self.save_button = primary_button(
            "Save thresholds",
            icon=ft.Icons.SAVE_OUTLINED,
            on_click=self._on_save,
        )
        self.dialog = dialog_shell(
            icon=ft.Icons.TUNE,
            title="Quality thresholds",
            subtitle="Limits the checks use for every animation in this project.",
            width=780,
            scrollable=False,
            content=ft.Container(
                height=470,
                padding=ft.Padding.only(top=4, right=8),
                content=ft.Column(
                    controls=controls,
                    spacing=10,
                    tight=True,
                    scroll=ft.ScrollMode.AUTO,
                ),
            ),
            actions=[self.reset_button, self.cancel_button, self.save_button],
        )

    def open(self) -> None:
        self.app.page.show_dialog(self.dialog)
        self.app.page.update()

    def _close(self) -> None:
        self.app.page.pop_dialog()

    def _on_cancel(self, _event: object = None) -> None:
        self._close()

    def _load_values(self, thresholds: QualityThresholds) -> None:
        for attr, _label, kind, _minimum, _maximum, _helper in THRESHOLD_FIELDS:
            value = getattr(thresholds, attr)
            self.fields[attr].value = str(value)
            self.fields[attr].error = None
        set_form_error(self.error_text, None)

    def _on_reset_defaults(self, _event: object = None) -> None:
        self._load_values(QualityThresholds())
        self.app.page.update()

    def _on_save(self, _event: object = None) -> None:
        if self.project is None:
            return
        set_form_error(self.error_text, None)
        values: dict[str, object] = {}
        errors: list[str] = []
        for attr, label, kind, minimum, maximum, _helper in THRESHOLD_FIELDS:
            field = self.fields[attr]
            raw = (field.value or "").strip()
            try:
                if kind == "int":
                    parsed: object = int(raw)
                else:
                    parsed = float(raw)
            except ValueError:
                field.error = "Number required."
                errors.append(f"{label}: enter a number.")
                continue
            numeric = float(parsed)  # type: ignore[arg-type]
            if not (minimum <= numeric <= maximum) or (
                kind == "int" and minimum == 1 and numeric < 1
            ):
                field.error = f"{minimum:g} to {maximum:g}"
                errors.append(f"{label}: enter a number between {minimum:g} and {maximum:g}.")
                continue
            field.error = None
            values[attr] = parsed
        if errors:
            set_form_error(self.error_text, " ".join(errors))
            self.app.page.update()
            return
        try:
            thresholds = QualityThresholds(**values)
        except ValueError as exc:
            set_form_error(
                self.error_text,
                format_validation_error(exc) if hasattr(exc, "errors") else str(exc),
            )
            self.app.page.update()
            return
        old = self.project.quality_thresholds.model_copy(deep=True)
        try:
            self.project.quality_thresholds = thresholds
            self.app.manager.save_project(self.project)
        except ProjectError as exc:
            self.project.quality_thresholds = old
            set_form_error(self.error_text, str(exc))
            self.app.page.update()
            return
        self._close()
        self.app.refresh()
        self.app.show_snack(
            "Thresholds saved. Run checks again to refresh existing reports.",
            kind="success",
        )


__all__ = ["QualityThresholdsDialog"]
