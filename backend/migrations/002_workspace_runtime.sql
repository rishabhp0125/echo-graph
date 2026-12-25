-- Apply after 001 once using a trusted migration role with CREATEROLE and
-- ownership of the private echograph schema. This only creates a NOLOGIN
-- privilege group; it does not provision a login, password or provider service.
-- A dedicated, separately provisioned backend login should inherit this group
-- only. Do not grant this group to Supabase anon/authenticated or expose its
-- credentials to browsers. Row-level tenant authorization remains server-side.
BEGIN;

CREATE ROLE echograph_workspace_runtime
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

GRANT USAGE ON SCHEMA echograph TO echograph_workspace_runtime;
GRANT SELECT (id, name, created_at), INSERT (id, name)
    ON echograph.workspaces TO echograph_workspace_runtime;
GRANT SELECT (workspace_id, user_id, role, active),
      INSERT (workspace_id, user_id, role, active)
    ON echograph.workspace_memberships TO echograph_workspace_runtime;

-- Quota queries count owner memberships whether or not access is active, to
-- avoid orphaned/revoked workspaces permitting unbounded new allocations.
CREATE INDEX workspace_memberships_owner_user
    ON echograph.workspace_memberships (user_id, workspace_id)
    WHERE role = 'owner';

COMMIT;
