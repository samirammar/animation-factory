"""Shared modal dialog chrome."""

from __future__ import annotations

import flet as ft

from ..theme import COLORS
from .primitives import icon_chip


def dialog_title_row(
    icon: ft.IconData,
    title: str,
    subtitle: str,
    *,
    color: str = COLORS.accent,
    bgcolor: str = COLORS.accent_soft,
) -> ft.Row:
    return ft.Row(
        controls=[
            icon_chip(icon, color=color, bgcolor=bgcolor, size=36),
            ft.Column(
                controls=[
                    ft.Text(title, size=17, weight=ft.FontWeight.W_600, color=COLORS.text),
                    ft.Text(subtitle, size=12, color=COLORS.text_muted),
                ],
                spacing=2,
                tight=True,
                expand=True,
            ),
        ],
        spacing=12,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )


def dialog_shell(
    *,
    icon: ft.IconData,
    title: str,
    subtitle: str,
    content: ft.Control,
    actions: list[ft.Control],
    width: int = 600,
    scrollable: bool = True,
    icon_color: str = COLORS.accent,
    icon_bgcolor: str = COLORS.accent_soft,
) -> ft.AlertDialog:
    return ft.AlertDialog(
        modal=True,
        scrollable=scrollable,
        bgcolor=COLORS.surface,
        shape=ft.RoundedRectangleBorder(
            radius=16, side=ft.BorderSide(1, COLORS.border_strong)
        ),
        barrier_color="#B3000000",
        title_padding=ft.Padding.only(left=24, right=24, top=22, bottom=6),
        content_padding=ft.Padding.only(left=24, right=24, top=8, bottom=8),
        actions_padding=ft.Padding.only(left=24, right=24, top=8, bottom=20),
        title=dialog_title_row(
            icon, title, subtitle, color=icon_color, bgcolor=icon_bgcolor
        ),
        content=ft.Container(width=width, content=content),
        actions=actions,
        actions_alignment=ft.MainAxisAlignment.END,
    )
