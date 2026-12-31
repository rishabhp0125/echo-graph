-- Durable capacity reservation before any hosted upload. Internal trusted API
-- only; no storage, HTTP route, promotion, expiry or reconciliation wiring.
-- A started reservation must remain counted even after process interruption or
-- an ambiguous provider response. Only an unstarted reservation can be canceled.
BEGIN;

CREATE TABLE echograph.hosted_upload_reservations (
    object_key uuid PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES echograph.workspaces(id) ON DELETE RESTRICT,
    principal_id uuid NOT NULL,
    attempt_token uuid NOT NULL UNIQUE,
    size_bytes integer NOT NULL CHECK (size_bytes > 0 AND size_bytes <= 20971520),
    sha256_hex varchar(64) NOT NULL CHECK (sha256_hex ~ '^[0-9a-f]{64}$'),
    started boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (workspace_id, sha256_hex)
);
REVOKE ALL ON echograph.hosted_upload_reservations FROM PUBLIC,
    echograph_workspace_runtime, echograph_analysis_worker_runtime,
    echograph_deletion_worker_runtime;

-- The existing trusted allocation view includes each reservation exactly once.
-- No object key, principal, token, or started state is exposed by the view.
CREATE OR REPLACE VIEW echograph.recording_allocations AS
    SELECT workspace_id, size_bytes, sha256_hex FROM echograph.recordings
    UNION ALL
    SELECT workspace_id, size_bytes, NULL::varchar(64)
    FROM echograph.pending_recording_deletions
    UNION ALL
    SELECT workspace_id, size_bytes, sha256_hex
    FROM echograph.hosted_upload_reservations;
REVOKE ALL ON echograph.recording_allocations FROM PUBLIC,
    echograph_analysis_worker_runtime, echograph_deletion_worker_runtime;
GRANT SELECT ON echograph.recording_allocations TO echograph_workspace_runtime;

-- Ordinary recording registration cannot turn a reserved key into a recording.
-- Promotion will require a separately reviewed, atomic reservation transition.
CREATE OR REPLACE FUNCTION echograph.guard_pending_object_key()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'Recording registration requires read committed isolation'
            USING ERRCODE='25000';
    END IF;
    PERFORM pg_advisory_xact_lock(7382684165495342201::bigint);
    IF EXISTS (SELECT FROM echograph.pending_recording_deletions d
               WHERE d.object_key=NEW.object_key)
       OR EXISTS (SELECT FROM echograph.hosted_upload_reservations s
                  WHERE s.object_key=NEW.object_key
                     OR (s.workspace_id=NEW.workspace_id AND s.sha256_hex=NEW.sha256_hex)) THEN
        RAISE EXCEPTION 'Private object key unavailable' USING ERRCODE='23505';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION echograph.guard_pending_object_key() FROM PUBLIC,
    echograph_workspace_runtime, echograph_analysis_worker_runtime,
    echograph_deletion_worker_runtime;

-- All operations below use the existing deployment-wide lock before acquiring
-- any membership row lock. The auth check is repeated after lock acquisition to
-- fence concurrent revocation. Volatile PL/pgSQL queries under READ COMMITTED
-- observe committed allocations after waiting. Caller-provided identifiers are
-- internal server values (never client-chosen); only the exact original
-- principal, workspace, key and attempt token permit a state transition.
CREATE FUNCTION echograph.reserve_hosted_upload(
    p_principal uuid, p_workspace uuid, p_key uuid, p_token uuid,
    p_size integer, p_digest varchar
) RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    global_count bigint;
    global_bytes bigint;
    workspace_count bigint;
    workspace_bytes bigint;
    duplicate_digest boolean;
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN
        RETURN 'invalid';
    END IF;
    IF NOT EXISTS (SELECT FROM echograph.workspace_memberships m
                   WHERE m.workspace_id=p_workspace AND m.user_id=p_principal
                     AND m.active AND m.role IN ('owner','editor','contributor')) THEN
        RETURN 'denied';
    END IF;
    IF p_key IS NULL OR p_token IS NULL OR p_size IS NULL OR
       p_size <= 0 OR p_size > 20971520 OR p_digest IS NULL OR
       length(p_digest) <> 64 OR p_digest !~ '^[0-9a-f]{64}$' THEN
        RETURN 'invalid';
    END IF;
    PERFORM pg_advisory_xact_lock(7382684165495342201::bigint);
    PERFORM 1 FROM echograph.workspace_memberships m
    WHERE m.workspace_id=p_workspace AND m.user_id=p_principal
      AND m.active AND m.role IN ('owner','editor','contributor')
    FOR SHARE;
    IF NOT FOUND THEN RETURN 'denied'; END IF;

    -- Exact key conflicts are generic across live, pending, and reserved keys.
    IF EXISTS (SELECT FROM echograph.recordings r WHERE r.object_key=p_key)
       OR EXISTS (SELECT FROM echograph.pending_recording_deletions d WHERE d.object_key=p_key)
       OR EXISTS (SELECT FROM echograph.hosted_upload_reservations s
                  WHERE s.object_key=p_key OR s.attempt_token=p_token) THEN
        RETURN 'conflict';
    END IF;

    SELECT count(*), coalesce(sum(a.size_bytes), 0),
           count(*) FILTER (WHERE a.workspace_id=p_workspace),
           coalesce(sum(a.size_bytes) FILTER (WHERE a.workspace_id=p_workspace), 0),
           coalesce(bool_or(a.workspace_id=p_workspace AND a.sha256_hex=p_digest), false)
    INTO global_count, global_bytes, workspace_count, workspace_bytes, duplicate_digest
    FROM echograph.recording_allocations a;
    IF duplicate_digest THEN RETURN 'duplicate'; END IF;
    -- Same fixed hosted caps as recording_contract.py (10/100 MiB and
    -- 100/500 MiB). Keep these bounds synchronized; callers cannot raise them.
    IF workspace_count >= 10 OR workspace_bytes + p_size > 104857600
       OR global_count >= 100 OR global_bytes + p_size > 524288000 THEN
        RETURN 'quota';
    END IF;

    INSERT INTO echograph.hosted_upload_reservations
        (object_key, workspace_id, principal_id, attempt_token, size_bytes, sha256_hex)
    VALUES (p_key,p_workspace,p_principal,p_token,p_size,p_digest);
    RETURN 'reserved';
