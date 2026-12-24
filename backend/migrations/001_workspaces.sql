-- Initial workspace schema. Apply once using a trusted migration role.
-- Keep this schema out of public/PostgREST exposed schemas. Runtime credentials
-- will be server-only, with explicitly scoped grants; do not use client roles.
BEGIN;

CREATE SCHEMA echograph;
REVOKE ALL ON SCHEMA echograph FROM PUBLIC;

CREATE TABLE echograph.workspaces (
    id uuid PRIMARY KEY,
    name varchar(120) NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 120),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE echograph.workspace_memberships (
    workspace_id uuid NOT NULL REFERENCES echograph.workspaces(id) ON DELETE CASCADE,
    user_id uuid NOT NULL,
    role text NOT NULL CHECK (role IN ('owner', 'editor', 'contributor', 'viewer')),
    active boolean NOT NULL DEFAULT true,
    PRIMARY KEY (workspace_id, user_id)
);

-- Principals are subject UUIDs from the verified authentication provider;
-- there is no client-writeable user table or role claim.
CREATE INDEX workspace_memberships_active_user
    ON echograph.workspace_memberships (user_id, workspace_id)
    WHERE active;

REVOKE ALL ON ALL TABLES IN SCHEMA echograph FROM PUBLIC;
-- Supabase roles may not exist in the disposable standalone PostgreSQL test DB.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON SCHEMA echograph FROM anon;
        REVOKE ALL ON ALL TABLES IN SCHEMA echograph FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON SCHEMA echograph FROM authenticated;
        REVOKE ALL ON ALL TABLES IN SCHEMA echograph FROM authenticated;
    END IF;
END;
$$;

COMMIT;
