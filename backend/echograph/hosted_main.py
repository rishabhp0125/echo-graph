"""Workspace-only hosted readiness factory; no storage, worker or demo wiring."""
import os
from contextlib import asynccontextmanager
from urllib.parse import unquote, urlsplit

from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.engine import make_url

from .api import RequestBudget, SupabaseAuthVerifier, create_app
from .hosted_config import load_hosted_config
from .main import _engine, _ROLE_CHECK, API_ROLE
from .workspace_store import WorkspaceStore

_SCHEMA_CHECK = text("""
SELECT to_regclass('echograph.workspaces') IS NOT NULL
   AND to_regclass('echograph.workspace_memberships') IS NOT NULL
   AND to_regclass('echograph.retrieval_vectors') IS NOT NULL
   AND to_regclass('echograph.preferred_takes') IS NOT NULL
   AND to_regprocedure('echograph.workspace_revoke_member(uuid,uuid,uuid)') IS NOT NULL
   AND EXISTS (SELECT 1 FROM pg_catalog.pg_extension WHERE extname='vector')
   AND NOT has_any_column_privilege(current_user, 'echograph.workspace_memberships', 'UPDATE')
   AND NOT has_table_privilege(current_user, 'echograph.workspace_memberships', 'DELETE')
""")
_TLS_CHECK = text("SELECT ssl FROM pg_catalog.pg_stat_ssl WHERE pid=pg_backend_pid()")


def verify_readiness(engine):
    """Fail closed on missing privileges, schema or verified TLS session.

    The libpq URL uses verify-full and an explicit CA file. Check connected
    session TLS too; a pooler that cannot prove backend TLS is ineligible.
    This is an additional checkpoint, not a replacement for a full grant audit.
    """
    try:
        with engine.connect() as conn:
            if conn.connection.driver_connection.pgconn.ssl_in_use is not True:
                raise ValueError
            conn.execute(text("SET LOCAL statement_timeout = '5s'"))
            if any(conn.execute(stmt, params).scalar_one_or_none() is not True
                   for stmt, params in ((_TLS_CHECK, {}),
                                        (_ROLE_CHECK, {"required_role": API_ROLE}),
                                        (_SCHEMA_CHECK, {}))):
                raise ValueError
    except Exception:
        raise ValueError("Hosted database readiness unavailable") from None


def create_app_from_env():
    config = load_hosted_config(os.environ)
    engine = None
    try:
        # No SQL logging or exception text with URL material. The base engine
        # uses a fixed two-connection pool, bounded connect and pool timeouts.
        url = make_url(config.database_url)
        parsed = urlsplit(config.database_url)
        if (url.drivername != parsed.scheme or url.host != parsed.hostname
                or url.port != parsed.port or url.database != "postgres"
                or url.username != unquote(parsed.username)
                or url.password != unquote(parsed.password)
                or url.query.get("sslmode") != "verify-full"):
            raise ValueError
        engine = _engine(url)
        verify_readiness(engine)
        verifier = SupabaseAuthVerifier(config.supabase_url, config.publishable_key)
        @asynccontextmanager
        async def lifespan(_app):
            try:
                yield
            finally:
                engine.dispose()

        app = create_app(WorkspaceStore(engine), verifier,
                         frontend_origin=config.frontend_origin, lifespan=lifespan)
        budget = RequestBudget(3, 0.1)

        @app.get("/ready")
        def ready():
            if not budget.allow():
                return JSONResponse({"status": "unavailable"}, status_code=429,
                                    headers={"Cache-Control": "no-store", "Retry-After": "10"})
            try:
                verify_readiness(engine)
                return JSONResponse({"status": "ready", "profile": "workspace-only"},
                                    headers={"Cache-Control": "no-store"})
            except ValueError:
                return JSONResponse({"status": "unavailable"}, status_code=503,
                                    headers={"Cache-Control": "no-store"})
        return app
    except Exception:
        if engine is not None:
            engine.dispose()
        raise ValueError("Hosted readiness startup unavailable") from None
