"""Unwired, read-only bridge from hosted private objects to local analysis stages.

The operator supplies an existing HostedObjectTransport and a PrivateStorage
root reserved for ephemeral stages on a trusted Linux host. No persistent local
copy, external URL, write, delete, reconciliation or production wiring is
provided. Global hosted storage quotas and erasure remain separate gates.
"""
from contextlib import contextmanager
from hashlib import sha256
import re
from threading import Lock
from uuid import UUID

from .media_validation import MAX_FILE_BYTES
from .private_storage import StorageError


_DIGEST = re.compile(r"[a-f0-9]{64}")


def _require_authorized(authorize, key, size, digest):
    try:
        allowed = authorize(key, size, digest)
    except Exception:
        raise StorageError("Hosted staging authorization unavailable") from None
    if allowed is not True:
        raise StorageError("Hosted staging not authorized")


class _DeferredRead:
    """Fetch only after PrivateStorage has reserved a physical stage slot."""

    def __init__(self, read):
        self._read = read
        self._content = None
        self._offset = 0

    def read(self, count: int) -> bytes:
        if self._content is None:
            self._content = self._read()
        chunk = self._content[self._offset:self._offset + count]
        self._offset += len(chunk)
        return chunk

    def clear(self):
        self._content = None


class HostedReadStaging:
    """Return one temporary, verified object copy at a time per adapter.

    All parameters are trusted server-side inputs. The authorization callback
    must query current database access and check the exact object key, size and
    digest against the recording row (including deletion state), not a cached
    authorization decision. The caller supplies its identity/workspace/job
    context via that callback, never via request-provided object metadata.

    Authorization is checked immediately before download and again before
    yielding the stage. The analysis caller MUST still check revocation and
    job ownership at processing/publication boundaries. It must not serve or
    retain the path. The stage is removed on context exit, including errors.
    Configure a single instance per worker and enforce a global workload
    bound externally; this lock is process-local.
    """

    def __init__(self, transport, staging):
        self._transport = transport
        self._staging = staging
        self._lock = Lock()

    @contextmanager
    def stage_object(self, object_key: UUID, *, expected_size: int,
                     expected_sha256: str, authorize):
        if (not isinstance(object_key, UUID)
                or type(expected_size) is not int
                or not 0 < expected_size <= MAX_FILE_BYTES
                or not isinstance(expected_sha256, str)
                or _DIGEST.fullmatch(expected_sha256) is None
                or not callable(authorize)):
            raise StorageError("Invalid hosted staging metadata")

        def read():
            _require_authorized(authorize, object_key, expected_size, expected_sha256)
            try:
                content = self._transport.read_verified(
                    object_key, expected_size=expected_size,
                    expected_sha256=expected_sha256)
            except StorageError:
                raise
            except Exception:
                raise StorageError("Hosted storage unavailable") from None
            # Defend this boundary too; an injected or future transport cannot
            # pass unverified data downstream. No decoder has run yet.
            if (type(content) is not bytes or len(content) != expected_size
                    or sha256(content).hexdigest() != expected_sha256):
                raise StorageError("Hosted object verification failed")
            return content

        if not self._lock.acquire(blocking=False):
            raise StorageError("Hosted staging busy")
        reader = _DeferredRead(read)
        try:
            with self._staging.stage(reader) as staged:
                reader.clear()
                _require_authorized(authorize, object_key, expected_size, expected_sha256)
                yield staged
        finally:
            reader.clear()
            self._lock.release()
