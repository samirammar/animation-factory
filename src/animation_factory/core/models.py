"""Pydantic models for projects, characters, animations, and app settings."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .constants import (
    DEFAULT_FPS,
    DEFAULT_FRAME_HEIGHT,
    DEFAULT_FRAME_WIDTH,
    DEFAULT_PROJECTS_FOLDER_NAME,
    MAX_FPS,
    MAX_FRAME_SIZE,
    MAX_RECENT_PROJECTS,
    MIN_FPS,
    MIN_FRAME_SIZE,
    PROJECT_SCHEMA_VERSION,
)


def utcnow() -> datetime:
    """Timezone-aware UTC timestamp used for all persisted dates."""
    return datetime.now(timezone.utc)


def new_id() -> str:
    """Generate a new opaque identifier."""
    return uuid.uuid4().hex


def _clean_name(value: str, *, label: str, max_length: int) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{label} cannot be blank.")
    if len(cleaned) > max_length:
        raise ValueError(f"{label} must be at most {max_length} characters.")
    return cleaned


_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _clean_id(value: str) -> str:
    cleaned = value.strip()
    if not _ID_PATTERN.fullmatch(cleaned):
        raise ValueError("ID must be 1-64 characters using only letters, digits, '-' and '_'.")
    return cleaned


class TargetEngine(StrEnum):
    GODOT_4 = "godot_4"

    @property
    def label(self) -> str:
        return "Godot 4"


class ExportFormat(StrEnum):
    PNG_FRAMES = "png_frames"
    SPRITE_SHEETS = "sprite_sheets"

    @property
    def label(self) -> str:
        if self is ExportFormat.PNG_FRAMES:
            return "Individual PNG frames"
        return "Sprite sheets"


class PivotMode(StrEnum):
    CENTER = "center"
    BOTTOM_CENTER = "bottom_center"
    BOTTOM_LEFT = "bottom_left"
    BOTTOM_RIGHT = "bottom_right"
    CUSTOM = "custom"

    @property
    def label(self) -> str:
        return {
            PivotMode.CENTER: "Center",
            PivotMode.BOTTOM_CENTER: "Bottom center",
            PivotMode.BOTTOM_LEFT: "Bottom left",
            PivotMode.BOTTOM_RIGHT: "Bottom right",
            PivotMode.CUSTOM: "Custom coordinates",
        }[self]


class PlaybackDirection(StrEnum):
    FORWARD = "forward"
    REVERSE = "reverse"
    PING_PONG = "ping_pong"

    @property
    def label(self) -> str:
        return {
            PlaybackDirection.FORWARD: "Forward",
            PlaybackDirection.REVERSE: "Reverse",
            PlaybackDirection.PING_PONG: "Ping-pong",
        }[self]


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"

    @property
    def label(self) -> str:
        return {
            JobStatus.PENDING: "Pending",
            JobStatus.RUNNING: "Running",
            JobStatus.COMPLETED: "Completed",
            JobStatus.FAILED: "Failed",
            JobStatus.CANCELLED: "Cancelled",
            JobStatus.INTERRUPTED: "Interrupted",
        }[self]


class PivotConfig(BaseModel):
    """Pivot definition expressed for a frame canvas.

    ``x`` and ``y`` are normalized coordinates in the range 0..1 and are only
    used when ``mode`` is :attr:`PivotMode.CUSTOM`. ``0, 0`` is the top-left
    corner of the canvas, ``1, 1`` the bottom-right corner.
    """

    model_config = ConfigDict(validate_assignment=True)

    mode: PivotMode = PivotMode.BOTTOM_CENTER
    x: float | None = Field(default=None, ge=0.0, le=1.0)
    y: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _require_custom_coordinates(self) -> "PivotConfig":
        if self.mode is PivotMode.CUSTOM and (self.x is None or self.y is None):
            raise ValueError("Custom pivot requires both x and y coordinates.")
        return self


class BackgroundRemovalMode(StrEnum):
    NONE = "none"
    COLOR = "color"
    SCREEN = "screen"
    REMBG = "rembg"

    @property
    def label(self) -> str:
        return {
            BackgroundRemovalMode.NONE: "Already transparent (none)",
            BackgroundRemovalMode.COLOR: "Color keying",
            BackgroundRemovalMode.SCREEN: "Screen color (all of it, clean edges)",
            BackgroundRemovalMode.REMBG: "AI (rembg)",
        }[self]


class ScaleMode(StrEnum):
    FIT = "fit"
    MATCH = "match"
    NONE = "none"

    @property
    def label(self) -> str:
        return {
            ScaleMode.FIT: "Fit uniformly (shared scale)",
            ScaleMode.MATCH: "Match character size, then fit",
            ScaleMode.NONE: "Canvas only (no scaling)",
        }[self]


class ProcessingStage(StrEnum):
    BACKGROUND_REMOVAL = "background_removal"
    NORMALIZATION = "normalization"
    PIVOT_ALIGNMENT = "pivot_alignment"

    @property
    def label(self) -> str:
        return {
            ProcessingStage.BACKGROUND_REMOVAL: "Background removal",
            ProcessingStage.NORMALIZATION: "Canvas normalization",
            ProcessingStage.PIVOT_ALIGNMENT: "Pivot alignment",
        }[self]


_HEX_COLOR_PATTERN = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def normalize_hex_color(value: str) -> str:
    """Validate ``#RGB``/``#RRGGBB`` and return uppercase ``#RRGGBB``."""
    cleaned = value.strip()
    match = _HEX_COLOR_PATTERN.fullmatch(cleaned)
    if not match:
        raise ValueError("Color must be a hex value such as #FFFFFF.")
    digits = match.group(1).upper()
    if len(digits) == 3:
        digits = "".join(char * 2 for char in digits)
    return f"#{digits}"


