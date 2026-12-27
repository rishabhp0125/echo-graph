"""Hydration/ranking tests from nonmusical calibration measurements only."""
from array import array
from copy import deepcopy
from dataclasses import asdict, replace
import json
import sys
import unittest
from uuid import UUID

from echograph.audio_features import _extract_pcm
from echograph.pitch_analysis import (
    FRAME_SAMPLES, HOP_SAMPLES, PITCH_VERSION, SAMPLE_RATE, PitchAnalysis,
    PitchFrame, analyze_pitch_pcm,
)
from echograph.retrieval_features import DescriptorError, derive_descriptor
from echograph.retrieval_index_contract import (
    CandidateDescriptor, MAX_CANDIDATES, MAX_RESULTS,
    descriptor_from_result, rank_authorized_candidates,
)


def measured(value, count=SAMPLE_RATE):
    samples = array("h", [value]) * count  # nonmusical DC/silence calibration
    if sys.byteorder != "little":
        samples.byteswap()
    raw = samples.tobytes()
    return _extract_pcm(raw), analyze_pitch_pcm(raw)


def payload(acoustic, pitch):
    # Exact result_store.serialize_result JSON shape, without depending on
    # SQLAlchemy in these pure local tests.
    return json.loads(json.dumps({"acoustic": asdict(acoustic), "pitch": asdict(pitch)},
                                 allow_nan=False, separators=(",", ":")))


def descriptor(value):
    return descriptor_from_result(payload(*measured(value)))


def observed(histogram):
    # Abstract frequency-bin measurements only, not audio or music.
    acoustic, _ = measured(8192, count=SAMPLE_RATE * 6)
    classes = [note for note, count in histogram.items() for _ in range(count)]
    frames = []
    for i, note in enumerate(classes):
        start = i * HOP_SAMPLES
        frames.append(PitchFrame(start, start + FRAME_SAMPLES,
                                 440 * 2 ** ((note - 69) / 12), 0.95, None))
    pitch = PitchAnalysis(PITCH_VERSION, SAMPLE_RATE, acoustic.sample_count,
                          FRAME_SAMPLES, HOP_SAMPLES, tuple(frames),
                          None, "insufficient_class_diversity", None)
    return descriptor_from_result(payload(acoustic, pitch))


class RetrievalHydrationTests(unittest.TestCase):
    def test_real_calibration_payload_matches_direct_derivation(self):
        for value, count in ((8192, SAMPLE_RATE), (0, SAMPLE_RATE),
                             (4096, FRAME_SAMPLES - 1)):
            acoustic, pitch = measured(value, count)
            self.assertEqual(descriptor_from_result(payload(acoustic, pitch)),
                             derive_descriptor(acoustic, pitch))

    def test_abstract_pitch_observations_hydrate_class_evidence(self):
        output = observed({60: 8, 64: 4})
        self.assertAlmostEqual(output.pitch_vector[0], 2 / 3)
        self.assertAlmostEqual(output.pitch_vector[4], 1 / 3)

    def test_malformed_shapes_unknown_keys_and_types_rejected(self):
        raw = payload(*measured(8192))
        invalid = [None, [], "{}", {"payload": raw}, {**raw, "schema_version": "analysis-result-v1"}]
        for path, value in (
            (("acoustic", "version"), "future"),
            (("acoustic", "sample_count"), True),
            (("acoustic", "overall", "rms"), float("nan")),
            (("acoustic", "overall", "peak"), 10**1000),
            (("acoustic", "windows"), raw["acoustic"]["windows"] * 301),
            (("acoustic", "windows", 0, "end_sample"), 1),
            (("pitch", "frames"), raw["pitch"]["frames"] * 601),
            (("pitch", "frames", 0, "reason"), "unrecognized"),
            (("pitch", "frames", 0, "periodicity"), 0.9),
            (("pitch", "tonic_reason"), None),
            (("pitch", "tonic_hint"), {"supporting_frames": 12}),
            (("pitch", "reason"), "recording_too_short"),
        ):
            bad = deepcopy(raw)
            current = bad
            for key in path[:-1]:
                current = current[key]
            current[path[-1]] = value
            invalid.append(bad)
        bad = deepcopy(raw)
        bad["acoustic"]["windows"][0]["raw_samples"] = [0]
        invalid.append(bad)
        for i, value in enumerate(invalid):
            with self.subTest(case=i), self.assertRaises(DescriptorError):
                descriptor_from_result(value)


class RetrievalRankingTests(unittest.TestCase):
    def test_acoustic_ranking_limit_ties_and_silence(self):
        query = descriptor(8192)
        candidates = tuple(CandidateDescriptor(UUID(int=i), feature) for i, feature in (
            (8, descriptor(16384)), (3, query), (2, query), (1, descriptor(0)),
        ))
        ranked = rank_authorized_candidates(query, candidates, limit=2)
        self.assertEqual([item.recording_id.int for item in ranked], [2, 3])
        self.assertEqual([item.selected_distance for item in ranked], [0, 0])
        ranked = rank_authorized_candidates(query, candidates)
        self.assertEqual([item.recording_id.int for item in ranked], [2, 3, 8])
        self.assertGreater(ranked[-1].selected_distance, 0)
        self.assertIsNone(ranked[-1].evidence.pitch_class_distance)

    def test_pitch_component_rotation_and_unavailable_evidence(self):
        query = observed({60: 8, 64: 4})
        shifted = observed({62: 8, 66: 4})
        candidates = (CandidateDescriptor(UUID(int=2), shifted),
                      CandidateDescriptor(UUID(int=1), descriptor(8192)),
                      CandidateDescriptor(UUID(int=3), query))
        ranked = rank_authorized_candidates(query, candidates, component="pitch_class")
        self.assertEqual([item.recording_id.int for item in ranked], [3, 2])
        self.assertEqual([item.selected_distance for item in ranked], [0, 1])
        ranked = rank_authorized_candidates(query, candidates, component="pitch_class",
                                            transposition_invariant=True)
        self.assertEqual([item.recording_id.int for item in ranked], [2, 3])
        self.assertEqual(ranked[0].evidence.candidate_rotation, 10)
        self.assertEqual(ranked[0].selected_distance, 0)
        self.assertEqual(rank_authorized_candidates(descriptor(8192), candidates,
                                                   component="pitch_class"), ())

    def test_invalid_ranking_inputs_fail_closed(self):
        query = descriptor(8192)
        candidate = CandidateDescriptor(UUID(int=1), query)
        for candidates in (
            [candidate], (candidate, candidate), (candidate,) * (MAX_CANDIDATES + 1),
            (CandidateDescriptor("not-uuid", query),),
            (CandidateDescriptor(UUID(int=2), replace(query, version="future")),),
        ):
            with self.assertRaises(DescriptorError):
                rank_authorized_candidates(query, candidates)
        for kwargs in ({"limit": 0}, {"limit": True}, {"limit": MAX_RESULTS + 1},
                       {"component": "combined"}, {"transposition_invariant": 1}):
            with self.assertRaises(DescriptorError):
                rank_authorized_candidates(query, (candidate,), **kwargs)
        with self.assertRaises(DescriptorError):
            rank_authorized_candidates(replace(query, version="future"), ())


if __name__ == "__main__":
    unittest.main()
