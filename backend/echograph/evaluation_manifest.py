"""Fail-closed checks for private, steward-reviewed evaluation metadata.

These checks neither verify licenses nor grant access to recordings. Callers
must independently verify current rights before accessing any audio.
"""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date
import re
from typing import NoReturn


class ManifestError(ValueError):
    """Invalid metadata; diagnostics deliberately omit record values."""


PURPOSES = frozenset({"private_analysis", "evaluation", "training", "demo", "sharing"})
_SPLIT_PURPOSES = {
    "train": {"training"},
    "validation": {"evaluation"},
    "test": {"evaluation"},
    "demo": {"demo", "sharing"},
}
_DISTRIBUTION_LEVEL = {"private": 0, "restricted": 1, "public": 2}
_PERMISSION_BASES = frozenset({"explicit_consent", "verified_license", "verified_public_domain"})
_TRANSFORMS = frozenset({"original", "retime", "transpose", "retime_transpose"})
_FIELDS = frozenset({
    "record_id", "performer_group", "idea_group", "recorded_on",
    "authorization_status", "permission_basis", "rights_evidence_id",
    "rights_reviewed_on", "allowed_uses", "distribution", "transform_allowed",
    "source_record_id", "transformation", "split",
})
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")


@dataclass(frozen=True, repr=False)
class ManifestRecord:
    record_id: str
    performer_group: str
    idea_group: str
    recorded_on: date
    permission_basis: str
    rights_evidence_id: str
    rights_reviewed_on: date
    allowed_uses: frozenset[str]
    distribution: str
    transform_allowed: bool
    source_record_id: str | None
    transformation: str
    split: str


@dataclass(frozen=True, repr=False)
class ValidatedManifest:
    records: tuple[ManifestRecord, ...] = field(repr=False)

    def records_for(self, purpose: str, *, split: str) -> tuple[ManifestRecord, ...]:
        """Select only records explicitly permitted for a compatible split.

        No audio access or external redistribution is implied by selection.
        """
        if not isinstance(purpose, str) or purpose not in PURPOSES:
            raise ManifestError("Unknown purpose")
        if not isinstance(split, str) or split not in _SPLIT_PURPOSES:
            raise ManifestError("Unknown split")
        if purpose in {"training", "evaluation", "demo"} and purpose not in _SPLIT_PURPOSES[split]:
            raise ManifestError("Purpose is incompatible with split")
        return tuple(
            item for item in self.records
            if item.split == split and purpose in item.allowed_uses
        )


def _fail(row: int, problem: str) -> NoReturn:
    raise ManifestError(f"Row {row}: {problem}")


