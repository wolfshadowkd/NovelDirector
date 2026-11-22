-- 0032: 文档信封、双版本指针与AI修订预览表
CREATE TABLE IF NOT EXISTS project_document_versions (
    id BIGSERIAL PRIMARY KEY,
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    doc_type VARCHAR(40) NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    lifecycle_status VARCHAR(20) NOT NULL DEFAULT 'draft' CHECK (lifecycle_status IN ('draft', 'confirmed', 'outdated')),
    data JSONB NOT NULL DEFAULT '{}'::jsonb,
    field_sources JSONB NOT NULL DEFAULT '{}'::jsonb,
    dependencies JSONB NOT NULL DEFAULT '{}'::jsonb,
    outdated_reason TEXT,
    audit_cache JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_proj_doc_version UNIQUE (project_id, doc_type, version)
);

CREATE INDEX IF NOT EXISTS idx_proj_doc_versions_lookup 
ON project_document_versions (project_id, doc_type, version);

CREATE TABLE IF NOT EXISTS project_doc_pointers (
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    doc_type VARCHAR(40) NOT NULL,
    confirmed_version INTEGER,
    working_version INTEGER NOT NULL DEFAULT 1,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (project_id, doc_type)
);

CREATE TABLE IF NOT EXISTS revision_previews (
    preview_id VARCHAR(64) PRIMARY KEY,
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    doc_type VARCHAR(40) NOT NULL,
    base_working_version INTEGER NOT NULL,
    base_content_hash VARCHAR(64) NOT NULL,
    target_field_path VARCHAR(255) NOT NULL,
    proposed_value JSONB,
    revision_note TEXT,
    cascade_suggestions JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rev_previews_proj_doc 
ON revision_previews (project_id, doc_type);
