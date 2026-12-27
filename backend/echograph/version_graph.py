"""Internal immutable version-history domain, not a persistence or auth boundary.

One DAG is scoped to one musical idea in one project/workspace. Version links
are references to original recording identities, never audio edits or merges.
Cross-idea/project discovery relationships belong to the separate typed graph.

Only construct graphs and GraphAccess from authoritative server-side records.
The future repository must check current membership and resource access in
the same transaction as graph hydration/mutation/publication, and remove
references when a recording is permanently deleted. Never expose the internal
dataclass or accept GraphAccess from clients. This module performs no I/O.
"""
from dataclasses import dataclass, replace
from enum import StrEnum
from heapq import heappop, heappush
from uuid import UUID

from echograph.workspace_policy import Action, Membership, permits


MAX_VERSIONS = 256
MAX_LINKS = 1024


class GraphError(ValueError):
    """Invalid graph structure or operation (including capacity)."""


class GraphAccessDenied(Exception):
    """Current access to the complete graph could not be established."""


class LinkState(StrEnum):
    MANUAL = "manual"
    SUGGESTED = "suggested"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


_ACTIVE_STATES = frozenset({LinkState.MANUAL, LinkState.CONFIRMED})


@dataclass(frozen=True, slots=True)
class VersionScope:
    workspace_id: UUID
    project_id: UUID
    idea_id: UUID

    def __post_init__(self):
        if not all(isinstance(value, UUID) for value in
                   (self.workspace_id, self.project_id, self.idea_id)):
            raise GraphError("invalid graph scope")


@dataclass(frozen=True, slots=True)
class GraphAccess:
    """Trusted, point-in-time authorization; must be resolved afresh per call."""

    principal_id: UUID
    membership: Membership
    readable_recording_ids: frozenset[UUID]
    readable_evidence_ids: frozenset[UUID] = frozenset()


@dataclass(frozen=True, slots=True)
class VersionNode:
    scope: VersionScope
    version_id: UUID
    recording_id: UUID
    created_by: UUID


@dataclass(frozen=True, slots=True)
class VersionLink:
    scope: VersionScope
    parent_id: UUID
    child_id: UUID
    state: LinkState
    proposed_by: UUID
    # Opaque, resource-authorized evidence reference (not a confidence claim).
    evidence_ref: UUID | None = None
    decided_by: UUID | None = None


def _active_order(versions, links):
    """Deterministic Kahn topological sort; ignore unaccepted suggestions."""
    ids = {node.version_id for node in versions}
    children = {key: [] for key in ids}
    indegree = dict.fromkeys(ids, 0)
    for link in links:
        if link.state in _ACTIVE_STATES:
            children[link.parent_id].append(link.child_id)
            indegree[link.child_id] += 1
    ready = []
    for key, degree in indegree.items():
        if degree == 0:
            heappush(ready, key)
    order = []
    while ready:
        parent = heappop(ready)
        order.append(parent)
        for child in children[parent]:
            indegree[child] -= 1
            if not indegree[child]:
                heappush(ready, child)
    if len(order) != len(ids):
        raise GraphError("active version links would form a cycle")
    return tuple(order)


