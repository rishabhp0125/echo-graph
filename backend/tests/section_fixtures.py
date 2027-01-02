"""Seeded abstract numerical observations; no music or audio."""
import random

from echograph.pitch_analysis import (
    FRAME_SAMPLES, HOP_SAMPLES, PITCH_VERSION, SAMPLE_RATE,
    PitchAnalysis, PitchFrame,
)


def evidence(values):
    frames = tuple(
        PitchFrame(i * HOP_SAMPLES, i * HOP_SAMPLES + FRAME_SAMPLES,
                   value, None if value is None else 0.95,
                   "weak_periodicity" if value is None else None)
        for i, value in enumerate(values)
    )
    count = (len(frames) - 1) * HOP_SAMPLES + FRAME_SAMPLES if frames else 1
    return PitchAnalysis(
        PITCH_VERSION, SAMPLE_RATE, count, FRAME_SAMPLES, HOP_SAMPLES, frames,
        None, "insufficient_class_diversity", None if frames else "recording_too_short",
    )


def sequence(seed, length, levels=24):
    """Values on a 100-cent grid above 120 Hz; adjacent values always differ."""
    rng = random.Random(seed)
    values, previous = [], None
    for _ in range(length):
        level = rng.randrange(levels)
        while level == previous:
            level = rng.randrange(levels)
        values.append(120.0 * 2 ** (level / 12))
        previous = level
    return values


def stretch(values, factor):
    """Nearest-previous resampling; factor > 1 lengthens."""
    return [values[int(i / factor)] for i in range(int(len(values) * factor))]


def held(seed, count, frames=4):
    return [v for v in sequence(seed, count) for _ in range(frames)]
