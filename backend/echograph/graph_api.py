"""Opt-in, authenticated project/idea/version history boundary.

GraphStore checks current authorization in the same database operation as each
read or write. Only explicit manual links are supported; no graph suggestions,
audio mutations, or production configuration are exposed here.
"""
import asyncio
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .version_graph import LinkState, MAX_LINKS, MAX_VERSIONS, VersionGraph, VersionScope

MAX_PROJECTS = 32  # migration 008 workspace cap
MAX_IDEAS = 128  # migration 008 workspace cap

Name = Annotated[str, StringConstraints(strict=True, strip_whitespace=True,
                                        min_length=1, max_length=120)]


class NameCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Invalid name")
        return value


class NamedResource(BaseModel):
    id: UUID
    name: Name


class VersionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recording_id: UUID


class ManualLinkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parent_id: UUID
    child_id: UUID


class VersionResponse(BaseModel):
    version_id: UUID
    recording_id: UUID


class ManualLinkResponse(BaseModel):
    parent_id: UUID
    child_id: UUID
    state: Literal["manual"] = "manual"


class GraphResponse(BaseModel):
    versions: Annotated[tuple[VersionResponse, ...], Field(max_length=MAX_VERSIONS)]
    links: Annotated[tuple[ManualLinkResponse, ...], Field(max_length=MAX_LINKS)]


class GraphBodyLimit:
    """Reject unexpected inputs and bound streamed JSON before parsing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        parts = scope.get("path", "").strip("/").split("/")
        method = scope.get("method")
        if (scope["type"] != "http" or method not in {"GET", "POST"}
                or len(parts) < 4 or parts[:2] != ["api", "workspaces"]
                or parts[3] != "projects"):
            await self.app(scope, receive, send)
            return

        async def reject(code, detail="Invalid request"):
            await JSONResponse({"detail": detail}, status_code=code,
                               headers={"Cache-Control": "no-store"})(scope, receive, send)

        if scope.get("query_string"):
            await reject(422)
            return
        body = bytearray()
        try:
            async with asyncio.timeout(2.0):
                while True:
                    message = await receive()
                    if message["type"] != "http.request":
                        return  # disconnected
                    chunk = message.get("body", b"")
                    if method == "GET" and chunk:
                        await reject(422)
                        return
                    if len(body) + len(chunk) > 4096:
                        await reject(413, "Request too large")
                        return
                    body.extend(chunk)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await reject(400)
            return
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def _denied():
    return HTTPException(404, "Graph resource unavailable")


def _unavailable():
    return HTTPException(503, "Graph service unavailable")


def _call(operation, *args):
    try:
        return operation(*args)
    except Exception:
        raise _unavailable() from None


def _named(rows, cap):
    if rows is None:
        raise _denied()
    # Explicitly project public fields rather than return persistence objects.
    if not isinstance(rows, list) or len(rows) > cap:
        raise _unavailable()
    try:
        return [NamedResource(id=row["id"], name=row["name"]) for row in rows]
    except Exception:
        raise _unavailable() from None


def _created(key, name):
    if key is None:
        raise _denied()
    try:
        return NamedResource(id=key, name=name)
    except Exception:
        raise _unavailable() from None


def register_graph(app, store, principal):
    projects = "/api/workspaces/{workspace_id}/projects"
    ideas = projects + "/{project_id}/ideas"
    idea = ideas + "/{idea_id}"

    @app.get(projects, response_model=Annotated[list[NamedResource], Field(max_length=MAX_PROJECTS)])
    def list_projects(workspace_id: UUID, identity: Annotated[UUID, Depends(principal)]):
        return _named(_call(store.list_projects, identity, workspace_id), MAX_PROJECTS)

    @app.post(projects, status_code=201, response_model=NamedResource)
    def create_project(workspace_id: UUID, body: NameCreate,
                       identity: Annotated[UUID, Depends(principal)]):
        return _created(_call(store.create_project, identity, workspace_id, body.name),
                        body.name)

    @app.get(ideas, response_model=Annotated[list[NamedResource], Field(max_length=MAX_IDEAS)])
    def list_ideas(workspace_id: UUID, project_id: UUID,
                   identity: Annotated[UUID, Depends(principal)]):
        return _named(_call(store.list_ideas, identity, workspace_id, project_id), MAX_IDEAS)

    @app.post(ideas, status_code=201, response_model=NamedResource)
    def create_idea(workspace_id: UUID, project_id: UUID, body: NameCreate,
                    identity: Annotated[UUID, Depends(principal)]):
        return _created(_call(store.create_idea, identity, workspace_id, project_id, body.name),
                        body.name)

    @app.get(idea + "/versions", response_model=GraphResponse)
    def snapshot(workspace_id: UUID, project_id: UUID, idea_id: UUID,
                 identity: Annotated[UUID, Depends(principal)]):
        scope = VersionScope(workspace_id, project_id, idea_id)
        graph = _call(store.get_graph, identity, scope)
        if graph is None:
            raise _denied()
        if (not isinstance(graph, VersionGraph) or graph.scope != scope or
                any(link.state is not LinkState.MANUAL for link in graph.links)):
            raise _unavailable()
        try:
            return GraphResponse(
                versions=tuple(VersionResponse(version_id=node.version_id,
                                               recording_id=node.recording_id)
                               for node in graph.versions),
                links=tuple(ManualLinkResponse(parent_id=link.parent_id, child_id=link.child_id)
                            for link in graph.links),
            )
        except Exception:
            raise _unavailable() from None

    @app.post(idea + "/versions", status_code=201, response_model=VersionResponse)
    def add_version(workspace_id: UUID, project_id: UUID, idea_id: UUID,
                    body: VersionCreate, identity: Annotated[UUID, Depends(principal)]):
        key = _call(store.add_version, identity, VersionScope(workspace_id, project_id, idea_id),
                    body.recording_id)
        if key is None:
            raise _denied()
        try:
            return VersionResponse(version_id=key, recording_id=body.recording_id)
        except Exception:
            raise _unavailable() from None

    @app.post(idea + "/links", status_code=204, response_class=Response)
    def link_manually(workspace_id: UUID, project_id: UUID, idea_id: UUID,
                      body: ManualLinkCreate, identity: Annotated[UUID, Depends(principal)]):
        if _call(store.link_manually, identity, VersionScope(workspace_id, project_id, idea_id),
                 body.parent_id, body.child_id) is not True:
            raise _denied()
        return Response(status_code=204)
