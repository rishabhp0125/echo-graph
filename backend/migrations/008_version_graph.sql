-- Apply after 007 using the trusted migration owner. No provider writes outside
-- this migration, client access, or public routes. Manual version links only;
-- suggested links require a future persisted, authorized evidence contract.
BEGIN;

CREATE TABLE echograph.musical_projects (
    workspace_id uuid NOT NULL REFERENCES echograph.workspaces(id) ON DELETE CASCADE,
    id uuid NOT NULL,
    name varchar(120) NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 120),
    PRIMARY KEY (workspace_id,id)
);
CREATE TABLE echograph.musical_ideas (
    workspace_id uuid NOT NULL,
    project_id uuid NOT NULL,
    id uuid NOT NULL,
    name varchar(120) NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 120),
    PRIMARY KEY (workspace_id,project_id,id),
    FOREIGN KEY (workspace_id,project_id)
        REFERENCES echograph.musical_projects(workspace_id,id) ON DELETE CASCADE
);
CREATE TABLE echograph.version_nodes (
    workspace_id uuid NOT NULL,
    project_id uuid NOT NULL,
    idea_id uuid NOT NULL,
    id uuid NOT NULL,
    recording_id uuid NOT NULL,
    created_by uuid NOT NULL,
    PRIMARY KEY (workspace_id,project_id,idea_id,id),
    UNIQUE (workspace_id,project_id,idea_id,recording_id),
    FOREIGN KEY (workspace_id,project_id,idea_id)
        REFERENCES echograph.musical_ideas(workspace_id,project_id,id) ON DELETE CASCADE,
    FOREIGN KEY (workspace_id,recording_id)
        REFERENCES echograph.recordings(workspace_id,id) ON DELETE CASCADE
);
CREATE INDEX version_nodes_recording ON echograph.version_nodes(workspace_id,recording_id);
CREATE TABLE echograph.manual_version_links (
    workspace_id uuid NOT NULL,
    project_id uuid NOT NULL,
    idea_id uuid NOT NULL,
    parent_id uuid NOT NULL,
    child_id uuid NOT NULL,
    proposed_by uuid NOT NULL,
    CHECK (parent_id <> child_id),
    PRIMARY KEY (workspace_id,project_id,idea_id,parent_id,child_id),
    FOREIGN KEY (workspace_id,project_id,idea_id,parent_id)
        REFERENCES echograph.version_nodes(workspace_id,project_id,idea_id,id) ON DELETE CASCADE,
    FOREIGN KEY (workspace_id,project_id,idea_id,child_id)
        REFERENCES echograph.version_nodes(workspace_id,project_id,idea_id,id) ON DELETE CASCADE
);
CREATE INDEX manual_version_links_child
    ON echograph.manual_version_links(workspace_id,project_id,idea_id,child_id);

REVOKE ALL ON echograph.musical_projects, echograph.musical_ideas,
    echograph.version_nodes, echograph.manual_version_links FROM PUBLIC, echograph_workspace_runtime;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='anon') THEN
        REVOKE ALL ON echograph.musical_projects, echograph.musical_ideas,
            echograph.version_nodes, echograph.manual_version_links FROM anon;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='authenticated') THEN
        REVOKE ALL ON echograph.musical_projects, echograph.musical_ideas,
            echograph.version_nodes, echograph.manual_version_links FROM authenticated;
    END IF;
END $$;

