"""Dynamic-programming contracts over abstract cents values; no audio."""
import unittest

from echograph.section_alignment import (
    DIAGONAL, HOLD_CANDIDATE, HOLD_SOURCE, SKIP_CANDIDATE, SKIP_SOURCE,
    best_path, match_table,
)


def path(source, candidate, blocked_source=None, blocked_candidate=None):
    return best_path(
        match_table(source, candidate),
        bytearray(blocked_source or len(source)),
        bytearray(blocked_candidate or len(candidate)),
    )


A, B, C, D = 0.0, 300.0, 700.0, 1200.0


class SectionAlignmentTests(unittest.TestCase):
    def test_substitution_classes(self):
        self.assertEqual(match_table((A, None), (A + 50, A + 51, None)),
                         (bytes((1, 0, 2)), bytes((2, 2, 2))))

    def test_identity_is_diagonal(self):
        score, steps = path((A, B, C, D), (A, B, C, D))
        self.assertEqual(score, 16)
        self.assertEqual([s[0] for s in steps], [DIAGONAL] * 4)

    def test_hold_steps_cover_equal_neighbours_only(self):
        score, steps = path((A, B, C), (A, B, B, C))
        self.assertEqual(score, 14)
        self.assertEqual([s[0] for s in steps], [DIAGONAL, HOLD_CANDIDATE, DIAGONAL])
        _, steps = path((A, B, B, C), (A, B, C))
        self.assertEqual([s[0] for s in steps], [DIAGONAL, HOLD_SOURCE, DIAGONAL])
        _, steps = path((A, B, C, A), (A, B, D, C, A))
        self.assertIn(SKIP_CANDIDATE, [s[0] for s in steps])
        self.assertNotIn(HOLD_CANDIDATE, [s[0] for s in steps])
        _, steps = path((A, B, D, C, A), (A, B, C, A))
        self.assertIn(SKIP_SOURCE, [s[0] for s in steps])

    def test_blocked_positions_are_never_used(self):
        score, steps = path((A, B, C), (A, B, C, A, B, C),
                            blocked_candidate=bytearray((1, 1, 1, 0, 0, 0)))
        self.assertEqual(score, 12)
        self.assertEqual([s[2] for s in steps], [3, 4, 5])
        self.assertEqual(path((A, B), (A, B), blocked_source=bytearray((1, 1))), (0, ()))

    def test_empty_and_unobserved_inputs(self):
        self.assertEqual(path((), ()), (0, ()))
        self.assertEqual(path((None, None), (A, B)), (0, ()))


if __name__ == "__main__":
    unittest.main()
