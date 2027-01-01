-- Apply after 014 by the trusted schema owner.
-- Recover lost retry tickets from durable state without exposing uploader,
-- digest, content, uncertain started attempts, or a public listing surface.
BEGIN;

CREATE FUNCTION echograph.list_hosted_upload_recovery_candidates(
    p_owner uuid, p_workspace uuid, p_limit integer
) RETURNS TABLE(object_key uuid, attempt_token uuid, recovery_state text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed'
       OR p_limit IS NULL OR p_limit < 1 OR p_limit > 10 THEN
        RETURN;
    END IF;
    IF NOT EXISTS (
        SELECT FROM echograph.workspace_memberships m
        WHERE m.workspace_id=p_workspace AND m.user_id=p_owner
          AND m.active AND m.role='owner'
    ) THEN
        RETURN;
    END IF;

    -- Same lock order as reservation transitions; a revocation that won
    -- before the lock must prevent even discovery of server-only tickets.
    PERFORM pg_advisory_xact_lock(7382684165495342201::bigint);
    PERFORM 1 FROM echograph.workspace_memberships m
    WHERE m.workspace_id=p_workspace AND m.user_id=p_owner
      AND m.active AND m.role='owner'
    FOR SHARE;
    IF NOT FOUND THEN RETURN; END IF;

    -- Listing does not change state or imply a write has stopped. Age is
    -- ordering only; an unverified started attempt is always excluded.
    RETURN QUERY
    SELECT s.object_key, s.attempt_token,
           CASE WHEN NOT s.started THEN 'unstarted'::text
                ELSE 'verified_quiescent'::text END
    FROM echograph.hosted_upload_reservations s
    WHERE s.workspace_id=p_workspace
      AND (NOT s.started OR (s.started AND s.quiescent_verified))
      AND NOT EXISTS (SELECT FROM echograph.recordings r
                      WHERE r.object_key=s.object_key)
      AND NOT EXISTS (SELECT FROM echograph.pending_recording_deletions d
                      WHERE d.object_key=s.object_key)
    ORDER BY s.created_at,s.object_key
    LIMIT p_limit;
END $$;

CREATE FUNCTION echograph.recover_discovered_hosted_upload(
    p_owner uuid, p_workspace uuid, p_key uuid, p_token uuid,
    p_expected_state text
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed'
       OR p_expected_state IS NULL
       OR p_expected_state NOT IN ('unstarted','verified_quiescent') THEN
        RETURN 'unavailable';
    END IF;
    IF NOT EXISTS (
        SELECT FROM echograph.workspace_memberships m
        WHERE m.workspace_id=p_workspace AND m.user_id=p_owner
          AND m.active AND m.role='owner'
    ) THEN
        RETURN 'unavailable';
    END IF;

    -- A prior discovery is only a snapshot, not a lease or permission.
    -- Serialize and recheck current membership, exact ticket and state.
    PERFORM pg_advisory_xact_lock(7382684165495342201::bigint);
    PERFORM 1 FROM echograph.workspace_memberships m
    WHERE m.workspace_id=p_workspace AND m.user_id=p_owner
      AND m.active AND m.role='owner'
    FOR SHARE;
    IF NOT FOUND THEN RETURN 'unavailable'; END IF;

    IF NOT EXISTS (
        SELECT FROM echograph.hosted_upload_reservations s
        WHERE s.workspace_id=p_workspace AND s.object_key=p_key
          AND s.attempt_token=p_token
          AND ((p_expected_state='unstarted' AND NOT s.started)
            OR (p_expected_state='verified_quiescent' AND s.started
                AND s.quiescent_verified))
    ) THEN
        RETURN 'unavailable';
    END IF;

    -- Reuse 014 under the held transaction lock. Its contradiction checks
    -- and exact transition keep queued deletions counted until worker ack.
    RETURN echograph.recover_hosted_upload(p_owner,p_workspace,p_key,p_token);
END $$;

DO $$
DECLARE
    signature text;
    client_role text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'list_hosted_upload_recovery_candidates(uuid,uuid,integer)',
        'recover_discovered_hosted_upload(uuid,uuid,uuid,uuid,text)'
    ] LOOP
        EXECUTE 'REVOKE ALL ON FUNCTION echograph.' || signature ||
            ' FROM PUBLIC, echograph_workspace_runtime, echograph_analysis_worker_runtime, echograph_deletion_worker_runtime';
        EXECUTE 'GRANT EXECUTE ON FUNCTION echograph.' || signature || ' TO echograph_workspace_runtime';
        FOREACH client_role IN ARRAY ARRAY['anon','authenticated','service_role'] LOOP
            IF EXISTS (SELECT FROM pg_roles WHERE rolname=client_role) THEN
                EXECUTE 'REVOKE ALL ON FUNCTION echograph.' || signature || ' FROM ' || quote_ident(client_role);
            END IF;
        END LOOP;
    END LOOP;
END $$;

COMMIT;
