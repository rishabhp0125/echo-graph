"""Tempo-bounded local alignment over sparse log-pitch observations.

Pure dynamic programming: no audio, I/O, authorization, randomness or emitted
pitch values. Inputs are tuples of cents-or-None from already validated
evidence. Used only through section_comparison.

Moves are Smith-Waterman diagonal and gap steps, plus two "hold" steps that
let one observation correspond to two equal observations on the other side.
Both held pairs must match, so local time scaling is limited to [0.5, 2] and
cannot absorb differing material.
"""

MATCH_CENTS = 50.0
MATCH = 4
HOLD = 2  # Extra held pair; keeps score per consumed observation equal to diagonal.
MISMATCH = -6
UNOBSERVED = -2  # Missing evidence is neither agreement nor strong contradiction.
GAP = -4

# Traceback codes. Order is also the deterministic tie-break preference.
DIAGONAL, HOLD_SOURCE, HOLD_CANDIDATE, SKIP_SOURCE, SKIP_CANDIDATE = range(1, 6)


def matches(left, right) -> bool:
    return left is not None and right is not None and abs(left - right) <= MATCH_CENTS


def match_table(source, candidate) -> tuple[bytes, ...]:
    """Substitution classes computed once and reused across bounded passes."""
    return tuple(
        bytes(2 if a is None or b is None else (1 if abs(a - b) <= MATCH_CENTS else 0)
              for b in candidate)
        for a in source
    )


def best_path(table, blocked_source, blocked_candidate):
    """Best local path avoiding blocked positions.

    Returns (score, steps); each step is (code, i, j) with zero-based indices
    of the last observation consumed on each side. Equal scores keep the
    earliest end and the lowest move code.
    """
    n = len(table)
    m = len(table[0]) if n else 0
    width = m + 1
    zero = [0] * width
    two_back, previous = zero, zero
    directions = [bytearray(width) for _ in range(n + 1)]
    best, end_i, end_j = 0, 0, 0
    # Visit only usable columns so work matches the caller's cell accounting.
    columns = [j for j in range(1, width) if not blocked_candidate[j - 1]]
    scores = (MISMATCH, MATCH, UNOBSERVED)
    for i in range(1, n + 1):
        current = [0] * width
        if blocked_source[i - 1]:
            two_back, previous = previous, current
            continue
        row = table[i - 1]
        held_row = table[i - 2] if i > 1 and not blocked_source[i - 2] else None
        trace = directions[i]
        for j in columns:
            kind = row[j - 1]
            score = previous[j - 1] + scores[kind]
            code = DIAGONAL
            if kind == 1:
                if (held_row is not None and held_row[j - 1] == 1):
                    value = two_back[j - 1] + MATCH + HOLD
                    if value > score:
                        score, code = value, HOLD_SOURCE
                if j > 1 and not blocked_candidate[j - 2] and row[j - 2] == 1:
                    value = previous[j - 2] + MATCH + HOLD
                    if value > score:
                        score, code = value, HOLD_CANDIDATE
            value = previous[j] + GAP
            if value > score:
                score, code = value, SKIP_SOURCE
            value = current[j - 1] + GAP
            if value > score:
                score, code = value, SKIP_CANDIDATE
            if score > 0:
                current[j] = score
                trace[j] = code
                if score > best:
                    best, end_i, end_j = score, i, j
        two_back, previous = previous, current

    steps = []
    i, j = end_i, end_j
    while i > 0 and j > 0 and directions[i][j]:
        code = directions[i][j]
        steps.append((code, i - 1, j - 1))
        if code == DIAGONAL:
            i, j = i - 1, j - 1
        elif code == HOLD_SOURCE:
            i, j = i - 2, j - 1
        elif code == HOLD_CANDIDATE:
            i, j = i - 1, j - 2
        elif code == SKIP_SOURCE:
            i -= 1
        else:
            j -= 1
    steps.reverse()
    return best, tuple(steps)
