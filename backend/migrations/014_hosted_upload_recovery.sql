-- Apply after 013 by the trusted schema owner. Internal trusted API only:
-- no provider I/O, timer-based expiry, public endpoint or direct table grants.
BEGIN;

-- Positive evidence only: the trusted coordinator has received the exact
-- upload acknowledgement, read back the exact matching immutable object and
-- finished the one-shot transfer (no outstanding or future writes for ticket).
-- A lost/ambiguous acknowledgement or absence must never set this marker.
ALTER TABLE echograph.hosted_upload_reservations
    ADD COLUMN quiescent_verified boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT hosted_upload_quiescence_requires_started
        CHECK (NOT quiescent_verified OR started);

CREATE FUNCTION echograph.mark_hosted_upload_quiescent(
    p_principal uuid, p_workspace uuid, p_key uuid, p_token uuid,
    p_size integer, p_digest varchar
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RETURN false;
    END IF;
    PERFORM pg_advisory_xact_lock(7382684165495342201::bigint);
    -- Recording proven completion is not permission to access, promote or
    -- erase an object. The original uploader may since have been revoked.
    -- Only the exact original ticket and validated size/digest may be marked.
    UPDATE echograph.hosted_upload_reservations s SET quiescent_verified=true
    WHERE s.object_key=p_key AND s.workspace_id=p_workspace
      AND s.principal_id=p_principal AND s.attempt_token=p_token
      AND s.started AND s.size_bytes=p_size AND s.sha256_hex=p_digest
      AND NOT s.quiescent_verified;
    RETURN FOUND;
END $$;

CREATE FUNCTION echograph.recover_hosted_upload(
    p_owner uuid, p_workspace uuid, p_key uuid, p_token uuid
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    was_started boolean;
    target_size integer;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RETURN 'unavailable';
    END IF;
    IF NOT EXISTS (
        SELECT FROM echograph.workspace_memberships m
        WHERE m.workspace_id=p_workspace AND m.user_id=p_owner
          AND m.active AND m.role='owner'
    ) THEN
        RETURN 'unavailable';
    END IF;
    -- Serialize the transition against begin, cancellation, promotion and
    -- ordinary recording registration, then fence owner revocation.
    PERFORM pg_advisory_xact_lock(7382684165495342201::bigint);
    PERFORM 1 FROM echograph.workspace_memberships m
    WHERE m.workspace_id=p_workspace AND m.user_id=p_owner
      AND m.active AND m.role='owner'
    FOR SHARE;
    IF NOT FOUND THEN RETURN 'unavailable'; END IF;

    -- A promotion that won the lock is never interpreted as an orphan.
    -- Fail closed if there is any contradictory allocation for this key.
    IF EXISTS (SELECT FROM echograph.recordings r WHERE r.object_key=p_key)
       OR EXISTS (SELECT FROM echograph.pending_recording_deletions d
                  WHERE d.object_key=p_key) THEN
        RETURN 'unavailable';
    END IF;

    DELETE FROM echograph.hosted_upload_reservations s
    WHERE s.object_key=p_key AND s.workspace_id=p_workspace
      AND s.attempt_token=p_token
      AND (NOT s.started OR s.quiescent_verified)
    RETURNING s.started,s.size_bytes INTO was_started,target_size;
    IF NOT FOUND THEN RETURN 'unavailable'; END IF;

    -- No write can begin after an unstarted ticket was cancelled. For a
    -- started ticket we never release capacity here: atomically replace the
    -- reservation with the existing exact-key durable deletion outbox.
    -- Only the separate erasure worker can confirm and acknowledge deletion.
    IF was_started THEN
        INSERT INTO echograph.pending_recording_deletions
            (object_key,workspace_id,size_bytes)
        VALUES (p_key,p_workspace,target_size);
        RETURN 'queued';
    END IF;
    RETURN 'cancelled';
END $$;

DO $$
DECLARE
    signature text;
    client_role text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'mark_hosted_upload_quiescent(uuid,uuid,uuid,uuid,integer,varchar)',
        'recover_hosted_upload(uuid,uuid,uuid,uuid)'
    ] LOOP
        EXECUTE 'REVOKE ALL ON FUNCTION echograph.' || signature ||
            ' FROM PUBLIC, echograph_workspace_runtime, echograph_analysis_worker_runtime, echograph_deletion_worker_runtime';
        EXECUTE 'GRANT EXECUTE ON FUNCTION echograph.' || signature || ' TO echograph_workspace_runtime';
        FOREACH client_role IN ARRAY ARRAY['anon','authenticated'] LOOP
            IF EXISTS (SELECT FROM pg_roles WHERE rolname=client_role) THEN
                EXECUTE 'REVOKE ALL ON FUNCTION echograph.' || signature || ' FROM ' || quote_ident(client_role);
            END IF;
        END LOOP;
    END LOOP;
END $$;

COMMIT;
