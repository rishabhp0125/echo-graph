-- Immutable, workspace-scoped version annotation revisions. Apply after 008
-- using the trusted schema owner. No new provider resources or public grants.
BEGIN;

CREATE TABLE echograph.version_annotations (
    workspace_id uuid NOT NULL,
    project_id uuid NOT NULL,
    idea_id uuid NOT NULL,
    version_id uuid NOT NULL,
    id uuid NOT NULL,
    previous_id uuid,
    ordinal smallint NOT NULL CHECK (ordinal BETWEEN 1 AND 64),
    at_ms integer NOT NULL CHECK (at_ms BETWEEN 0 AND 300000),
    kind text NOT NULL CHECK (kind IN ('note','milestone')),
    body varchar(500) NOT NULL CHECK (body=btrim(body,U&'\0020\00A0\1680\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000') AND char_length(body) BETWEEN 1 AND 500 AND body !~ U&'[\0001-\001F\007F-\009F]'),
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (workspace_id,project_id,idea_id,version_id,id),
    UNIQUE (workspace_id,project_id,idea_id,version_id,ordinal),
    UNIQUE (workspace_id,project_id,idea_id,version_id,previous_id),
    CHECK (previous_id IS DISTINCT FROM id),
    FOREIGN KEY (workspace_id,project_id,idea_id,version_id)
        REFERENCES echograph.version_nodes(workspace_id,project_id,idea_id,id) ON DELETE CASCADE,
    FOREIGN KEY (workspace_id,project_id,idea_id,version_id,previous_id)
        REFERENCES echograph.version_annotations(workspace_id,project_id,idea_id,version_id,id) ON DELETE CASCADE
);

REVOKE ALL ON echograph.version_annotations FROM PUBLIC, echograph_workspace_runtime;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='anon') THEN
        REVOKE ALL ON echograph.version_annotations FROM anon;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='authenticated') THEN
        REVOKE ALL ON echograph.version_annotations FROM authenticated;
    END IF;
END $$;

-- Snapshot authorization and scope checks are part of the same SQL query.
-- No audit actor IDs or recording metadata escape this boundary.
CREATE FUNCTION echograph.graph_list_annotations(p_principal uuid,p_workspace uuid,
    p_project uuid,p_idea uuid,p_version uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT CASE WHEN EXISTS (
        SELECT FROM echograph.workspace_memberships m JOIN echograph.version_nodes v
            ON v.workspace_id=m.workspace_id
        WHERE m.workspace_id=p_workspace AND m.user_id=p_principal AND m.active
            AND v.project_id=p_project AND v.idea_id=p_idea AND v.id=p_version
    ) THEN COALESCE((
        SELECT jsonb_agg(jsonb_build_object(
            'id',a.id,'previous_id',a.previous_id,'at_ms',a.at_ms,'kind',a.kind,'text',a.body)
            ORDER BY a.ordinal)
        FROM echograph.version_annotations a
        WHERE a.workspace_id=p_workspace AND a.project_id=p_project
            AND a.idea_id=p_idea AND a.version_id=p_version
    ),'[]'::jsonb) END
$$;

-- Existing graph write helper locks active owner/editor membership and
-- serializes all graph writes within the workspace under READ COMMITTED.
-- Immutable versions require no UPDATE or DELETE grants. Erasure cascades.
CREATE FUNCTION echograph.graph_add_annotation(p_principal uuid,p_workspace uuid,p_project uuid,
    p_idea uuid,p_version uuid,p_id uuid,p_previous uuid,p_at_ms integer,p_kind text,p_text text)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    duration double precision;
    next_ordinal integer;
BEGIN
    IF NOT echograph.graph_write_lock(p_principal,p_workspace) THEN RETURN false; END IF;
    IF p_id IS NULL OR p_id=p_previous OR p_at_ms IS NULL
        OR p_at_ms<0 OR p_at_ms>300000 OR p_kind IS NULL OR p_kind NOT IN ('note','milestone')
        OR p_text IS NULL OR p_text<>btrim(p_text,U&'\0020\00A0\1680\2000\2001\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000') OR char_length(p_text) NOT BETWEEN 1 AND 500
        OR p_text ~ U&'[\0001-\001F\007F-\009F]'
        THEN RETURN false; END IF;

    -- Under the workspace lock, acquire the exact version and recording key
    -- locks so an erased recording cannot gain a new persistent annotation.
    SELECT r.duration_seconds INTO duration
    FROM echograph.version_nodes v JOIN echograph.recordings r
        ON r.workspace_id=v.workspace_id AND r.id=v.recording_id
    WHERE v.workspace_id=p_workspace AND v.project_id=p_project
        AND v.idea_id=p_idea AND v.id=p_version FOR KEY SHARE OF v,r;
    IF NOT FOUND OR p_at_ms > duration*1000 THEN RETURN false; END IF;

    IF (SELECT count(*) FROM echograph.version_annotations a WHERE a.workspace_id=p_workspace)>=512
        THEN RETURN false; END IF;
    SELECT COALESCE(max(a.ordinal),0)+1 INTO next_ordinal
        FROM echograph.version_annotations a
        WHERE a.workspace_id=p_workspace AND a.project_id=p_project
            AND a.idea_id=p_idea AND a.version_id=p_version;
    IF next_ordinal>64 THEN RETURN false; END IF;

    IF p_previous IS NOT NULL THEN
        -- Revision must continue the exact scoped tip of the same kind.
        -- The single-successor unique constraint adds independent protection.
        IF NOT EXISTS (
            SELECT FROM echograph.version_annotations a
            WHERE a.workspace_id=p_workspace AND a.project_id=p_project
                AND a.idea_id=p_idea AND a.version_id=p_version AND a.id=p_previous AND a.kind=p_kind
        ) OR EXISTS (
            SELECT FROM echograph.version_annotations a
            WHERE a.workspace_id=p_workspace AND a.project_id=p_project
                AND a.idea_id=p_idea AND a.version_id=p_version AND a.previous_id=p_previous
        ) THEN RETURN false; END IF;
    END IF;

    INSERT INTO echograph.version_annotations
        (workspace_id,project_id,idea_id,version_id,id,previous_id,ordinal,at_ms,kind,body,created_by)
        VALUES(p_workspace,p_project,p_idea,p_version,p_id,p_previous,next_ordinal,p_at_ms,p_kind,p_text,p_principal)
        ON CONFLICT DO NOTHING;
    RETURN FOUND;
END $$;

-- Revoke default grants, including possible provider-specific defaults.
DO $$
DECLARE
    signature text;
BEGIN
    FOREACH signature IN ARRAY ARRAY[
        'graph_list_annotations(uuid,uuid,uuid,uuid,uuid)',
        'graph_add_annotation(uuid,uuid,uuid,uuid,uuid,uuid,uuid,integer,text,text)'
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
