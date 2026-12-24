"""Authenticated workspace HTTP endpoints and Supabase identity adapter."""
from collections.abc import Callable
from typing import Annotated, Protocol
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator


class WorkspaceStore(Protocol):
    """Server-side persistence boundary; identities are already verified."""

    def create_workspace(self, principal_id: UUID, name: str) -> dict: ...
    def list_workspaces(self, principal_id: UUID) -> list[dict]: ...
    def get_workspace(self, principal_id: UUID, workspace_id: UUID) -> dict | None: ...


AuthVerifier = Callable[[str], UUID | None]


class SupabaseAuthVerifier:
    """Validate access tokens with Supabase Auth, never trusting JWT claims locally.

    The URL and publishable/anon key must come from administrator configuration.
    Access tokens and keys are not logged; redirects are forbidden. Authentication
    fails closed on timeouts, malformed provider responses and provider errors.
    """

    def __init__(
        self,
        supabase_url: str,
        anon_key: str,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        try:
            parsed = urlsplit(supabase_url)
            valid_url = (
                parsed.scheme == "https"
                and parsed.hostname is not None
                and parsed.username is None
                and parsed.password is None
                and parsed.path in ("", "/")
                and not parsed.query
                and not parsed.fragment
            )
            # Accessing port surfaces malformed ports.
            _ = parsed.port
        except (TypeError, ValueError, AttributeError):
            valid_url = False
        if (
            not valid_url
            or not isinstance(anon_key, str)
            or not anon_key
            or not anon_key.isascii()
            or any(not 33 <= ord(ch) <= 126 for ch in anon_key)
        ):
            raise ValueError("Invalid Supabase authentication configuration")
        self._url = supabase_url.rstrip("/") + "/auth/v1/user"
        self._key = anon_key
        self._transport = transport

    def __call__(self, access_token: str) -> UUID | None:
        if not _valid_token(access_token):
            return None
        try:
            with httpx.Client(
                timeout=httpx.Timeout(5.0, connect=3.0),
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = client.get(
                    self._url,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "apikey": self._key,
                        "Accept": "application/json",
                    },
                )
                if response.status_code != 200:
                    return None
                data = response.json()
                if not isinstance(data, dict) or not isinstance(data.get("id"), str):
                    return None
                return UUID(data["id"])
        except (httpx.HTTPError, TypeError, ValueError):
            return None


def _valid_token(token: object) -> bool:
    # Supabase access tokens are ASCII; reject malformed and excessive headers
    # before making an upstream request.
    return (
        isinstance(token, str)
        and 0 < len(token) <= 8192
        and token.isascii()
        and all(33 <= ord(ch) <= 126 for ch in token)
    )


class WorkspaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
    ]


    @field_validator("name")
    @classmethod
    def reject_null_name(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Invalid workspace name")
        return value


class WorkspaceResponse(BaseModel):
    id: UUID
    name: str


def create_app(store: WorkspaceStore, verifier: AuthVerifier) -> FastAPI:
    """Create an app with trusted persistence and identity dependencies."""
    app = FastAPI(title="EchoGraph API", debug=False)
    bearer = HTTPBearer(auto_error=False)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, __: RequestValidationError) -> JSONResponse:
        # Pydantic errors can echo raw request input; never do so for this API.
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid request"},
        )

    def unauthorized() -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    def principal(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> UUID:
        if (
            credentials is None
            or credentials.scheme.lower() != "bearer"
            or not _valid_token(credentials.credentials)
        ):
            raise unauthorized()
        identity = verifier(credentials.credentials)
        if not isinstance(identity, UUID):
            raise unauthorized()
        return identity

    # Dependencies are bound by closure rather than request data; role,
    # workspace membership and user identity never come from the client.
    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}  # Liveness only; does not promise database readiness.

    @app.post(
        "/api/workspaces",
        status_code=status.HTTP_201_CREATED,
        response_model=WorkspaceResponse,
    )
    def create_workspace(
        request: WorkspaceCreate, identity: Annotated[UUID, Depends(principal)]
    ) -> dict:
        return store.create_workspace(identity, request.name)

    @app.get("/api/workspaces", response_model=list[WorkspaceResponse])
    def list_workspaces(identity: Annotated[UUID, Depends(principal)]) -> list[dict]:
        return store.list_workspaces(identity)

    @app.get("/api/workspaces/{workspace_id}", response_model=WorkspaceResponse)
    def get_workspace(
        workspace_id: UUID, identity: Annotated[UUID, Depends(principal)]
    ) -> dict:
        workspace = store.get_workspace(identity, workspace_id)
        if workspace is None:
            # Hide existence of inaccessible or revoked workspaces.
            raise HTTPException(status_code=404, detail="Workspace not found")
        return workspace

    return app
