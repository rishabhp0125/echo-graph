"""Opt-in, authenticated whole-recording index/search HTTP boundary.

Only persisted analysis evidence from trusted stores is used. These routes
do not accept user-supplied vectors, raw audio, roles, or model parameters.
No production factory or public demo is enabled by this module.
"""
import asyncio
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.requests import ClientDisconnect

from .recording_search import MAX_SEARCH_CANDIDATES, search_recording
from .retrieval_service import index_authorized_result


Component = Literal["acoustic", "pitch_class"]
Distance = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Seconds = Annotated[float, Field(ge=0, le=300, allow_inf_nan=False)]
Span = tuple[Seconds, Seconds]


class SearchParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component: Component = "acoustic"
    limit: int = Field(default=5, ge=1, le=MAX_SEARCH_CANDIDATES)
    transposition_invariant: bool = False

    @model_validator(mode="after")
    def validate_rotation(self):
        if self.transposition_invariant and self.component != "pitch_class":
            raise ValueError("Histogram rotation requires pitch-class comparison")
        return self


class EvidenceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    version: Literal["acoustic-pitch-class-v1"]
    acoustic_distance: Distance | None
    pitch_class_distance: Distance | None
    candidate_rotation: Annotated[int, Field(ge=0, le=11)] | None


class MatchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    recording_id: UUID
    analysis_span_seconds: Span
    selected_distance: Distance
    evidence: EvidenceResponse


class SearchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    status: Literal["ranked", "insufficient_query_evidence", "no_comparable_candidates"]
    component: Component
    transposition_invariant: bool
    source_span_seconds: Span | None
    matches: Annotated[tuple[MatchResponse, ...], Field(max_length=MAX_SEARCH_CANDIDATES)]
    limitations: tuple[Literal[
        "whole_analyzed_recording_not_matched_passage",
        "indexed_candidates_only",
        "acoustic_statistics_and_optional_unordered_pitch_classes",
        "distances_not_calibrated_match_confidence",
    ], ...]


async def no_request_body(request: Request) -> None:
    """Reject bodies without parsing or retaining client-controlled payloads."""
    try:
        async with asyncio.timeout(2.0):
            async for chunk in request.stream():
                if chunk:
                    raise HTTPException(422, "Invalid request")
    except (TimeoutError, ClientDisconnect):
        raise HTTPException(400, "Invalid request") from None


def register_recording_search(app, results, vectors, principal):
    path = "/api/workspaces/{workspace_id}/recordings/{recording_id}"

    @app.post(path + "/retrieval-index", status_code=204, response_class=Response)
    def index(workspace_id: UUID, recording_id: UUID,
              identity: Annotated[UUID, Depends(principal)],
              request: Request,
              _empty: Annotated[None, Depends(no_request_body)]) -> Response:
        if request.query_params:
            raise HTTPException(422, "Invalid request")
        try:
            indexed = index_authorized_result(results, vectors, identity, workspace_id, recording_id)
        except Exception:
            raise HTTPException(503, "Retrieval service unavailable") from None
        if not indexed:
            # A denied, absent, changed or insufficient result has the same
            # public outcome; do not reveal another workspace's result.
            raise HTTPException(404, "Indexable analysis not found")
        return Response(status_code=204)

    @app.get(path + "/similar", response_model=SearchResponse)
    def similar(workspace_id: UUID, recording_id: UUID,
                identity: Annotated[UUID, Depends(principal)],
                options: Annotated[SearchParameters, Query()],
                request: Request,
                _empty: Annotated[None, Depends(no_request_body)]) -> SearchResponse:
        if any(len(request.query_params.getlist(key)) != 1 for key in request.query_params):
            raise HTTPException(422, "Invalid request")
        try:
            found = search_recording(
                results, vectors, identity, workspace_id, recording_id,
                component=options.component, limit=options.limit,
                transposition_invariant=options.transposition_invariant,
            )
            if found.status != "source_unavailable":
                # Explicit allowlist prevents internal job IDs, payloads,
                # descriptors, or newly added attributes becoming API fields.
                return SearchResponse.model_validate(found)
        except Exception:
            raise HTTPException(503, "Retrieval service unavailable") from None
        raise HTTPException(404, "Analysis not found")
