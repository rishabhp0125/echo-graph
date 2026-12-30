-- Owner-only inventory and revocation of existing workspace memberships.
-- No invitations, grants, role changes, owner transfers or provider calls.
BEGIN;

-- SQL NULL means inaccessible workspace, not an empty member list. The
-- authorization predicate and inventory are evaluated in the same snapshot.
-- Fetch one extra row to detect an oversized inventory without truncation.
CREATE FUNCTION echograph.workspace_list_members(p_principal uuid,p_workspace uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT (
        SELECT coalesce(jsonb_agg(jsonb_build_object(
            'user_id', m.user_id, 'role', m.role, 'active', m.active)
            ORDER BY m.user_id), '[]'::jsonb)
        FROM (
            SELECT user_id, role, active
            FROM echograph.workspace_memberships
            WHERE workspace_id=p_workspace
            ORDER BY user_id
            LIMIT 101
        ) m
    )
    WHERE EXISTS (
        SELECT 1 FROM echograph.workspace_memberships actor
        WHERE actor.workspace_id=p_workspace AND actor.user_id=p_principal
            AND actor.role='owner' AND actor.active
    )
$$;

-- Hold a share lock on the authorizing membership until commit; update the
-- target row (even when previously revoked) so distinct concurrent revocations
-- serialize. Owner rows, cross-workspace rows and missing targets are denied
-- uniformly. Nothing changes a user's global identity or other memberships.
CREATE FUNCTION echograph.workspace_revoke_member(p_principal uuid,p_workspace uuid,p_target uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF current_setting('transaction_isolation') <> 'read committed' THEN RETURN false; END IF;
    PERFORM 1 FROM echograph.workspace_memberships m
        WHERE m.workspace_id=p_workspace AND m.user_id=p_principal
            AND m.role='owner' AND m.active FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    IF p_target=p_principal THEN RETURN false; END IF;
    PERFORM 1 FROM echograph.workspace_memberships m
        WHERE m.workspace_id=p_workspace AND m.user_id=p_target
            AND m.role IN ('editor','contributor','viewer') FOR NO KEY UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE echograph.workspace_memberships m SET active=false
        WHERE m.workspace_id=p_workspace AND m.user_id=p_target
            AND m.role IN ('editor','contributor','viewer') AND m.active;
    RETURN true;
END $$;

DO $$
DECLARE
    signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'workspace_list_members(uuid,uuid)',
        'workspace_revoke_member(uuid,uuid,uuid)'
    ] LOOP
        EXECUTE 'REVOKE ALL ON FUNCTION echograph.' || signature || ' FROM PUBLIC, echograph_workspace_runtime';
        IF EXISTS (SELECT FROM pg_roles WHERE rolname='anon') THEN
            EXECUTE 'REVOKE ALL ON FUNCTION echograph.' || signature || ' FROM anon';
        END IF;
        IF EXISTS (SELECT FROM pg_roles WHERE rolname='authenticated') THEN
            EXECUTE 'REVOKE ALL ON FUNCTION echograph.' || signature || ' FROM authenticated';
        END IF;
        EXECUTE 'GRANT EXECUTE ON FUNCTION echograph.' || signature || ' TO echograph_workspace_runtime';
    END LOOP;
END $$;

COMMIT;
