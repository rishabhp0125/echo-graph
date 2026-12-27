"""Tests of in-memory version identities and provenance; no recordings used."""
from dataclasses import FrozenInstanceError, replace
import unittest
from uuid import UUID

from echograph.version_graph import (
    GraphAccess, GraphAccessDenied, GraphError, LinkState, MAX_LINKS,
    MAX_VERSIONS, VersionGraph, VersionLink, VersionNode, VersionScope,
)
from echograph.workspace_policy import Membership, Role


def uid(value):
    return UUID(int=value)


SCOPE = VersionScope(uid(1), uid(2), uid(3))
USER = uid(4)
EDITOR = uid(5)
VIEWER = uid(6)
RECORDINGS = frozenset(uid(i) for i in range(1000, 1000 + MAX_VERSIONS + 1))


def access(role=Role.OWNER, user=USER):
    return GraphAccess(user, Membership(user, SCOPE.workspace_id, role), RECORDINGS,
                       frozenset({uid(2000), uid(2001)}))


class VersionGraphTests(unittest.TestCase):
    def setUp(self):
        self.owner = access()
        self.editor = access(Role.EDITOR, EDITOR)
        self.viewer = access(Role.VIEWER, VIEWER)
        self.empty = VersionGraph(SCOPE)
        self.graph = self.empty
        for key in (13, 12, 11, 14):
            self.graph = self.graph.add_version(self.owner, uid(key), uid(1000 + key))

    def test_immutable_branching_multi_parent_history(self):
        graph = (self.graph.link_manually(self.owner, uid(11), uid(12))
                 .link_manually(self.owner, uid(11), uid(13))
                 .link_manually(self.owner, uid(12), uid(14))
                 .link_manually(self.owner, uid(13), uid(14)))
        self.assertEqual([node.version_id for node in graph.ancestors(self.viewer, uid(14))],
                         [uid(11), uid(12), uid(13)])
        self.assertEqual(graph.ancestors(self.viewer, uid(11)), ())
        self.assertEqual([node.version_id for node in graph.ancestors(self.viewer, uid(13))],
                         [uid(11)])
        self.assertEqual(self.empty.versions, ())
        self.assertEqual(self.graph.links, ())
        self.assertEqual(graph.versions, self.graph.versions)
        with self.assertRaises(FrozenInstanceError):
            graph.versions[0].recording_id = uid(9999)

    def test_pending_and_rejected_suggestions_never_change_history(self):
        pending = self.graph.propose(self.owner, uid(11), uid(12), uid(2000))
        self.assertEqual(pending.ancestors(self.viewer, uid(12)), ())
        rejected = pending.decide(self.editor, uid(11), uid(12), confirm=False)
        self.assertEqual(rejected.ancestors(self.viewer, uid(12)), ())
        self.assertEqual(rejected.links[0].state, LinkState.REJECTED)
        self.assertEqual(rejected.links[0].proposed_by, USER)
        self.assertEqual(rejected.links[0].decided_by, EDITOR)
        self.assertEqual(rejected.links[0].evidence_ref, uid(2000))
        self.assertEqual(pending.links[0].state, LinkState.SUGGESTED)
        with self.assertRaises(GraphError):
            rejected.decide(self.owner, uid(11), uid(12), confirm=True)

    def test_explicit_confirmation_maintains_provenance(self):
        pending = self.graph.propose(self.owner, uid(11), uid(12), uid(2000))
        confirmed = pending.decide(self.editor, uid(11), uid(12), confirm=True)
        self.assertEqual([n.version_id for n in confirmed.ancestors(self.viewer, uid(12))],
                         [uid(11)])
        self.assertEqual(confirmed.links[0].state, LinkState.CONFIRMED)
        self.assertEqual(confirmed.links[0].proposed_by, USER)
        self.assertEqual(confirmed.links[0].decided_by, EDITOR)
        self.assertEqual(confirmed.links[0].evidence_ref, uid(2000))

    def test_cycle_rejected_directly_and_when_confirming_conflicting_proposals(self):
        graph = (self.graph.link_manually(self.owner, uid(11), uid(12))
                 .link_manually(self.owner, uid(12), uid(13)))
        with self.assertRaisesRegex(GraphError, "cycle"):
            graph.link_manually(self.owner, uid(13), uid(11))
        pending = (graph.propose(self.owner, uid(13), uid(14), uid(2000))
                   .propose(self.owner, uid(14), uid(11), uid(2001)))
        confirmed = pending.decide(self.editor, uid(13), uid(14), confirm=True)
        with self.assertRaisesRegex(GraphError, "cycle"):
            confirmed.decide(self.editor, uid(14), uid(11), confirm=True)
        self.assertEqual(confirmed.links[-1].state, LinkState.SUGGESTED)
        rejected = confirmed.decide(self.editor, uid(14), uid(11), confirm=False)
        self.assertEqual(rejected.links[-1].state, LinkState.REJECTED)
        self.assertEqual(len(rejected.ancestors(self.viewer, uid(14))), 3)

    def test_invalid_endpoints_duplicates_and_scope_rejected(self):
        for parent, child in ((uid(11), uid(11)), (uid(11), uid(9999)), ("11", uid(12))):
            with self.subTest(parent=parent, child=child), self.assertRaises(GraphError):
                self.graph.link_manually(self.owner, parent, child)
        graph = self.graph.link_manually(self.owner, uid(11), uid(12))
        with self.assertRaises(GraphError):
            graph.propose(self.owner, uid(11), uid(12), uid(2000))
        with self.assertRaises(GraphError):
            self.graph.add_version(self.owner, uid(11), uid(1001))
        with self.assertRaises(GraphError):
            self.graph.add_version(self.owner, uid(99), uid(1011))
        for scope in (replace(SCOPE, workspace_id=uid(88)), replace(SCOPE, project_id=uid(88)),
                      replace(SCOPE, idea_id=uid(88))):
            with self.subTest(scope=scope), self.assertRaises(GraphError):
                replace(self.graph, versions=(replace(self.graph.versions[0], scope=scope),))
            with self.subTest(scope=scope), self.assertRaises(GraphError):
                replace(graph, links=(replace(graph.links[0], scope=scope),))
        with self.assertRaises(GraphError):
            self.graph.ancestors(self.viewer, uid(9999))

    def test_malformed_hydration_rejected(self):
        pending = self.graph.propose(self.owner, uid(11), uid(12), uid(2000))
        base = pending.links[0]
        for bad in (
            replace(base, state="suggested"),
            replace(base, proposed_by="user"),
            replace(base, evidence_ref=None),
            replace(base, decided_by=EDITOR),
            replace(base, state=LinkState.CONFIRMED),
            replace(base, state=LinkState.REJECTED),
            replace(base, state=LinkState.MANUAL),
        ):
            with self.subTest(bad=bad), self.assertRaises(GraphError):
                replace(pending, links=(bad,))
        with self.assertRaises(GraphError):
            replace(self.graph, versions=list(self.graph.versions))
        with self.assertRaises(GraphAccessDenied):
            self.graph.propose(self.owner, uid(11), uid(12), None)
        with self.assertRaises(GraphError):
            pending.decide(self.owner, uid(11), uid(12), confirm=1)
        with self.assertRaises(GraphError):
            replace(self.graph, links=(
                VersionLink(SCOPE, uid(11), uid(12), LinkState.MANUAL, USER),
                VersionLink(SCOPE, uid(12), uid(11), LinkState.CONFIRMED, USER,
                            uid(2000), EDITOR),
            ))

    def test_bounds(self):
        versions = tuple(VersionNode(SCOPE, uid(i + 100), uid(i + 1000), USER)
                         for i in range(MAX_VERSIONS))
        graph = VersionGraph(SCOPE, versions)
        with self.assertRaises(GraphError):
            graph.add_version(self.owner, uid(9999), uid(1000 + MAX_VERSIONS))
        link = VersionLink(SCOPE, versions[0].version_id, versions[1].version_id,
                           LinkState.MANUAL, USER)
        with self.assertRaisesRegex(GraphError, "oversized"):
            replace(graph, links=(link,) * (MAX_LINKS + 1))

    def test_stale_revoked_partial_and_wrong_workspace_access_denied(self):
        bad_accesses = (
            replace(self.owner, principal_id=uid(9999)),
            replace(self.owner, membership=replace(self.owner.membership, active=False)),
            replace(self.owner, membership=replace(self.owner.membership, workspace_id=uid(99))),
            replace(self.owner, readable_recording_ids=RECORDINGS - {uid(1012)}),
            replace(self.owner, readable_recording_ids=set(RECORDINGS)),
            None,
        )
        for bad in bad_accesses:
            with self.subTest(bad=bad), self.assertRaises(GraphAccessDenied):
                self.graph.snapshot(bad)
            with self.assertRaises(GraphAccessDenied):
                self.graph.ancestors(bad, uid(12))
            with self.assertRaises(GraphAccessDenied):
                self.graph.link_manually(bad, uid(11), uid(12))
        with self.assertRaises(GraphAccessDenied):
            self.graph.add_version(self.owner, uid(99), uid(9999))

    def test_denied_evidence_access_blocks_proposal_and_graph_operations(self):
        no_evidence = replace(self.owner, readable_evidence_ids=frozenset())
        with self.assertRaises(GraphAccessDenied):
            self.graph.propose(no_evidence, uid(11), uid(12), uid(2000))
        with self.assertRaises(GraphAccessDenied):
            self.graph.propose(self.owner, uid(11), uid(12), uid(9999))
        with self.assertRaises(GraphAccessDenied):
            self.graph.add_version(self.owner, uid(99), None)
        pending = self.graph.propose(self.owner, uid(11), uid(12), uid(2000))
        with self.assertRaises(GraphAccessDenied):
            pending.snapshot(no_evidence)
        with self.assertRaises(GraphAccessDenied):
            pending.ancestors(no_evidence, uid(12))
        with self.assertRaises(GraphAccessDenied):
            pending.decide(no_evidence, uid(11), uid(12), confirm=True)
        with self.assertRaises(GraphAccessDenied):
            pending.link_manually(no_evidence, uid(12), uid(13))

    def test_read_roles_cannot_mutate_and_editors_can(self):
        for reader in (self.viewer, access(Role.CONTRIBUTOR)):
            self.assertEqual(self.graph.snapshot(reader), (self.graph.versions, ()))
            for mutate in (
                lambda: self.graph.add_version(reader, uid(99), uid(1001)),
                lambda: self.graph.link_manually(reader, uid(11), uid(12)),
                lambda: self.graph.propose(reader, uid(11), uid(12), uid(2000)),
                lambda: self.graph.propose(self.owner, uid(11), uid(12), uid(2000))
                    .decide(reader, uid(11), uid(12), confirm=True),
            ):
                with self.assertRaises(GraphAccessDenied):
                    mutate()
        edited = self.graph.add_version(self.editor, uid(99), uid(1001))
        self.assertEqual(edited.versions[-1].created_by, EDITOR)


if __name__ == "__main__":
    unittest.main()
