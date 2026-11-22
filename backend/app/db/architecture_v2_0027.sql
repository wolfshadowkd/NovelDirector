-- ============================================================================
-- Architecture v2（对应《AI 商业网文共创平台：核心架构与完整工作流设计方案》）
--
-- 本迁移只做加法：新增对象全部独立建表，不改写既有表的数据。已有列只在
-- 必要处补指针（story_bibles / projects.bible_version / foreshadows 扩展列）。
--
-- 权威归属（与 docs/schema-v2.sql 文末章节一致）：
--   Kernel         projects.kernel + project_snapshots(kind='kernel')
--   Bible          story_bibles.document（一级文档，可版本化）
--   Genesis        projects.genesis（冻结，不可覆盖）
--   Planning       plan_versions + project_snapshots(kind='planning')
--   Contract       world_bibles.rules（判定器条款）+ world_bibles.contract（作者文档）
--   Canon 事实      state_deltas + delta_items（append-only）
--   Canon 语义      canon_events（引用 delta，不独立造事实）
--   World State    state_snapshots / state_view（投影）
--   Narrative      narrative_state_entries（派生信号，永不阻断）
--   Foreshadow     foreshadows + foreshadow_events（证据链）
--   Provenance     dependency_edges（派生索引）
--   Unknown        unknown_items（派生索引）
-- ============================================================================

-- ----------------------------------------------------------------------------
-- 1. Story Bible：一级文档
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS story_bibles (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version         INTEGER NOT NULL,
    document        JSONB NOT NULL,                        -- Bible 全量文档（含 world/characters/.../unresolved_items）
    status          VARCHAR(16) NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft','confirmed','superseded')),
    change_reason   TEXT,
    source          VARCHAR(20) NOT NULL DEFAULT 'ai_inferred',
    created_by      UUID REFERENCES users(id),
    confirmed_at    TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, version),
    UNIQUE (project_id, id)
);
CREATE INDEX IF NOT EXISTS idx_story_bibles_current
    ON story_bibles (project_id, version DESC);

ALTER TABLE projects ADD COLUMN IF NOT EXISTS bible_version INTEGER NOT NULL DEFAULT 0;
-- 0 = 尚未确认；>0 = 已确认且对应 story_bibles.version

-- ----------------------------------------------------------------------------
-- 2. Canon Events：已提交剧情的语义层（事实仍是 delta 日志）
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS canon_events (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    branch_no           INTEGER NOT NULL DEFAULT 1,
    loop_iteration      INTEGER NOT NULL DEFAULT 1,
    chapter_no          INTEGER NOT NULL,
    chapter_id          UUID,
    scene_id            UUID,
    event_type          VARCHAR(40) NOT NULL DEFAULT 'character_action',
    description         TEXT NOT NULL,
    participants        JSONB NOT NULL DEFAULT '[]'::jsonb,  -- [{entity_id, role}]
    location_id         UUID,
    cause_event_ids     JSONB NOT NULL DEFAULT '[]'::jsonb,
    source_plan_node_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    delta_item_ids      JSONB NOT NULL DEFAULT '[]'::jsonb,
    knowledge_changes   JSONB NOT NULL DEFAULT '[]'::jsonb,  -- [{character_id, change_type, content_ref, certainty}]
    story_time          VARCHAR(100),
    story_time_sort     BIGINT,
    status              VARCHAR(16) NOT NULL DEFAULT 'proposed'
                        CHECK (status IN ('proposed','committed','superseded')),
    committed_at        TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, id)
);
CREATE INDEX IF NOT EXISTS idx_canon_events_timeline
    ON canon_events (project_id, branch_no, loop_iteration, story_time_sort, chapter_no);

