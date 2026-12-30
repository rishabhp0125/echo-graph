"""PostgreSQL-backed workspace metadata and authoritative membership lookup.

The caller must resolve the principal from a verified authentication session.
No client-supplied membership, role, or workspace claims are authoritative.
"""
from hashlib import blake2b
from uuid import UUID, uuid4

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, MetaData, String, Table, Uuid, func, insert, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.sql import Select

from .workspace_limits import (
    MAX_OWNED_WORKSPACES,
    MAX_WORKSPACE_OFFSET,
    MAX_WORKSPACE_PAGE_SIZE,
    WorkspaceQuotaExceeded,
)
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


def _principal_lock_key(principal_id: UUID) -> int:
    # Stable across processes. A hash collision may serialize unrelated creates
    # but cannot grant access or bypass the per-principal quota.
    digest = blake2b(principal_id.bytes, digest_size=8, person=b"eg-workspace").digest()
    return int.from_bytes(digest, byteorder="big", signed=True)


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
        # Acquire a transaction-scoped lock before counting, so concurrent
        # API instances cannot both see spare quota and exceed it. At READ
        # COMMITTED the count sees the previous lock holder's committed writes.
        # A revoked owner membership still consumes quota until the actual
        # workspace ownership changes or the workspace is removed.
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                conn.execute(
                    text("SELECT pg_advisory_xact_lock(CAST(:lock_key AS bigint))"),
                    {"lock_key": _principal_lock_key(principal_id)},
                )
                owned = (
                    select(_memberships.c.workspace_id)
                    .where(
                        _memberships.c.user_id == principal_id,
                        _memberships.c.role == Role.OWNER.value,
                    )
                    .limit(MAX_OWNED_WORKSPACES)
                    .subquery()
                )
                count = conn.execute(select(func.count()).select_from(owned)).scalar_one()
                if count >= MAX_OWNED_WORKSPACES:
                    raise WorkspaceQuotaExceeded("Workspace creation limit reached")
                # Workspace creation and initial owner grant are atomic.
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

    def list_workspaces(
        self, principal_id: UUID, *, limit: int = MAX_WORKSPACE_PAGE_SIZE, offset: int = 0
    ) -> list[dict]:
        _require_uuid(principal_id)
        if type(limit) is not int or not 1 <= limit <= MAX_WORKSPACE_PAGE_SIZE:
            raise ValueError("invalid workspace page size")
        if type(offset) is not int or not 0 <= offset <= MAX_WORKSPACE_OFFSET:
            raise ValueError("invalid workspace page offset")
        statement = (
            _workspace_query(principal_id)
            .order_by(_workspaces.c.created_at, _workspaces.c.id)
            .limit(limit)
            .offset(offset)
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


    def list_members(self, principal_id: UUID, workspace_id: UUID) -> list[dict] | None:
        """Owner-only bounded inventory; None means inaccessible."""
        _require_uuid(principal_id)
        _require_uuid(workspace_id)
        with self._engine.connect() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '5s'"))
            rows = conn.execute(
                text("SELECT echograph.workspace_list_members(:p,:w)"),
                {"p": principal_id, "w": workspace_id},
            ).scalar_one()
        if rows is None:
            return None
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("Membership inventory unavailable")
        result = []
        seen = set()
        for row in rows:
            user_id = UUID(row["user_id"])
            role = Role(row["role"]).value
            active = row["active"]
            if type(active) is not bool or user_id in seen:
                raise ValueError("Membership inventory unavailable")
            seen.add(user_id)
            result.append({"user_id": user_id, "role": role, "active": active})
        return result

    def revoke_member(self, principal_id: UUID, workspace_id: UUID, target_id: UUID) -> bool:
        """Revoke an existing non-owner without altering any other workspace."""
        _require_uuid(principal_id)
        _require_uuid(workspace_id)
        _require_uuid(target_id)
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                conn.execute(text("SET LOCAL statement_timeout = '5s'"))
                return conn.execute(
                    text("SELECT echograph.workspace_revoke_member(:p,:w,:t)"),
                    {"p": principal_id, "w": workspace_id, "t": target_id},
                ).scalar_one() is True
