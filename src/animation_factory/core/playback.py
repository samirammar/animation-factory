"""Shared playback sequencing for Studio preview and video export."""

from __future__ import annotations

from .models import PlaybackDirection


def playback_sequence(
    frame_count: int,
    *,
    direction: PlaybackDirection | str = PlaybackDirection.FORWARD,
    loop: bool = True,
) -> list[int]:
    """Return frame indices for one playback cycle in ``direction``."""
    if frame_count <= 0:
        return []
    resolved = PlaybackDirection(direction)
    if resolved is PlaybackDirection.FORWARD:
        return list(range(frame_count))
    if resolved is PlaybackDirection.REVERSE:
        return list(range(frame_count - 1, -1, -1))
    if frame_count == 1:
        return [0]
    if loop:
        # 0,1,..,n-1,n-2,..,1 (endpoints are not repeated inside a cycle)
        return list(range(frame_count)) + list(range(frame_count - 2, 0, -1))
    # A single forth-and-back pass ending on frame 0.
    return list(range(frame_count)) + list(range(frame_count - 2, -1, -1))


__all__ = ["playback_sequence"]
