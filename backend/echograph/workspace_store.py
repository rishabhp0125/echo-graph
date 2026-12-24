"""PostgreSQL-backed workspace metadata and authoritative membership lookup.

The caller must resolve the principal from a verified authentication session.
No client-supplied membership, role, or workspace claims are authoritative.
"""
from uuid import UUID, uuid4

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, MetaData, String, Table, Uuid, insert, select
from sqlalchemy.engine import Engine
from sqlalchemy.sql import Select

from .workspace_policy import Action, Membership, Role, permits


_metadata = MetaData(schema="echograph")
_workspaces = Table(
    "workspaces",
    _metadata,
    Column("id", Uuid, primary_key=True),
    Column("name", String(120), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
_memberships = Table(
    "workspace_memberships",
    _metadata,
    Column("workspace_id", Uuid, ForeignKey("echograph.workspaces.id"), primary_key=True),
    Column("user_id", Uuid, primary_key=True),
    Column("role", String, nullable=False),
    Column("active", Boolean, nullable=False),
)


def _require_uuid(value: UUID) -> None:
    if not isinstance(value, UUID):
        raise ValueError("invalid identifier")


def _workspace_query(principal_id: UUID) -> Select:
    return (
        select(
            _workspaces.c.id,
            _workspaces.c.name,
            _memberships.c.user_id,
            _memberships.c.role,
            _memberships.c.active,
        )
        .join(_memberships, _memberships.c.workspace_id == _workspaces.c.id)
        .where(_memberships.c.user_id == principal_id, _memberships.c.active.is_(True))
    )


def _permitted_workspace(principal_id: UUID, row) -> dict | None:
    if row is None:
        return None
    try:
        role = Role(row.role)
    except (TypeError, ValueError):
        return None
    membership = Membership(row.user_id, row.id, role, row.active)
    if not permits(principal_id, row.id, membership, Action.READ):
        return None
    return {"id": row.id, "name": row.name}


class WorkspaceStore:
    def __init__(self, engine: Engine):
        self._engine = engine

    def create_workspace(self, principal_id: UUID, name: str) -> dict:
        _require_uuid(principal_id)
        if not isinstance(name, str):
            raise ValueError("invalid workspace name")
        name = name.strip()
        if not 1 <= len(name) <= 120 or "\x00" in name:
            raise ValueError("invalid workspace name")
        workspace_id = uuid4()
        # A workspace and its initial owner membership must succeed or roll back together.
        with self._engine.begin() as conn:
            conn.execute(insert(_workspaces).values(id=workspace_id, name=name))
            conn.execute(
                insert(_memberships).values(
                    workspace_id=workspace_id,
                    user_id=principal_id,
                    role=Role.OWNER.value,
                    active=True,
                )
            )
        return {"id": workspace_id, "name": name}

    def list_workspaces(self, principal_id: UUID) -> list[dict]:
        _require_uuid(principal_id)
        statement = _workspace_query(principal_id).order_by(
            _workspaces.c.created_at, _workspaces.c.id
        )
        with self._engine.connect() as conn:
            return [
                workspace
                for row in conn.execute(statement)
                if (workspace := _permitted_workspace(principal_id, row)) is not None
            ]

    def get_workspace(self, principal_id: UUID, workspace_id: UUID) -> dict | None:
        _require_uuid(principal_id)
        _require_uuid(workspace_id)
        statement = _workspace_query(principal_id).where(_workspaces.c.id == workspace_id)
        with self._engine.connect() as conn:
            return _permitted_workspace(principal_id, conn.execute(statement).one_or_none())
