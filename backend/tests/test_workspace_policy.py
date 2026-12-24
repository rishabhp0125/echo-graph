import unittest
from dataclasses import replace
from uuid import UUID
from echograph.workspace_policy import Action, Membership, Role, permits


USER = UUID(int=1)
OTHER_USER = UUID(int=2)
WORKSPACE = UUID(int=3)
OTHER_WORKSPACE = UUID(int=4)


class WorkspacePolicyTests(unittest.TestCase):
    def test_role_action_matrix(self):
        expected = {
            Role.OWNER: {Action.READ, Action.ADD_RECORDING, Action.EDIT_CONTENT, Action.MANAGE_MEMBERS},
            Role.EDITOR: {Action.READ, Action.ADD_RECORDING, Action.EDIT_CONTENT},
            Role.CONTRIBUTOR: {Action.READ, Action.ADD_RECORDING},
            Role.VIEWER: {Action.READ},
        }
        for role, actions in expected.items():
            membership = Membership(USER, WORKSPACE, role)
            for action in Action:
                with self.subTest(role=role, action=action):
                    self.assertEqual(permits(USER, WORKSPACE, membership, action), action in actions)

    def test_cross_workspace_and_identity_denied_even_for_owner(self):
        membership = Membership(USER, WORKSPACE, Role.OWNER)
        for action in Action:
            self.assertFalse(permits(USER, OTHER_WORKSPACE, membership, action))
            self.assertFalse(permits(OTHER_USER, WORKSPACE, membership, action))

    def test_anonymous_and_missing_membership_denied(self):
        membership = Membership(USER, WORKSPACE, Role.OWNER)
        self.assertFalse(permits(None, WORKSPACE, membership, Action.READ))
        self.assertFalse(permits(USER, WORKSPACE, None, Action.READ))

    def test_inactive_membership_denies_all_actions(self):
        membership = Membership(USER, WORKSPACE, Role.OWNER, active=False)
        for action in Action:
            self.assertFalse(permits(USER, WORKSPACE, membership, action))

    def test_invalid_role_and_action_fail_closed(self):
        membership = Membership(USER, WORKSPACE, Role.OWNER)
        self.assertFalse(permits(USER, WORKSPACE, replace(membership, role="owner"), Action.READ))
        self.assertFalse(permits(USER, WORKSPACE, membership, "read"))
        self.assertFalse(permits(USER, WORKSPACE, membership, "publish"))
        self.assertFalse(permits(USER, WORKSPACE, replace(membership, active=1), Action.READ))

    def test_malformed_ids_are_denied(self):
        membership = Membership(USER, WORKSPACE, Role.OWNER)
        self.assertFalse(permits(str(USER), WORKSPACE, membership, Action.READ))
        self.assertFalse(permits(USER, str(WORKSPACE), membership, Action.READ))


if __name__ == "__main__":
    unittest.main()