class BackgroundRemovalConfig(BaseModel):
    """Optional background-removal settings for one animation."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    mode: BackgroundRemovalMode = BackgroundRemovalMode.NONE
    color: str = "#FFFFFF"
    tolerance: int = Field(default=12, ge=0, le=100)

    @field_validator("color")
    @classmethod
    def _validate_color(cls, value: str) -> str:
        return normalize_hex_color(value)


class NormalizationConfig(BaseModel):
    """Output canvas settings; scaling is shared across all frames of an animation."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    width: int = Field(default=DEFAULT_FRAME_WIDTH, ge=MIN_FRAME_SIZE, le=MAX_FRAME_SIZE)
    height: int = Field(default=DEFAULT_FRAME_HEIGHT, ge=MIN_FRAME_SIZE, le=MAX_FRAME_SIZE)
    scale_mode: ScaleMode = ScaleMode.FIT
    allow_upscale: bool = False
    # Empty pixels kept above the tallest frame when scaling (0 = none).
    top_margin: int = Field(default=0, ge=0, le=512)

    @model_validator(mode="after")
    def _margin_fits(self) -> "NormalizationConfig":
        if self.top_margin >= self.height:
            raise ValueError("top_margin must be smaller than the frame height")
        return self


def default_top_margin(height: int) -> int:
    """Headroom for new clips: 4% of the frame height, at least 2 px."""
    return min(height - 1, max(2, round(height * 0.04)))


class FrameOffset(BaseModel):
    """Manual pixel offset applied to one frame during pivot alignment."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    x: int = Field(default=0, ge=-8192, le=8192)
    y: int = Field(default=0, ge=-8192, le=8192)


class AlignmentConfig(BaseModel):
    """Pivot / foot-contact alignment and manual offsets for one animation."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    pivot: PivotConfig = Field(default_factory=PivotConfig)
    foot_contact: bool = False
    offset_x: int = Field(default=0, ge=-8192, le=8192)
    offset_y: int = Field(default=0, ge=-8192, le=8192)
    frame_offsets: dict[str, FrameOffset] = Field(default_factory=dict)

    @field_validator("frame_offsets")
    @classmethod
    def _validate_frame_offsets(cls, value: dict[str, FrameOffset]) -> dict[str, FrameOffset]:
        cleaned: dict[str, FrameOffset] = {}
        for key, offset in value.items():
            cleaned[_clean_id(key)] = offset
        return cleaned


