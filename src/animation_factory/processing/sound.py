"""Sounds and music for a game, made from numbers: no recordings, no AI, no downloads.

:func:`game_sounds` gives the short sounds (footsteps, a jump, a landing) and
:func:`tune` a music loop that fits the place: an old Egyptian sound for
temples and deserts, a darker one for caves and castles, a bright one for
forests. The same seed always gives the same tune.

Everything is mono 16-bit WAV. No ``core`` imports.
"""

from __future__ import annotations

import io
import random
import wave
from dataclasses import dataclass

import numpy as np

RATE = 22050  # samples a second: plenty for game sounds, and small files

_MOODS: dict[str, tuple[tuple[int, ...], int, tuple[str, ...]]] = {
    # scale (semitones from the root), beats a minute, words that pick it
    "ancient": ((0, 1, 4, 5, 7, 8, 10), 108, (
        "temple", "desert", "tomb", "palace", "pharaoh", "pyramid", "sand", "nile", "egypt", "river", "oasis", "dune",
    )),
    "dark": ((0, 2, 3, 5, 7, 8, 10), 92, (
        "cave", "castle", "night", "dungeon", "crypt", "frozen", "ice", "haunted", "dark", "shadow", "ruin", "storm",
    )),
    "bright": ((0, 2, 4, 7, 9), 120, (
        "forest", "meadow", "sky", "beach", "village", "garden", "island", "spring", "field", "jungle", "sunny",
    )),
    "calm": ((0, 2, 3, 5, 7, 9, 10), 100, ()),
}
MOODS = tuple(_MOODS)


def mood_for(place: str) -> str:
    """The music mood a place's words ask for; ``calm`` when none match."""
    words = place.lower()
    best, hits = "calm", 0
    for mood, (_scale, _tempo, keys) in _MOODS.items():
        count = sum(1 for key in keys if key in words)
        if count > hits:
            best, hits = mood, count
    return best


def tempo(mood: str) -> int:
    """The mood's own beats a minute."""
    return _MOODS.get(mood, _MOODS["calm"])[1]


def from_wav(data: bytes) -> np.ndarray:
    """WAV bytes written by ``to_wav`` back to float samples."""
    with wave.open(io.BytesIO(data)) as clip:
        frames = clip.readframes(clip.getnframes())
    return np.frombuffer(frames, "<i2").astype(np.float64) / 32768.0


def to_wav(samples: np.ndarray) -> bytes:
    """Float samples in -1..1 as WAV bytes."""
    data = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(data.tobytes())
    return buffer.getvalue()


def _time(seconds: float) -> np.ndarray:
    return np.arange(int(seconds * RATE)) / RATE


def _smooth(noise: np.ndarray, width: int) -> np.ndarray:
    """A cheap low-pass: a moving average."""
    return np.convolve(noise, np.ones(width) / width, mode="same")


