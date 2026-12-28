"""Low-level file helpers shared by persistence code."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def _fsync_directory(directory: Path) -> None:
    """Persist a rename on POSIX filesystems; silently skip elsewhere."""
    if os.name != "posix":
        return
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def atomic_write_bytes(path: str | Path, data: bytes) -> None:
    """Write ``data`` to ``path`` so readers only ever see old or new content.

    The payload is written to a temporary file in the destination directory,
    flushed and fsynced, then swapped in with :func:`os.replace`. A failure
    leaves any existing file untouched and removes the temporary file.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
    except BaseException:
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise
    _fsync_directory(target.parent)


def atomic_write_text(path: str | Path, text: str, *, encoding: str = "utf-8") -> None:
    """Write UTF-8 (or ``encoding``) text atomically."""
    atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(path: str | Path, data: Any, *, indent: int = 2) -> None:
    """Serialize ``data`` as pretty UTF-8 JSON and write it atomically."""
    payload = json.dumps(data, indent=indent, ensure_ascii=False)
    atomic_write_text(path, payload + "\n")


def read_json(path: str | Path) -> Any:
    """Read and decode a UTF-8 JSON file."""
    with open(Path(path), "r", encoding="utf-8") as handle:
        return json.load(handle)


def unique_path(directory: str | Path, filename: str) -> Path:
    """Return a non-existing path inside ``directory`` for ``filename``.

    The original name is kept when free; otherwise ``-2``, ``-3``, ... is
    appended before the extension.
    """
    base_dir = Path(directory)
    safe_name = Path(filename).name.strip() or "file"
    stem = Path(safe_name).stem or "file"
    suffix = Path(safe_name).suffix
    candidate = base_dir / safe_name
    index = 2
    while candidate.exists():
        candidate = base_dir / f"{stem}-{index}{suffix}"
        index += 1
    return candidate


def slugify(value: str, *, fallback: str = "project", max_length: int = 60) -> str:
    """Turn an arbitrary display name into a safe folder name.

    Letters and digits (including non-Latin scripts) are kept, every other run
    of characters becomes a single hyphen.
    """
    slug = re.sub(r"[^\w]+", "-", value.strip(), flags=re.UNICODE)
    slug = re.sub(r"-{2,}", "-", slug).strip("-_").lower()
    if not slug:
        slug = fallback
    slug = slug[:max_length].rstrip("-_")
    return slug or fallback



def unique_slug_map(
    items: Sequence[tuple[str, str]],
    *,
    fallback: str = "item",
    max_length: int = 60,
) -> dict[str, str]:
    """Map stable ids to filesystem-safe slugs unique within one scope.

    The first entry keeps the plain slug; collisions append a short id suffix
    deterministically.
    """
    result: dict[str, str] = {}
    used: set[str] = set()
    for item_id, name in items:
        identifier = str(item_id)
        base = slugify(str(name or identifier), fallback=fallback, max_length=max_length)
        candidate = base
        suffix_index = 1
        while candidate in used:
            short = identifier[:8] or str(suffix_index)
            suffix = f"-{short}" if suffix_index == 1 else f"-{short}-{suffix_index}"
            candidate = f"{base[: max(1, max_length - len(suffix))]}{suffix}"
            suffix_index += 1
        used.add(candidate)
        result[identifier] = candidate
    return result
