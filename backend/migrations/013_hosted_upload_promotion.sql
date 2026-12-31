-- Apply after 012 as the trusted schema owner. Internal trusted API only.
-- The caller must already have committed a successful begin transition and
-- verified the private provider object against the exact ticket size/digest.
-- This function performs only the database transition, not provider verification.
BEGIN;

CREATE FUNCTION echograph.promote_hosted_upload(
    p_principal uuid, p_workspace uuid, p_key uuid, p_token uuid,
    p_recording uuid, p_size integer, p_digest varchar,
    p_filename varchar, p_title varchar, p_content_type varchar,
    p_authorized boolean, p_duration double precision, p_sample_rate integer,
    p_channels integer, p_codec text, p_format text
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed'
       OR p_authorized IS DISTINCT FROM true OR p_recording IS NULL THEN
        RETURN false;
    END IF;
    IF NOT EXISTS (SELECT FROM echograph.workspace_memberships m
                   WHERE m.workspace_id=p_workspace AND m.user_id=p_principal
                     AND m.active AND m.role IN ('owner','editor','contributor')) THEN
        RETURN false;
    END IF;

    -- Same lock order and authorization fence as reservation and ordinary
    -- registration. A revocation that commits first prevents promotion.
    PERFORM pg_advisory_xact_lock(7382684165495342201::bigint);
    PERFORM 1 FROM echograph.workspace_memberships m
    WHERE m.workspace_id=p_workspace AND m.user_id=p_principal
      AND m.active AND m.role IN ('owner','editor','contributor')
    FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;

    -- Exact started ticket only. Removal is inside the same transaction as
    -- the insert, while the global lock prevents any competing allocation.
    -- An exception (including constraints and registration trigger failures)
    -- propagates; the reservation deletion cannot commit without the insert.
    DELETE FROM echograph.hosted_upload_reservations s
    WHERE s.object_key=p_key AND s.workspace_id=p_workspace
      AND s.principal_id=p_principal AND s.attempt_token=p_token
      AND s.started AND s.size_bytes=p_size AND s.sha256_hex=p_digest;
    IF NOT FOUND THEN RETURN false; END IF;

    INSERT INTO echograph.recordings (
        id, workspace_id, uploader_id, object_key, filename, title,
        content_type, rights_attested, size_bytes, sha256_hex,
        duration_seconds, sample_rate, channels, codec, format
    ) VALUES (
        p_recording, p_workspace, p_principal, p_key, p_filename, p_title,
        p_content_type, p_authorized, p_size, p_digest,
        p_duration, p_sample_rate, p_channels, p_codec, p_format
    );
    RETURN true;
END $$;

REVOKE ALL ON FUNCTION echograph.promote_hosted_upload(
    uuid,uuid,uuid,uuid,uuid,integer,varchar,varchar,varchar,varchar,
    boolean,double precision,integer,integer,text,text
) FROM PUBLIC, echograph_workspace_runtime,
    echograph_analysis_worker_runtime, echograph_deletion_worker_runtime;
GRANT EXECUTE ON FUNCTION echograph.promote_hosted_upload(
    uuid,uuid,uuid,uuid,uuid,integer,varchar,varchar,varchar,varchar,
    boolean,double precision,integer,integer,text,text
) TO echograph_workspace_runtime;

DO $$
DECLARE
    client_role text;
BEGIN
    FOREACH client_role IN ARRAY ARRAY['anon','authenticated'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=client_role) THEN
            EXECUTE 'REVOKE ALL ON FUNCTION echograph.promote_hosted_upload(' ||
                'uuid,uuid,uuid,uuid,uuid,integer,varchar,varchar,varchar,varchar,' ||
                'boolean,double precision,integer,integer,text,text) FROM ' ||
                quote_ident(client_role);
        END IF;
    END LOOP;
END $$;

COMMIT;
