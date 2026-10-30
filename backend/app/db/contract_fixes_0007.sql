-- 0007: bookshelf (PRD v1.3 §15.4) + resumable onboarding wizard (§15.3).
-- Mirrors docs/002_to_v1.3.sql; the extra index supports the shelf's
-- "sort by last edited" default, which would otherwise seq-scan per user.

ALTER TABLE projects ADD COLUMN IF NOT EXISTS setup_state JSONB NOT NULL DEFAULT '{}'::jsonb;

CREATE INDEX IF NOT EXISTS idx_projects_user_updated
    ON projects (user_id, updated_at DESC);
