"""Explicit local one-shot analysis runner; never a hosted service or loop."""
import os
import sys

from .analysis_worker import Outcome, process_next
from .job_store import WorkerJobStore
from .main import WORKER_ROLE, _engine, database_url, local_opt_in, local_storage, verify_local_role
from .result_store import WorkerResultStore


def run_one(env) -> Outcome:
    engine = None
    try:
        if not local_opt_in(env):
            return Outcome.UNAVAILABLE
        url = database_url(env.get("ECHO_ANALYSIS_WORKER_DATABASE_URL", ""), local_analysis=True)
        storage = local_storage(env)
        engine = _engine(url, local_analysis=True)
        verify_local_role(engine, WORKER_ROLE)
        result = process_next(WorkerJobStore(engine), WorkerResultStore(engine), storage)
        return result if isinstance(result, Outcome) else Outcome.UNAVAILABLE
    except Exception:
        # Fail closed without exposing credentials, paths, SQL or private data.
        return Outcome.UNAVAILABLE
    finally:
        if engine is not None:
            try:
                engine.dispose()
            except Exception:
                return Outcome.UNAVAILABLE


def main() -> int:
    # No arbitrary command-line inputs or retries.
    outcome = run_one(os.environ) if len(sys.argv) == 1 else Outcome.UNAVAILABLE
    print(outcome.value)
    return int(outcome not in {Outcome.IDLE, Outcome.SUCCEEDED})


if __name__ == "__main__":
    raise SystemExit(main())
