"""Godot: the game engine Komaya writes games for today.

Everything Komaya does with the engine program itself lives here: finding it,
turning the written project into a game that opens with a double-click, and
opening the project to change it. Another engine would get a module like this
one; ``game_service`` only uses the names in ``__all__``.

The double-click game is the engine's own player with the game packed inside:
on a Mac a copy of ``Godot.app`` with the game as ``Contents/Resources/Godot.pck``
(the player loads that file by itself), elsewhere a copy of the program with
``<name>.pck`` next to it. So nothing extra has to be downloaded.

No Flet imports.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

NAME = "Godot"
DOWNLOAD_URL = "https://godotengine.org/download"
BUNDLE_PREFIX = "com.komaya.game."  # how Komaya knows a Mac app in the folder is one it made
Log = Callable[[str], None]

EXPORT_PRESETS = """[preset.0]

name="Game"
platform="macOS"
runnable=true
export_filter="all_resources"
include_filter=""
exclude_filter="tools/*"
export_path=""

[preset.0.options]
"""


CHECK_SCRIPT = """extends SceneTree
# Komaya's check of a packed game: the first screen opens, lists levels, and every level loads.
func _initialize() -> void:
	var main: String = ProjectSettings.get_setting("application/run/main_scene", "")
	var scene = load(main)
	if scene == null:
		print("KOMAYA_FAIL the first screen does not open")
		quit(1)
		return
	var first = scene.instantiate()
	var levels = first.get("levels")
	if levels != null:
		if levels.is_empty():
			print("KOMAYA_FAIL the menu lists no levels")
			quit(1)
			return
		for path in levels:
			if load(path) == null:
				print("KOMAYA_FAIL a level does not open: ", path)
				quit(1)
				return
	first.free()
	print("KOMAYA_OK")
	quit()
"""


class BuildError(Exception):
    """The engine could not pack the game."""


def find() -> str | None:
    """The engine program, if it is installed somewhere usual."""
    for name in ("godot", "godot4", "Godot"):
        found = shutil.which(name)
        if found:
            return found
    if sys.platform == "darwin":
        for app in (Path("/Applications/Godot.app"), Path.home() / "Applications" / "Godot.app"):
            binary = app / "Contents" / "MacOS" / "Godot"
            if binary.is_file():
                return str(binary)
    if sys.platform.startswith("win"):
        for root in (os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", "")):
            if root:
                for exe in Path(root).glob("Godot*/Godot*.exe"):
                    return str(exe)
    return None


def _import(godot: str, project: Path) -> None:
    if not (project / ".godot").is_dir():
        # The first time, the engine must import the pictures before the game can run.
        subprocess.run([godot, "--headless", "--path", str(project), "--import"], capture_output=True, timeout=600)


def open_project(project: Path, *, play: bool = False) -> bool:
    """Open the project in the engine's editor (or run it from there). False when the engine is missing."""
    godot = find()
    if godot is None:
        return False
    _import(godot, project)
    args = [godot, "--path", str(project)] if play else [godot, "--editor", "--path", str(project)]
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def file_name(title: str) -> str:
    """The title, safe as a file name on every system."""
    cleaned = "".join("-" if c in '/\\:*?"<>|' else c for c in title).strip(" .")
    return cleaned or "Game"


def playable_path(folder: Path, title: str) -> Path:
    """Where :func:`build_playable` puts the game for this computer."""
    name = file_name(title)
    if sys.platform == "darwin":
        return folder / f"{name}.app"
    if sys.platform.startswith("win"):
        return folder / f"{name}.exe"
    return folder / name


def _mac_app(godot: str) -> Path | None:
    binary = Path(godot).resolve()
    app = binary.parents[1] if len(binary.parents) > 1 else None
    return app.parent if app is not None and app.name == "Contents" and app.parent.suffix == ".app" else None


def _ours(app: Path) -> bool:
    try:
        with (app / "Contents" / "Info.plist").open("rb") as handle:
            return str(plistlib.load(handle).get("CFBundleIdentifier", "")).startswith(BUNDLE_PREFIX)
    except (OSError, plistlib.InvalidFileException):
        return False


def _copy_tree(source: Path, target: Path) -> None:
    # A clone on Mac disks is instant and takes no space; fall back to a real copy.
    if sys.platform == "darwin" and subprocess.run(["cp", "-cR", str(source), str(target)], capture_output=True).returncode == 0:
        return
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target, symlinks=True)


def _slug(title: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in title.lower()).strip("-") or "game"


