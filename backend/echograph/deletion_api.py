"""Owner-authorized local erasure request; physical deletion is asynchronous."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException
from pydantic import BaseModel


class DeletionResponse(BaseModel):
    status: Literal["erasure_requested"] = "erasure_requested"


def register_deletion_requests(app, store, principal):
    @app.delete(
        "/api/workspaces/{workspace_id}/recordings/{recording_id}",
        status_code=202,
        response_model=DeletionResponse,
    )
    def request_deletion(
        workspace_id: UUID, recording_id: UUID,
        identity: Annotated[UUID, Depends(principal)],
    ):
        # The verified principal and workspace/recording IDs are the only input.
        # The DB checks current active ownership and atomically revokes the
        # recording and its DB derivatives while queuing original byte erasure.
        try:
            accepted = store.request(identity, workspace_id, recording_id)
        except Exception:
            raise HTTPException(503, "Recording deletion unavailable") from None
        if accepted is not True:
            # Missing, unauthorized, already requested and wrong-workspace
            # recordings must be indistinguishable.
            raise HTTPException(404, "Recording not found")
        # Never claim physical erasure or disclosure of pending object details.
        return DeletionResponse()
