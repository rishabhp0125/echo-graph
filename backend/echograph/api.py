"""Authenticated workspace HTTP endpoints and Supabase identity adapter."""
from collections.abc import Callable
from typing import Annotated, Protocol
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from threading import Lock
from time import monotonic
from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator


from .workspace_limits import MAX_WORKSPACE_OFFSET, MAX_WORKSPACE_PAGE_SIZE, WorkspaceQuotaExceeded


class WorkspaceStore(Protocol):
    """Server-side persistence boundary; identities are already verified."""

    def create_workspace(self, principal_id: UUID, name: str) -> dict: ...
    def list_workspaces(self, principal_id: UUID, *, limit: int = MAX_WORKSPACE_PAGE_SIZE, offset: int = 0) -> list[dict]: ...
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


class WorkspaceBodyLimit:
    """Bound workspace creation JSON before FastAPI parses it; handle chunked bodies."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or scope["method"] != "POST"
                or scope["path"].rstrip("/") != "/api/workspaces"):
            await self.app(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return  # disconnected
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > 4096:
                await JSONResponse(status_code=413, content={"detail": "Request too large"})(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        delivered = False
        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()
        await self.app(scope, replay, send)


class RequestBudget:
    """Fixed-memory process-local token bucket; a shared ingress limit is still needed."""
    def __init__(self, capacity: int, refill_per_second: float):
        self.capacity = capacity
        self.refill = refill_per_second
        self.tokens = float(capacity)
        self.updated = monotonic()
        self.lock = Lock()

    def allow(self) -> bool:
        with self.lock:
            now = monotonic()
            self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.refill)
            self.updated = now
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True


def create_app(
    store: WorkspaceStore,
    verifier: AuthVerifier,
    *,
    frontend_origin: str | None = None,
    auth_budget: RequestBudget | None = None,
    recording_store=None,
    recording_storage=None,
    analysis_job_store=None,
    analysis_result_store=None,
    retrieval_vector_store=None,
    graph_store=None,
    deletion_store=None,
    membership_management: bool = False,
    lifespan=None,
) -> FastAPI:
    """Create an app with trusted persistence and identity dependencies."""
    if deletion_store is not None and (recording_store is None or recording_storage is None):
        raise ValueError("Deletion requires recording dependencies")
    app = FastAPI(title="EchoGraph API", debug=False, lifespan=lifespan)
    bearer = HTTPBearer(auto_error=False)
    budget = auth_budget if auth_budget is not None else RequestBudget(60, 2)
    app.add_middleware(WorkspaceBodyLimit)
    if graph_store is not None:
        from .graph_api import GraphBodyLimit
        app.add_middleware(GraphBodyLimit)
    if membership_management:
        from .membership_api import MembershipBodyLimit
        app.add_middleware(MembershipBodyLimit)
    if frontend_origin:
        parsed = urlsplit(frontend_origin)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment
            or "*" in frontend_origin
            or (parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"})):
            raise ValueError("Invalid frontend origin")
        app.add_middleware(
            CORSMiddleware, allow_origins=[frontend_origin],
            allow_methods=["GET", "POST"] + (["DELETE"] if deletion_store is not None else []), allow_headers=["Authorization", "Content-Type", "X-Recording-Filename", "X-Recording-Title", "X-Recording-Authorized"],
            allow_credentials=False,
        )

    @app.middleware("http")
    async def private_response(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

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
        if not budget.allow():
            raise HTTPException(status_code=429, detail="Request limit reached", headers={"Retry-After": "1"})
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
        try:
            return store.create_workspace(identity, request.name)
        except WorkspaceQuotaExceeded:
            raise HTTPException(status_code=409, detail="Workspace limit reached") from None

    @app.get("/api/workspaces", response_model=list[WorkspaceResponse])
    def list_workspaces(
        identity: Annotated[UUID, Depends(principal)],
        limit: Annotated[int, Query(ge=1, le=MAX_WORKSPACE_PAGE_SIZE)] = MAX_WORKSPACE_PAGE_SIZE,
        offset: Annotated[int, Query(ge=0, le=MAX_WORKSPACE_OFFSET)] = 0,
    ) -> list[dict]:
        return store.list_workspaces(identity, limit=limit, offset=offset)

    @app.get("/api/workspaces/{workspace_id}", response_model=WorkspaceResponse)
    def get_workspace(
        workspace_id: UUID, identity: Annotated[UUID, Depends(principal)]
    ) -> dict:
        workspace = store.get_workspace(identity, workspace_id)
        if workspace is None:
            # Hide existence of inaccessible or revoked workspaces.
            raise HTTPException(status_code=404, detail="Workspace not found")
        return workspace

    if membership_management:
        from .membership_api import register_memberships
        register_memberships(app, store, principal)

    if (recording_store is None) != (recording_storage is None):
        raise ValueError("Both recording dependencies are required")
    if recording_store is not None:
        from .recording_api import register_recordings
        register_recordings(app, recording_store, recording_storage, principal)
    if deletion_store is not None:
        from .deletion_api import register_deletion_requests
        register_deletion_requests(app, deletion_store, principal)
    if analysis_job_store is not None:
        if recording_store is None:
            raise ValueError("Analysis jobs require recording dependencies")
        from .job_api import register_analysis_jobs
        register_analysis_jobs(app, analysis_job_store, principal)
    if (analysis_result_store is None) != (retrieval_vector_store is None):
        raise ValueError("Both retrieval dependencies are required")
    if analysis_result_store is not None:
        from .search_api import register_recording_search
        register_recording_search(app, analysis_result_store, retrieval_vector_store, principal)
        from .comparison_api import register_comparison
        register_comparison(app, analysis_result_store, principal)
        from .passage_api import register_passage_search
        register_passage_search(app, analysis_result_store, retrieval_vector_store, principal)
    if graph_store is not None:
        from .graph_api import register_graph
        register_graph(app, graph_store, principal)
    return app
