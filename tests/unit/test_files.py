from __future__ import annotations

import json
from pathlib import Path

import pytest

from animation_factory.utils import files
from animation_factory.utils.files import (
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    read_json,
    slugify,
    unique_path,
)


def test_atomic_write_text_creates_parent_directories(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "dir" / "file.txt"
    atomic_write_text(target, "hello\n")
    assert target.read_text(encoding="utf-8") == "hello\n"


def test_atomic_write_json_replaces_existing_content(tmp_path: Path) -> None:
    target = tmp_path / "data.json"
    atomic_write_json(target, {"value": 1})
    atomic_write_json(target, {"value": 2, "label": "café"})

    assert read_json(target) == {"value": 2, "label": "café"}
    assert sorted(path.name for path in tmp_path.iterdir()) == ["data.json"]


def test_atomic_write_keeps_previous_file_when_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "data.json"
    atomic_write_json(target, {"version": 1})

    def failing_replace(src: object, dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(files.os, "replace", failing_replace)
    with pytest.raises(OSError, match="disk full"):
        atomic_write_json(target, {"version": 2})

    monkeypatch.undo()
    assert read_json(target) == {"version": 1}
    assert sorted(path.name for path in tmp_path.iterdir()) == ["data.json"]


def test_read_json_propagates_decode_errors(tmp_path: Path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{ nope", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        read_json(broken)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("My Cool Project!", "my-cool-project"),
        ("  ---  ", "project"),
        ("", "project"),
        ("Café Crème", "café-crème"),
        ("a" * 100, "a" * 60),
        ("Walk/Run Cycle 2", "walk-run-cycle-2"),
    ],
)
def test_slugify(raw: str, expected: str) -> None:
    assert slugify(raw) == expected


def test_atomic_write_bytes_and_unique_path(tmp_path: Path) -> None:
    target = tmp_path / "blob.bin"
    atomic_write_bytes(target, b"\x00\x01\x02")
    assert target.read_bytes() == b"\x00\x01\x02"

    (tmp_path / "hero.png").write_bytes(b"a")
    assert unique_path(tmp_path, "hero.png").name == "hero-2.png"
    (tmp_path / "hero-2.png").write_bytes(b"b")
    assert unique_path(tmp_path, "hero.png").name == "hero-3.png"
    assert unique_path(tmp_path, "new.png").name == "new.png"
    escaped = unique_path(tmp_path, "../escape.png")
    assert escaped.parent == tmp_path and escaped.name == "escape.png"
