-- Apply after 004 by trusted schema owner. No credentials or provider changes.
BEGIN;

-- The requesting member is immutable at enqueue time. Legacy rows without a
-- requester cannot authorize processing; do not invent a principal for them.
ALTER TABLE echograph.analysis_jobs ADD COLUMN requested_by uuid;
GRANT INSERT (requested_by) ON echograph.analysis_jobs TO echograph_workspace_runtime;

ALTER TABLE echograph.analysis_jobs
    DROP CONSTRAINT analysis_jobs_status_check,
    DROP CONSTRAINT analysis_jobs_check,
    ADD CONSTRAINT analysis_jobs_status_check
        CHECK (status IN ('queued', 'running', 'failed', 'succeeded')),
    ADD CONSTRAINT analysis_jobs_state_check CHECK (
        (status = 'queued' AND attempts < 3 AND lease_token IS NULL AND lease_expires_at IS NULL)
        OR (status = 'running' AND attempts > 0 AND lease_token IS NOT NULL
            AND lease_expires_at IS NOT NULL AND failure_code IS NULL)
        OR (status = 'failed' AND attempts > 0 AND lease_token IS NULL
            AND lease_expires_at IS NULL AND failure_code IS NOT NULL)
        OR (status = 'succeeded' AND attempts > 0 AND lease_token IS NULL
            AND lease_expires_at IS NULL AND failure_code IS NULL)
    );

-- One immutable result per job, private, versioned and bounded (256 KiB).
-- The job's composite FK is the single authoritative workspace/recording scope.
CREATE TABLE echograph.analysis_results (
    job_id uuid PRIMARY KEY REFERENCES echograph.analysis_jobs(id) ON DELETE CASCADE,
    schema_version text NOT NULL CHECK (schema_version = 'analysis-result-v1'),
    payload jsonb NOT NULL CHECK (
        octet_length(payload::text) <= 262144
        AND jsonb_typeof(payload) = 'object'
        AND payload ?& ARRAY['acoustic','pitch']
        AND (payload - 'acoustic' - 'pitch') = '{}'::jsonb
        AND jsonb_typeof(payload->'acoustic') = 'object'
        AND jsonb_typeof(payload->'pitch') = 'object'
        AND coalesce(payload->'acoustic'->>'version', '') = 'acoustic-mono-v1'
        AND coalesce(payload->'pitch'->>'version', '') = 'periodicity-mono-v1'
        AND coalesce(jsonb_typeof(payload->'acoustic'->'windows'), '') = 'array'
        AND coalesce(jsonb_typeof(payload->'pitch'->'frames'), '') = 'array'
    ),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
REVOKE ALL ON echograph.analysis_results FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='anon') THEN
        REVOKE ALL ON echograph.analysis_results FROM anon;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='authenticated') THEN
        REVOKE ALL ON echograph.analysis_results FROM authenticated;
    END IF;
END $$;
-- Authorized API reads are also scoped in a definer function rather than
-- granting broad result access to the runtime role.
CREATE FUNCTION echograph.read_analysis_result(
    p_principal uuid, p_workspace uuid, p_recording uuid
) RETURNS TABLE (
    job_id uuid, schema_version text, payload jsonb, created_at timestamptz
) LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
    SELECT a.job_id, a.schema_version, a.payload, a.created_at
    FROM echograph.analysis_results a
    JOIN echograph.analysis_jobs j ON j.id=a.job_id
    JOIN echograph.workspace_memberships m
      ON m.workspace_id=j.workspace_id AND m.user_id=p_principal
    WHERE j.workspace_id=p_workspace AND j.recording_id=p_recording
      AND j.status='succeeded' AND m.active
      AND m.role IN ('owner','editor','contributor','viewer')
