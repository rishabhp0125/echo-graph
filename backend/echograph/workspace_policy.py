"""Fail-closed workspace role policy for trusted server-side membership data.

This is a domain policy, not authentication or resource-level authorization.
Callers must resolve principal and active membership from authenticated session
and authoritative storage, never from client-supplied roles.
"""
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class Role(StrEnum):
    OWNER = "owner"
    EDITOR = "editor"
    CONTRIBUTOR = "contributor"
    VIEWER = "viewer"


class Action(StrEnum):
    READ = "read"
    ADD_RECORDING = "add_recording"
    EDIT_CONTENT = "edit_content"
    MANAGE_MEMBERS = "manage_members"


@dataclass(frozen=True, slots=True)
class Membership:
    user_id: UUID
    workspace_id: UUID
    role: Role
    active: bool = True


_ALLOWED = {
    Role.OWNER: frozenset(Action),
    Role.EDITOR: frozenset({Action.READ, Action.ADD_RECORDING, Action.EDIT_CONTENT}),
    Role.CONTRIBUTOR: frozenset({Action.READ, Action.ADD_RECORDING}),
    Role.VIEWER: frozenset({Action.READ}),
}


def permits(
    principal_id: UUID | None,
    workspace_id: UUID,
    membership: Membership | None,
    action: Action,
) -> bool:
    """Deny cross-workspace, revoked, malformed, or unrecognized requests."""
    if (
        not isinstance(principal_id, UUID)
        or not isinstance(workspace_id, UUID)
        or not isinstance(membership, Membership)
        or membership.active is not True
        or membership.user_id != principal_id
        or membership.workspace_id != workspace_id
        or not isinstance(membership.role, Role)
        or not isinstance(action, Action)
    ):
        return False
    return action in _ALLOWED[membership.role]
