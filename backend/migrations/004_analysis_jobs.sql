-- Apply after 003 as trusted schema owner with CREATEROLE. No worker login,
-- hosting service, storage access or credentials are provisioned by this migration.
BEGIN;

-- A composite FK prevents a job referring to a recording in another workspace.
ALTER TABLE echograph.recordings
    ADD CONSTRAINT recordings_workspace_id_id_unique UNIQUE (workspace_id, id);

CREATE TABLE echograph.analysis_jobs (
    id uuid PRIMARY KEY,
    workspace_id uuid NOT NULL,
    recording_id uuid NOT NULL UNIQUE,
    FOREIGN KEY (workspace_id, recording_id)
        REFERENCES echograph.recordings(workspace_id, id) ON DELETE RESTRICT,
    -- Success cannot be stored until a future atomic durable result migration.
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
    failure_code text CHECK (failure_code IN ('decode_failed', 'processing_failed', 'lease_expired')),
    available_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    lease_token uuid,
    lease_expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (
        (status = 'queued' AND attempts < 3 AND lease_token IS NULL AND lease_expires_at IS NULL)
        OR (status = 'running' AND attempts > 0 AND lease_token IS NOT NULL
            AND lease_expires_at IS NOT NULL AND failure_code IS NULL)
        OR (status = 'failed' AND attempts > 0 AND lease_token IS NULL
            AND lease_expires_at IS NULL AND failure_code IS NOT NULL)
    )
);
CREATE INDEX analysis_jobs_queue ON echograph.analysis_jobs (available_at, created_at, id)
    WHERE status = 'queued';
CREATE INDEX analysis_jobs_expiry ON echograph.analysis_jobs (lease_expires_at, id)
    WHERE status = 'running';

REVOKE ALL ON echograph.analysis_jobs FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON echograph.analysis_jobs FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON echograph.analysis_jobs FROM authenticated;
    END IF;
END;
$$;

-- Server API can enqueue queued rows via defaults and read safe job fields only.
-- Tenant/user authorization is enforced in the server's scoped SQL.
GRANT SELECT (id, workspace_id, recording_id, status, attempts, failure_code, created_at, updated_at),
      INSERT (id, workspace_id, recording_id)
    ON echograph.analysis_jobs TO echograph_workspace_runtime;

-- Worker privilege group is intentionally separate from API role and has no
-- recording/object key, membership or result access. A future scoped trusted
-- service must acquire recording bytes and persist durable results atomically
-- before it may represent any job as succeeded.
CREATE ROLE echograph_analysis_worker_runtime
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT USAGE ON SCHEMA echograph TO echograph_analysis_worker_runtime;
GRANT SELECT (id, workspace_id, recording_id, status, attempts, failure_code,
              available_at, lease_token, lease_expires_at, created_at, updated_at),
      UPDATE (status, attempts, failure_code, available_at, lease_token, lease_expires_at, updated_at)
    ON echograph.analysis_jobs TO echograph_analysis_worker_runtime;

COMMIT;