$$;
REVOKE ALL ON FUNCTION echograph.read_analysis_result(uuid,uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION echograph.read_analysis_result(uuid,uuid,uuid)
    TO echograph_workspace_runtime;

-- No direct worker object-key or membership SELECT grant. Return metadata only
-- for an exact active fenced lease with a currently eligible requester.
CREATE FUNCTION echograph.worker_analysis_input(
    p_job uuid, p_workspace uuid, p_recording uuid, p_token uuid, p_attempt integer
) RETURNS TABLE (
    object_key uuid, size_bytes integer, sha256_hex varchar, duration_seconds double precision,
    sample_rate integer, channels integer, codec text, format text
) LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog AS $$
    SELECT r.object_key, r.size_bytes, r.sha256_hex, r.duration_seconds,
           r.sample_rate, r.channels, r.codec, r.format
    FROM echograph.analysis_jobs j
    JOIN echograph.recordings r ON r.id=j.recording_id AND r.workspace_id=j.workspace_id
    JOIN echograph.workspace_memberships m
      ON m.workspace_id=j.workspace_id AND m.user_id=j.requested_by
    WHERE j.id=p_job AND j.workspace_id=p_workspace AND j.recording_id=p_recording
      AND j.lease_token=p_token AND j.attempts=p_attempt AND j.status='running'
      AND j.lease_expires_at>clock_timestamp() AND r.rights_attested
      AND m.active AND m.role IN ('owner','editor','contributor')
$$;
REVOKE ALL ON FUNCTION echograph.worker_analysis_input(uuid,uuid,uuid,uuid,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION echograph.worker_analysis_input(uuid,uuid,uuid,uuid,integer)
    TO echograph_analysis_worker_runtime;

-- Defense in depth: the preexisting worker UPDATE grant must not allow a
-- direct successful status transition without its durable result.
CREATE FUNCTION echograph.guard_analysis_success() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.status='succeeded' THEN
        RAISE EXCEPTION 'Completed analysis is immutable' USING ERRCODE='23514';
    END IF;
    IF NEW.status='succeeded' AND NOT EXISTS (
        SELECT FROM echograph.analysis_results ar WHERE ar.job_id=NEW.id
    ) THEN
        RAISE EXCEPTION 'Durable result required' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION echograph.guard_analysis_success() FROM PUBLIC;
CREATE TRIGGER analysis_success_guard BEFORE UPDATE ON echograph.analysis_jobs
FOR EACH ROW EXECUTE FUNCTION echograph.guard_analysis_success();

-- Both writes happen inside one transaction. Lock requested membership and
-- source recording so revocation/deletion serializes with final publication.
-- Recheck wall clock after waiting for locks, not only statement start time.
CREATE FUNCTION echograph.worker_complete_analysis(
    p_job uuid, p_workspace uuid, p_recording uuid, p_token uuid,
    p_attempt integer, p_payload jsonb
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    expiry timestamptz;
    source_samples integer;
BEGIN
    SELECT j.lease_expires_at, round(r.duration_seconds * 8000)::integer INTO expiry, source_samples
    FROM echograph.analysis_jobs j
    JOIN echograph.recordings r ON r.id=j.recording_id AND r.workspace_id=j.workspace_id
    JOIN echograph.workspace_memberships m
      ON m.workspace_id=j.workspace_id AND m.user_id=j.requested_by
    WHERE j.id=p_job AND j.workspace_id=p_workspace AND j.recording_id=p_recording
      AND j.lease_token=p_token AND j.attempts=p_attempt AND j.status='running'
      AND r.rights_attested AND m.active AND m.role IN ('owner','editor','contributor')
    FOR UPDATE OF j FOR SHARE OF m, r;
    IF NOT FOUND OR expiry<=clock_timestamp() THEN
        RETURN false;
    END IF;
    IF p_payload#>>'{acoustic,sample_count}' IS DISTINCT FROM source_samples::text
       OR p_payload#>>'{pitch,sample_count}' IS DISTINCT FROM source_samples::text THEN
        RAISE EXCEPTION 'Analysis sample count mismatch' USING ERRCODE='23514';
    END IF;
    INSERT INTO echograph.analysis_results(job_id,schema_version,payload)
    VALUES (p_job,'analysis-result-v1',p_payload);
    IF expiry<=clock_timestamp() THEN
        -- Delete only the uncommitted insert, never an existing result.
        DELETE FROM echograph.analysis_results WHERE job_id=p_job;
        RETURN false;
    END IF;
    UPDATE echograph.analysis_jobs SET status='succeeded', lease_token=NULL,
        lease_expires_at=NULL, failure_code=NULL, updated_at=clock_timestamp()
    WHERE id=p_job;
    RETURN true;
END $$;
REVOKE ALL ON FUNCTION echograph.worker_complete_analysis(uuid,uuid,uuid,uuid,integer,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION echograph.worker_complete_analysis(uuid,uuid,uuid,uuid,integer,jsonb)
    TO echograph_analysis_worker_runtime;

COMMIT;
