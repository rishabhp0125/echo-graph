"""Opt-in, authenticated read-only comparison of two persisted results.

Uses only authorized numerical observations; no audio, raw pitch observations,
internal job IDs, alignment trace, or user-controlled features appear here.
The sparse absolute-pitch baseline is not a calibrated match or musical diff.
"""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .comparison_service import compare_recordings
from .search_api import no_request_body
from .temporal_alignment import MAX_FRAMES


Seconds = Annotated[float, Field(ge=0, le=300, allow_inf_nan=False)]
Coverage = Annotated[float, Field(ge=0.8, le=1, allow_inf_nan=False)]
PitchError = Annotated[float, Field(ge=0, le=50, allow_inf_nan=False)]


class SpanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    start_seconds: Seconds
    end_seconds: Seconds

    @model_validator(mode="after")
    def ordered(self):
        if self.start_seconds >= self.end_seconds:
            raise ValueError("Invalid span")
        return self


class ComparisonResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: Literal["sparse-pitch-local-v1"]
    status: Literal["aligned", "abstained"]
    reason: Literal[
        "insufficient_acoustic_evidence", "insufficient_periodic_observations",
        "insufficient_pitch_variation", "insufficient_correspondence",
        "weak_span_coverage", "insufficient_matched_pitch_variation",
        "ambiguous_repeated_correspondence",
    ] | None
    source_span: SpanResponse | None
    candidate_span: SpanResponse | None
    matched_observations: Annotated[int, Field(strict=True, ge=0, le=MAX_FRAMES)]
    source_coverage: Coverage | None
    candidate_coverage: Coverage | None
    pitch_error_cents: PitchError | None
    unmatched_source_before: SpanResponse | None
    unmatched_source_after: SpanResponse | None
    unmatched_candidate_before: SpanResponse | None
    unmatched_candidate_after: SpanResponse | None
    limitations: tuple[
        Literal["sparse_monophonic_observations"],
        Literal["absolute_pitch_only"],
        Literal["unobserved_audio_not_compared"],
        Literal["heuristic_evidence_not_calibrated_confidence"],
        Literal["outside_aligned_span_not_proven_structural_change"],
    ]

    @model_validator(mode="after")
    def consistent(self):
        evidence = (self.source_span, self.candidate_span,
                    self.source_coverage, self.candidate_coverage, self.pitch_error_cents)
        outside = (self.unmatched_source_before, self.unmatched_source_after,
                   self.unmatched_candidate_before, self.unmatched_candidate_after)
        if self.status == "abstained":
            if (self.reason is None or self.matched_observations
                    or any(item is not None for item in evidence + outside)):
                raise ValueError("Invalid abstention")
            return self
        if (self.reason is not None or self.matched_observations < 8
                or any(item is None for item in evidence)):
            raise ValueError("Invalid evidence")
        for span, before, after in (
            (self.source_span, self.unmatched_source_before, self.unmatched_source_after),
            (self.candidate_span, self.unmatched_candidate_before, self.unmatched_candidate_after),
        ):
            if before is not None:
                if before.start_seconds != 0 or before.end_seconds != span.start_seconds:
                    raise ValueError("Invalid unmatched span")
            elif span.start_seconds != 0:
                raise ValueError("Missing unmatched span")
            if after is not None and after.start_seconds != span.end_seconds:
                raise ValueError("Invalid unmatched span")
        return self


def register_comparison(app, results, principal):
    path = "/api/workspaces/{workspace_id}/recordings/{source_id}/compare/{candidate_id}"

    @app.get(path, response_model=ComparisonResponse)
    def compare(workspace_id: UUID, source_id: UUID, candidate_id: UUID,
                identity: Annotated[UUID, Depends(principal)], request: Request,
                _empty: Annotated[None, Depends(no_request_body)]) -> ComparisonResponse:
        if request.query_params or source_id == candidate_id:
            raise HTTPException(422, "Invalid request")
        try:
            evidence = compare_recordings(results, identity, workspace_id, source_id, candidate_id)
            if evidence is not None:
                # Explicit response model prevents accidental exposure of newly
                # added fields; reject inconsistent or unsupported evidence.
                return ComparisonResponse.model_validate(evidence)
        except Exception:
            raise HTTPException(503, "Comparison service unavailable") from None
        raise HTTPException(404, "Comparison unavailable")