class ProcessingConfig(BaseModel):
    """Reusable processing profile; each pipeline stage can be re-run on its own."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    background: BackgroundRemovalConfig = Field(default_factory=BackgroundRemovalConfig)
    normalization: NormalizationConfig = Field(default_factory=NormalizationConfig)
    alignment: AlignmentConfig = Field(default_factory=AlignmentConfig)


class SpriteSheetLayout(StrEnum):
    HORIZONTAL = "horizontal"
    VERTICAL = "vertical"
    GRID = "grid"

    @property
    def label(self) -> str:
        return {
            SpriteSheetLayout.HORIZONTAL: "Horizontal row",
            SpriteSheetLayout.VERTICAL: "Vertical column",
            SpriteSheetLayout.GRID: "Grid",
        }[self]


class SpriteSheetConfig(BaseModel):
    """Per-animation sprite sheet layout settings."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    layout: SpriteSheetLayout = SpriteSheetLayout.HORIZONTAL
    max_columns: int = Field(default=4, ge=1, le=256)
    spacing_x: int = Field(default=0, ge=0, le=1024)
    spacing_y: int = Field(default=0, ge=0, le=1024)
    margin_left: int = Field(default=0, ge=0, le=4096)
    margin_top: int = Field(default=0, ge=0, le=4096)
    margin_right: int = Field(default=0, ge=0, le=4096)
    margin_bottom: int = Field(default=0, ge=0, le=4096)
    power_of_two: bool = False


class GodotExportMethod(StrEnum):
    INDIVIDUAL_FRAMES = "individual_frames"
    SPRITE_SHEETS = "sprite_sheets"
    BOTH = "both"

    @property
    def label(self) -> str:
        return {
            GodotExportMethod.INDIVIDUAL_FRAMES: "Method A — individual PNG frames",
            GodotExportMethod.SPRITE_SHEETS: "Method B — sprite sheets",
            GodotExportMethod.BOTH: "Both methods (frames + sheets)",
        }[self]


class FrameMeta(BaseModel):
    """Project-relative metadata for one ordered frame id.

    Frame order stays in :attr:`Animation.frames`. Image edits are stored as
    immutable content-addressed PNG blobs under ``working/.../edited/blobs/``
    so the extracted source frame is never modified and undo/redo can point
    back to any earlier version.
    """

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    source_path: str | None = None
    extracted_path: str | None = None
    edited_path: str | None = None
    processed_path: str | None = None
    approved_path: str | None = None
    width: int | None = Field(default=None, ge=1, le=32768)
    height: int | None = Field(default=None, ge=1, le=32768)
    pivot_override: PivotConfig | None = None

    @field_validator(
        "source_path",
        "extracted_path",
        "edited_path",
        "processed_path",
        "approved_path",
    )
    @classmethod
    def _validate_relative_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().replace("\\", "/")
        if not cleaned:
            return None
        path = PurePosixPath(cleaned)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("Frame paths must be project-relative without '..'.")
        return path.as_posix()


class QualitySeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"

    @property
    def label(self) -> str:
        return {
            QualitySeverity.INFO: "Info",
            QualitySeverity.WARNING: "Warning",
            QualitySeverity.ERROR: "Error",
        }[self]


class QualityThresholds(BaseModel):
    """Project-level thresholds for automated animation quality checks."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    alpha_content_threshold: int = Field(default=16, ge=1, le=254)
    min_opaque_ratio: float = Field(default=0.005, gt=0.0, le=1.0)
    duplicate_max_hash_distance: int = Field(default=4, ge=0, le=64)
    edge_touch_margin_px: int = Field(default=0, ge=0, le=256)
    max_interior_transparency: float = Field(default=0.80, ge=0.0, le=1.0)
    position_drift_px: float = Field(default=4.0, ge=0.0, le=4096.0)
    scale_height_tolerance: float = Field(default=0.25, ge=0.0, le=10.0)
    scale_area_tolerance: float = Field(default=0.35, ge=0.0, le=10.0)
    bbox_variation_tolerance: float = Field(default=0.45, ge=0.0, le=10.0)
    bbox_aspect_tolerance: float = Field(default=0.35, ge=0.0, le=10.0)
    motion_outlier_factor: float = Field(default=2.5, ge=1.0, le=100.0)
    motion_min_difference: float = Field(default=0.08, ge=0.0, le=1.0)


class QualityIssue(BaseModel):
    """One potential quality issue identified for manual review."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    id: str = Field(default_factory=new_id)
    animation_id: str = ""
    frame_index: int | None = Field(default=None, ge=0)
    frame_id: str | None = None
    check: str
    severity: QualitySeverity = QualitySeverity.WARNING
    message: str
    measured_value: float | int | str | None = None
    threshold: float | int | str | None = None

    @field_validator("check", "message")
    @classmethod
    def _validate_nonblank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Quality issue fields cannot be blank.")
        return cleaned


