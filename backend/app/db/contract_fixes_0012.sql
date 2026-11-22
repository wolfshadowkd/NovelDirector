-- 0012: NarrativeOS v3.2 P0 骨架。
--
-- 这一次迁移只放「一旦在 schema 层错了，后面全是历史数据迁移」的四件事：
--
--   1. narrative_contracts —— 契约从 Bible 里独立出来，带版本、四档强度、
--      确认状态和生效区间。只有 confirmed 参与闸门（模型产物默认 draft）。
--   2. runtime_baselines   —— 运行时容器 T=0 基线：初始 World State +
--      初始 Narrative State + 初始化依据 + 校验和 + 归约器版本，写入后冻结。
--   3. gate_waivers        —— 豁免是一等制品（规则/范围/理由/批准人/过期），
--      必须能出现在定稿记录里，而不是一个布尔开关。
--   4. state_deltas 的 event_kind / correction_of —— 区分「世界事实」与
--      「更正事件」；章节改文不再混进来（改文只产生新 Chapter Version）。
--
-- 另外补两张最小表：chapter_finalizations（定稿记录 + 版本向量 + 豁免快照）
-- 与 outbox_events（事务内写、事务后消费，避免「库提交成功但通知丢了」）。
--
-- 幂等：全部 IF NOT EXISTS / DO 块，重复执行不报错。

-- ---------------------------------------------------------------------------
-- 1. 契约
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS narrative_contracts (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id            UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version               INTEGER NOT NULL CHECK (version >= 1),
    status                VARCHAR(16) NOT NULL DEFAULT 'draft'
                          CHECK (status IN ('draft', 'confirmed', 'archived')),
    source                VARCHAR(16) NOT NULL DEFAULT 'model'
                          CHECK (source IN ('system', 'author', 'model')),
    clauses               JSONB NOT NULL DEFAULT '[]'::jsonb,
    validation            JSONB NOT NULL DEFAULT '{}'::jsonb,
    effective_from_chapter INTEGER NOT NULL DEFAULT 1,
    effective_to_chapter   INTEGER,
    created_by            UUID REFERENCES users(id) ON DELETE SET NULL,
    confirmed_by          UUID REFERENCES users(id) ON DELETE SET NULL,
    confirmed_at          TIMESTAMPTZ,
    archived_at           TIMESTAMPTZ,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, version),
    CONSTRAINT contract_effective_range_chk CHECK (
        effective_to_chapter IS NULL OR effective_to_chapter > effective_from_chapter
    )
);
CREATE INDEX IF NOT EXISTS idx_contracts_active
    ON narrative_contracts (project_id, version DESC)
    WHERE status = 'confirmed';

COMMENT ON COLUMN narrative_contracts.clauses IS
    '条款数组：{id,category,tier,text,rule_key,params,effective,source,confirmation}。'
    'tier 四档：hard / structural / soft / preference。只有 confirmed 参与闸门。';

-- ---------------------------------------------------------------------------
-- 2. 运行时基线（T=0，不可变、可版本化）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS runtime_baselines (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id              UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version                 INTEGER NOT NULL CHECK (version >= 1),
    branch_no               INTEGER NOT NULL DEFAULT 1,
    status                  VARCHAR(16) NOT NULL DEFAULT 'confirmed'
                            CHECK (status IN ('confirmed', 'reconstructed', 'superseded')),
    schema_version          INTEGER NOT NULL DEFAULT 1,
    reducer_version         INTEGER NOT NULL DEFAULT 1,
    narrative_reducer_version INTEGER NOT NULL DEFAULT 1,
    -- 初始化依据：引用了哪一版 Bible / 契约 / 规划，便于追溯「这份 T=0 是谁定的」。
    source_refs             JSONB NOT NULL DEFAULT '{}'::jsonb,
    world_state             JSONB NOT NULL DEFAULT '{}'::jsonb,
    narrative_state         JSONB NOT NULL DEFAULT '{}'::jsonb,
    checksum                VARCHAR(64) NOT NULL,
    created_by              UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at            TIMESTAMPTZ,
    UNIQUE (project_id, branch_no, version)
);
CREATE INDEX IF NOT EXISTS idx_runtime_baselines_latest
    ON runtime_baselines (project_id, branch_no, version DESC);

COMMENT ON TABLE runtime_baselines IS
    '故事原点（T=0）的不可变基线。之后所有状态都是 project(baseline + Canon) 的取值；'
    '基线变化 = 换书或开新分支，不是改写同一本书的历史。';

