"""Dependency-free limits and error types for the private recording boundary."""

MAX_WORKSPACE_RECORDINGS = 10
MAX_WORKSPACE_RECORDING_BYTES = 100 * 1024 * 1024
MAX_GLOBAL_RECORDINGS = 100
MAX_GLOBAL_RECORDING_BYTES = 500 * 1024 * 1024
MAX_RECORDING_PAGE_SIZE = 50
MAX_RECORDING_OFFSET = 10_000


class RecordingAccessDenied(Exception):
    """No current permission to create recordings in this workspace."""


class DuplicateRecording(Exception):
    """Identical bytes already registered in this authorized workspace."""


class RecordingQuotaExceeded(Exception):
    """Workspace or deployment recording allocation has reached its cap."""
