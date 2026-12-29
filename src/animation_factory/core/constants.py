"""Shared constants for the application and the project file format."""

from __future__ import annotations

APP_NAME = "Komaya"
# Shown next to the name: コマ屋, "the frame shop". A koma is one frame of
# animation (and one manga panel).
APP_NAME_JA = "コマ屋"
APP_TAGLINE = "Frames in, Godot out"
DISTRIBUTION_NAME = "animation-factory"

CONFIG_FILE_NAME = "settings.json"
PROJECT_FILE_NAME = "project.json"
PROJECT_SCHEMA_VERSION = 2

DEFAULT_FRAME_WIDTH = 128
DEFAULT_FRAME_HEIGHT = 128
DEFAULT_FPS = 12
MIN_FRAME_SIZE = 8
MAX_FRAME_SIZE = 4096
MIN_FPS = 1
MAX_FPS = 120

MAX_RECENT_PROJECTS = 10
DEFAULT_PROJECTS_FOLDER_NAME = "AnimationFactoryProjects"

# Subdirectories created inside every project workspace. Keeping each artifact
# class in its own folder prevents generated output from ever overwriting
# imported source artwork.
SOURCES_DIR = "sources"
WORKING_DIR = "working"
APPROVED_DIR = "approved"
SPRITESHEETS_DIR = "spritesheets"
EXPORTS_DIR = "exports"
LOGS_DIR = "logs"
PROJECT_SUBDIRS: tuple[str, ...] = (
    SOURCES_DIR,
    WORKING_DIR,
    APPROVED_DIR,
    SPRITESHEETS_DIR,
    EXPORTS_DIR,
    LOGS_DIR,
)

DEFAULT_ANIMATION_PRESETS: tuple[str, ...] = (
    "Idle",
    "Walk",
    "Run",
    "Jump",
    "Fall",
    "Land",
    "Attack",
    "Heavy Attack",
    "Dash",
    "Hit",
    "Death",
    "Climb",
    "Block",
    "Dodge",
)