class QualityReport(BaseModel):
    """Persisted quality report and manual approval state for one animation."""

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    animation_id: str
    generated_at: datetime = Field(default_factory=utcnow)
    fingerprint: str = ""
    frame_count: int = Field(default=0, ge=0)
    thresholds: QualityThresholds = Field(default_factory=QualityThresholds)
    issues: list[QualityIssue] = Field(default_factory=list)
    approved: bool = False
    approval_note: str = Field(default="", max_length=500)
    approved_at: datetime | None = None

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity is QualitySeverity.ERROR)

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity is QualitySeverity.WARNING)

    @property
    def info_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity is QualitySeverity.INFO)

    @property
    def has_errors(self) -> bool:
        return self.error_count > 0


class Animation(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=new_id)
    name: str
    fps: int = Field(default=DEFAULT_FPS, ge=MIN_FPS, le=MAX_FPS)
    loop: bool = True
    playback_direction: PlaybackDirection = PlaybackDirection.FORWARD
    frames: list[str] = Field(default_factory=list)
    frame_meta: dict[str, FrameMeta] = Field(default_factory=dict)
    processing: ProcessingConfig = Field(default_factory=ProcessingConfig)
    quality_report: QualityReport | None = None
    sheet_config: SpriteSheetConfig = Field(default_factory=SpriteSheetConfig)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _clean_name(value, label="Animation name", max_length=60)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _clean_id(value)

    @field_validator("frames")
    @classmethod
    def _validate_frames(cls, frames: list[str]) -> list[str]:
        cleaned: list[str] = []
        for frame_id in frames:
            value = frame_id.strip()
            if not value:
                raise ValueError("Frame IDs cannot be blank.")
            cleaned.append(value)
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("Frame IDs must be unique within an animation.")
        return cleaned

    @field_validator("frame_meta")
    @classmethod
    def _validate_frame_meta_keys(
        cls, value: dict[str, FrameMeta]
    ) -> dict[str, FrameMeta]:
        cleaned: dict[str, FrameMeta] = {}
        for key, meta in value.items():
            cleaned[_clean_id(key)] = meta
        return cleaned

    @model_validator(mode="after")
    def _validate_frame_meta_membership(self) -> "Animation":
        known = set(self.frames)
        orphans = [key for key in self.frame_meta if key not in known]
        if orphans:
            raise ValueError(
                f"Frame metadata references ids not in the animation: {', '.join(sorted(orphans))}."
            )
        return self


class Character(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=new_id)
    name: str
    description: str = ""
    art_style: str = ""
    reference_images: list[str] = Field(default_factory=list)
    frame_width: int | None = Field(default=None, ge=MIN_FRAME_SIZE, le=MAX_FRAME_SIZE)
    frame_height: int | None = Field(default=None, ge=MIN_FRAME_SIZE, le=MAX_FRAME_SIZE)
    pivot: PivotConfig = Field(default_factory=PivotConfig)
    animations: list[Animation] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _clean_name(value, label="Character name", max_length=80)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _clean_id(value)

    @model_validator(mode="after")
    def _validate_contents(self) -> "Character":
        if (self.frame_width is None) != (self.frame_height is None):
            raise ValueError("frame_width and frame_height must be set together.")
        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        for animation in self.animations:
            if animation.id in seen_ids:
                raise ValueError(f"Duplicate animation ID: '{animation.id}'.")
            seen_ids.add(animation.id)
            key = animation.name.casefold()
            if key in seen_names:
                raise ValueError(f"Duplicate animation name: '{animation.name}'.")
            seen_names.add(key)
        return self


class ExportRecord(BaseModel):
    """One completed export, shown in the dashboard's export history."""

    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=new_id)
    created_at: datetime = Field(default_factory=utcnow)
    format: ExportFormat = ExportFormat.SPRITE_SHEETS
    destination: str = ""
    character_names: list[str] = Field(default_factory=list)
    animation_count: int = Field(default=0, ge=0)
    frame_count: int = Field(default=0, ge=0)


class ProcessingJob(BaseModel):
    """Persisted state of a background pipeline job."""

    model_config = ConfigDict(validate_assignment=True)

    id: str = Field(default_factory=new_id)
    label: str
    stage: str
    status: JobStatus = JobStatus.PENDING
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    error: str | None = None
    character_id: str | None = None
    animation_id: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str) -> str:
        return _clean_name(value, label="Job label", max_length=120)


