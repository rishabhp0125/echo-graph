"""Explicit one-shot local original erasure; no hosted runtime or retries."""
from enum import Enum
import os
import sys

from .deletion_store import DeletionWorkerStore
from .main import DELETION_ROLE, _engine, database_url, local_opt_in, local_storage, verify_local_role


class Outcome(str, Enum):
    IDLE = "idle"
    ERASED_ORIGINAL = "erased_original"
    UNAVAILABLE = "unavailable"


def run_one(env) -> Outcome:
    """Process at most one durable pending erasure with its own local login.

    Success concerns the queued original only, not independent temporary
    analysis copies or backups. No access to arbitrary object identifiers.
    """
    engine = None
    try:
        if not local_opt_in(env):
            return Outcome.UNAVAILABLE
        url = database_url(env.get("ECHO_DELETION_WORKER_DATABASE_URL", ""), local_analysis=True)
        storage = local_storage(env)
        engine = _engine(url, local_analysis=True)
        verify_local_role(engine, DELETION_ROLE)
        erased = DeletionWorkerStore(engine).process_next(storage)
        if erased is True:
            return Outcome.ERASED_ORIGINAL
        return Outcome.IDLE if erased is False else Outcome.UNAVAILABLE
    except Exception:
        # Never expose keys, local paths, credentials, SQL or storage failures.
        return Outcome.UNAVAILABLE
    finally:
        if engine is not None:
            try:
                engine.dispose()
            except Exception:
                return Outcome.UNAVAILABLE


def main() -> int:
    outcome = run_one(os.environ) if len(sys.argv) == 1 else Outcome.UNAVAILABLE
    print(outcome.value)
    return int(outcome is Outcome.UNAVAILABLE)


if __name__ == "__main__":
    raise SystemExit(main())
