-- Apply only to a disposable local PostgreSQL with pgvector available.
-- Do not run this against production without separately verified extension
-- namespace and authorized migration privileges. No external provisioning.
BEGIN;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA echograph;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace
        WHERE e.extname='vector' AND n.nspname='echograph'
    ) THEN
        RAISE EXCEPTION 'vector extension namespace must be echograph';
    END IF;
END $$;

-- A private bounded exact-search baseline; one immutable index row per result.
CREATE TABLE echograph.retrieval_vectors (
    job_id uuid PRIMARY KEY REFERENCES echograph.analysis_results(job_id) ON DELETE CASCADE,
    descriptor_version text NOT NULL CHECK (descriptor_version='acoustic-pitch-class-v1'),
    acoustic echograph.vector(7) NOT NULL,
    pitch echograph.vector(12),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
REVOKE ALL ON echograph.retrieval_vectors FROM PUBLIC;

-- Validate arrays before conversion; no NaN/infinity, arbitrary dimensions,
-- or zero-evidence placeholders. The authorized server also validates the
-- full descriptor (including coverage and abstention metadata).
CREATE FUNCTION echograph.valid_retrieval_values(p_values real[], p_dimension integer)
RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path=pg_catalog AS $$
    SELECT coalesce(
        array_ndims(p_values)=1 AND array_lower(p_values,1)=1
        AND cardinality(p_values)=p_dimension
        AND NOT EXISTS (SELECT FROM unnest(p_values) v WHERE v IS NULL OR NOT (v BETWEEN 0 AND 1)),
        false
    )
$$;
REVOKE ALL ON FUNCTION echograph.valid_retrieval_values(real[],integer) FROM PUBLIC;

CREATE FUNCTION echograph.index_retrieval_result(
    p_principal uuid, p_workspace uuid, p_recording uuid, p_job uuid,
    p_acoustic real[], p_pitch real[]
) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    target uuid;
    av echograph.vector;
    pv echograph.vector;
BEGIN
    IF NOT echograph.valid_retrieval_values(p_acoustic,7)
        OR p_acoustic[1]>p_acoustic[2] OR p_acoustic[3]>=0.95
        OR (p_pitch IS NOT NULL AND (
            NOT echograph.valid_retrieval_values(p_pitch,12)
            OR abs((SELECT sum(v::double precision) FROM unnest(p_pitch) v)-1)>0.000001
            OR (SELECT count(*) FROM unnest(p_pitch) v WHERE v>0)<2
        )) THEN
        RAISE EXCEPTION 'Invalid retrieval evidence' USING ERRCODE='22023';
    END IF;
    SELECT j.id INTO target
    FROM echograph.analysis_jobs j
    JOIN echograph.analysis_results a ON a.job_id=j.id
    JOIN echograph.workspace_memberships m
      ON m.workspace_id=j.workspace_id AND m.user_id=p_principal
    WHERE j.id=p_job AND j.workspace_id=p_workspace AND j.recording_id=p_recording
      AND j.status='succeeded' AND a.schema_version='analysis-result-v1'
      AND m.active AND m.role IN ('owner','editor','contributor')
    FOR SHARE OF j,a,m;
    IF NOT FOUND THEN
        RETURN false;
    END IF;
    av := p_acoustic::echograph.vector;
    pv := p_pitch::echograph.vector;
    INSERT INTO echograph.retrieval_vectors(job_id,descriptor_version,acoustic,pitch)
    VALUES (target,'acoustic-pitch-class-v1',av,pv)
    ON CONFLICT (job_id) DO NOTHING;
    -- Immutable and idempotent. A conflicting descriptor cannot replace a row.
    RETURN EXISTS (
        SELECT FROM echograph.retrieval_vectors v WHERE v.job_id=target
          AND v.acoustic::text=av::text
          AND v.pitch::text IS NOT DISTINCT FROM pv::text
    );
END $$;
REVOKE ALL ON FUNCTION echograph.index_retrieval_result(uuid,uuid,uuid,uuid,real[],real[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION echograph.index_retrieval_result(uuid,uuid,uuid,uuid,real[],real[])
    TO echograph_workspace_runtime;

CREATE FUNCTION echograph.search_retrieval_vectors(
    p_principal uuid, p_workspace uuid, p_component text,
    p_query real[], p_limit integer, p_exclude uuid
) RETURNS TABLE (
    recording_id uuid, job_id uuid, distance double precision
) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    q echograph.vector;
BEGIN
    IF p_limit IS NULL OR p_limit<1 OR p_limit>10
       OR p_component IS NULL OR p_component NOT IN ('acoustic','pitch_class') THEN
        RAISE EXCEPTION 'Invalid retrieval request' USING ERRCODE='22023';
    END IF;
    IF p_component='acoustic' THEN
        IF NOT echograph.valid_retrieval_values(p_query,7)
            OR p_query[1]>p_query[2] OR p_query[3]>=0.95 THEN
            RAISE EXCEPTION 'Invalid retrieval evidence' USING ERRCODE='22023';
        END IF;
    ELSE
        IF NOT echograph.valid_retrieval_values(p_query,12)
            OR abs((SELECT sum(v::double precision) FROM unnest(p_query) v)-1)>0.000001
            OR (SELECT count(*) FROM unnest(p_query) v WHERE v>0)<2 THEN
            RAISE EXCEPTION 'Invalid retrieval evidence' USING ERRCODE='22023';
        END IF;
    END IF;
    q := p_query::echograph.vector;
    -- Membership, workspace, result and status filtering precede exact
    -- ordering. The bounded workspace has at most ten recordings today.
    -- L1 / 7 = mean absolute acoustic distance; L1 / 2 = fixed-class
    -- total variation. Neither distance is a calibrated musical match score.
    RETURN QUERY
        SELECT j.recording_id, j.id,
            CASE WHEN p_component='acoustic'
                 THEN (v.acoustic OPERATOR(echograph.<+>) q)/7.0
                 ELSE least(1.0,(v.pitch OPERATOR(echograph.<+>) q)/2.0)
            END
        FROM echograph.retrieval_vectors v
        JOIN echograph.analysis_results a ON a.job_id=v.job_id
        JOIN echograph.analysis_jobs j ON j.id=a.job_id
        JOIN echograph.workspace_memberships m
          ON m.workspace_id=j.workspace_id AND m.user_id=p_principal
        WHERE j.workspace_id=p_workspace AND j.status='succeeded'
          AND a.schema_version='analysis-result-v1'
          AND v.descriptor_version='acoustic-pitch-class-v1'
          AND m.active AND m.role IN ('owner','editor','contributor','viewer')
          AND (p_exclude IS NULL OR j.recording_id<>p_exclude)
          AND (p_component='acoustic' OR v.pitch IS NOT NULL)
        ORDER BY 3,j.recording_id
        LIMIT p_limit;
END $$;
REVOKE ALL ON FUNCTION echograph.search_retrieval_vectors(uuid,uuid,text,real[],integer,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION echograph.search_retrieval_vectors(uuid,uuid,text,real[],integer,uuid)
    TO echograph_workspace_runtime;

COMMIT;