@dataclass(frozen=True, slots=True)
class VersionGraph:
    scope: VersionScope
    versions: tuple[VersionNode, ...] = ()
    links: tuple[VersionLink, ...] = ()

    def __post_init__(self):
        """Reject malformed hydration as well as malformed mutations."""
        if (not isinstance(self.scope, VersionScope) or
                not isinstance(self.versions, tuple) or
                not isinstance(self.links, tuple) or
                len(self.versions) > MAX_VERSIONS or len(self.links) > MAX_LINKS):
            raise GraphError("invalid or oversized version graph")
        ids, recordings = set(), set()
        for node in self.versions:
            if (not isinstance(node, VersionNode) or node.scope != self.scope or
                    not all(isinstance(value, UUID) for value in
                            (node.version_id, node.recording_id, node.created_by))):
                raise GraphError("invalid version node")
            if node.version_id in ids or node.recording_id in recordings:
                raise GraphError("duplicate version or recording in idea")
            ids.add(node.version_id)
            recordings.add(node.recording_id)
        pairs = set()
        for link in self.links:
            if (not isinstance(link, VersionLink) or link.scope != self.scope or
                    not all(isinstance(value, UUID) for value in
                            (link.parent_id, link.child_id, link.proposed_by)) or
                    not isinstance(link.state, LinkState)):
                raise GraphError("invalid version link")
            pair = (link.parent_id, link.child_id)
            if (link.parent_id not in ids or link.child_id not in ids or
                    link.parent_id == link.child_id or pair in pairs):
                raise GraphError("invalid or duplicate link endpoints")
            pairs.add(pair)
            if link.state is LinkState.MANUAL:
                if link.evidence_ref is not None or link.decided_by is not None:
                    raise GraphError("manual link has suggestion provenance")
            elif not isinstance(link.evidence_ref, UUID):
                raise GraphError("suggestion requires an evidence reference")
            elif link.state is LinkState.SUGGESTED:
                if link.decided_by is not None:
                    raise GraphError("pending suggestion has a decision")
            elif not isinstance(link.decided_by, UUID):
                raise GraphError("resolved suggestion requires a deciding actor")
        _active_order(self.versions, self.links)

    def _authorize(self, access: GraphAccess, action: Action):
        if (not isinstance(access, GraphAccess) or
                not permits(access.principal_id, self.scope.workspace_id,
                            access.membership, action) or
                not isinstance(access.readable_recording_ids, frozenset) or
                not all(isinstance(key, UUID) for key in access.readable_recording_ids) or
                any(node.recording_id not in access.readable_recording_ids
                    for node in self.versions) or
                not isinstance(access.readable_evidence_ids, frozenset) or
                not all(isinstance(key, UUID) for key in access.readable_evidence_ids) or
                any(link.evidence_ref is not None and
                    link.evidence_ref not in access.readable_evidence_ids
                    for link in self.links)):
            raise GraphAccessDenied("graph unavailable")

    def add_version(self, access: GraphAccess, version_id: UUID,
                    recording_id: UUID) -> "VersionGraph":
        """Register an already-authorized recording, without modifying it."""
        self._authorize(access, Action.EDIT_CONTENT)
        if not isinstance(recording_id, UUID) or recording_id not in access.readable_recording_ids:
            raise GraphAccessDenied("graph unavailable")
        return replace(self, versions=self.versions + (
            VersionNode(self.scope, version_id, recording_id, access.principal_id),
        ))

    def link_manually(self, access: GraphAccess, parent_id: UUID,
                      child_id: UUID) -> "VersionGraph":
        self._authorize(access, Action.EDIT_CONTENT)
        return replace(self, links=self.links + (
            VersionLink(self.scope, parent_id, child_id, LinkState.MANUAL,
                        access.principal_id),
        ))

    def propose(self, access: GraphAccess, parent_id: UUID, child_id: UUID,
                evidence_ref: UUID) -> "VersionGraph":
        """Store pending provenance; do not alter history until confirmation."""
        self._authorize(access, Action.EDIT_CONTENT)
        if not isinstance(evidence_ref, UUID) or evidence_ref not in access.readable_evidence_ids:
            raise GraphAccessDenied("graph unavailable")
        return replace(self, links=self.links + (
            VersionLink(self.scope, parent_id, child_id, LinkState.SUGGESTED,
                        access.principal_id, evidence_ref),
        ))

    def decide(self, access: GraphAccess, parent_id: UUID, child_id: UUID,
               *, confirm: bool) -> "VersionGraph":
        """Explicitly confirm or reject once; preserve original provenance."""
        self._authorize(access, Action.EDIT_CONTENT)
        if not isinstance(parent_id, UUID) or not isinstance(child_id, UUID) or type(confirm) is not bool:
            raise GraphError("invalid decision")
        for i, link in enumerate(self.links):
            if (link.parent_id, link.child_id) == (parent_id, child_id):
                if link.state is not LinkState.SUGGESTED:
                    raise GraphError("link is not a pending suggestion")
                chosen = replace(link, state=(LinkState.CONFIRMED if confirm else
                                              LinkState.REJECTED),
                                 decided_by=access.principal_id)
                return replace(self, links=self.links[:i] + (chosen,) + self.links[i + 1:])
        raise GraphError("link is not a pending suggestion")

    def snapshot(self, access: GraphAccess) -> tuple[tuple[VersionNode, ...], tuple[VersionLink, ...]]:
        """Fail closed if any recording or suggestion evidence is not currently readable."""
        self._authorize(access, Action.READ)
        return self.versions, self.links

    def ancestors(self, access: GraphAccess, version_id: UUID) -> tuple[VersionNode, ...]:
        """Return confirmed/manual ancestors, deterministic parent-before-child."""
        self._authorize(access, Action.READ)
        if (not isinstance(version_id, UUID) or
                not any(node.version_id == version_id for node in self.versions)):
            raise GraphError("version unavailable")
        parents = {node.version_id: [] for node in self.versions}
        nodes = {node.version_id: node for node in self.versions}
        for link in self.links:
            if link.state in _ACTIVE_STATES:
                parents[link.child_id].append(link.parent_id)
        ancestors = set()
        pending = list(parents[version_id])
        while pending:
            parent = pending.pop()
            if parent not in ancestors:
                ancestors.add(parent)
                pending.extend(parents[parent])
        return tuple(nodes[key] for key in _active_order(self.versions, self.links)
                     if key in ancestors)
