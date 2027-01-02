"""Seeded numerical comparison of the section engine with the v1 baseline.

Run from backend/: python tests/section_benchmark.py
Synthetic numbers only. The rates describe these generators, not recordings,
and say nothing about musical accuracy.
"""
from pathlib import Path
import random
import sys
import time

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]

from section_fixtures import evidence, sequence, stretch

from echograph.section_comparison import compare_pitch_sections
from echograph.temporal_alignment import align_pitch_evidence

TRIALS = 200


def walk(seed, length, span=12, hold=(1, 1)):
    """Stepwise sequence: harder negatives than independent uniform values."""
    rng = random.Random(seed)
    level, values = span // 2, []
    while len(values) < length:
        level = min(span, max(0, level + rng.choice((-2, -1, 1, 2))))
        values.extend([120.0 * 2 ** (level / 12)] * rng.randint(*hold))
    return values[:length]


GENERATORS = {
    "uniform24": lambda seed, n: sequence(seed, n),
    "uniform8": lambda seed, n: sequence(seed, n, 8),
    "walk12": lambda seed, n: walk(seed, n),
    "walk6held": lambda seed, n: walk(seed, n, 6, (1, 4)),
}


def found(a, b):
    source, candidate = evidence(a), evidence(b)
    return (align_pitch_evidence(source, candidate).status == "aligned",
            compare_pitch_sections(source, candidate).status == "compared")


def negatives(make, length, base):
    v1 = v2 = 0
    for trial in range(TRIALS):
        old, new = found(make(base + 2 * trial, length), make(base + 2 * trial + 1, length))
        v1, v2 = v1 + old, v2 + new
    return v1, v2


def positives(make, factor, dropout, jitter, base, passage=40):
    v1 = v2 = 0
    for trial in range(TRIALS):
        rng = random.Random(base + trial)
        shared = make(base + trial, passage)
        other = stretch(shared, factor)
        other = [None if rng.random() < dropout else v * 2 ** (rng.uniform(-jitter, jitter) / 1200)
                 for v in other]
        candidate = make(base + 10_000 + trial, 15) + other + make(base + 20_000 + trial, 15)
        old, new = found(shared, candidate)
        v1, v2 = v1 + old, v2 + new
    return v1, v2


def main(base=1_000_000):
    print(f"seed base {base}, {TRIALS} trials per row; counts are v1 / sections-v1")
    print("\nUnrelated pairs reporting any match (false matches)")
    for name, make in GENERATORS.items():
        for length in (30, 120, 600):
            if length == 600 and name != "walk6held":
                continue
            v1, v2 = negatives(make, length, base)
            print(f"  {name:10} n={length:<4} {v1:4} / {v2:<4}")
    print("\nPlanted 40-observation passage reporting a match (detection)")
    for name in ("uniform24", "walk12"):
        for factor, dropout, jitter in (
            (1, 0, 0), (1, 0, 30), (1, 0.15, 0), (1.25, 0, 0), (0.75, 0, 0), (1.5, 0.1, 20),
        ):
            v1, v2 = positives(GENERATORS[name], factor, dropout, jitter, base)
            print(f"  {name:10} tempo={factor:<4} dropout={dropout:<4} jitter={jitter:<2}c"
                  f"  {v1:4} / {v2:<4}")
    print("\nPlanted passage in low-variety material (the hard case)")
    for passage in (40, 120):
        v1, v2 = positives(GENERATORS["walk6held"], 1, 0, 0, base, passage)
        print(f"  walk6held  passage={passage:<4} {v1:4} / {v2:<4}")
    worst = (evidence(sequence(base, 600)), evidence(sequence(base, 600)[300:] + sequence(base, 600)[:300]))
    started = time.perf_counter()
    compare_pitch_sections(*worst)
    print(f"\n600x600 reordered halves: {time.perf_counter() - started:.2f}s on this machine")


if __name__ == "__main__":
    main(*(int(arg) for arg in sys.argv[1:2]))