def _fade(samples: np.ndarray, ms: float = 4) -> np.ndarray:
    n = min(len(samples) // 2, int(RATE * ms / 1000))
    if n:
        samples[:n] *= np.linspace(0, 1, n)
        samples[-n:] *= np.linspace(1, 0, n)
    return samples


def step(variant: int = 0) -> np.ndarray:
    """A soft footstep: a dull thump with a little grit."""
    rng = np.random.default_rng(11 + variant)
    t = _time(0.09)
    thump = np.sin(2 * np.pi * (85 + 12 * variant) * t) * np.exp(-t * 60)
    grit = _smooth(rng.uniform(-1, 1, len(t)), 6 + 3 * variant) * np.exp(-t * 45)
    return _fade(0.55 * thump + 0.9 * grit) * 0.55


def jump() -> np.ndarray:
    """A short rising whoosh-blip."""
    t = _time(0.16)
    pitch = 260 + 520 * (t / t[-1]) ** 0.7
    phase = 2 * np.pi * np.cumsum(pitch) / RATE
    body = 0.6 * np.sin(phase) + 0.2 * np.sign(np.sin(phase))
    return _fade(body * np.exp(-t * 14)) * 0.35


def land() -> np.ndarray:
    """A landing: a low thud and a puff."""
    rng = np.random.default_rng(5)
    t = _time(0.2)
    pitch = 120 * np.exp(-t * 9) + 45
    thud = np.sin(2 * np.pi * np.cumsum(pitch) / RATE) * np.exp(-t * 22)
    puff = _smooth(rng.uniform(-1, 1, len(t)), 10) * np.exp(-t * 30)
    return _fade(0.9 * thud + 0.8 * puff) * 0.6


@dataclass(frozen=True)
class GameSounds:
    steps: tuple[bytes, ...]
    jump: bytes
    land: bytes


def game_sounds() -> GameSounds:
    return GameSounds(steps=(to_wav(step(0)), to_wav(step(1))), jump=to_wav(jump()), land=to_wav(land()))


# ------------------------------------------------------------------- music


def _freq(semitone: float) -> float:
    return 220.0 * 2 ** ((semitone - 9) / 12)  # 0 = C4 area around A3


def _pluck(freq: float, seconds: float) -> np.ndarray:
    t = _time(seconds)
    tone = np.sin(2 * np.pi * freq * t) + 0.35 * np.sin(4 * np.pi * freq * t) + 0.12 * np.sin(6 * np.pi * freq * t)
    return _fade(tone * np.exp(-t * 5.5), 3)


def _bass(freq: float, seconds: float) -> np.ndarray:
    t = _time(seconds)
    triangle = 2 / np.pi * np.arcsin(np.sin(2 * np.pi * freq * t))
    return _fade(triangle * np.minimum(1, np.exp(-(t - 0.05) * 3)), 6)


def _pad(freqs: list[float], seconds: float) -> np.ndarray:
    t = _time(seconds)
    tone = sum(np.sin(2 * np.pi * f * t) + 0.3 * np.sin(2 * np.pi * f * 1.003 * t) for f in freqs)
    swell = np.minimum(1, t / 0.4) * np.minimum(1, (seconds - t) / 0.4)
    return tone * swell / max(1, len(freqs))


def _kick(seconds: float = 0.18) -> np.ndarray:
    t = _time(seconds)
    return np.sin(2 * np.pi * np.cumsum(110 * np.exp(-t * 20) + 40) / RATE) * np.exp(-t * 18)


def _tick(rng: np.random.Generator, seconds: float = 0.05) -> np.ndarray:
    t = _time(seconds)
    noise = rng.uniform(-1, 1, len(t))
    return (noise - _smooth(noise, 4)) * np.exp(-t * 90)


def _add(track: np.ndarray, sound: np.ndarray, at: float, gain: float) -> None:
    start = int(at * RATE) % len(track)
    end = min(len(track), start + len(sound))
    track[start:end] += sound[: end - start] * gain
    rest = len(sound) - (end - start)
    if rest > 0:  # wrap the tail to the start, so the loop joins without a click
        track[:rest] += sound[end - start :] * gain


def tune(mood: str = "calm", seed: int = 0, bars: int = 16, speed: float = 1.0) -> np.ndarray:
    """A music loop: bass, chords, a plucked melody and light drums. Loops without a gap.

    ``speed`` scales the mood's own beats a minute (1.0 keeps it).
    """
    scale, tempo, _keys = _MOODS.get(mood, _MOODS["calm"])
    tempo = tempo * speed
    rng = random.Random(f"{mood}:{seed}")
    noise = np.random.default_rng(seed)
    beat = 60.0 / tempo
    track = np.zeros(int(bars * 4 * beat * RATE))
    root = rng.choice((-3, -2, 0, 2))  # the key, a few steps around C
    degrees = len(scale)

    def note(degree: int, octave: int = 0) -> float:
        return _freq(root + scale[degree % degrees] + 12 * (degree // degrees + octave))

    progressions = [(0, 5, 3, 4), (0, 3, 4, 0), (0, 5, 6, 4), (0, 2, 3, 4)]
    if degrees < 7:
        progressions = [(0, 3, 4, 2), (0, 2, 3, 0), (0, 4, 3, 1)]
    chords = rng.choice(progressions)
    rhythm = rng.choice([(0, 1, 1.5, 2, 3), (0, 0.5, 1, 2, 2.5, 3), (0, 1.5, 2, 3, 3.5)])
    motif = [rng.randint(0, degrees + 2) for _ in rhythm]

    for bar in range(bars):
        start = bar * 4 * beat
        chord = chords[bar % len(chords)]
        # Bass: the chord's root on beats 1 and 3, an octave jump on the "and" of 4.
        for at, octave in ((0, -1), (2, -1), (3.5, 0)):
            _add(track, _bass(note(chord, octave - 1), beat * 1.4), start + at * beat, 0.32)
        _add(track, _pad([note(chord), note(chord + 2), note(chord + 4)], 4 * beat), start, 0.10)
        # Melody: the motif, moved with the chord, changed a little every second bar.
        if bar % 8 not in (3, 7) or rng.random() < 0.3:
            for index, at in enumerate(rhythm):
                degree = chord + motif[index]
                if bar % 2 == 1 and rng.random() < 0.35:
                    degree += rng.choice((-1, 1, 2))
                _add(track, _pluck(note(degree, 1), beat * 1.2), start + at * beat, 0.16)
        # Drums: kick on 1 and 3, soft ticks on the off-beats.
        for at in (0, 2):
            _add(track, _kick(), start + at * beat, 0.45)
        for at in (0.5, 1.5, 2.5, 3.5):
            _add(track, _tick(noise), start + at * beat, 0.12)
    peak = float(np.max(np.abs(track))) or 1.0
    return track / peak * 0.6


def tune_wav(mood: str = "calm", seed: int = 0, speed: float = 1.0) -> bytes:
    return to_wav(tune(mood, seed, speed=speed))


__all__ = ["GameSounds", "MOODS", "RATE", "from_wav", "tempo", "game_sounds", "land", "jump", "mood_for", "step", "to_wav", "tune", "tune_wav"]
