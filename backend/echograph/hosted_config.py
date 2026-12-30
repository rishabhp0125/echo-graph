"""Fail-closed configuration for the hosted workspace-only readiness profile.

No provider connection or secret output from this module. The full recording
and worker profile is deliberately not enabled.
"""
from dataclasses import dataclass, field
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlsplit

_REF = re.compile(r"[a-z0-9]{20}")
_POOL = re.compile(r"aws-[0-9]+-[a-z0-9-]+\.pooler\.supabase\.com")
_LOGIN = re.compile(r"echograph_[a-z0-9_]{1,48}")
_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


@dataclass(frozen=True)
class HostedConfig:
    database_url: str = field(repr=False)
    supabase_url: str
    publishable_key: str = field(repr=False)
    frontend_origin: str


def _origin(value):
    p = urlsplit(value)
    if (p.scheme != "https" or not p.hostname or not _DOMAIN.fullmatch(p.hostname)
            or p.username is not None or p.password is not None
            or p.port is not None or p.path or p.query or p.fragment
            or value != f"https://{p.hostname}"):
        raise ValueError
    return p.hostname


def load_hosted_config(env):
    if env.get("ECHO_HOSTED_READINESS") != "1":
        raise ValueError("Hosted readiness opt-in required")
    try:
        if (env.get("ECHO_LOCAL_ANALYSIS", "0") != "0"
                or env.get("ECHO_LOCAL_STORAGE_ROOT")
                or any(k.startswith("PG") for k in env)):
            raise ValueError
        supabase = env["SUPABASE_URL"]
        host = _origin(supabase)
        suffix = ".supabase.co"
        if not host.endswith(suffix):
            raise ValueError
        ref = host[:-len(suffix)]
        if not _REF.fullmatch(ref):
            raise ValueError
        frontend = env["FRONTEND_ORIGIN"]
        _origin(frontend)
        if frontend == supabase:
            raise ValueError
        key = env["SUPABASE_ANON_KEY"]
        # Only the new public key class is accepted by this hosted profile.
        # Never accept a service-role JWT or sb_secret value.
        if not re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]{1,4000}", key):
            raise ValueError
        database = env["DATABASE_URL"]
        db = urlsplit(database)
        if (db.scheme != "postgresql+psycopg" or db.port != 5432
                or not db.username or not db.password or db.fragment
                or db.path != "/postgres"):
            raise ValueError
        if db.hostname == f"db.{ref}.supabase.co":
            login = db.username
        elif db.hostname and _POOL.fullmatch(db.hostname) and db.username.endswith("." + ref):
            login = db.username[:-len(ref)-1]
        else:
            raise ValueError
        if not _LOGIN.fullmatch(login):
            raise ValueError
        options = parse_qsl(db.query, strict_parsing=True, keep_blank_values=True)
        if len(options) != 2 or dict(options).keys() != {"sslmode", "sslrootcert"}:
            raise ValueError
        opts = dict(options)
        if opts["sslmode"] != "verify-full":
            raise ValueError
        # Explicit trusted CA bundle file; do not silently fall back to an
        # unverified default, a relative path or an operator's working tree.
        ca = Path(opts["sslrootcert"])
        if (not ca.is_absolute() or ".." in ca.parts or not ca.is_file()
                or not (ca == Path("/etc/ssl/certs/ca-certificates.crt")
                        or ca.is_relative_to("/etc/secrets"))):
            raise ValueError
        return HostedConfig(database, supabase, key, frontend)
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        raise ValueError("Invalid hosted readiness configuration") from None
