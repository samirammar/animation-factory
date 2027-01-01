"""Game audio made by AI (ElevenLabs): sound effects, the hero's voice, music.

Models, checked against ElevenLabs' model list (January 2027):

- ``eleven_text_to_sound_v3`` for sound effects and the hero's voice sounds
  (grunts, a cheer). It follows prompts closely and does vocal sounds better
  than v2, which is deprecated. 0.5 to 30 seconds, optional seamless loop.
- ``music_v2_5`` for the tune: the newest music model (``music_v1`` is
  deprecated). Always instrumental, so it never talks over the game.

Audio comes back as raw 16-bit PCM at 22,050 Hz (lower rates work on every
plan; 44.1 kHz needs a paid tier), the rate Komaya's own sounds use, so the
result is wrapped as WAV and treated exactly like them.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Protocol

import numpy as np

from ..processing import sound
from .generation_service import GenerationError, GenerationSetupError, environment

logger = logging.getLogger(__name__)

KEY_NAME = "ELEVENLABS_API_KEY"
SOUND_MODEL = "eleven_text_to_sound_v3"
MUSIC_MODEL = "music_v2_5"
OUTPUT_FORMAT = f"pcm_{sound.RATE}"
REQUEST_TIMEOUT_S = 240.0


class AudioClient(Protocol):
    """The parts of ``elevenlabs.ElevenLabs`` used here (tests pass a fake)."""

    text_to_sound_effects: Any
    music: Any


def api_key(env: Mapping[str, str] | None = None) -> str | None:
    value = environment(env).get(KEY_NAME, "").strip()
    return value or None


def make_client(env: Mapping[str, str] | None = None) -> AudioClient:
    key = api_key(env)
    if key is None:
        raise GenerationSetupError(
            "No ElevenLabs key. Paste it in Settings, under API keys, or set ELEVENLABS_API_KEY."
        )
    from elevenlabs import ElevenLabs

    return ElevenLabs(api_key=key, timeout=REQUEST_TIMEOUT_S)


def _samples(chunks) -> np.ndarray:
    data = b"".join(chunks)
    if len(data) < 2:
        raise GenerationError("ElevenLabs sent back no sound. Try again.")
    return np.frombuffer(data[: len(data) // 2 * 2], "<i2").astype(np.float64) / 32768.0


def _problem(exc: Exception) -> GenerationError:
    from elevenlabs.core import ApiError

    if isinstance(exc, ApiError):
        code = exc.status_code
        if code == 401:
            return GenerationSetupError("ElevenLabs did not accept the key. Check it in Settings, under API keys.")
        if code == 402 or code == 429:
            return GenerationError("ElevenLabs says the plan's limit is reached. Wait a little, or check your plan.")
        detail = exc.body.get("detail") if isinstance(exc.body, dict) else exc.body
        return GenerationError(f"ElevenLabs could not make the sound ({code}): {detail}")
    return GenerationError(f"Could not reach ElevenLabs: {exc}")


def _trim(samples: np.ndarray, floor: float = 0.01) -> np.ndarray:
    """Drop the quiet start and end, so a footstep plays the moment a foot lands."""
    loud = np.flatnonzero(np.abs(samples) > floor)
    if len(loud) == 0:
        return samples
    start = max(0, loud[0] - sound.RATE // 200)
    return samples[start : loud[-1] + sound.RATE // 50]


def _level(samples: np.ndarray, peak: float) -> np.ndarray:
    top = float(np.max(np.abs(samples))) or 1.0
    return samples / top * peak


def make_sound(client: AudioClient, prompt: str, seconds: float, *, loop: bool = False) -> np.ndarray:
    """One sound effect (or voice sound) from words."""
    try:
        chunks = client.text_to_sound_effects.convert(
            text=prompt,
            model_id=SOUND_MODEL,
            duration_seconds=max(0.5, min(30.0, seconds)),
            prompt_influence=0.6,
            loop=loop,
            output_format=OUTPUT_FORMAT,
        )
        samples = _samples(chunks)
    except GenerationError:
        raise
    except Exception as exc:  # SDK and network errors  # noqa: BLE001
        raise _problem(exc) from exc
    # Komaya's own sounds peak near 0.6: keep AI ones as loud, so the volume slider means the same.
    return _level(samples if loop else _trim(samples), 0.6)


def make_music(client: AudioClient, prompt: str, seconds: int = 60, seed: int | None = None) -> np.ndarray:
    """An instrumental tune from words."""
    try:
        chunks = client.music.compose(
            prompt=prompt,
            music_length_ms=int(max(10, min(180, seconds)) * 1000),
            model_id=MUSIC_MODEL,
            force_instrumental=True,
            output_format=OUTPUT_FORMAT,
            **({"seed": seed} if seed is not None else {}),
        )
        samples = _samples(chunks)
    except GenerationError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _problem(exc) from exc
    # A short fade at both ends hides the join when the game loops it.
    fade = min(len(samples) // 4, sound.RATE // 4)
    if fade:
        samples = samples.copy()
        samples[:fade] *= np.linspace(0, 1, fade)
        samples[-fade:] *= np.linspace(1, 0, fade)
    return _level(samples, 0.6)


__all__ = ["KEY_NAME", "MUSIC_MODEL", "SOUND_MODEL", "AudioClient", "api_key", "make_client", "make_music", "make_sound"]
