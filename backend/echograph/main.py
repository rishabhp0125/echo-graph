"""Explicit environment-configured production application factory."""
import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from .api import SupabaseAuthVerifier, create_app
from .workspace_store import WorkspaceStore


def create_app_from_env():
    database_url = os.environ.get("DATABASE_URL", "")
    try:
        url = make_url(database_url)
        if url.drivername != "postgresql+psycopg" or not url.host or not url.database:
            raise ValueError
        # Local development can use loopback only; remote DB links must verify TLS.
        if url.host not in {"localhost", "127.0.0.1", "::1"} and url.query.get("sslmode") != "verify-full":
            raise ValueError
    except Exception:
        raise ValueError("DATABASE_URL must specify PostgreSQL+psycopg with verified TLS for remote hosts") from None

    verifier = SupabaseAuthVerifier(
        os.environ.get("SUPABASE_URL", ""),
        os.environ.get("SUPABASE_ANON_KEY", ""),
    )
    engine = create_engine(
        url,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=0,
        pool_timeout=5,
        hide_parameters=True,
        connect_args={"connect_timeout": 5},
    )
    # Explicit local-only opt-in; never create or pretend to configure cloud storage.
    root = os.environ.get("ECHO_LOCAL_STORAGE_ROOT")
    options = {}
    if root:
        from .private_storage import PrivateStorage
        from .recording_store import RecordingStore
        options = {"recording_store": RecordingStore(engine), "recording_storage": PrivateStorage(Path(root))}
    app = create_app(WorkspaceStore(engine), verifier, frontend_origin=os.environ.get("FRONTEND_ORIGIN") or None, **options)
    return app