def build_playable(project: Path, folder: Path, title: str, *, log: Log | None = None) -> Path | None:
    """Pack the project into a game that opens with a double-click, in ``folder``.

    Returns its path, or None when the engine is not installed. Raises
    :class:`BuildError` when packing fails. A game Komaya made earlier under
    another title is removed; nothing else in ``folder`` is touched.
    """
    say = log or (lambda _message: None)
    godot = find()
    if godot is None:
        return None
    presets = project / "export_presets.cfg"
    if not presets.is_file():
        presets.write_text(EXPORT_PRESETS, encoding="utf-8")
    _import(godot, project)
    folder.mkdir(parents=True, exist_ok=True)
    pack = folder / ".game.pck"
    pack.unlink(missing_ok=True)
    say("Game: packing the game…")
    done = subprocess.run(
        [godot, "--headless", "--path", str(project), "--export-pack", "Game", str(pack)],
        capture_output=True, text=True, timeout=900,
    )
    if not pack.is_file() or pack.stat().st_size == 0:
        tail = (done.stderr or done.stdout or "").strip().splitlines()[-3:]
        raise BuildError("Packing the game failed. " + " ".join(tail))
    target = playable_path(folder, title)
    say("Game: checking the packed game…")
    _check(godot, pack, folder)
    try:
        if sys.platform == "darwin":
            _build_mac(godot, pack, folder, target, title)
        else:
            _build_other(godot, pack, target)
    finally:
        pack.unlink(missing_ok=True)
    return target


def _check(godot: str, pack: Path, folder: Path) -> None:
    """Open the packed game without a window and make sure it really starts."""
    script = folder / ".komaya_check.gd"
    script.write_text(CHECK_SCRIPT, encoding="utf-8")
    try:
        done = subprocess.run(
            [godot, "--headless", "--main-pack", str(pack), "--script", str(script)],
            capture_output=True, text=True, timeout=180,
        )
    except subprocess.TimeoutExpired as exc:
        raise BuildError("The packed game did not start in time.") from exc
    finally:
        script.unlink(missing_ok=True)
    output = (done.stdout or "") + (done.stderr or "")
    if "KOMAYA_OK" not in output:
        failed = next((line.split("KOMAYA_FAIL", 1)[1].strip() for line in output.splitlines() if "KOMAYA_FAIL" in line), "")
        raise BuildError(f"The packed game does not work: {failed or 'it did not start'}.")


def _build_mac(godot: str, pack: Path, folder: Path, target: Path, title: str) -> None:
    source = _mac_app(godot)
    if source is None:
        raise BuildError(f"Could not find the {NAME} app to build the game with.")
    for old in folder.glob("*.app"):
        if old != target and _ours(old):
            shutil.rmtree(old)  # the same game under an old title
    building = folder / ".building.app"
    if building.exists():
        shutil.rmtree(building)
    _copy_tree(source, building)
    # macOS checks a copied app the first time it starts. Start the untouched copy
    # once, while it still carries the engine's own signature, so the check passes;
    # a copy changed first is held at start for good.
    subprocess.run([str(building / "Contents" / "MacOS" / "Godot"), "--headless", "--version"],
                   capture_output=True, timeout=120)
    shutil.move(str(pack), building / "Contents" / "Resources" / "Godot.pck")
    info = building / "Contents" / "Info.plist"
    with info.open("rb") as handle:
        plist = plistlib.load(handle)
    plist["CFBundleName"] = title[:60]
    plist["CFBundleIdentifier"] = BUNDLE_PREFIX + _slug(title)
    plist.pop("CFBundleDisplayName", None)
    with info.open("wb") as handle:
        plistlib.dump(plist, handle)
    # Changing the app breaks the engine's signature; sign it again for this Mac,
    # keeping the engine's permissions (without them it never starts).
    signed = subprocess.run(
        ["codesign", "--force", "-s", "-", "--preserve-metadata=entitlements,flags", str(building)],
        capture_output=True, text=True,
    )
    if signed.returncode != 0:
        shutil.rmtree(building, ignore_errors=True)
        raise BuildError("Signing the game failed. " + signed.stderr.strip()[-200:])
    if target.exists():
        shutil.rmtree(target)
    building.rename(target)


def _build_other(godot: str, pack: Path, target: Path) -> None:
    # The player loads "<its own name>.pck" from next to itself.
    shutil.copy2(godot, target)
    target.chmod(0o755)
    name = target.stem if sys.platform.startswith("win") else target.name
    shutil.move(str(pack), target.parent / f"{name}.pck")


def play(game: Path) -> bool:
    """Start a game made by :func:`build_playable`. False when it is not there."""
    if not game.exists():
        return False
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-n", str(game)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen([str(game)], cwd=str(game.parent), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    return True


__all__ = [
    "BuildError",
    "DOWNLOAD_URL",
    "NAME",
    "build_playable",
    "file_name",
    "find",
    "open_project",
    "play",
    "playable_path",
]
