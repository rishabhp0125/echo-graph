import unittest

from echograph.evaluation_manifest import ManifestError, validate_manifest


def record(record_id="metadata-a", **changes):
    """Metadata-only test fixtures; no actual rights or recordings implied."""
    data = {
        "record_id": record_id,
        "performer_group": "test-performer-a",
        "idea_group": "test-idea-a",
        "recorded_on": "2026-01-01",
        "authorization_status": "confirmed",
        "permission_basis": "explicit_consent",
        "rights_evidence_id": "fixture-not-real-evidence",
        "rights_reviewed_on": "2026-01-02",
        "allowed_uses": ["evaluation", "private_analysis"],
        "distribution": "private",
        "transform_allowed": True,
        "source_record_id": None,
        "transformation": "original",
        "split": "test",
    }
    data.update(changes)
    return data


class EvaluationManifestTests(unittest.TestCase):
    def assert_invalid(self, *rows):
        with self.assertRaises(ManifestError):
            validate_manifest(list(rows))

    def test_accepts_separate_groups_and_derivative_in_same_split(self):
        result = validate_manifest([
            record("metadata-b", source_record_id="metadata-a", transformation="retime"),
            record(),
            record("metadata-c", performer_group="test-performer-b",
                   idea_group="test-idea-b", split="train", allowed_uses=["training"]),
            record("metadata-d", performer_group="test-performer-c",
                   idea_group="test-idea-c", split="validation", allowed_uses=["evaluation"]),
        ])
        self.assertEqual(
            [item.record_id for item in result.records_for("evaluation", split="test")],
            ["metadata-b", "metadata-a"],
        )
        self.assertEqual(len(result.records_for("training", split="train")), 1)
        self.assertEqual(result.records_for("sharing", split="test"), ())
        with self.assertRaises(ManifestError):
            result.records_for("training", split="test")

    def test_missing_or_unknown_authorization_and_permission(self):
        for field, value in [
            ("authorization_status", "pending"),
            ("authorization_status", "revoked"),
            ("authorization_status", None),
            ("permission_basis", "unknown"),
            ("rights_evidence_id", ""),
            ("allowed_uses", ["unknown"]),
            ("allowed_uses", []),
            ("allowed_uses", ["evaluation", "evaluation"]),
            ("allowed_uses", "evaluation"),
            ("transform_allowed", "yes"),
        ]:
            with self.subTest(field=field, value=value):
                self.assert_invalid(record(**{field: value}))
        missing = record()
        del missing["authorization_status"]
        self.assert_invalid(missing)
        self.assert_invalid(record(extra_field="unexpected"))

    def test_training_requires_explicit_opt_in(self):
        self.assert_invalid(record(split="train"))
        valid = validate_manifest([record(split="train", allowed_uses=["training"])])
        self.assertEqual(len(valid.records_for("training", split="train")), 1)

    def test_public_demo_requires_both_permission_and_distribution(self):
        self.assert_invalid(record(split="demo", allowed_uses=["demo"], distribution="public"))
        self.assert_invalid(record(split="demo", allowed_uses=["demo", "sharing"]))
        self.assert_invalid(record(split="demo", allowed_uses=["demo", "sharing"], distribution="restricted"))
        self.assert_invalid(record(allowed_uses=["evaluation", "sharing"]))
        result = validate_manifest([
            record(split="demo", allowed_uses=["demo", "sharing"], distribution="public")
        ])
        self.assertEqual(len(result.records_for("demo", split="demo")), 1)

    def test_group_leakage_independent_of_order_and_other_group(self):
        for changed in [
            {"performer_group": "test-performer-b"},
            {"idea_group": "test-idea-b"},
            {},
        ]:
            with self.subTest(changed=changed):
                other = record("metadata-b", split="train", allowed_uses=["training"], **changed)
                self.assert_invalid(record(), other)
                self.assert_invalid(other, record())

    def test_missing_source_and_source_mismatch(self):
        self.assert_invalid(record(source_record_id="missing", transformation="retime"))
        self.assert_invalid(record(transformation="transpose"))
        self.assert_invalid(record(source_record_id="metadata-b"))
        self.assert_invalid(record(), record("metadata-b", source_record_id="metadata-a",
                                             transformation="retime", idea_group="other"))

    def test_derivative_does_not_expand_rights(self):
        base = record(transform_allowed=False)
        child = record("metadata-b", source_record_id="metadata-a", transformation="retime")
        self.assert_invalid(base, child)
        self.assert_invalid(record(allowed_uses=["evaluation"]), child)
        wider = dict(child, distribution="restricted")
        self.assert_invalid(record(), wider)
        # Narrower permissions and distribution are allowed.
        valid = validate_manifest([
            record(distribution="restricted"),
            dict(child, allowed_uses=["evaluation"]),
        ])
        self.assertEqual(len(valid.records), 2)

    def test_cyclic_and_duplicate_lineage(self):
        self.assert_invalid(record(), record())
        self.assert_invalid(record(source_record_id="metadata-a", transformation="transpose"))
        self.assert_invalid(
            record(source_record_id="metadata-b", transformation="transpose"),
            record("metadata-b", source_record_id="metadata-a", transformation="retime"),
        )

    def test_invalid_dates_and_id_do_not_leak_values(self):
        for kwargs in [
            {"recorded_on": "20260101"},
            {"recorded_on": "2026-02-31"},
            {"rights_reviewed_on": "2025-12-31"},
            {"rights_evidence_id": "https://private.invalid/recording"},
            {"performer_group": "Sensitive Name"},
        ]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ManifestError) as raised:
                validate_manifest([record(**kwargs)])
            for value in kwargs.values():
                self.assertNotIn(value, str(raised.exception))

    def test_wrong_payload_and_malformed_values(self):
        for payload in (None, [], {}, [None], [record(split=[])], [record(allowed_uses=[{}])]):
            with self.subTest(payload=payload), self.assertRaises(ManifestError):
                validate_manifest(payload)
        result = validate_manifest([record()])
        for purpose, split in [("unknown", "test"), ("evaluation", "unknown"), ([], "test")]:
            with self.subTest(purpose=purpose, split=split), self.assertRaises(ManifestError):
                result.records_for(purpose, split=split)


if __name__ == "__main__":
    unittest.main()