class Project(BaseModel):
    """Portable project configuration stored as ``project.json``.

    ``directory`` is a runtime binding to the folder that contains the project
    file. It is never serialized, so a project folder can be moved or imported
    elsewhere without breaking.
    """

    model_config = ConfigDict(validate_assignment=True, extra="forbid")

    schema_version: int = PROJECT_SCHEMA_VERSION
    id: str = Field(default_factory=new_id)
    name: str
    description: str = ""
    target_engine: TargetEngine = TargetEngine.GODOT_4
    frame_width: int = Field(default=DEFAULT_FRAME_WIDTH, ge=MIN_FRAME_SIZE, le=MAX_FRAME_SIZE)
    frame_height: int = Field(default=DEFAULT_FRAME_HEIGHT, ge=MIN_FRAME_SIZE, le=MAX_FRAME_SIZE)
    default_fps: int = Field(default=DEFAULT_FPS, ge=MIN_FPS, le=MAX_FPS)
    default_export_format: ExportFormat = ExportFormat.SPRITE_SHEETS
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    characters: list[Character] = Field(default_factory=list)
    export_history: list[ExportRecord] = Field(default_factory=list)
    processing_jobs: list[ProcessingJob] = Field(default_factory=list)
    quality_thresholds: QualityThresholds = Field(default_factory=QualityThresholds)
    godot_export_method: GodotExportMethod = GodotExportMethod.BOTH
    directory: Path | None = Field(default=None, exclude=True)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _clean_name(value, label="Project name", max_length=80)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _clean_id(value)

    @field_validator("schema_version")
    @classmethod
    def _validate_schema_version(cls, value: int) -> int:
        if value < 1:
            raise ValueError("schema_version must be at least 1.")
        if value > PROJECT_SCHEMA_VERSION:
            raise ValueError(
                f"Project uses schema version {value}, but this application "
                f"supports up to version {PROJECT_SCHEMA_VERSION}."
            )
        return value

    @model_validator(mode="after")
    def _validate_contents(self) -> "Project":
        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        for character in self.characters:
            if character.id in seen_ids:
                raise ValueError(f"Duplicate character ID: '{character.id}'.")
            seen_ids.add(character.id)
            key = character.name.casefold()
            if key in seen_names:
                raise ValueError(f"Duplicate character name: '{character.name}'.")
            seen_names.add(key)
        return self

    @property
    def character_count(self) -> int:
        return len(self.characters)

    @property
    def animation_count(self) -> int:
        return sum(len(character.animations) for character in self.characters)

    @property
    def processed_frame_count(self) -> int:
        return sum(
            len(animation.frames)
            for character in self.characters
            for animation in character.animations
        )

    @property
    def pending_jobs(self) -> list[ProcessingJob]:
        return [
            job
            for job in self.processing_jobs
            if job.status in (JobStatus.PENDING, JobStatus.RUNNING)
        ]

    @property
    def pending_job_count(self) -> int:
        return len(self.pending_jobs)

    def recent_exports(self, limit: int = 5) -> list[ExportRecord]:
        ordered = sorted(self.export_history, key=lambda record: record.created_at, reverse=True)
        return ordered[:limit]


