"""Every call to a shared UI helper passes only arguments the helper accepts.

Screens are not built in unit tests, so a wrong keyword (like ``width=`` on
``styled_text_field``) would only show up when someone opens the screen.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from animation_factory.ui.components import primitives

SRC = Path(__file__).resolve().parents[2] / "src" / "animation_factory"

HELPERS = {
    name: inspect.signature(fn)
    for name, fn in vars(primitives).items()
    if inspect.isfunction(fn) and fn.__module__ == primitives.__name__ and not name.startswith("_")
}


def _calls():
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
                if name in HELPERS:
                    yield path, node, name


def test_helpers_are_found() -> None:
    assert "styled_text_field" in HELPERS
    assert any(True for _ in _calls())


@pytest.mark.parametrize(
    "path,node,name",
    [pytest.param(p, n, name, id=f"{p.relative_to(SRC)}:{n.lineno}") for p, n, name in _calls()],
)
def test_helper_keywords_exist(path: Path, node: ast.Call, name: str) -> None:
    params = HELPERS[name].parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return
    for keyword in node.keywords:
        if keyword.arg is None:
            continue
        assert keyword.arg in params, f"{name}() has no '{keyword.arg}' argument"


def test_no_material_slider():
    """``ft.Slider`` adds a full-window layer above the app that takes clicks
    meant for the sidebar (seen in the browser build). Use ``ft.CupertinoSlider``."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "Slider"
            ):
                found.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert not found, f"ft.Slider used at {found}; use ft.CupertinoSlider"