-- ---------------------------------------------------------------------------
-- 3. 豁免
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS gate_waivers (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id    UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    gate          VARCHAR(12) NOT NULL CHECK (gate IN ('G1', 'G2', 'G3', 'G4-A', 'G4-B', 'G5', 'G6')),
    rule_key      VARCHAR(80) NOT NULL,
    -- 作用范围：{chapter_id?, chapter_no?, from_chapter?, to_chapter?, volume?}。
    scope         JSONB NOT NULL DEFAULT '{}'::jsonb,
    reason        TEXT NOT NULL,
    approved_by   UUID REFERENCES users(id) ON DELETE SET NULL,
    expires_at    TIMESTAMPTZ,
    revoked_at    TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_gate_waivers_lookup
    ON gate_waivers (project_id, gate, rule_key)
    WHERE revoked_at IS NULL;

COMMENT ON TABLE gate_waivers IS
    '豁免必须写明规则、范围、理由、批准人、过期时间，并进入定稿记录；'
    '没有这些字段的「豁免」等于静默忽略。';

-- ---------------------------------------------------------------------------
-- 4. 项目上的版本指针
-- ---------------------------------------------------------------------------
ALTER TABLE projects
    ADD COLUMN IF NOT EXISTS contract_version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE projects
    ADD COLUMN IF NOT EXISTS baseline_version INTEGER NOT NULL DEFAULT 0;

COMMENT ON COLUMN projects.contract_version IS '当前生效的已确认契约版本；0 表示尚未确认契约';
COMMENT ON COLUMN projects.baseline_version IS '当前分支的 T=0 基线版本；0 表示尚未建立基线';

-- ---------------------------------------------------------------------------
-- 5. Canon 事件类型
-- ---------------------------------------------------------------------------
ALTER TABLE state_deltas
    ADD COLUMN IF NOT EXISTS event_kind VARCHAR(16) NOT NULL DEFAULT 'fact';
ALTER TABLE state_deltas
    ADD COLUMN IF NOT EXISTS correction_of UUID REFERENCES state_deltas(id) ON DELETE SET NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'state_deltas_event_kind_chk'
    ) THEN
        ALTER TABLE state_deltas
            ADD CONSTRAINT state_deltas_event_kind_chk
            CHECK (event_kind IN ('fact', 'correction', 'branch'));
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_state_deltas_correction
    ON state_deltas (project_id, correction_of)
    WHERE correction_of IS NOT NULL;

COMMENT ON COLUMN state_deltas.event_kind IS
    'fact=世界中真正发生的事；correction=对历史记录的正式更正（保留原事件）；'
    'branch=新时间线分支产生的事件。章节改文不是事件，只产生新的 chapter_version。';

-- ---------------------------------------------------------------------------
-- 6. 定稿记录（版本向量 + 豁免快照）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chapter_finalizations (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id          UUID NOT NULL,
    chapter_version_id  UUID NOT NULL,
    chapter_no          INTEGER,
    state_version       BIGINT NOT NULL,
    branch_no           INTEGER NOT NULL DEFAULT 1,
    contract_version    INTEGER NOT NULL DEFAULT 0,
    baseline_version    INTEGER NOT NULL DEFAULT 0,
    reducer_version     INTEGER NOT NULL DEFAULT 1,
    narrative_reducer_version INTEGER NOT NULL DEFAULT 1,
    runtime_checksum    VARCHAR(64),
    review_round        INTEGER,
    gate_result         JSONB NOT NULL DEFAULT '{}'::jsonb,
    waivers             JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_by          UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, chapter_id, chapter_version_id),
    CONSTRAINT fk_finalization_chapter FOREIGN KEY (project_id, chapter_id)
        REFERENCES chapters (project_id, id) ON DELETE CASCADE
);

COMMENT ON TABLE chapter_finalizations IS
    '一次定稿的完整证据：正文版本、Canon 版本、基线/契约/归约器版本、闸门结果与豁免快照。';

-- ---------------------------------------------------------------------------
-- 7. 事务内 outbox（后置任务：看板、索引、向量库）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS outbox_events (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id    UUID REFERENCES projects(id) ON DELETE CASCADE,
    topic         VARCHAR(60) NOT NULL,
    payload       JSONB NOT NULL DEFAULT '{}'::jsonb,
    attempts      SMALLINT NOT NULL DEFAULT 0,
    last_error    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_outbox_pending
    ON outbox_events (created_at)
    WHERE processed_at IS NULL;
