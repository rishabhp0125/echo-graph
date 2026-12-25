"""Conservative workspace limits shared by persistence and HTTP boundaries."""

MAX_OWNED_WORKSPACES = 5
MAX_WORKSPACE_PAGE_SIZE = 50
MAX_WORKSPACE_OFFSET = 10_000


class WorkspaceQuotaExceeded(Exception):
    """The authenticated principal cannot create another owned workspace."""