-- ----------------------------------------------------------------------------
-- 3. Delta Draft：提交前的结构化草案
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS delta_drafts (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id              UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id              UUID,
    chapter_version         INTEGER NOT NULL DEFAULT 1,
    branch_no               INTEGER NOT NULL DEFAULT 1,
    loop_iteration          INTEGER NOT NULL DEFAULT 1,
    expected_state_version  BIGINT NOT NULL,                -- 乐观锁：草案基于哪个状态版本
    status                  VARCHAR(16) NOT NULL DEFAULT 'draft'
                            CHECK (status IN ('draft','approved','rejected','committed','superseded')),
    source_spec_id          UUID,                           -- chapter_specs.id
    committed_delta_id      UUID REFERENCES state_deltas(id) ON DELETE SET NULL,
    unresolved_changes      JSONB NOT NULL DEFAULT '[]'::jsonb,
    validation_run_id       UUID,
    idempotency_key         VARCHAR(80),
    created_by              UUID REFERENCES users(id),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, id),
    UNIQUE (project_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_delta_drafts_chapter
    ON delta_drafts (project_id, chapter_id, status);

CREATE TABLE IF NOT EXISTS delta_draft_items (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    draft_id            UUID NOT NULL REFERENCES delta_drafts(id) ON DELETE CASCADE,
    seq                 SMALLINT NOT NULL,
    subject_entity_id   UUID,
    subject_entity_type VARCHAR(30),
    state_domain        VARCHAR(30) NOT NULL,
    state_path          VARCHAR(160) NOT NULL,
    operation           VARCHAR(20) NOT NULL,
    before_value        JSONB,                              -- 由投影器回填，模型不得提供
    after_value         JSONB,
    cause_description   TEXT,
    source_scene_ref    VARCHAR(80),
    source_beat_ref     VARCHAR(80),
    must_present        BOOLEAN NOT NULL DEFAULT TRUE,
    status              VARCHAR(16) NOT NULL DEFAULT 'proposed'
                        CHECK (status IN ('proposed','approved','rejected')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (draft_id, seq),
    UNIQUE (project_id, id)
);
CREATE INDEX IF NOT EXISTS idx_delta_draft_items_draft
    ON delta_draft_items (draft_id, seq);

-- ----------------------------------------------------------------------------
-- 4. Chapter Spec：渲染的唯一输入契约
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chapter_specs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id      UUID NOT NULL,
    version         INTEGER NOT NULL DEFAULT 1,
    direction       JSONB NOT NULL DEFAULT '{}'::jsonb,     -- 章节方向（目标/冲突/转折/钩子）
    scenes          JSONB NOT NULL DEFAULT '[]'::jsonb,     -- [{scene_key, seq, goal, conflict, outcome, beats[]}]
    status          VARCHAR(16) NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft','approved','superseded')),
    compiled_from   JSONB NOT NULL DEFAULT '{}'::jsonb,     -- {bible_version, contract_version, plan_version, plan_node_ids}
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, chapter_id, version),
    UNIQUE (project_id, id)
);

-- ----------------------------------------------------------------------------
-- 5. Validation Engine
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS validation_runs (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    target_object_type  VARCHAR(30) NOT NULL,               -- chapter_spec / chapter / delta_draft / canon_event
    target_object_id    UUID,
    target_version      INTEGER NOT NULL DEFAULT 1,
    overall_status      VARCHAR(16) NOT NULL DEFAULT 'pass'
                        CHECK (overall_status IN ('pass','warning','blocked')),
    checks              JSONB NOT NULL DEFAULT '[]'::jsonb,
    issues              JSONB NOT NULL DEFAULT '[]'::jsonb,
    delta_consistency   JSONB NOT NULL DEFAULT '{}'::jsonb,
    planning_staleness  JSONB NOT NULL DEFAULT '[]'::jsonb,
    blocking_issue_ids  JSONB NOT NULL DEFAULT '[]'::jsonb, -- 由代码计算，模型无权写
    engine              VARCHAR(24) NOT NULL DEFAULT 'deterministic',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_validation_target
    ON validation_runs (project_id, target_object_type, target_object_id, created_at DESC);

-- ----------------------------------------------------------------------------
-- 6. Provenance：依赖边（派生索引）
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dependency_edges (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_object_type  VARCHAR(30) NOT NULL,
    source_object_id    UUID,
    source_version      INTEGER NOT NULL DEFAULT 1,
    target_object_type  VARCHAR(30) NOT NULL,
    target_object_id    UUID,
    target_version      INTEGER NOT NULL DEFAULT 1,
    dependency_type     VARCHAR(12) NOT NULL DEFAULT 'hard'
                        CHECK (dependency_type IN ('hard','soft','reference')),
    validity_status     VARCHAR(16) NOT NULL DEFAULT 'valid'
                        CHECK (validity_status IN ('valid','stale','invalidated','superseded')),
    reason              TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, source_object_type, source_object_id,
            target_object_type, target_object_id)
);
CREATE INDEX IF NOT EXISTS idx_dependency_target
    ON dependency_edges (project_id, target_object_type, target_object_id, validity_status);

