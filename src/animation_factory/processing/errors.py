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
