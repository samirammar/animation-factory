"""Dialog for editing project-level quality check thresholds."""

from __future__ import annotations

from typing import TYPE_CHECKING

import flet as ft

from ...core.models import QualityThresholds
from ...core.project_manager import ProjectError, format_validation_error
from ...ui.components.dialog import dialog_shell
from ...ui.components.primitives import (
    form_error_text,
    primary_button,
    secondary_button,
    set_form_error,
    styled_text_field,
)
from ...ui.theme import COLORS

if TYPE_CHECKING:
    from ...ui.app import FactoryApp

# (attribute, label, kind, minimum, maximum, helper)
THRESHOLD_FIELDS: tuple[tuple[str, str, str, float, float, str], ...] = (
    ("alpha_content_threshold", "Alpha content threshold", "int", 1, 254, "Alpha ≥ this counts as visible."),
    ("min_opaque_ratio", "Minimum visible ratio", "float", 0.0, 1.0, "0.005 = 0.5% of pixels."),
    ("duplicate_max_hash_distance", "Near-duplicate hash distance", "int", 0, 64, "Lower = stricter (0–64)."),
    ("edge_touch_margin_px", "Edge-touch margin (px)", "int", 0, 256, "Content within this margin of an edge."),
    ("max_interior_transparency", "Max interior transparency", "float", 0.0, 1.0, "Transparent fraction inside bbox."),
    ("position_drift_px", "Position drift limit (px)", "float", 0.0, 4096.0, "Center X / foot-line drift vs median."),
    ("scale_height_tolerance", "Scale height tolerance", "float", 0.0, 10.0, "e.g. 0.25 = 25%."),
    ("scale_area_tolerance", "Scale area tolerance", "float", 0.0, 10.0, "e.g. 0.35 = 35%."),
    ("bbox_variation_tolerance", "Bbox width tolerance", "float", 0.0, 10.0, "e.g. 0.45 = 45%."),
    ("bbox_aspect_tolerance", "Bbox aspect tolerance", "float", 0.0, 10.0, "e.g. 0.35 = 35%."),
    ("motion_outlier_factor", "Motion outlier factor", "float", 1.0, 100.0, "Larger = fewer discontinuity flags."),
    ("motion_min_difference", "Min motion difference", "float", 0.0, 1.0, "Floor before discontinuity flagging."),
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
        controls: list[ft.Control] = [ft.Container(height=12)]
        for index in range(0, len(THRESHOLD_FIELDS), 2):
            pair = THRESHOLD_FIELDS[index : index + 2]
            row_fields: list[ft.Control] = []
            for attr, label, _kind, _minimum, _maximum, helper in pair:
                field = styled_text_field(label=label, helper=helper, expand=True)
                self.fields[attr] = field
                row_fields.append(field)
            controls.append(ft.Row(controls=row_fields, spacing=8))
        controls.append(
            ft.Text(
                "Changing thresholds marks existing quality reports as outdated; "
                "re-run checks to refresh them.",
                size=11,
                color=COLORS.text_muted,
            )
        )
        self.error_text = form_error_text()
        controls.append(self.error_text)

        self.reset_button = secondary_button(
            "Defaults", on_click=self._on_reset_defaults
        )
        self.cancel_button = secondary_button(
            "Cancel", icon=ft.Icons.CLOSE, on_click=self._on_cancel
        )
        self.save_button = primary_button(
            "Save Thresholds",
            icon=ft.Icons.SAVE_OUTLINED,
            on_click=self._on_save,
        )
        self.dialog = dialog_shell(
            icon=ft.Icons.TUNE,
            title="Quality Thresholds",
            subtitle="Project-level thresholds for automated checks.",
            width=780,
            scrollable=False,
            content=ft.Container(
                height=430,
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
            "Quality thresholds saved; existing reports are now outdated until re-run.",
            kind="success",
        )


__all__ = ["QualityThresholdsDialog"]
