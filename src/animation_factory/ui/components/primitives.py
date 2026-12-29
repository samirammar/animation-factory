"""Reusable visual primitives shared across feature views."""

from __future__ import annotations

from collections.abc import Sequence

import flet as ft

from ..theme import COLORS


def page_header(
    title: str,
    subtitle: str = "",
    *,
    actions: Sequence[ft.Control] | None = None,
) -> ft.Row:
    heading = ft.Column(
        controls=[
            ft.Text(title, size=28, weight=ft.FontWeight.W_600, color=COLORS.text),
            *(
                [ft.Text(subtitle, size=13, color=COLORS.text_muted, max_lines=2)]
                if subtitle
                else []
            ),
        ],
        spacing=4,
        tight=True,
        expand=True,
    )
    controls: list[ft.Control] = [heading]
    if actions:
        controls.append(
            ft.Row(controls=list(actions), spacing=8, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        )
    return ft.Row(
        controls=controls,
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        vertical_alignment=ft.CrossAxisAlignment.START,
        spacing=16,
    )


def card(
    content: ft.Control,
    *,
    padding: int | ft.Padding = 20,
    expand: bool | int = False,
    bgcolor: str = COLORS.surface,
    width: int | None = None,
) -> ft.Container:
    return ft.Container(
        content=content,
        padding=padding,
        bgcolor=bgcolor,
        border=ft.Border.all(1, COLORS.border),
        border_radius=14,
        expand=expand,
        width=width,
    )


def stage(
    content: ft.Control,
    *,
    height: int | None = None,
    width: int | None = None,
    expand: bool | int = False,
    padding: int | ft.Padding = 0,
    radius: int = 14,
) -> ft.Container:
    """Dark, softly lit surface for artwork (the screening-room stage).

    Every place that shows frames or sprites puts them on a stage so the art
    is the brightest thing on screen. Pair with ``render_studio_frame(...,
    stage=True)`` or transparent PNGs so the light shows around the frame.
    """
    return ft.Container(
        content=content,
        height=height,
        width=width,
        expand=expand,
        padding=padding,
        alignment=ft.Alignment.CENTER,
        gradient=ft.RadialGradient(
            center=ft.Alignment(0, 0.55),
            radius=0.95,
            colors=[COLORS.stage_glow, COLORS.stage],
        ),
        border=ft.Border.all(1, COLORS.border),
        border_radius=radius,
    )


def inspector(
    *controls: ft.Control,
    width: int = 318,
    spacing: int = 14,
) -> ft.Container:
    """Right-hand settings rail: one surface, sections separated by space."""
    return ft.Container(
        width=width,
        bgcolor=COLORS.surface,
        border=ft.Border.all(1, COLORS.border),
        border_radius=14,
        padding=18,
        content=ft.Column(controls=list(controls), spacing=spacing, tight=True),
    )


def section(title: str, *controls: ft.Control, note: str | None = None) -> ft.Column:
    """Titled group inside an inspector or card (sentence-case title)."""
    items: list[ft.Control] = [
        ft.Text(title, size=13, weight=ft.FontWeight.W_600, color=COLORS.text)
    ]
    items.extend(controls)
    if note:
        items.append(ft.Text(note, size=11, color=COLORS.text_dim))
    return ft.Column(controls=items, spacing=8, tight=True)


def big_number(value: int | str, unit: str = "", *, size: int = 30) -> ft.Row:
    """Large light numeral with a small unit, the app's readout style."""
    controls: list[ft.Control] = [
        ft.Text(str(value), size=size, weight=ft.FontWeight.W_300, color=COLORS.text)
    ]
    if unit:
        controls.append(ft.Text(unit, size=13, color=COLORS.text_muted))
    return ft.Row(
        controls=controls,
        spacing=6,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.END,
    )


def icon_chip(
    icon: ft.IconData,
    *,
    color: str = COLORS.accent,
    bgcolor: str = COLORS.accent_soft,
    size: int = 38,
    icon_size: int | None = None,
) -> ft.Container:
    return ft.Container(
        content=ft.Icon(icon, color=color, size=icon_size or int(size * 0.52)),
        width=size,
        height=size,
        bgcolor=bgcolor,
        border_radius=10,
        alignment=ft.Alignment.CENTER,
    )


def badge(label: str, *, color: str, bgcolor: str) -> ft.Container:
    return ft.Container(
        content=ft.Text(label, size=11, weight=ft.FontWeight.W_600, color=color),
        bgcolor=bgcolor,
        padding=ft.Padding.symmetric(horizontal=8, vertical=3),
        border_radius=99,
    )


def card_header(
    title: str,
    subtitle: str = "",
    *,
    trailing: ft.Control | None = None,
) -> ft.Row:
    controls: list[ft.Control] = [
        ft.Column(
            controls=[
                ft.Text(title, size=15, weight=ft.FontWeight.W_600, color=COLORS.text),
                *(
                    [ft.Text(subtitle, size=12, color=COLORS.text_muted)]
                    if subtitle
                    else []
                ),
            ],
            spacing=2,
            tight=True,
            expand=True,
        )
    ]
    if trailing is not None:
        controls.append(trailing)
    return ft.Row(
        controls=controls,
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        spacing=12,
    )


def stat_card(
    *,
    icon: ft.IconData,
    label: str,
    value: int | str,
    accent: str,
    soft: str,
    hint: str = "",
) -> ft.Container:
    texts: list[ft.Control] = [
        ft.Row(
            controls=[
                ft.Icon(icon, size=15, color=accent),
                ft.Text(label, size=12, color=COLORS.text_muted, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Text(str(value), size=34, weight=ft.FontWeight.W_300, color=COLORS.text),
    ]
    if hint:
        texts.append(
            ft.Text(hint, size=11, color=COLORS.text_dim, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
        )
    return card(
        ft.Column(controls=texts, spacing=2, tight=True),
        padding=ft.Padding.only(left=18, right=18, top=14, bottom=14),
        expand=True,
    )


def info_pair(label: str, value: str) -> ft.Container:
    return ft.Container(
        width=170,
        content=ft.Column(
            controls=[
                ft.Text(label, size=11, color=COLORS.text_dim),
                ft.Text(value, size=13, color=COLORS.text, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
            ],
            spacing=2,
            tight=True,
        ),
    )


def empty_state(
    *,
    icon: ft.IconData,
    title: str,
    message: str,
    actions: Sequence[ft.Control] | None = None,
    compact: bool = False,
) -> ft.Container:
    controls: list[ft.Control] = [
        icon_chip(
            icon,
            color=COLORS.text_muted,
            bgcolor=COLORS.surface_alt,
            size=40 if compact else 48,
        ),
        ft.Text(title, size=14, weight=ft.FontWeight.W_600, color=COLORS.text, text_align=ft.TextAlign.CENTER),
        ft.Text(message, size=12, color=COLORS.text_muted, text_align=ft.TextAlign.CENTER),
    ]
    if actions:
        controls.append(ft.Row(controls=list(actions), spacing=8, alignment=ft.MainAxisAlignment.CENTER))
    return ft.Container(
        content=ft.Column(
            controls=controls,
            spacing=8,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        padding=20 if compact else 32,
        alignment=ft.Alignment.CENTER,
    )


def divider() -> ft.Divider:
    return ft.Divider(height=1, thickness=1, color=COLORS.border)


# --------------------------------------------------------------------- buttons


def _button_shape() -> ft.RoundedRectangleBorder:
    return ft.RoundedRectangleBorder(radius=8)


def primary_button(
    label: str,
    *,
    icon: ft.IconData | None = None,
    on_click: object | None = None,
    disabled: bool = False,
    tooltip: str | None = None,
) -> ft.FilledButton:
    return ft.FilledButton(
        content=label,
        icon=icon,
        on_click=on_click,
        disabled=disabled,
        tooltip=tooltip,
        style=ft.ButtonStyle(
            bgcolor={
                ft.ControlState.DEFAULT: COLORS.accent,
                ft.ControlState.DISABLED: COLORS.surface_alt,
            },
            color={
                ft.ControlState.DEFAULT: "#FFFFFF",
                ft.ControlState.DISABLED: COLORS.text_dim,
            },
            icon_color={
                ft.ControlState.DEFAULT: "#FFFFFF",
                ft.ControlState.DISABLED: COLORS.text_dim,
            },
            elevation=0,
            shape=_button_shape(),
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
            text_style=ft.TextStyle(size=13, weight=ft.FontWeight.W_600),
            icon_size=17,
        ),
    )


def secondary_button(
    label: str,
    *,
    icon: ft.IconData | None = None,
    on_click: object | None = None,
    disabled: bool = False,
    tooltip: str | None = None,
    height: int | None = None,
) -> ft.OutlinedButton:
    return ft.OutlinedButton(
        content=label,
        icon=icon,
        on_click=on_click,
        disabled=disabled,
        tooltip=tooltip,
        height=height,
        style=ft.ButtonStyle(
            color={
                ft.ControlState.DEFAULT: COLORS.text,
                ft.ControlState.DISABLED: COLORS.text_dim,
            },
            bgcolor={
                ft.ControlState.DEFAULT: COLORS.surface,
                ft.ControlState.DISABLED: COLORS.surface_alt,
            },
            side={
                ft.ControlState.DEFAULT: ft.BorderSide(1, COLORS.border_strong),
                ft.ControlState.DISABLED: ft.BorderSide(1, COLORS.border),
            },
            shape=_button_shape(),
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            text_style=ft.TextStyle(size=13, weight=ft.FontWeight.W_500),
            icon_size=17,
        ),
    )


def danger_button(
    label: str,
    *,
    icon: ft.IconData | None = None,
    on_click: object | None = None,
) -> ft.FilledButton:
    return ft.FilledButton(
        content=label,
        icon=icon,
        on_click=on_click,
        style=ft.ButtonStyle(
            bgcolor={
                ft.ControlState.DEFAULT: COLORS.error,
                ft.ControlState.DISABLED: COLORS.surface_alt,
            },
            color={
                ft.ControlState.DEFAULT: "#2A0C0C",
                ft.ControlState.DISABLED: COLORS.text_dim,
            },
            elevation=0,
            shape=_button_shape(),
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
            text_style=ft.TextStyle(size=13, weight=ft.FontWeight.W_600),
            icon_size=17,
        ),
    )


def ghost_button(
    label: str,
    *,
    icon: ft.IconData | None = None,
    on_click: object | None = None,
    disabled: bool = False,
    tooltip: str | None = None,
    color: str = COLORS.text_muted,
    height: int | None = None,
) -> ft.TextButton:
    return ft.TextButton(
        content=label,
        icon=icon,
        on_click=on_click,
        disabled=disabled,
        tooltip=tooltip,
        height=height,
        style=ft.ButtonStyle(
            color={
                ft.ControlState.DEFAULT: color,
                ft.ControlState.DISABLED: COLORS.text_dim,
            },
            shape=_button_shape(),
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            text_style=ft.TextStyle(size=13, weight=ft.FontWeight.W_500),
            icon_size=17,
        ),
    )


def compact_text_button(
    label: str,
    *,
    icon: ft.IconData | None = None,
    on_click: object | None = None,
    disabled: bool = False,
    tooltip: str | None = None,
    color: str = COLORS.accent,
) -> ft.TextButton:
    return ft.TextButton(
        content=label,
        icon=icon,
        on_click=on_click,
        disabled=disabled,
        tooltip=tooltip,
        height=32,
        style=ft.ButtonStyle(
            color={
                ft.ControlState.DEFAULT: color,
                ft.ControlState.DISABLED: COLORS.text_dim,
            },
            shape=_button_shape(),
            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
            text_style=ft.TextStyle(size=12, weight=ft.FontWeight.W_600),
            icon_size=15,
        ),
    )


def icon_button(
    icon: ft.IconData,
    *,
    tooltip: str,
    on_click: object | None = None,
    color: str = COLORS.text_muted,
    disabled: bool = False,
) -> ft.IconButton:
    return ft.IconButton(
        icon=icon,
        tooltip=tooltip,
        icon_color=color,
        disabled_color=COLORS.text_dim,
        icon_size=18,
        width=32,
        height=32,
        on_click=on_click,
        disabled=disabled,
        style=ft.ButtonStyle(shape=_button_shape()),
    )


def segmented_control(
    *,
    options: Sequence[tuple[str, str]],
    selected: str,
    on_change: object | None = None,
    tooltip: str | None = None,
    expand: bool = False,
) -> ft.SegmentedButton:
    """Single-choice segmented control (``options`` are ``(value, label)``)."""
    return ft.SegmentedButton(
        segments=[
            ft.Segment(value=value, label=ft.Text(label, size=12))
            for value, label in options
        ],
        selected=[selected],
        allow_empty_selection=False,
        allow_multiple_selection=False,
        show_selected_icon=False,
        on_change=on_change,
        tooltip=tooltip,
        expand=expand,
        style=ft.ButtonStyle(
            bgcolor={
                ft.ControlState.SELECTED: COLORS.accent_soft,
                ft.ControlState.DEFAULT: COLORS.surface_alt,
            },
            color={
                ft.ControlState.SELECTED: COLORS.text,
                ft.ControlState.DEFAULT: COLORS.text_muted,
            },
            side=ft.BorderSide(1, COLORS.border_strong),
            shape=_button_shape(),
            padding=ft.Padding.symmetric(horizontal=4, vertical=0),
            visual_density=ft.VisualDensity.COMPACT,
        ),
    )


def segmented_value(control: object, default: str | None = None) -> str | None:
    """Current value of a single-choice ``segmented_control``.

    Flet reports ``selected`` as a list when set from Python and as a set
    after a click, so never index it.
    """
    selected = getattr(control, "selected", None)
    if isinstance(selected, (list, tuple, set, frozenset)):
        return next(iter(selected), default) or default
    return default


def toggle_chip(
    label: str,
    *,
    selected: bool,
    on_select: object | None = None,
    icon: ft.IconData | None = None,
    tooltip: str | None = None,
) -> ft.Chip:
    """On/off chip for view toggles (guides, overlays)."""
    return ft.Chip(
        label=ft.Text(label, size=12),
        leading=ft.Icon(icon, size=15) if icon is not None else None,
        selected=selected,
        show_checkmark=False,
        on_select=on_select,
        tooltip=tooltip,
        bgcolor=COLORS.surface_alt,
        selected_color=COLORS.accent_soft,
        border_side=ft.BorderSide(1, COLORS.border_strong),
        shape=_button_shape(),
        label_text_style=ft.TextStyle(size=12, color=COLORS.text),
        visual_density=ft.VisualDensity.COMPACT,
    )


def keycap(key: str) -> ft.Container:
    """A keyboard key drawn as a small cap, for shortcut legends."""
    return ft.Container(
        content=ft.Text(key, size=11, weight=ft.FontWeight.W_600, color=COLORS.text),
        padding=ft.Padding.symmetric(horizontal=6, vertical=2),
        border=ft.Border.only(
            left=ft.BorderSide(1, COLORS.border_strong),
            top=ft.BorderSide(1, COLORS.border_strong),
            right=ft.BorderSide(1, COLORS.border_strong),
            bottom=ft.BorderSide(2, COLORS.border_strong),
        ),
        border_radius=5,
        bgcolor=COLORS.surface_alt,
    )


# ----------------------------------------------------------------------- forms


def styled_text_field(
    *,
    label: str | None = None,
    value: str = "",
    hint_text: str | None = None,
    on_change: object | None = None,
    on_submit: object | None = None,
    keyboard_type: ft.KeyboardType = ft.KeyboardType.TEXT,
    error: str | None = None,
    helper: str | None = None,
    prefix_icon: ft.IconData | None = None,
    autofocus: bool = False,
    multiline: bool = False,
    min_lines: int | None = None,
    max_lines: int | None = None,
    read_only: bool = False,
    expand: bool = False,
    dense: bool = False,
) -> ft.TextField:
    return ft.TextField(
        label=label,
        value=value,
        hint_text=hint_text,
        on_change=on_change,
        on_submit=on_submit,
        keyboard_type=keyboard_type,
        error=error,
        helper=helper,
        prefix_icon=prefix_icon,
        autofocus=autofocus,
        multiline=multiline,
        min_lines=min_lines,
        max_lines=max_lines,
        read_only=read_only,
        expand=expand,
        dense=dense,
        text_size=14,
        color=COLORS.text,
        cursor_color=COLORS.accent,
        label_style=ft.TextStyle(size=12, color=COLORS.text_muted),
        hint_style=ft.TextStyle(size=13, color=COLORS.text_dim),
        error_style=ft.TextStyle(size=12, color=COLORS.error),
        helper_style=ft.TextStyle(size=12, color=COLORS.text_dim),
        filled=True,
        fill_color=COLORS.surface_alt,
        border=ft.OutlineInputBorder(border_radius=8),
        border_color=COLORS.border_strong,
        focused_border_color=COLORS.accent,
        content_padding=ft.Padding.symmetric(horizontal=12, vertical=12),
    )


def styled_dropdown(
    *,
    label: str | None = None,
    value: str | None = None,
    options: Sequence[ft.DropdownOption],
    on_select: object | None = None,
    hint_text: str | None = None,
    error_text: str | None = None,
    expand: bool = False,
) -> ft.Dropdown:
    return ft.Dropdown(
        label=label,
        value=value,
        options=list(options),
        on_select=on_select,
        hint_text=hint_text,
        error_text=error_text,
        expand=expand,
        editable=False,
        enable_filter=False,
        text_size=14,
        color=COLORS.text,
        label_style=ft.TextStyle(size=12, color=COLORS.text_muted),
        hint_style=ft.TextStyle(size=13, color=COLORS.text_dim),
        error_style=ft.TextStyle(size=12, color=COLORS.error),
        helper_style=ft.TextStyle(size=12, color=COLORS.text_dim),
        filled=True,
        fill_color=COLORS.surface_alt,
        border=ft.OutlineInputBorder(border_radius=8),
        border_color=COLORS.border_strong,
        focused_border_color=COLORS.accent,
        content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
    )


def form_error_text() -> ft.Text:
    return ft.Text("", size=12, color=COLORS.error, visible=False)


def set_form_error(error_text: ft.Text, message: str | None) -> None:
    error_text.value = message or ""
    error_text.visible = bool(message)
