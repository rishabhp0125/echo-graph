-- Apply after 001 and 002 as trusted schema owner. No provider resources,
-- storage bucket, or public access are provisioned by this migration.
BEGIN;

CREATE TABLE echograph.recordings (
    id uuid PRIMARY KEY,
    workspace_id uuid NOT NULL REFERENCES echograph.workspaces(id) ON DELETE RESTRICT,
    uploader_id uuid NOT NULL,
    object_key uuid NOT NULL UNIQUE,
    filename varchar(160) NOT NULL CHECK (char_length(btrim(filename)) > 0),
    title varchar(120) NOT NULL CHECK (char_length(btrim(title)) > 0),
    content_type varchar(100) NOT NULL CHECK (content_type IN ('audio/wav', 'audio/x-wav', 'audio/wave')),
    rights_attested boolean NOT NULL CHECK (rights_attested IS TRUE),
    size_bytes integer NOT NULL CHECK (size_bytes > 0 AND size_bytes <= 20971520),
    sha256_hex varchar(64) NOT NULL CHECK (sha256_hex ~ '^[0-9a-f]{64}$'),
    duration_seconds double precision NOT NULL CHECK (duration_seconds > 0 AND duration_seconds <= 300),
    sample_rate integer NOT NULL CHECK (sample_rate BETWEEN 8000 AND 48000),
    channels integer NOT NULL CHECK (channels BETWEEN 1 AND 2),
    codec text NOT NULL CHECK (codec IN ('pcm_s16le', 'pcm_s24le', 'pcm_s32le', 'pcm_u8', 'pcm_f32le')),
    format text NOT NULL CHECK (format = 'wav'),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (workspace_id, sha256_hex)
);

CREATE INDEX recordings_workspace_created ON echograph.recordings (workspace_id, created_at, id);

REVOKE ALL ON echograph.recordings FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON echograph.recordings FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON echograph.recordings FROM authenticated;
    END IF;
END;
$$;

-- Backend role can register immutable metadata and read only columns needed
-- by the authorized list/quota/dedup operations. No object key/uploader read,
-- UPDATE, DELETE, table ownership, or client grants in this scoped slice.
GRANT SELECT (id, workspace_id, filename, title, content_type, size_bytes,
              sha256_hex, duration_seconds, sample_rate, channels, codec, format, created_at),
      INSERT (id, workspace_id, uploader_id, object_key, filename, title, content_type,
              rights_attested, size_bytes, sha256_hex, duration_seconds,
              sample_rate, channels, codec, format)
    ON echograph.recordings TO echograph_workspace_runtime;

COMMIT;