END $$;

-- The caller MUST commit a successful transition and know the commit succeeded
-- before sending any bytes. Repeating begin after an ambiguous commit returns
-- false, not permission to retransmit. Never retry or replace an object blindly.
CREATE FUNCTION echograph.begin_hosted_upload(
    p_principal uuid, p_workspace uuid, p_key uuid, p_token uuid
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN RETURN false; END IF;
    IF NOT EXISTS (SELECT FROM echograph.workspace_memberships m
                   WHERE m.workspace_id=p_workspace AND m.user_id=p_principal
                     AND m.active AND m.role IN ('owner','editor','contributor')) THEN
        RETURN false;
    END IF;
    PERFORM pg_advisory_xact_lock(7382684165495342201::bigint);
    PERFORM 1 FROM echograph.workspace_memberships m
    WHERE m.workspace_id=p_workspace AND m.user_id=p_principal
      AND m.active AND m.role IN ('owner','editor','contributor')
    FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE echograph.hosted_upload_reservations s SET started=true
    WHERE s.object_key=p_key AND s.workspace_id=p_workspace
      AND s.principal_id=p_principal AND s.attempt_token=p_token AND NOT s.started;
    RETURN FOUND;
END $$;

-- No release by expiry, timeout, or revocation. Only the exact, still-authorized
-- caller may cancel a reservation that has never entered the transfer state.
-- A lost/revoked reservation and every started reservation remain counted.
CREATE FUNCTION echograph.cancel_unstarted_hosted_upload(
    p_principal uuid, p_workspace uuid, p_key uuid, p_token uuid
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN RETURN false; END IF;
    IF NOT EXISTS (SELECT FROM echograph.workspace_memberships m
                   WHERE m.workspace_id=p_workspace AND m.user_id=p_principal
                     AND m.active AND m.role IN ('owner','editor','contributor')) THEN
        RETURN false;
    END IF;
    PERFORM pg_advisory_xact_lock(7382684165495342201::bigint);
    PERFORM 1 FROM echograph.workspace_memberships m
    WHERE m.workspace_id=p_workspace AND m.user_id=p_principal
      AND m.active AND m.role IN ('owner','editor','contributor')
    FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    DELETE FROM echograph.hosted_upload_reservations s
    WHERE s.object_key=p_key AND s.workspace_id=p_workspace
      AND s.principal_id=p_principal AND s.attempt_token=p_token AND NOT s.started;
    RETURN FOUND;
END $$;

DO $$
DECLARE
    signature text;
    client_role text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'reserve_hosted_upload(uuid,uuid,uuid,uuid,integer,varchar)',
        'begin_hosted_upload(uuid,uuid,uuid,uuid)',
        'cancel_unstarted_hosted_upload(uuid,uuid,uuid,uuid)'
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
    FOREACH client_role IN ARRAY ARRAY['anon','authenticated'] LOOP
        IF EXISTS (SELECT FROM pg_roles WHERE rolname=client_role) THEN
            EXECUTE 'REVOKE ALL ON TABLE echograph.hosted_upload_reservations FROM ' || quote_ident(client_role);
            EXECUTE 'REVOKE ALL ON TABLE echograph.recording_allocations FROM ' || quote_ident(client_role);
            EXECUTE 'REVOKE ALL ON FUNCTION echograph.guard_pending_object_key() FROM ' || quote_ident(client_role);
        END IF;
    END LOOP;
END $$;

COMMIT;
