-- ============================================================================
-- v1.2.1 -> v0.1 implementation contract fixes
-- Applied after schema_v1_2_1.sql. Keeps the original design traceable.
-- Date: 2026-10-25
-- ============================================================================

-- ---------------------------------------------------------------------------
-- 1. Enums: align M1's source values and chapter lifecycle
-- ---------------------------------------------------------------------------
ALTER TYPE delta_source ADD VALUE IF NOT EXISTS 'custom_input';
ALTER TYPE delta_source ADD VALUE IF NOT EXISTS 'review_fix';
ALTER TYPE delta_source ADD VALUE IF NOT EXISTS 'rollback';
ALTER TYPE chapter_status ADD VALUE IF NOT EXISTS 'ready_to_render';

CREATE TYPE presentation_requirement AS ENUM ('must_enact', 'may_mention', 'offstage');
CREATE TYPE presentation_state AS ENUM ('pending', 'assigned', 'offstage');

-- ---------------------------------------------------------------------------
-- 2. Branch lineage: rollback creates a new branch; replay can target history
-- ---------------------------------------------------------------------------
CREATE TABLE narrative_branches (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    branch_no           INTEGER NOT NULL,
    parent_branch_id    UUID REFERENCES narrative_branches(id) ON DELETE SET NULL,
    fork_state_version  BIGINT NOT NULL,
    reason              TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, branch_no)
);
CREATE INDEX idx_branches_project ON narrative_branches (project_id, branch_no);

-- ---------------------------------------------------------------------------
-- 3. Project / plan pointers
-- ---------------------------------------------------------------------------
ALTER TABLE projects ADD COLUMN archived_at TIMESTAMPTZ;
ALTER TABLE projects ADD COLUMN current_plan_version_id UUID;

ALTER TABLE plan_versions ADD COLUMN is_current BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE plan_versions ADD CONSTRAINT uq_plan_project_id UNIQUE (project_id, id);
CREATE UNIQUE INDEX uq_plan_current ON plan_versions (project_id) WHERE is_current;

ALTER TABLE goals   ADD COLUMN plan_version_id UUID;
ALTER TABLE chapters ADD COLUMN plan_version_id UUID;
ALTER TABLE scenes  ADD COLUMN plan_version_id UUID;
ALTER TABLE beats   ADD COLUMN plan_version_id UUID;
ALTER TABLE chapters ADD COLUMN goal_reached_at TIMESTAMPTZ;

ALTER TABLE goals    ADD CONSTRAINT fk_goal_plan    FOREIGN KEY (project_id, plan_version_id) REFERENCES plan_versions (project_id, id) ON DELETE SET NULL (plan_version_id);
ALTER TABLE chapters ADD CONSTRAINT fk_chapter_plan FOREIGN KEY (project_id, plan_version_id) REFERENCES plan_versions (project_id, id) ON DELETE SET NULL (plan_version_id);
ALTER TABLE scenes   ADD CONSTRAINT fk_scene_plan   FOREIGN KEY (project_id, plan_version_id) REFERENCES plan_versions (project_id, id) ON DELETE SET NULL (plan_version_id);
ALTER TABLE beats    ADD CONSTRAINT fk_beat_plan    FOREIGN KEY (project_id, plan_version_id) REFERENCES plan_versions (project_id, id) ON DELETE SET NULL (plan_version_id);

ALTER TABLE projects
    ADD CONSTRAINT fk_project_plan FOREIGN KEY (current_plan_version_id)
    REFERENCES plan_versions (id) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE state_snapshots ADD COLUMN plan_version_id UUID;
ALTER TABLE state_snapshots
    ADD CONSTRAINT fk_snapshot_plan FOREIGN KEY (plan_version_id)
    REFERENCES plan_versions (id) ON DELETE SET NULL;

-- ---------------------------------------------------------------------------
-- 4. Runtime state fields used by M1 Projector
-- ---------------------------------------------------------------------------
ALTER TABLE characters
    ADD COLUMN current_goal TEXT,
    ADD COLUMN emotion VARCHAR(30),
    ADD COLUMN power_state JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE character_relationships
    ADD COLUMN trust SMALLINT NOT NULL DEFAULT 0 CHECK (trust BETWEEN -100 AND 100),
    ADD COLUMN stance VARCHAR(30),
    ADD COLUMN secrets JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE truth_fragments
    ADD COLUMN revealed_level SMALLINT NOT NULL DEFAULT 0
    CHECK (revealed_level BETWEEN 0 AND 2);

ALTER TABLE goals
    ADD COLUMN progress NUMERIC(5,2) NOT NULL DEFAULT 0
    CHECK (progress BETWEEN 0 AND 100);