-- ----------------------------------------------------------------------------
-- 7. Unknown Registry：未决信息派生索引
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS unknown_items (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id              UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    source_object_type      VARCHAR(30) NOT NULL,
    source_object_id        UUID,
    source_version          INTEGER NOT NULL DEFAULT 1,
    field_path              VARCHAR(200),
    question                TEXT NOT NULL,
    impact_scope            JSONB NOT NULL DEFAULT '[]'::jsonb,
    decision_priority       VARCHAR(10) NOT NULL DEFAULT 'normal'
                            CHECK (decision_priority IN ('high','normal','low')),
    resolution_status       VARCHAR(12) NOT NULL DEFAULT 'open'
                            CHECK (resolution_status IN ('open','resolved','deferred','rejected')),
    resolved_by_object_id   UUID,
    last_checked_version    INTEGER NOT NULL DEFAULT 0,
    dedupe_key              VARCHAR(220) NOT NULL,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, dedupe_key)
);
CREATE INDEX IF NOT EXISTS idx_unknown_open
    ON unknown_items (project_id, resolution_status, decision_priority);

-- ----------------------------------------------------------------------------
-- 8. Foreshadow：证据链 + 规划期 planned 状态
-- ----------------------------------------------------------------------------
ALTER TABLE foreshadows ADD COLUMN IF NOT EXISTS foreshadow_type VARCHAR(30) NOT NULL DEFAULT 'mystery_clue';
ALTER TABLE foreshadows ADD COLUMN IF NOT EXISTS scope VARCHAR(12) NOT NULL DEFAULT 'book';
ALTER TABLE foreshadows ADD COLUMN IF NOT EXISTS target_window JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE foreshadows ADD COLUMN IF NOT EXISTS source_refs JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE foreshadows ADD COLUMN IF NOT EXISTS related_milestone_ids JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE foreshadows ADD COLUMN IF NOT EXISTS lifecycle_version INTEGER NOT NULL DEFAULT 1;

CREATE TABLE IF NOT EXISTS foreshadow_events (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    foreshadow_id   UUID NOT NULL REFERENCES foreshadows(id) ON DELETE CASCADE,
    event_type      VARCHAR(16) NOT NULL
                    CHECK (event_type IN ('setup','reinforce','misdirect','reveal','payoff','abandon')),
    chapter_id      UUID,
    canon_event_id  UUID REFERENCES canon_events(id) ON DELETE SET NULL,
    evidence_ref    TEXT,
    description     TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_foreshadow_events
    ON foreshadow_events (project_id, foreshadow_id, created_at);

-- ----------------------------------------------------------------------------
-- 9. Canon Commit：一次正式提交的完整证据
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS canon_commits (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id              UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id              UUID,
    chapter_version         INTEGER NOT NULL DEFAULT 1,
    branch_no               INTEGER NOT NULL DEFAULT 1,
    loop_iteration          INTEGER NOT NULL DEFAULT 1,
    expected_state_version  BIGINT NOT NULL,
    resulting_state_version BIGINT NOT NULL,
    draft_id                UUID REFERENCES delta_drafts(id) ON DELETE SET NULL,
    delta_id                UUID REFERENCES state_deltas(id) ON DELETE SET NULL,
    canon_event_ids         JSONB NOT NULL DEFAULT '[]'::jsonb,
    validation_run_id       UUID REFERENCES validation_runs(id) ON DELETE SET NULL,
    idempotency_key         VARCHAR(80),
    committed_by            UUID REFERENCES users(id),
    committed_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, idempotency_key)
);

-- ----------------------------------------------------------------------------
-- 10. 叙事信号：复用既有 narrative_state_entries（表已存在，此前无代码引用）
--     只补一个便于按项目取最新信号的索引。
-- ----------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_nse_latest
    ON narrative_state_entries (project_id, kind, computed_at DESC);
