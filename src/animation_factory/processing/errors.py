"""Domain errors raised by processing stages."""

from __future__ import annotations


class ProcessingError(Exception):
    """Base class for processing failures."""


class ProcessingCancelled(ProcessingError):
    """Raised when a running operation notices its cancellation token."""


class ImageLoadError(ProcessingError):
    """An image file is missing, unreadable, or in an unsupported format."""


class FrameDetectionError(ProcessingError):
    """Frame boundaries could not be determined from the given input."""


class ExtractionError(ProcessingError):
    """Frames could not be planned or written."""


class BackgroundRemovalError(ProcessingError):
    """Background removal failed or its settings are invalid."""


class NormalizationError(ProcessingError):
    """A frame could not be normalized onto the target canvas."""


class AlignmentError(ProcessingError):
    """A frame could not be aligned to the pivot configuration."""


class PipelineError(ProcessingError):
    """A processing stage could not read or write its frame data."""


class FrameOperationError(ProcessingError):
    """A frame editor image operation is invalid for the supplied image."""


class SpriteSheetError(ProcessingError):
    """A sprite sheet cannot be laid out or written."""


class ExportError(ProcessingError):
    """A Godot export could not be written or failed validation."""


class VideoExportError(ProcessingError):
    """An animation video could not be encoded."""


class VideoFramesError(ProcessingError):
    """Raised when frames cannot be read or cut from a video."""
