-- One explicit current preferred version per idea. Apply after 009.
-- This preference is mutable metadata, never an edit to source recordings,
-- version nodes, manual links, or annotation revision history.
BEGIN;

CREATE TABLE echograph.preferred_takes (
    workspace_id uuid NOT NULL,
    project_id uuid NOT NULL,
    idea_id uuid NOT NULL,
    version_id uuid NOT NULL,
    PRIMARY KEY (workspace_id,project_id,idea_id),
    FOREIGN KEY (workspace_id,project_id,idea_id,version_id)
        REFERENCES echograph.version_nodes(workspace_id,project_id,idea_id,id) ON DELETE CASCADE
);

REVOKE ALL ON echograph.preferred_takes FROM PUBLIC, echograph_workspace_runtime;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='anon') THEN
        REVOKE ALL ON echograph.preferred_takes FROM anon;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='authenticated') THEN
        REVOKE ALL ON echograph.preferred_takes FROM authenticated;
    END IF;
END $$;

-- SQL NULL represents missing/denied scope; the JSON object with a null
-- version_id represents an authorized idea with no current preference.
-- Membership, idea scope and the current preference share one snapshot.
CREATE FUNCTION echograph.graph_get_preferred_take(p_principal uuid,p_workspace uuid,
    p_project uuid,p_idea uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT jsonb_build_object('version_id',t.version_id)
    FROM echograph.musical_ideas i
    JOIN echograph.workspace_memberships m ON m.workspace_id=i.workspace_id
    LEFT JOIN echograph.preferred_takes t ON t.workspace_id=i.workspace_id
        AND t.project_id=i.project_id AND t.idea_id=i.id
    WHERE m.user_id=p_principal AND m.active
        AND i.workspace_id=p_workspace AND i.project_id=p_project AND i.id=p_idea
$$;

-- Serialize explicit preference changes using the graph's existing owner/editor
-- membership and workspace lock. A clear is idempotent even for an empty idea.
-- A selected version must be in this exact idea, not merely the same workspace.
CREATE FUNCTION echograph.graph_set_preferred_take(p_principal uuid,p_workspace uuid,
    p_project uuid,p_idea uuid,p_version uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT echograph.graph_write_lock(p_principal,p_workspace) THEN RETURN false; END IF;
    PERFORM 1 FROM echograph.musical_ideas i WHERE i.workspace_id=p_workspace
        AND i.project_id=p_project AND i.id=p_idea FOR KEY SHARE;
    IF NOT FOUND THEN RETURN false; END IF;

    IF p_version IS NULL THEN
        DELETE FROM echograph.preferred_takes t WHERE t.workspace_id=p_workspace
            AND t.project_id=p_project AND t.idea_id=p_idea;
    ELSE
        -- Prevent a version/recording erasure from racing a selected reference.
        -- The FK removes the pointer when its version is erased.
        PERFORM 1 FROM echograph.version_nodes v WHERE v.workspace_id=p_workspace
            AND v.project_id=p_project AND v.idea_id=p_idea AND v.id=p_version FOR KEY SHARE;
        IF NOT FOUND THEN RETURN false; END IF;
        INSERT INTO echograph.preferred_takes AS t(workspace_id,project_id,idea_id,version_id)
            VALUES(p_workspace,p_project,p_idea,p_version)
            ON CONFLICT (workspace_id,project_id,idea_id) DO UPDATE
            SET version_id=EXCLUDED.version_id
            WHERE t.version_id IS DISTINCT FROM EXCLUDED.version_id;
    END IF;
    RETURN true;
END $$;

DO $$
DECLARE
    signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'graph_get_preferred_take(uuid,uuid,uuid,uuid)',
        'graph_set_preferred_take(uuid,uuid,uuid,uuid,uuid)'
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
