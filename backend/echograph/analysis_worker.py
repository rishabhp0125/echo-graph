"""One bounded private analysis job; no production wiring or continuous loop."""
from enum import StrEnum

from .audio_features import AudioFeatureError, extract_audio_and_pitch
from .hosted_adapter import HostedReadStaging
from .hosted_job_staging import LeasedHostedReadStaging
from .job_contract import FailureCode
from .private_storage import StorageError


class Outcome(StrEnum):
    IDLE = "idle"
    SUCCEEDED = "succeeded"
    FAILURE_RECORDED = "failure_recorded"
    SUPERSEDED = "superseded"
    UNAVAILABLE = "unavailable"


def process_next(jobs, results, storage) -> Outcome:
    """Process at most one job using trusted local private storage."""
    return _process_next(jobs, results, lambda _lease: storage)


def process_next_hosted(jobs, results, staging: HostedReadStaging) -> Outcome:
    """Process at most one job using the existing fenced hosted read adapter.

    Supply a single shared staging adapter with reserved private temporary
    storage and trusted worker-only stores. This is an unwired component,
    not a hosted runner, public route or permission to contact a provider.
    Bind only to the exact lease claimed inside this invocation; no callers
    supply IDs, tokens or authorization callbacks. Local/hosted paths share
    pre-decode and atomic publication authorization, failures and cleanup.
    """
    if not isinstance(staging, HostedReadStaging):
        return Outcome.UNAVAILABLE
    return _process_next(jobs, results,
                         lambda lease: LeasedHostedReadStaging(staging, results, lease))


def _process_next(jobs, results, storage_for_lease) -> Outcome:
    """Use trusted worker-only stores; return only non-identifying outcomes.

    A database error may have an ambiguous transaction outcome. Do not mark
    failure after an ambiguous commit; leave recovery to the durable lease.
    The result store rechecks requester authorization and the lease atomically
    at publication. No object identifiers, paths or feature payloads are logged.
    """
    try:
        lease = jobs.claim_next()
        if lease is None:
            return Outcome.IDLE

        def fail(code, retryable):
            return (Outcome.FAILURE_RECORDED if jobs.fail(lease, code, retryable=retryable)
                    else Outcome.SUPERSEDED)

        source = results.get_input(lease)
        if source is None:
            return fail(FailureCode.PROCESSING_FAILED, False)
        try:
            with storage_for_lease(lease).stage_object(
                source.object_key, expected_size=source.validation.size_bytes,
                expected_sha256=source.validation.sha256_hex,
            ) as (directory, name):
                # Recheck immediately before decoding the private staged bytes.
                # The database also checks again in the atomic publish step.
                if results.get_input(lease) != source:
                    return fail(FailureCode.PROCESSING_FAILED, False)
                acoustic, pitch = extract_audio_and_pitch(directory, name, source.validation)
        except StorageError:
            return fail(FailureCode.PROCESSING_FAILED, True)
        except AudioFeatureError:
            return fail(FailureCode.DECODE_FAILED, False)

        if results.complete(lease, acoustic, pitch):
            return Outcome.SUCCEEDED
        return fail(FailureCode.PROCESSING_FAILED, False)
    except Exception:
        # No untrusted exceptions, IDs or paths returned/logged. An expired
        # lease is recoverable; never retry immediately inside this worker.
        return Outcome.UNAVAILABLE
