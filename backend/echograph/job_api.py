"""Authenticated, opt-in job API; worker credentials and tokens are never exposed."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .job_contract import JobAccessDenied


class JobResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    recording_id: UUID
    status: Literal["queued", "running", "succeeded", "failed"]
    attempts: int = Field(ge=0, le=3)
    failure_code: Literal["decode_failed", "processing_failed", "lease_expired"] | None
    created_at: datetime
    updated_at: datetime


def register_analysis_jobs(app, store, principal):
    path = "/api/workspaces/{workspace_id}/recordings/{recording_id}/analysis"

    @app.post(path, response_model=JobResponse, status_code=202)
    def enqueue(workspace_id: UUID, recording_id: UUID,
                identity: Annotated[UUID, Depends(principal)]):
        try:
            return store.enqueue(identity, workspace_id, recording_id)
        except JobAccessDenied:
            raise HTTPException(404, "Recording not found") from None
        except Exception:
            raise HTTPException(503, "Analysis service unavailable") from None

    @app.get(path, response_model=JobResponse)
    def status(workspace_id: UUID, recording_id: UUID,
               identity: Annotated[UUID, Depends(principal)]):
        try:
            row = store.get_status(identity, workspace_id, recording_id)
        except Exception:
            raise HTTPException(503, "Analysis service unavailable") from None
        if row is None:
            raise HTTPException(404, "Analysis not found")
        return row
