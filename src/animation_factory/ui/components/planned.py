"""Honest status view for navigation sections delivered in later milestones."""

from __future__ import annotations

import flet as ft

from ..navigation import NavSection
from ..theme import COLORS
from .primitives import badge, card, card_header, divider, icon_chip, page_header


def build_planned_section(section: NavSection) -> ft.Control:
    status = card(
        ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        icon_chip(
                            ft.Icons.SCHEDULE,
                            color=COLORS.warning,
                            bgcolor=COLORS.warning_soft,
                            size=42,
                        ),
                        ft.Column(
                            controls=[
                                badge(section.milestone, color=COLORS.warning, bgcolor=COLORS.warning_soft),
                                ft.Text(
                                    "Not available in this build",
                                    size=16,
                                    weight=ft.FontWeight.W_600,
                                    color=COLORS.text,
                                ),
                            ],
                            spacing=6,
                            tight=True,
                            expand=True,
                        ),
                    ],
                    spacing=14,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Text(
                    f"This workspace is scheduled for {section.milestone}. It is intentionally not "
                    "implemented yet so that earlier pipeline stages can be built and tested first.",
                    size=13,
                    color=COLORS.text_muted,
                ),
            ],
            spacing=14,
            tight=True,
        ),
        padding=20,
    )

    capabilities: list[ft.Control] = []
    for index, capability in enumerate(section.capabilities):
        if index:
            capabilities.append(divider())
        capabilities.append(
            ft.Row(
                controls=[
                    ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE, size=18, color=COLORS.success),
                    ft.Text(capability, size=13, color=COLORS.text, expand=True),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.START,
            )
        )

    planned = card(
        ft.Column(
            controls=[
                card_header(
                    "Planned capabilities",
                    f"What {section.label} will provide when it ships.",
                ),
                ft.Column(controls=capabilities, spacing=10, tight=True),
            ],
            spacing=14,
            tight=True,
        ),
        padding=20,
    )

    return ft.Column(
        controls=[
            page_header(section.label, section.description),
            status,
            planned,
        ],
        spacing=18,
        tight=True,
    )
