"""Open files and folders with the operating system's own app."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def open_path(path: str | Path) -> None:
    """Open ``path`` in Finder/Explorer, or a file in its default app."""
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
        return
    command = ["open", str(path)] if sys.platform == "darwin" else ["xdg-open", str(path)]
    subprocess.Popen(  # noqa: S603 - fixed command, path passed as one argument
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


_player: subprocess.Popen | None = None


def play_sound(path: str | Path) -> bool:
    """Play a WAV file with the system's own player, stopping the one before.

    Returns False when this computer has no player Komaya knows.
    """
    stop_sound()
    global _player
    if os.name == "nt":
        import winsound

        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
        return True
    import shutil

    for command in (["afplay"], ["paplay"], ["aplay", "-q"]):
        if shutil.which(command[0]):
            _player = subprocess.Popen(  # noqa: S603 - fixed command, path passed as one argument
                [*command, str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
    return False


def stop_sound() -> None:
    """Stop whatever play_sound started."""
    global _player
    if os.name == "nt":
        import winsound

        winsound.PlaySound(None, 0)
        return
    if _player is not None and _player.poll() is None:
        _player.terminate()
    _player = None
