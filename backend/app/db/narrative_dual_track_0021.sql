-- 0021: 叙事双轨制与工作态沙盒（Narrative Dual-Track & Working State Sandbox）
--
-- 1. 跨章节剧情弧（Narrative Arcs）：全书骨架与长期兑现承诺
-- 2. 章节创作工作态会话（Chapter Working Session）：沙盒隔离未定稿状态
-- 3. 工作态状态变化记录（Chapter Working Deltas）：定稿前草案，放弃不留痕
-- 4. 节拍戏剧计划（Beat Plans）：戏剧目标、情绪、信息差、潜台词与禁透露项
-- 5. 选项表增强（Choice Options）：增加 dramatic_intent 字段，解耦意图与事实

-- ---------------------------------------------------------------------------
-- 1. narrative_arcs
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS narrative_arcs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    volume_no INT NOT NULL DEFAULT 1,
    name VARCHAR(100) NOT NULL,
    arc_type VARCHAR(30) NOT NULL DEFAULT 'main_plot',
    status VARCHAR(30) NOT NULL DEFAULT 'open',
    target_chapters INT[] DEFAULT '{}',
    core_promise TEXT NOT NULL DEFAULT '',
    milestones JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_narrative_arcs_project FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_narrative_arcs_project
    ON narrative_arcs (project_id, volume_no);

-- ---------------------------------------------------------------------------
-- 2. chapter_working_sessions
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chapter_working_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id UUID NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    base_canonical_version INT NOT NULL DEFAULT 0,
    working_version INT NOT NULL DEFAULT 0,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    session_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_chapter_working_sessions_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters(project_id, id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_working_sessions_active
    ON chapter_working_sessions (project_id, chapter_id)
    WHERE is_active;

-- ---------------------------------------------------------------------------
-- 3. chapter_working_deltas
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chapter_working_deltas (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    working_session_id UUID NOT NULL REFERENCES chapter_working_sessions(id) ON DELETE CASCADE,
    seq INT NOT NULL,
    beat_no INT,
    source_option_id UUID,
    delta_draft JSONB NOT NULL DEFAULT '{}'::jsonb,
    dramatic_intent JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_working_deltas_seq UNIQUE (working_session_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_working_deltas_session
    ON chapter_working_deltas (working_session_id, seq);

-- ---------------------------------------------------------------------------
-- 4. beat_plans
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS beat_plans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id UUID NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    seq INT NOT NULL,
    beat_type VARCHAR(30) NOT NULL DEFAULT 'plot',
    dramatic_goal TEXT NOT NULL DEFAULT '',
    emotional_shift TEXT NOT NULL DEFAULT '',
    information_gap TEXT NOT NULL DEFAULT '',
    dialogue_subtext TEXT NOT NULL DEFAULT '',
    forbidden_reveals TEXT[] NOT NULL DEFAULT '{}',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_beat_plans_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters(project_id, id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_beat_plans_chapter
    ON beat_plans (project_id, chapter_id, seq);

-- ---------------------------------------------------------------------------
-- 5. choice_options: dramatic_intent
-- ---------------------------------------------------------------------------
ALTER TABLE choice_options
    ADD COLUMN IF NOT EXISTS dramatic_intent JSONB NOT NULL DEFAULT '{}'::jsonb;