def _id(value: object, row: int, name: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        _fail(row, f"Invalid opaque identifier ({name})")
    return value


def _date(value: object, row: int, name: str) -> date:
    if not isinstance(value, str):
        _fail(row, f"Invalid ISO date ({name})")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        _fail(row, f"Invalid ISO date ({name})")
    if parsed.isoformat() != value:
        _fail(row, f"Invalid ISO date ({name})")
    return parsed


def _choice(value: object, options: Collection[str], row: int, name: str) -> str:
    if not isinstance(value, str) or value not in options:
        _fail(row, f"Unknown or missing {name}")
    return value


def _parse(data: object, row: int) -> ManifestRecord:
    if not isinstance(data, dict) or set(data) != _FIELDS:
        _fail(row, "Missing or unexpected manifest fields")
    if data["authorization_status"] != "confirmed":
        _fail(row, "Rights are not explicitly confirmed")
    basis = _choice(data["permission_basis"], _PERMISSION_BASES, row, "permission basis")
    recorded_on = _date(data["recorded_on"], row, "recorded_on")
    reviewed_on = _date(data["rights_reviewed_on"], row, "rights_reviewed_on")
    if reviewed_on < recorded_on:
        _fail(row, "Rights review predates recording")
    permission_list = data["allowed_uses"]
    if not isinstance(permission_list, list) or not permission_list:
        _fail(row, "Explicit allowed uses required")
    permissions = frozenset(_choice(use, PURPOSES, row, "purpose") for use in permission_list)
    if len(permissions) != len(permission_list):
        _fail(row, "Duplicate allowed use")
    split = _choice(data["split"], _SPLIT_PURPOSES, row, "split")
    if not _SPLIT_PURPOSES[split] <= permissions:
        _fail(row, "Split requires explicit purpose permission")
    distribution = _choice(data["distribution"], _DISTRIBUTION_LEVEL, row, "distribution")
    if "sharing" in permissions and distribution == "private":
        _fail(row, "Sharing conflicts with private-only distribution")
    if "demo" in permissions and (distribution != "public" or "sharing" not in permissions):
        _fail(row, "Demo requires public distribution and explicit sharing permission")
    transform = _choice(data["transformation"], _TRANSFORMS, row, "transformation")
    source = data["source_record_id"]
    if (transform == "original") != (source is None):
        _fail(row, "Originals must have no source; derivatives must have a source")
    if source is not None:
        source = _id(source, row, "source_record_id")
    if type(data["transform_allowed"]) is not bool:
        _fail(row, "Explicit boolean transform permission required")
    return ManifestRecord(
        record_id=_id(data["record_id"], row, "record_id"),
        performer_group=_id(data["performer_group"], row, "performer_group"),
        idea_group=_id(data["idea_group"], row, "idea_group"),
        recorded_on=recorded_on,
        permission_basis=basis,
        rights_evidence_id=_id(data["rights_evidence_id"], row, "rights_evidence_id"),
        rights_reviewed_on=reviewed_on,
        allowed_uses=permissions,
        distribution=distribution,
        transform_allowed=data["transform_allowed"],
        source_record_id=source,
        transformation=transform,
        split=split,
    )


def validate_manifest(payload: object) -> ValidatedManifest:
    """Validate a nonempty JSON array of rows, including lineage and split.

    The steward must assign canonical opaque idea and performer groups and
    retain rights evidence outside version control. This validator cannot
    detect incorrectly assigned group labels, forged consent, or revocation.
    """
    if not isinstance(payload, list) or not payload:
        raise ManifestError("A nonempty manifest array is required")
    records = tuple(_parse(data, i) for i, data in enumerate(payload, start=1))
    by_id: dict[str, tuple[int, ManifestRecord]] = {}
    performer_splits: dict[str, str] = {}
    idea_splits: dict[str, str] = {}
    for row, item in enumerate(records, start=1):
        if item.record_id in by_id:
            _fail(row, "Duplicate recording identifier")
        by_id[item.record_id] = (row, item)
        for groups, group, label in (
            (performer_splits, item.performer_group, "performer"),
            (idea_splits, item.idea_group, "idea"),
        ):
            if groups.setdefault(group, item.split) != item.split:
                _fail(row, f"{label.capitalize()} group occurs in multiple splits")

    for row, item in enumerate(records, start=1):
        if item.source_record_id is None:
            continue
        parent_info = by_id.get(item.source_record_id)
        if parent_info is None:
            _fail(row, "Derivative source absent from manifest")
        _, parent = parent_info
        if (item.split, item.performer_group, item.idea_group) != (
            parent.split, parent.performer_group, parent.idea_group
        ):
            _fail(row, "Derivative must retain parent split and groups")
        if not parent.transform_allowed:
            _fail(row, "Source does not explicitly authorize transformation")
        if (
            not item.allowed_uses <= parent.allowed_uses
            or _DISTRIBUTION_LEVEL[item.distribution] > _DISTRIBUTION_LEVEL[parent.distribution]
        ):
            _fail(row, "Derivative cannot expand source permissions or distribution")

    # Iteratively traverse parent chains so long legitimate chains do not
    # cause recursion errors. Each node is finalized at most once.
    checked: set[str] = set()
    for row, item in enumerate(records, start=1):
        path: set[str] = set()
        current: str | None = item.record_id
        while current is not None and current not in checked:
            if current in path:
                _fail(row, "Cyclic transformation lineage")
            path.add(current)
            current = by_id[current][1].source_record_id
        checked.update(path)
    return ValidatedManifest(records)
