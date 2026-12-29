"""Authenticated bounded passage re-ranking of persisted private results."""
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .comparison_api import ComparisonResponse
from .passage_search import search_passages
from .recording_search import MAX_SEARCH_CANDIDATES
from .search_api import no_request_body


class PassageParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=5, ge=1, le=MAX_SEARCH_CANDIDATES)


class PassageMatchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    recording_id: UUID
    alignment: ComparisonResponse

    @model_validator(mode="after")
    def aligned_only(self):
        if self.alignment.status != "aligned":
            raise ValueError("Invalid passage evidence")
        return self


class PassageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    status: Literal["ranked", "insufficient_query_evidence", "no_comparable_passages"]
    matches: Annotated[tuple[PassageMatchResponse, ...], Field(max_length=MAX_SEARCH_CANDIDATES)]
    limitations: tuple[
        Literal["indexed_candidates_only"],
        Literal["bounded_sparse_absolute_pitch_alignment"],
        Literal["abstentions_excluded"],
        Literal["ranking_not_calibrated_match_confidence"],
    ]

    @model_validator(mode="after")
    def consistent(self):
        if bool(self.matches) != (self.status == "ranked"):
            raise ValueError("Invalid passage response")
        if len({match.recording_id for match in self.matches}) != len(self.matches):
            raise ValueError("Duplicate passage")
        return self


def register_passage_search(app, results, vectors, principal):
    # Alignment is more expensive than vector distance. One in-flight call
    # per app process; an external shared ingress bound is still required
    # for any hosted/multi-process deployment.
    running = Lock()
    path = "/api/workspaces/{workspace_id}/recordings/{recording_id}/passages"

    @app.get(path, response_model=PassageResponse)
    def passages(workspace_id: UUID, recording_id: UUID,
                 identity: Annotated[UUID, Depends(principal)],
                 options: Annotated[PassageParameters, Query()], request: Request,
                 _empty: Annotated[None, Depends(no_request_body)]) -> PassageResponse:
        if any(len(request.query_params.getlist(key)) != 1 for key in request.query_params):
            raise HTTPException(422, "Invalid request")
        if not running.acquire(blocking=False):
            raise HTTPException(429, "Passage search busy", headers={"Retry-After": "1"})
        try:
            found = search_passages(results, vectors, identity, workspace_id, recording_id,
                                    limit=options.limit)
            if found.status != "source_unavailable":
                response = PassageResponse.model_validate(found)
                if (len(response.matches) > options.limit
                        or any(match.recording_id == recording_id for match in response.matches)):
                    raise ValueError("Invalid passage scope")
                return response
        except Exception:
            raise HTTPException(503, "Passage search unavailable") from None
        finally:
            running.release()
        raise HTTPException(404, "Analysis not found")
