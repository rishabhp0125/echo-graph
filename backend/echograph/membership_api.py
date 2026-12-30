"""Restricted owner-only access review and revocation; no invitations or grants."""
import asyncio
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool


class MemberResponse(BaseModel):
    user_id: UUID
    role: Literal["owner", "editor", "contributor", "viewer"]
    active: StrictBool


class MembershipBodyLimit:
    """The list and revoke endpoints accept neither body nor query parameters."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        parts = scope.get("path", "").strip("/").split("/")
        if (scope["type"] != "http" or len(parts) < 4
                or parts[:2] != ["api", "workspaces"] or parts[3] != "members"
                or scope.get("method") not in {"GET", "POST"}):
            await self.app(scope, receive, send)
            return

        async def reject(status):
            await JSONResponse({"detail": "Invalid request"}, status_code=status,
                               headers={"Cache-Control": "no-store"})(scope, receive, send)
        if scope.get("query_string"):
            await reject(422)
            return
        try:
            async with asyncio.timeout(2):
                while True:
                    message = await receive()
                    if message["type"] != "http.request":
                        return
                    if message.get("body"):
                        await reject(422)
                        return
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
                return {"type": "http.request", "body": b"", "more_body": False}
            return await receive()
        await self.app(scope, replay, send)


def register_memberships(app, store, principal):
    def unavailable():
        return HTTPException(503, "Membership service unavailable")

    def denied():
        return HTTPException(404, "Membership unavailable")

    @app.get("/api/workspaces/{workspace_id}/members", response_model=list[MemberResponse])
    def members(workspace_id: UUID, identity: Annotated[UUID, Depends(principal)]):
        try:
            rows = store.list_members(identity, workspace_id)
            if rows is not None:
                if not isinstance(rows, list) or len(rows) > 100:
                    raise ValueError("Invalid list")
                result = [MemberResponse(user_id=row["user_id"], role=row["role"],
                                         active=row["active"]) for row in rows]
                if (len({r.user_id for r in result}) != len(result)
                        or not any(r.user_id == identity and r.role == "owner" and r.active
                                   for r in result)):
                    raise ValueError("Invalid member scope")
        except Exception:
            raise unavailable() from None
        if rows is None:
            raise denied()
        return result

    @app.post("/api/workspaces/{workspace_id}/members/{user_id}/revoke", status_code=204)
    def revoke(workspace_id: UUID, user_id: UUID, identity: Annotated[UUID, Depends(principal)]):
        if identity == user_id:
            raise denied()
        try:
            success = store.revoke_member(identity, workspace_id, user_id)
        except Exception:
            raise unavailable() from None
        if success is not True:
            raise denied()
        return Response(status_code=204)
