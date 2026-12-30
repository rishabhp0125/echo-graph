"""Environment-configured API; analysis/retrieval/graph are explicit local opt-in."""
import os
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from .api import SupabaseAuthVerifier, create_app
from .workspace_store import WorkspaceStore


LOOPBACK = frozenset({"127.0.0.1", "::1"})
API_ROLE = "echograph_workspace_runtime"
WORKER_ROLE = "echograph_analysis_worker_runtime"
DELETION_ROLE = "echograph_deletion_worker_runtime"

# Check the actual connected login, its effective inherited role and endpoint.
# Extra role memberships are not permitted; direct grants remain the local
# operator's responsibility. Never report usernames, network details or URLs.
_ROLE_CHECK = text("""
SELECT current_user = session_user
   AND rl.rolcanlogin AND rl.rolinherit
   AND NOT (rl.rolsuper OR rl.rolcreatedb OR rl.rolcreaterole
            OR rl.rolreplication OR rl.rolbypassrls)
   AND NOT (grp.rolcanlogin OR grp.rolsuper OR grp.rolcreatedb
            OR grp.rolcreaterole OR grp.rolreplication OR grp.rolbypassrls)
   AND pg_has_role(rl.oid, grp.oid, 'USAGE')
   AND NOT EXISTS (
       SELECT FROM pg_catalog.pg_roles other
       WHERE other.oid NOT IN (rl.oid, grp.oid)
         AND pg_has_role(rl.oid, other.oid, 'MEMBER')
   )
   AND NOT has_database_privilege(rl.oid, current_database(), 'CREATE')
   AND NOT has_schema_privilege(rl.oid, 'echograph', 'CREATE')
FROM pg_catalog.pg_roles rl CROSS JOIN pg_catalog.pg_roles grp
WHERE rl.rolname = current_user AND grp.rolname = :required_role
""")


def local_opt_in(env) -> bool:
    value = env.get("ECHO_LOCAL_ANALYSIS", "0")
    if value not in {"0", "1"}:
        raise ValueError("Invalid local analysis opt-in")
    return value == "1"


def database_url(value, *, local_analysis=False):
    try:
        url = make_url(value)
        if url.drivername != "postgresql+psycopg" or not url.host or not url.database:
            raise ValueError
        if local_analysis:
            if url.host not in LOOPBACK or not url.username or url.query:
                raise ValueError
        elif url.host not in LOOPBACK | {"localhost"} and url.query.get("sslmode") != "verify-full":
            raise ValueError
        return url
    except Exception:
        if local_analysis:
            raise ValueError("Local analysis requires an explicit loopback PostgreSQL login without URL options") from None
        raise ValueError("DATABASE_URL must specify PostgreSQL+psycopg with verified TLS for remote hosts") from None


def _engine(url, *, local_analysis=False):
    args = {"connect_timeout": 5}
    if local_analysis:
        # Explicit hostaddr prevents a libpq environment default from steering
        # the local analysis connection to a different address.
        args["hostaddr"] = url.host
    return create_engine(
        url, pool_pre_ping=True, pool_size=2, max_overflow=0,
        pool_timeout=5, hide_parameters=True, connect_args=args,
    )


def verify_local_role(engine, required_role):
    if required_role not in {API_ROLE, WORKER_ROLE, DELETION_ROLE}:
        raise ValueError("Invalid local analysis role")
    try:
        with engine.connect() as conn:
            # libpq reports the actual client-side address. A local container
            # port may have a different server-side address.
            if conn.connection.driver_connection.info.hostaddr not in LOOPBACK:
                raise ValueError
            if conn.execute(_ROLE_CHECK, {"required_role": required_role}).scalar_one_or_none() is not True:
                raise ValueError
    except Exception:
        raise ValueError("Restricted local database login verification failed") from None


def local_storage(env):
    from .private_storage import PrivateStorage
    try:
        root = env.get("ECHO_LOCAL_STORAGE_ROOT")
        if not root:
            raise ValueError
        return PrivateStorage(Path(root))
    except Exception:
        raise ValueError("Existing private local storage is required") from None


def _check_local_origin(origin):
    if not origin:
        return
    try:
        parts = urlsplit(origin)
        if (parts.scheme not in {"http", "https"}
                or parts.hostname not in LOOPBACK | {"localhost"}
                or parts.username is not None or parts.password is not None
                or parts.path or parts.query or parts.fragment):
            raise ValueError
        _ = parts.port
    except Exception:
        raise ValueError("Local analysis requires a local frontend origin") from None


def create_app_from_env():
    enabled = local_opt_in(os.environ)
    url = database_url(os.environ.get("DATABASE_URL", ""), local_analysis=enabled)
    origin = os.environ.get("FRONTEND_ORIGIN") or None
    if enabled:
        _check_local_origin(origin)

    verifier = SupabaseAuthVerifier(
        os.environ.get("SUPABASE_URL", ""),
        os.environ.get("SUPABASE_ANON_KEY", ""),
    )
    options = {}
    # Existing local recording adapter remains independently opt-in.
    if enabled or os.environ.get("ECHO_LOCAL_STORAGE_ROOT"):
        options["recording_storage"] = local_storage(os.environ)

    engine = _engine(url, local_analysis=enabled)
    try:
        if "recording_storage" in options:
            from .recording_store import RecordingStore
            options["recording_store"] = RecordingStore(engine)
        if enabled:
            from .deletion_store import DeletionStore
            from .job_store import JobStore
            from .graph_store import GraphStore
            from .result_store import ResultStore
            from .retrieval_vector_store import RetrievalVectorStore
            verify_local_role(engine, API_ROLE)
            options.update(
                analysis_job_store=JobStore(engine),
                deletion_store=DeletionStore(engine),
                analysis_result_store=ResultStore(engine),
                retrieval_vector_store=RetrievalVectorStore(engine),
                graph_store=GraphStore(engine),
                membership_management=True,
            )

        app = create_app(WorkspaceStore(engine), verifier, frontend_origin=origin, **options)
        if enabled:
            from starlette.responses import JSONResponse

            @app.middleware("http")
            async def loopback_only(request, call_next):
                # Do not inspect or trust forwarding headers. Local operators
                # must disable the ASGI server's proxy header handling and
                # bind to loopback; no public reverse proxy is supported.
                if request.client is None or request.client.host not in LOOPBACK:
                    return JSONResponse({"detail": "Local analysis unavailable"},
                                        status_code=403, headers={"Cache-Control": "no-store"})
                return await call_next(request)
        return app
    except Exception:
        engine.dispose()
        raise