-- ---------------------------------------------------------------------------
-- 5. Delta log: actor, payload hash, presentation state
-- ---------------------------------------------------------------------------
ALTER TABLE state_deltas
    ADD COLUMN actor_user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    ADD COLUMN payload_hash VARCHAR(64);

ALTER TABLE delta_items
    ADD COLUMN presentation_requirement presentation_requirement NOT NULL DEFAULT 'must_enact',
    ADD COLUMN presentation_state presentation_state NOT NULL DEFAULT 'pending';

ALTER TABLE delta_items ADD CONSTRAINT uq_delta_item_project_id UNIQUE (project_id, id);
ALTER TABLE delta_items ADD CONSTRAINT chk_offstage_state
    CHECK (presentation_requirement <> 'offstage' OR presentation_state = 'offstage');

CREATE INDEX idx_delta_items_pending
    ON delta_items (project_id, presentation_state)
    WHERE presentation_requirement = 'must_enact';

-- ---------------------------------------------------------------------------
-- 6. Presentation: project/chapter columns + composite integrity
-- ---------------------------------------------------------------------------
ALTER TABLE beat_delta_items ADD COLUMN project_id UUID;
ALTER TABLE beat_delta_items ADD COLUMN chapter_id UUID;
UPDATE beat_delta_items bdi
SET project_id = b.project_id,
    chapter_id = b.chapter_id
FROM beats b
WHERE b.id = bdi.beat_id;
ALTER TABLE beat_delta_items ALTER COLUMN project_id SET NOT NULL;
ALTER TABLE beat_delta_items ALTER COLUMN chapter_id SET NOT NULL;

ALTER TABLE beat_delta_items
    ADD CONSTRAINT fk_bdi_beat FOREIGN KEY (project_id, beat_id)
        REFERENCES beats (project_id, id) ON DELETE CASCADE,
    ADD CONSTRAINT fk_bdi_chapter FOREIGN KEY (project_id, chapter_id)
        REFERENCES chapters (project_id, id) ON DELETE CASCADE,
    ADD CONSTRAINT fk_bdi_delta_item FOREIGN KEY (project_id, delta_item_id)
        REFERENCES delta_items (project_id, id) ON DELETE CASCADE;

-- ---------------------------------------------------------------------------
-- 7. Sessions / options / deltas: composite project integrity
-- ---------------------------------------------------------------------------
ALTER TABLE director_sessions ADD CONSTRAINT uq_session_project_id UNIQUE (project_id, id);
ALTER TABLE director_turns ADD COLUMN project_id UUID;
UPDATE director_turns dt
SET project_id = ds.project_id
FROM director_sessions ds
WHERE ds.id = dt.session_id;
ALTER TABLE director_turns ALTER COLUMN project_id SET NOT NULL;
ALTER TABLE director_turns
    ADD CONSTRAINT fk_turn_session_project FOREIGN KEY (project_id, session_id)
        REFERENCES director_sessions (project_id, id) ON DELETE CASCADE,
    ADD CONSTRAINT uq_turn_project_id UNIQUE (project_id, id);

ALTER TABLE state_deltas ADD CONSTRAINT uq_delta_project_id UNIQUE (project_id, id);
ALTER TABLE state_deltas
    ADD CONSTRAINT fk_delta_session_project FOREIGN KEY (project_id, session_id)
        REFERENCES director_sessions (project_id, id) ON DELETE SET NULL (session_id);

ALTER TABLE choice_options
    ADD CONSTRAINT fk_option_session_project FOREIGN KEY (project_id, session_id)
        REFERENCES director_sessions (project_id, id) ON DELETE CASCADE,
    ADD CONSTRAINT fk_option_turn_project FOREIGN KEY (project_id, turn_id)
        REFERENCES director_turns (project_id, id) ON DELETE SET NULL (turn_id),
    ADD CONSTRAINT fk_option_delta_project FOREIGN KEY (project_id, state_delta_id)
        REFERENCES state_deltas (project_id, id) ON DELETE SET NULL (state_delta_id);

-- ---------------------------------------------------------------------------
-- 8. Render / review lineage
-- ---------------------------------------------------------------------------
ALTER TABLE chapter_versions ADD COLUMN plan_version_id UUID;
ALTER TABLE chapter_versions ALTER COLUMN state_version SET NOT NULL;
ALTER TABLE chapter_versions ADD CONSTRAINT uq_version_project_id UNIQUE (project_id, id);
ALTER TABLE chapter_versions
    ADD CONSTRAINT fk_version_plan FOREIGN KEY (plan_version_id)
    REFERENCES plan_versions (id) ON DELETE SET NULL;

