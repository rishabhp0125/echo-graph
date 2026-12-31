"""Unwired, server-only Supabase private object transport.

This is a transport foundation, NOT the recording storage adapter. A future
adapter must provide private staging, current DB authorization, global quotas,
orphan reconciliation and a recoverable erasure protocol before enabling it.
The operator must verify the bucket is private and provision least-privilege
credentials; this module neither provisions nor audits a bucket. Erasure is
only eligible for an independently audited unversioned bucket. No public URL,
signed URL, browser credential, arbitrary path or object listing is supported.

REST contract:
https://supabase.com/docs/guides/storage/uploads/standard-uploads
https://supabase.com/docs/guides/storage/serving/downloads
https://supabase.com/docs/reference/javascript/storage-from-remove
"""
from contextlib import contextmanager
from hashlib import sha256
import json
import re
from threading import Lock
from time import monotonic
from uuid import UUID

import httpx

from .media_validation import MAX_FILE_BYTES
from .private_storage import StorageCollisionError, StorageError


_CONTROL_BYTES = 4096
_TIMEOUT_SECONDS = 5.0
_OPERATION_SECONDS = 20.0
_PROJECT_REF = re.compile(r"[a-z0-9]{20}")
_BUCKET = re.compile(r"[a-z][a-z0-9-]{0,62}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_CREDENTIAL = re.compile(r"[A-Za-z0-9_.-]{1,4096}")


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _validated_key(object_key, expected_size, expected_sha256):
    if (not isinstance(object_key, UUID)
            or type(expected_size) is not int
            or not 0 < expected_size <= MAX_FILE_BYTES
            or not _matches(_DIGEST, expected_sha256)):
        raise StorageError("Invalid hosted object metadata")
    return object_key.hex


def _bounded_body(response, maximum, deadline, *, expected=None):
    encodings = response.headers.get_list("content-encoding")
    if encodings and (len(encodings) != 1 or encodings[0].lower() != "identity"):
        raise StorageError("Hosted storage response invalid")
    lengths = response.headers.get_list("content-length")
    if lengths:
        value = lengths[0]
        if (len(lengths) != 1 or not value.isascii() or not value.isdigit()
                or len(value) > 10 or int(value) > maximum
                or (expected is not None and int(value) != expected)):
            raise StorageError("Hosted storage response invalid")
    data = bytearray()
    # The transport yields raw wire bytes; never decompress provider responses.
    for chunk in response.iter_raw():
        if monotonic() > deadline or len(chunk) > maximum - len(data):
            raise StorageError("Hosted storage response invalid")
        data.extend(chunk)
    if (monotonic() > deadline or (lengths and len(data) != int(lengths[0]))
            or (expected is not None and len(data) != expected)):
        raise StorageError("Hosted storage response invalid")
    return bytes(data)


class HostedObjectTransport:
    """One bounded transfer at a time, using a fixed HTTPS project and bucket.

    Accept only trusted server-side configuration, never request-supplied
    credentials, project refs, bucket names or object paths. The API key and
    scoped bearer token are separate inputs. Transport injection is for tests.
    Do not enable underlying HTTP library debug tracing in a private workload.
    """

    def __init__(self, *, project_ref: str, bucket: str, api_key: str,
                 bearer_token: str, transport=None):
        if (not _matches(_PROJECT_REF, project_ref)
                or not _matches(_BUCKET, bucket)
                or not _matches(_CREDENTIAL, api_key)
                or not _matches(_CREDENTIAL, bearer_token)):
            raise StorageError("Invalid hosted storage configuration")
        self._base = f"https://{project_ref}.supabase.co/storage/v1/object"
        self._bucket = bucket
        self._headers = {
            "apikey": api_key,
            "Authorization": "Bearer " + bearer_token,
            "Accept-Encoding": "identity",
            "Cache-Control": "no-store",
        }
        self._transport = transport if transport is not None else httpx.HTTPTransport(
            trust_env=False, verify=True, retries=0, limits=httpx.Limits(
                max_connections=1, max_keepalive_connections=0))
        self._lock = Lock()

    def close(self):
        # Only close after all caller-owned operations are complete.
        try:
            self._transport.close()
        except Exception:
            raise StorageError("Hosted storage unavailable") from None

    @contextmanager
    def _request(self, method, path, *, content=None, headers=None):
        if not self._lock.acquire(blocking=False):
            raise StorageError("Hosted storage busy")
        response = None
        try:
            deadline = monotonic() + _OPERATION_SECONDS
            request = httpx.Request(
                method, self._base + path,
                headers={**self._headers, **(headers or {})}, content=content,
                extensions={"timeout": dict.fromkeys(
                    ("connect", "read", "write", "pool"), _TIMEOUT_SECONDS)},
            )
            # Direct public transport interface: no redirect handling, cookie
            # persistence, env proxy, implicit auth, request or response hooks.
            response = self._transport.handle_request(request)
            if monotonic() > deadline:
                raise StorageError("Hosted storage unavailable")
            yield response, deadline
        except StorageError:
            raise
        except Exception:
            # Do not expose URL/key, provider error bodies or credentials.
            raise StorageError("Hosted storage unavailable") from None
        finally:
            try:
                if response is not None:
                    response.close()
            except Exception:
                raise StorageError("Hosted storage unavailable") from None
            finally:
                self._lock.release()

    def upload_verified(self, object_key: UUID, content: bytes, *,
                        expected_size: int, expected_sha256: str) -> None:
        """Upload an immutable validated snapshot; never overwrite or retry.

        A raised error may represent an ambiguous remote outcome. Never delete
        on this basis; reconciliation must resolve ownership later.
        """
        key = _validated_key(object_key, expected_size, expected_sha256)
        if (type(content) is not bytes or len(content) != expected_size
                or sha256(content).hexdigest() != expected_sha256):
            raise StorageError("Validated recording changed")
        with self._request("POST", f"/{self._bucket}/{key}", content=content,
                           headers={"Content-Type": "audio/wav",
                                    "x-upsert": "false",
                                    "Cache-Control": "max-age=0, no-cache, no-store"}) as (response, deadline):
            # Supabase also returns HTTP 400 with a JSON statusCode 409 on
            # duplicate paths. Do not treat any other error as a collision.
            if response.status_code == 409:
                raise StorageCollisionError("Private object already exists")
            if response.status_code not in (200, 201, 400):
                raise StorageError("Hosted storage unavailable")
            payload = json.loads(_bounded_body(response, _CONTROL_BYTES, deadline))
            if (response.status_code == 400 and isinstance(payload, dict)
                    and payload.get("statusCode") in ("409", 409)):
                raise StorageCollisionError("Private object already exists")
            if (response.status_code not in (200, 201) or not isinstance(payload, dict)
                    or payload.get("Key") != f"{self._bucket}/{key}"):
                raise StorageError("Hosted upload not confirmed")

    def read_verified(self, object_key: UUID, *, expected_size: int,
                      expected_sha256: str) -> bytes:
        """Return bytes only after a bounded, exact digest and size check.

        The trusted caller must authorize against the current recording row
        before use AND recheck before processing/publication. Only the internal
        ingestion coordinator may verify a just-written exact reserved object
        before its atomic, current-membership-fenced registration; it must
        never return these bytes to any requester. The provider's
        authenticated endpoint may cache responses; this transport is not a
        revocation gate or proof of physical erasure.
        """
        key = _validated_key(object_key, expected_size, expected_sha256)
        with self._request("GET", f"/authenticated/{self._bucket}/{key}") as (response, deadline):
            if response.status_code != 200:
                raise StorageError("Hosted storage unavailable")
            content = _bounded_body(response, expected_size, deadline, expected=expected_size)
            if sha256(content).hexdigest() != expected_sha256:
                raise StorageError("Hosted object verification failed")
            return content

    def erase_confirmed(self, object_key: UUID) -> None:
        """Erase one exact, immutable object with explicit provider confirmation.

        Use only for a DB-authorized pending erasure in an audited private,
        unversioned bucket. An empty result, denied/missing object, malformed
        response or transport error may indicate an ambiguous remote outcome.
        Never infer success from absence or automatically retry; retain the
        pending erasure and reconcile before releasing its quota reservation.
        A provider acknowledgment is not proof of physical backup erasure.
        """
        if type(object_key) is not UUID:
            raise StorageError("Invalid hosted object key")
        key = object_key.hex
        body = json.dumps({"prefixes": [key]}, separators=(",", ":")).encode("ascii")
        with self._request("DELETE", f"/{self._bucket}", content=body,
                           headers={"Content-Type": "application/json"}) as (response, deadline):
            if response.status_code != 200:
                raise StorageError("Hosted erasure not confirmed")

            def unique_fields(pairs):
                fields = {}
                for name, value in pairs:
                    if name in fields:
                        raise StorageError("Hosted erasure not confirmed")
                    fields[name] = value
                return fields

            payload = json.loads(_bounded_body(response, _CONTROL_BYTES, deadline),
                                 object_pairs_hook=unique_fields)
            if (not isinstance(payload, list) or len(payload) != 1
                    or not isinstance(payload[0], dict)
                    or payload[0].get("name") != key
                    or ("bucket_id" in payload[0] and payload[0]["bucket_id"] != self._bucket)):
                raise StorageError("Hosted erasure not confirmed")


class HostedErasureStorage:
    """Internal exact-key erasure adapter; intentionally not wired at runtime.

    A repeated call is safe for this immutable object key, but may fail
    conservatively if a prior request deleted it without an acknowledged
    result. A durable reconciliation protocol is required before activation.
    """

    def __init__(self, transport: HostedObjectTransport):
        self._transport = transport

    def delete(self, object_key: UUID) -> None:
        self._transport.erase_confirmed(object_key)
