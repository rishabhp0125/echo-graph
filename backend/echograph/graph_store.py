"""Authorized persistent project/idea/version graph, internal server boundary.

Principal must come from verified authentication, never a supplied role.
Only manual links are persisted until an authorized evidence store exists.
Read results reflect a single PostgreSQL authorization snapshot; do not cache
or use them for later requests without a new grant check.
"""
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .version_graph import GraphError, LinkState, VersionGraph, VersionLink, VersionNode, VersionScope


def _ids(*values: UUID) -> None:
    if not all(isinstance(value, UUID) for value in values):
        raise GraphError("invalid identifier")


def _name(name: str) -> str:
    if not isinstance(name, str):
        raise GraphError("invalid name")
    name = name.strip()
    if not 1 <= len(name) <= 120 or "\x00" in name:
        raise GraphError("invalid name")
    return name


class GraphStore:
    def __init__(self, engine: Engine):
        self._engine = engine

    def _write(self, statement: str, args: dict) -> bool:
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                return conn.execute(text(statement), args).scalar_one() is True

    def _read(self, statement: str, args: dict):
        with self._engine.connect() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '5s'"))
            return conn.execute(text(statement), args).scalar_one()

    def create_project(self, principal: UUID, workspace: UUID, name: str) -> UUID | None:
        _ids(principal, workspace)
        name = _name(name)
        key = uuid4()
        return key if self._write(
            "SELECT echograph.graph_create_project(:p,:w,:k,:n)",
            {"p": principal, "w": workspace, "k": key, "n": name}) else None

    def create_idea(self, principal: UUID, workspace: UUID, project: UUID, name: str) -> UUID | None:
        _ids(principal, workspace, project)
        name = _name(name)
        key = uuid4()
        return key if self._write(
            "SELECT echograph.graph_create_idea(:p,:w,:j,:k,:n)",
            {"p": principal, "w": workspace, "j": project, "k": key, "n": name}) else None

    def list_projects(self, principal: UUID, workspace: UUID) -> list[dict] | None:
        _ids(principal, workspace)
        rows = self._read("SELECT echograph.graph_projects(:p,:w)", {"p": principal, "w": workspace})
        return None if rows is None else [{"id": UUID(row["id"]), "name": row["name"]} for row in rows]

    def list_ideas(self, principal: UUID, workspace: UUID, project: UUID) -> list[dict] | None:
        _ids(principal, workspace, project)
        rows = self._read("SELECT echograph.graph_ideas(:p,:w,:j)",
                          {"p": principal, "w": workspace, "j": project})
        return None if rows is None else [{"id": UUID(row["id"]), "name": row["name"]} for row in rows]

    @staticmethod
    def _scope(principal: UUID, scope: VersionScope) -> dict:
        _ids(principal)
        if not isinstance(scope, VersionScope):
            raise GraphError("invalid graph scope")
        return {"p": principal, "w": scope.workspace_id, "j": scope.project_id, "i": scope.idea_id}

    def add_version(self, principal: UUID, scope: VersionScope, recording: UUID) -> UUID | None:
        values = self._scope(principal, scope)
        _ids(recording)
        key = uuid4()
        return key if self._write(
            "SELECT echograph.graph_add_version(:p,:w,:j,:i,:k,:r)",
            {**values, "k": key, "r": recording}) else None

    def link_manually(self, principal: UUID, scope: VersionScope, parent: UUID, child: UUID) -> bool:
        values = self._scope(principal, scope)
        _ids(parent, child)
        return self._write("SELECT echograph.graph_add_manual_link(:p,:w,:j,:i,:a,:b)",
                           {**values, "a": parent, "b": child})

    def get_graph(self, principal: UUID, scope: VersionScope) -> VersionGraph | None:
        """Read a scoped graph; None is intentionally indistinguishable denial/missing."""
        values = self._scope(principal, scope)
        row = self._read("SELECT echograph.graph_snapshot(:p,:w,:j,:i)", values)
        if row is None:
            return None
        # Hydrate through the existing immutable graph's structural/cycle checks.
        return VersionGraph(
            scope,
            tuple(VersionNode(scope, UUID(v["version_id"]), UUID(v["recording_id"]), UUID(v["created_by"]))
                  for v in row["versions"]),
            tuple(VersionLink(scope, UUID(l["parent_id"]), UUID(l["child_id"]), LinkState.MANUAL,
                              UUID(l["proposed_by"])) for l in row["links"]),
        )


    def list_annotations(self, principal: UUID, scope: VersionScope, version_id: UUID) -> list[dict] | None:
        """List immutable revisions in insertion order; no recording or actor disclosure."""
        _ids(version_id)
        rows = self._read("SELECT echograph.graph_list_annotations(:p,:w,:j,:i,:v)",
                          {**self._scope(principal, scope), "v": version_id})
        return None if rows is None else [
            {"id": UUID(row["id"]),
             "previous_id": UUID(row["previous_id"]) if row["previous_id"] is not None else None,
             "at_ms": row["at_ms"], "kind": row["kind"], "text": row["text"]} for row in rows
        ]

    def add_annotation(self, principal: UUID, scope: VersionScope, version_id: UUID, *,
                       at_ms: int, kind: str, text: str, previous_id: UUID | None) -> dict | None:
        """Append a note/milestone revision, or deny unavailable scope, cap or stale tip."""
        _ids(version_id)
        values = self._scope(principal, scope)
        if previous_id is not None:
            _ids(previous_id)
        if type(at_ms) is not int or not 0 <= at_ms <= 300000:
            raise GraphError("invalid annotation timestamp")
        if not isinstance(kind, str) or kind not in ("note", "milestone"):
            raise GraphError("invalid annotation kind")
        if not isinstance(text, str) or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in text):
            raise GraphError("invalid annotation text")
        body = text.strip()
        if not 1 <= len(body) <= 500:
            raise GraphError("invalid annotation text")
        key = uuid4()
        accepted = self._write(
            "SELECT echograph.graph_add_annotation(:p,:w,:j,:i,:v,:k,:previous,:at_ms,:kind,:body)",
            {**values, "v": version_id, "k": key, "previous": previous_id,
             "at_ms": at_ms, "kind": kind, "body": body},
        )
        if not accepted:
            return None
        return {"id": key, "previous_id": previous_id, "at_ms": at_ms, "kind": kind, "text": body}

    def get_preferred_take(self, principal: UUID, scope: VersionScope) -> dict | None:
        """Read the current choice or distinguish an authorized empty preference from denial."""
        row = self._read("SELECT echograph.graph_get_preferred_take(:p,:w,:j,:i)",
                         self._scope(principal, scope))
        if row is None:
            return None
        version = row["version_id"]
        return {"version_id": UUID(version) if version is not None else None}

    def set_preferred_take(self, principal: UUID, scope: VersionScope,
                           version_id: UUID | None) -> dict | None:
        """Set or clear only the scoped preference; preserve all source/version history."""
        values = self._scope(principal, scope)
        if version_id is not None:
            _ids(version_id)
        if not self._write(
            "SELECT echograph.graph_set_preferred_take(:p,:w,:j,:i,:v)",
            {**values, "v": version_id},
        ):
            return None
        return {"version_id": version_id}
