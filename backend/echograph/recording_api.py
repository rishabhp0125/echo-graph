"""Private local ingestion endpoints; hosted storage is not configured here."""
import asyncio
from datetime import datetime
from tempfile import SpooledTemporaryFile
from threading import BoundedSemaphore
from typing import Annotated
from urllib.parse import unquote_to_bytes
from uuid import UUID, uuid4

from fastapi import Depends, HTTPException, Query, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from .media_validation import MAX_FILE_BYTES, MediaValidationError, validate_audio_file, validate_upload_metadata
from .recording_contract import RecordingAccessDenied, DuplicateRecording, RecordingQuotaExceeded


class RecordingResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    filename: str
    title: str
    content_type: str
    size_bytes: int
    duration_seconds: float
    sample_rate: int
    channels: int
    codec: str
    format: str
    created_at: datetime


def _header_text(request, field):
    values = request.headers.getlist(field)
    if len(values) != 1 or len(values[0]) > 1536 or not values[0].isascii():
        raise MediaValidationError("Invalid recording metadata")
    try:
        return unquote_to_bytes(values[0]).decode("utf-8", errors="strict")
    except UnicodeError:
        raise MediaValidationError("Invalid recording metadata") from None


def register_recordings(app, store, storage, principal):
    # One process-local slot; a hosted ingress/global worker cap is still required.
    slot = BoundedSemaphore(1)
    path = "/api/workspaces/{workspace_id}/recordings"

    @app.get(path, response_model=list[RecordingResponse])
    def list_recordings(
        workspace_id: UUID, identity: Annotated[UUID, Depends(principal)],
        limit: Annotated[int, Query(ge=1, le=50)] = 50,
        offset: Annotated[int, Query(ge=0, le=10000)] = 0,
    ):
        try:
            rows = store.list_recordings(identity, workspace_id, limit=limit, offset=offset)
        except Exception:
            raise HTTPException(503, "Recording service unavailable") from None
        if rows is None:
            raise HTTPException(404, "Workspace not found")
        return rows

    def ingest(stream, identity, workspace_id, metadata):
        # Hold a private staged copy while validating; only original bytes persist.
        with storage.stage(stream) as (directory, generated_name):
            result = validate_audio_file(directory, generated_name, metadata)
            key = uuid4()
            storage.persist(directory, generated_name, key,
                            expected_size=result.size_bytes, expected_sha256=result.sha256_hex)
            try:
                return store.create_recording(identity, workspace_id, metadata, result, key)
            except (RecordingAccessDenied, DuplicateRecording, RecordingQuotaExceeded):
                # These exceptions are definite transaction rejections.
                storage.delete(key)
                raise
            # Ambiguous database errors can follow a commit. Never delete bytes
            # which may be referenced. Offline orphan reconciliation is required.

    @app.post(path, status_code=201, response_model=RecordingResponse)
    async def upload_recording(
        workspace_id: UUID, request: Request, identity: Annotated[UUID, Depends(principal)],
    ):
        try:
            permitted = await run_in_threadpool(store.can_upload, identity, workspace_id)
        except Exception:
            raise HTTPException(503, "Recording service unavailable") from None
        if not permitted:
            raise HTTPException(404, "Workspace not found")
        content_types = request.headers.getlist("content-type")
        encodings = request.headers.getlist("content-encoding")
        if len(content_types) != 1 or len(encodings) > 1:
            raise HTTPException(400, "Invalid recording headers")
        try:
            metadata = validate_upload_metadata(
                filename=_header_text(request, "x-recording-filename"),
                title=_header_text(request, "x-recording-title"),
                content_type=content_types[0],
                authorized=request.headers.getlist("x-recording-authorized") == ["true"],
            )
        except MediaValidationError:
            raise HTTPException(422, "Invalid recording metadata or authorization") from None
        if request.headers.get("content-encoding", "identity").lower() != "identity":
            raise HTTPException(415, "Unsupported content encoding")
        sizes = request.headers.getlist("content-length")
        if sizes:
            if len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdigit() or len(sizes[0]) > 10:
                raise HTTPException(400, "Invalid request size")
            if not 0 < int(sizes[0]) <= MAX_FILE_BYTES:
                raise HTTPException(413, "Recording size exceeds allowed bounds")
        if not slot.acquire(blocking=False):
            raise HTTPException(429, "Upload capacity reached", headers={"Retry-After": "2"})
        try:
            with SpooledTemporaryFile(max_size=1024*1024, mode="w+b") as stream:
                size = 0
                try:
                    async with asyncio.timeout(20):
                        async for chunk in request.stream():
                            size += len(chunk)
                            if size > MAX_FILE_BYTES:
                                raise HTTPException(413, "Recording size exceeds allowed bounds")
                            await run_in_threadpool(stream.write, chunk)
                except (TimeoutError, ClientDisconnect):
                    raise HTTPException(408, "Upload interrupted") from None
                if not size or (sizes and size != int(sizes[0])):
                    raise HTTPException(400, "Invalid request size")
                stream.seek(0)
                return await run_in_threadpool(ingest, stream, identity, workspace_id, metadata)
        except RecordingAccessDenied:
            raise HTTPException(404, "Workspace not found") from None
        except DuplicateRecording:
            raise HTTPException(409, "Recording already exists in this workspace") from None
        except RecordingQuotaExceeded:
            raise HTTPException(409, "Recording quota reached") from None
        except MediaValidationError:
            raise HTTPException(422, "Invalid or unsupported audio recording") from None
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "Recording service unavailable") from None
        finally:
            slot.release()