ALTER TABLE beat_render_runs ADD COLUMN chapter_version_id UUID;
ALTER TABLE beat_render_runs
    ADD CONSTRAINT fk_run_version FOREIGN KEY (project_id, chapter_version_id)
    REFERENCES chapter_versions (project_id, id) ON DELETE CASCADE;
CREATE UNIQUE INDEX uq_beat_run_version_current
    ON beat_render_runs (chapter_version_id, beat_id) WHERE is_current;

ALTER TABLE review_reports ADD COLUMN project_id UUID;
ALTER TABLE review_reports ADD COLUMN state_version BIGINT NOT NULL DEFAULT 0;
UPDATE review_reports r
SET project_id = cv.project_id
FROM chapter_versions cv
WHERE cv.id = r.chapter_version_id;
ALTER TABLE review_reports ALTER COLUMN project_id SET NOT NULL;
ALTER TABLE review_reports ADD CONSTRAINT uq_review_project_id UNIQUE (project_id, id);
ALTER TABLE review_reports
    ADD CONSTRAINT fk_review_chapter_project FOREIGN KEY (project_id, chapter_id)
        REFERENCES chapters (project_id, id) ON DELETE CASCADE,
    ADD CONSTRAINT fk_review_version_project FOREIGN KEY (project_id, chapter_version_id)
        REFERENCES chapter_versions (project_id, id) ON DELETE RESTRICT;
CREATE UNIQUE INDEX uq_review_version_round ON review_reports (chapter_version_id, round);

ALTER TABLE review_issues ADD COLUMN project_id UUID;
ALTER TABLE review_issues ADD COLUMN chapter_id UUID;
UPDATE review_issues i
SET project_id = r.project_id,
    chapter_id = r.chapter_id
FROM review_reports r
WHERE r.id = i.report_id;
ALTER TABLE review_issues ALTER COLUMN project_id SET NOT NULL;
ALTER TABLE review_issues ALTER COLUMN chapter_id SET NOT NULL;
ALTER TABLE review_issues
    ADD CONSTRAINT fk_issue_report_project FOREIGN KEY (project_id, report_id)
        REFERENCES review_reports (project_id, id) ON DELETE CASCADE,
    ADD CONSTRAINT fk_issue_beat_project FOREIGN KEY (project_id, beat_id)
        REFERENCES beats (project_id, id) ON DELETE SET NULL (beat_id),
    ADD CONSTRAINT fk_issue_chapter_project FOREIGN KEY (project_id, chapter_id)
        REFERENCES chapters (project_id, id) ON DELETE CASCADE;

ALTER TABLE rollback_records
    ADD COLUMN source_branch_no INTEGER,
    ADD COLUMN target_branch_no INTEGER,
    ADD COLUMN rollback_delta_id UUID REFERENCES state_deltas(id) ON DELETE SET NULL;

-- ---------------------------------------------------------------------------
-- 9. Idempotency / cost / task lineage
-- ---------------------------------------------------------------------------
ALTER TABLE usage_records
    ADD COLUMN idempotency_key VARCHAR(120),
    ADD COLUMN render_job_id UUID,
    ADD COLUMN attempt SMALLINT NOT NULL DEFAULT 0;
CREATE UNIQUE INDEX uq_usage_idempotency
    ON usage_records (idempotency_key) WHERE idempotency_key IS NOT NULL;
ALTER TABLE usage_records
    ADD CONSTRAINT fk_usage_render_job FOREIGN KEY (render_job_id)
    REFERENCES render_jobs (id) ON DELETE SET NULL;

CREATE UNIQUE INDEX uq_render_jobs_active_chapter
    ON render_jobs (chapter_id)
    WHERE status IN ('queued', 'running') AND beat_id IS NULL;
CREATE UNIQUE INDEX uq_render_jobs_active_beat
    ON render_jobs (beat_id)
    WHERE status IN ('queued', 'running') AND beat_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 10. Bible current version FK
-- ---------------------------------------------------------------------------
ALTER TABLE world_bible_versions
    ADD CONSTRAINT fk_bible_version_project UNIQUE (project_id, version);
ALTER TABLE world_bibles
    ADD CONSTRAINT fk_bible_current_version
    FOREIGN KEY (project_id, current_version)
    REFERENCES world_bible_versions (project_id, version)
    DEFERRABLE INITIALLY DEFERRED;

-- ---------------------------------------------------------------------------
-- 11. Analytics append-only
-- ---------------------------------------------------------------------------
CREATE TRIGGER trg_guard_analytics
    BEFORE UPDATE OR DELETE ON analytics_events
    FOR EACH ROW EXECUTE FUNCTION guard_append_only();
