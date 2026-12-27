-- Repeatable migration: upgrade projects.embedding and project_suggestions.embedding
-- from VECTOR(128) to VECTOR(384), clear incompatible 128-dimensional vectors,
-- and rebuild HNSW cosine similarity indexes.

BEGIN;

DO $$
DECLARE
    projects_emb_type TEXT;
    suggestions_emb_type TEXT;
BEGIN
    SELECT format_type(a.atttypid, a.atttypmod)
    INTO projects_emb_type
    FROM pg_attribute a
    JOIN pg_class c ON a.attrelid = c.oid
    JOIN pg_namespace n ON c.relnamespace = n.oid
    WHERE c.relname = 'projects'
      AND a.attname = 'embedding'
      AND a.attnum > 0
      AND NOT a.attisdropped
      AND n.nspname = current_schema();

    IF projects_emb_type IS NOT NULL AND projects_emb_type <> 'vector(384)' THEN
        DROP INDEX IF EXISTS project_embedding_idx;
        UPDATE projects SET embedding = NULL WHERE embedding IS NOT NULL;
        ALTER TABLE projects
            ALTER COLUMN embedding TYPE VECTOR(384)
            USING NULL::VECTOR(384);
    END IF;

    SELECT format_type(a.atttypid, a.atttypmod)
    INTO suggestions_emb_type
    FROM pg_attribute a
    JOIN pg_class c ON a.attrelid = c.oid
    JOIN pg_namespace n ON c.relnamespace = n.oid
    WHERE c.relname = 'project_suggestions'
      AND a.attname = 'embedding'
      AND a.attnum > 0
      AND NOT a.attisdropped
      AND n.nspname = current_schema();

    IF suggestions_emb_type IS NOT NULL AND suggestions_emb_type <> 'vector(384)' THEN
        DROP INDEX IF EXISTS project_suggestions_embedding_idx;
        UPDATE project_suggestions SET embedding = NULL WHERE embedding IS NOT NULL;
        ALTER TABLE project_suggestions
            ALTER COLUMN embedding TYPE VECTOR(384)
            USING NULL::VECTOR(384);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS project_embedding_idx
    ON projects USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS project_suggestions_embedding_idx
    ON project_suggestions USING hnsw (embedding vector_cosine_ops)
    WHERE (status = 'pending');

COMMIT;