-- Lock membership against revocation, then serialize all graph writes in the
-- workspace, including quota checks and cycle validation. The runtime cannot
-- write any graph table directly. A deadlock/lock timeout fails transactionally.
CREATE FUNCTION echograph.graph_write_lock(p_principal uuid,p_workspace uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    -- A stale REPEATABLE READ snapshot could miss a concurrent edge after
    -- waiting for the workspace lock. All mutations require READ COMMITTED.
    IF current_setting('transaction_isolation') <> 'read committed' THEN RETURN false; END IF;
    PERFORM 1 FROM echograph.workspace_memberships m
        WHERE m.workspace_id=p_workspace AND m.user_id=p_principal AND m.active
        AND m.role IN ('owner','editor') FOR SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM 1 FROM echograph.workspaces w WHERE w.id=p_workspace FOR NO KEY UPDATE;
    RETURN FOUND;
END $$;

CREATE FUNCTION echograph.graph_create_project(p_principal uuid,p_workspace uuid,p_id uuid,p_name text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT echograph.graph_write_lock(p_principal,p_workspace) THEN RETURN false; END IF;
    IF (SELECT count(*) FROM echograph.musical_projects p WHERE p.workspace_id=p_workspace) >= 32
        THEN RETURN false; END IF;
    INSERT INTO echograph.musical_projects(workspace_id,id,name)
        VALUES(p_workspace,p_id,p_name) ON CONFLICT DO NOTHING;
    RETURN FOUND;
END $$;

CREATE FUNCTION echograph.graph_create_idea(p_principal uuid,p_workspace uuid,p_project uuid,p_id uuid,p_name text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT echograph.graph_write_lock(p_principal,p_workspace) THEN RETURN false; END IF;
    IF NOT EXISTS (SELECT FROM echograph.musical_projects p WHERE p.workspace_id=p_workspace
        AND p.id=p_project) THEN RETURN false; END IF;
    IF (SELECT count(*) FROM echograph.musical_ideas i WHERE i.workspace_id=p_workspace) >= 128
        THEN RETURN false; END IF;
    INSERT INTO echograph.musical_ideas(workspace_id,project_id,id,name)
        VALUES(p_workspace,p_project,p_id,p_name) ON CONFLICT DO NOTHING;
    RETURN FOUND;
END $$;

CREATE FUNCTION echograph.graph_add_version(p_principal uuid,p_workspace uuid,p_project uuid,
    p_idea uuid,p_id uuid,p_recording uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT echograph.graph_write_lock(p_principal,p_workspace) THEN RETURN false; END IF;
    IF NOT EXISTS (SELECT FROM echograph.musical_ideas i WHERE i.workspace_id=p_workspace
        AND i.project_id=p_project AND i.id=p_idea) THEN RETURN false; END IF;
    -- Holding a recording key lock prevents deletion between visibility check
    -- and insertion. Deletion cascades away the node and every incident edge.
    PERFORM 1 FROM echograph.recordings r WHERE r.workspace_id=p_workspace
        AND r.id=p_recording FOR KEY SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    IF (SELECT count(*) FROM echograph.version_nodes v WHERE v.workspace_id=p_workspace) >= 512
        OR (SELECT count(*) FROM echograph.version_nodes v WHERE v.workspace_id=p_workspace
            AND v.project_id=p_project AND v.idea_id=p_idea) >= 256
        THEN RETURN false; END IF;
    INSERT INTO echograph.version_nodes(workspace_id,project_id,idea_id,id,recording_id,created_by)
        VALUES(p_workspace,p_project,p_idea,p_id,p_recording,p_principal) ON CONFLICT DO NOTHING;
    RETURN FOUND;
END $$;

CREATE FUNCTION echograph.graph_add_manual_link(p_principal uuid,p_workspace uuid,p_project uuid,
    p_idea uuid,p_parent uuid,p_child uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
    IF NOT echograph.graph_write_lock(p_principal,p_workspace) THEN RETURN false; END IF;
    IF p_parent IS NULL OR p_child IS NULL OR p_parent=p_child THEN RETURN false; END IF;
    -- Lock endpoints against concurrent deletion. Cross-idea/cross-tenant
    -- endpoints cannot be found even if their opaque UUIDs are known.
    PERFORM 1 FROM echograph.version_nodes v WHERE v.workspace_id=p_workspace
        AND v.project_id=p_project AND v.idea_id=p_idea AND v.id=p_parent FOR KEY SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    PERFORM 1 FROM echograph.version_nodes v WHERE v.workspace_id=p_workspace
        AND v.project_id=p_project AND v.idea_id=p_idea AND v.id=p_child FOR KEY SHARE;
    IF NOT FOUND THEN RETURN false; END IF;
    IF (SELECT count(*) FROM echograph.manual_version_links l WHERE l.workspace_id=p_workspace) >= 2048
        OR (SELECT count(*) FROM echograph.manual_version_links l WHERE l.workspace_id=p_workspace
            AND l.project_id=p_project AND l.idea_id=p_idea) >= 1024
        THEN RETURN false; END IF;
    -- Every link mutation holds the same workspace lock before checking
    -- child->parent reachability, so opposing concurrent writes cannot cycle.
    -- UNION (not UNION ALL) bounds traversal to distinct nodes.
    IF EXISTS (
        WITH RECURSIVE path(node) AS (
            SELECT p_child UNION
            SELECT l.child_id FROM echograph.manual_version_links l JOIN path ON l.parent_id=path.node
            WHERE l.workspace_id=p_workspace AND l.project_id=p_project AND l.idea_id=p_idea
        )
        SELECT FROM path WHERE node=p_parent
    ) THEN RETURN false; END IF;
    INSERT INTO echograph.manual_version_links(workspace_id,project_id,idea_id,parent_id,child_id,proposed_by)
        VALUES(p_workspace,p_project,p_idea,p_parent,p_child,p_principal) ON CONFLICT DO NOTHING;
    RETURN FOUND;
END $$;

-- Authorized reads are each one statement/snapshot; a revoked member cannot
-- distinguish an empty graph from a missing or inaccessible scope.
CREATE FUNCTION echograph.graph_projects(p_principal uuid,p_workspace uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT CASE WHEN EXISTS (
        SELECT FROM echograph.workspace_memberships m WHERE m.workspace_id=p_workspace
            AND m.user_id=p_principal AND m.active
    ) THEN COALESCE((SELECT jsonb_agg(jsonb_build_object('id',p.id,'name',p.name) ORDER BY p.id)
        FROM echograph.musical_projects p WHERE p.workspace_id=p_workspace),'[]'::jsonb)
    END
$$;

CREATE FUNCTION echograph.graph_ideas(p_principal uuid,p_workspace uuid,p_project uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT CASE WHEN EXISTS (
        SELECT FROM echograph.workspace_memberships m JOIN echograph.musical_projects p
            ON p.workspace_id=m.workspace_id
        WHERE m.workspace_id=p_workspace AND m.user_id=p_principal AND m.active AND p.id=p_project
    ) THEN COALESCE((SELECT jsonb_agg(jsonb_build_object('id',i.id,'name',i.name) ORDER BY i.id)
        FROM echograph.musical_ideas i WHERE i.workspace_id=p_workspace AND i.project_id=p_project),'[]'::jsonb)
    END
$$;

CREATE FUNCTION echograph.graph_snapshot(p_principal uuid,p_workspace uuid,p_project uuid,p_idea uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT CASE WHEN EXISTS (
        SELECT FROM echograph.workspace_memberships m JOIN echograph.musical_ideas i
            ON i.workspace_id=m.workspace_id
        WHERE m.workspace_id=p_workspace AND m.user_id=p_principal AND m.active
            AND i.project_id=p_project AND i.id=p_idea
    ) THEN jsonb_build_object(
        'versions',COALESCE((SELECT jsonb_agg(jsonb_build_object(
            'version_id',v.id,'recording_id',v.recording_id,'created_by',v.created_by) ORDER BY v.id)
            FROM echograph.version_nodes v WHERE v.workspace_id=p_workspace AND v.project_id=p_project
                AND v.idea_id=p_idea),'[]'::jsonb),
        'links',COALESCE((SELECT jsonb_agg(jsonb_build_object(
            'parent_id',l.parent_id,'child_id',l.child_id,'proposed_by',l.proposed_by)
            ORDER BY l.parent_id,l.child_id)
            FROM echograph.manual_version_links l WHERE l.workspace_id=p_workspace
                AND l.project_id=p_project AND l.idea_id=p_idea),'[]'::jsonb)
    ) END
$$;

-- Explicit function grants; the lock helper is inaccessible to runtime.
-- Revoke any Supabase default function grants as well as PUBLIC.
DO $$
DECLARE
    signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'graph_write_lock(uuid,uuid)',
        'graph_create_project(uuid,uuid,uuid,text)',
        'graph_create_idea(uuid,uuid,uuid,uuid,text)',
        'graph_add_version(uuid,uuid,uuid,uuid,uuid,uuid)',
        'graph_add_manual_link(uuid,uuid,uuid,uuid,uuid,uuid)',
        'graph_projects(uuid,uuid)',
        'graph_ideas(uuid,uuid,uuid)',
        'graph_snapshot(uuid,uuid,uuid,uuid)'
    ] LOOP
        EXECUTE 'REVOKE ALL ON FUNCTION echograph.' || signature || ' FROM PUBLIC, echograph_workspace_runtime';
        IF EXISTS (SELECT FROM pg_roles WHERE rolname='anon') THEN
            EXECUTE 'REVOKE ALL ON FUNCTION echograph.' || signature || ' FROM anon';
        END IF;
        IF EXISTS (SELECT FROM pg_roles WHERE rolname='authenticated') THEN
            EXECUTE 'REVOKE ALL ON FUNCTION echograph.' || signature || ' FROM authenticated';
        END IF;
        IF signature <> 'graph_write_lock(uuid,uuid)' THEN
            EXECUTE 'GRANT EXECUTE ON FUNCTION echograph.' || signature || ' TO echograph_workspace_runtime';
        END IF;
    END LOOP;
END $$;

COMMIT;