class RecentProject(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    path: Path
    name: str = ""
    last_opened: datetime = Field(default_factory=utcnow)


class GenerationRoute(StrEnum):
    """How key poses are generated."""

    BROWSER = "browser"
    API = "api"

    @property
    def label(self) -> str:
        return {"browser": "Browser", "api": "API"}[self.value]


class ImageProvider(StrEnum):
    """OpenAI-style services the API route can call (through the OpenAI package)."""

    OPENAI = "openai"
    GEMINI = "gemini"
    XAI = "xai"
    OTHER = "other"  # any OpenAI-style service, at the address in ``api_base_url``

    @property
    def label(self) -> str:
        return {"gemini": "Google Gemini", "openai": "OpenAI", "xai": "xAI", "other": "Other"}[self.value]


class VideoSource(StrEnum):
    """Where clip videos come from. The model is the user's choice, never fixed."""

    GEMINI_WEBSITE = "gemini_website"
    OPENAI_STYLE = "openai"  # any OpenAI-style service, through the OpenAI package
    VEO = "veo"
    FAL = "fal"
    MCP = "mcp"

    @property
    def label(self) -> str:
        return {
            "gemini_website": "Gemini website",
            "openai": "API service",
            "veo": "Veo API",
            "fal": "fal.ai",
            "mcp": "MCP server",
        }[self.value]


class GenerationSettings(BaseModel):
    """Where generated key poses come from.

    The browser route drives the Gemini website in Chrome with its own
    profile (sign in once). The API route calls an image API with any model
    the user picks; keys come from environment variables or the encrypted
    store in ``settings_db``, never from this model.
    """

    model_config = ConfigDict(validate_assignment=True, extra="ignore")

    route: GenerationRoute = GenerationRoute.BROWSER
    provider: ImageProvider = ImageProvider.GEMINI
    model: str = Field(default="", max_length=200)
    # The web address of an "Other" service (OpenAI-style, usually ending in /v1).
    api_base_url: str = Field(default="", max_length=500)
    # Which service makes videos when video_source is the API service.
    video_provider: ImageProvider = ImageProvider.OPENAI
    video_base_url: str = Field(default="", max_length=500)  # the video service's address when it is "Other"
    # Where clip videos come from, and the model to use there (Veo name or
    # fal.ai endpoint id such as kling/v4.5-preview/image-to-video).
    video_source: VideoSource = VideoSource.GEMINI_WEBSITE
    video_model: str = Field(default="", max_length=200)
    # Extra model inputs as a JSON object, merged into every video request
    # (fal.ai input or MCP tool arguments), for models with their own fields.
    video_options: str = Field(default="", max_length=4000)
    # MCP route: a server command (stdio) or an https:// address, and the tool.
    mcp_server: str = Field(default="", max_length=1000)
    mcp_tool: str = Field(default="", max_length=200)
    browser_url: str = Field(default="https://gemini.google.com/app", max_length=500)
    browser_profile_dir: Path | None = None
    # Show the Chrome window while generating; off runs it in the background.
    browser_visible: bool = True
    max_attempts: int = Field(default=3, ge=1, le=10)

    @field_validator("model", "video_model")
    @classmethod
    def _strip_model(cls, value: str) -> str:
        value = value.strip()
        if value.startswith("models/"):  # Gemini lists models with this prefix
            value = value[len("models/"):]
        if any(ch.isspace() for ch in value):
            raise ValueError("model names cannot contain spaces")
        return value

    @model_validator(mode="before")
    @classmethod
    def _video_source_from_old_settings(cls, data: object) -> object:
        # Before video_source existed, the API route with Gemini meant Veo.
        if isinstance(data, dict) and "video_source" not in data:
            if data.get("route") == "api" and data.get("provider", "gemini") == "gemini":
                data = {**data, "video_source": "veo"}
        return data

    @field_validator("api_base_url", "video_base_url")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        value = value.strip()
        if value and not value.startswith(("https://", "http://")):
            raise ValueError("the service address must start with https://")
        return value

    @field_validator("video_options")
    @classmethod
    def _check_options(cls, value: str) -> str:
        value = value.strip()
        if value:
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError(f"video options must be JSON: {exc.msg}") from exc
            if not isinstance(parsed, dict):
                raise ValueError('video options must be a JSON object, such as {"resolution": "480p"}')
        return value

    @field_validator("mcp_server", "mcp_tool")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("browser_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        value = value.strip()
        if not value.startswith("https://"):
            raise ValueError("the browser address must start with https://")
        return value

    @field_validator("browser_profile_dir")
    @classmethod
    def _expand_profile(cls, value: Path | None) -> Path | None:
        return value.expanduser() if value is not None else None


class AppSettings(BaseModel):
    """User-level settings persisted in the application data directory."""

    model_config = ConfigDict(validate_assignment=True, extra="ignore")

    default_projects_root: Path = Field(
        default_factory=lambda: Path.home() / DEFAULT_PROJECTS_FOLDER_NAME
    )
    recent_projects: list[RecentProject] = Field(default_factory=list)
    max_recent_projects: int = Field(default=MAX_RECENT_PROJECTS, ge=1, le=50)
    restore_last_project: bool = True
    last_project_path: Path | None = None
    generation: GenerationSettings = Field(default_factory=GenerationSettings)

    @field_validator("default_projects_root")
    @classmethod
    def _expand_root(cls, value: Path) -> Path:
        return value.expanduser()
