-- 0016 对齐《产品系统设计文档 v2.0》与 schema-v2.sql
--
-- 原则：**只做加法**。本迁移不删表、不删列、不改名，因此现有 327 个测试不受影响。
-- 被文档取代的 6 张表（story_kernels / narrative_contracts / runtime_baselines /
-- narrative_branches / chapter_finalizations / outbox_events）留到代码改造完成后
-- 由 0017 统一下线——先让新结构就位，再搬数据，最后拆旧壳，避免中间态把服务打断。
--
-- 覆盖内容：
--   4 个新枚举 + 2 个枚举加值
--   6 张新表
--   29 个新列（含 projects 的 Kernel 当前值 8 列 + 版本指针 2 列）
--   1 个复合外键（主角必须属于本项目）
--   3 处约束/索引调整（state_snapshots 唯一约束含 kind、uq_one_genesis、idx_deltas_replay）

BEGIN;

-- ---------------------------------------------------------------------------
-- 1. 枚举
-- ---------------------------------------------------------------------------
CREATE TYPE agent_tier          AS ENUM ('A','B','C','none');
CREATE TYPE performance_status  AS ENUM ('running','awaiting_author','adopted','rerolled','aborted');
CREATE TYPE proposal_outcome    AS ENUM ('pending','adopted','rejected','blocked','replaced');
CREATE TYPE gate_code           AS ENUM ('G1','G2','G3','G4','G5','G6');

-- 新值在本事务内不使用，故可在事务块中 ADD VALUE（PG 12+）。
ALTER TYPE delta_source      ADD VALUE IF NOT EXISTS 'actor_agent';
ALTER TYPE delta_item_entity ADD VALUE IF NOT EXISTS 'character_goal';

-- ---------------------------------------------------------------------------
-- 2. projects：Kernel 当前值 + 版本指针
--    草稿在 setup_state 里原地改、不升版；确认后才 kernel_version +1 并存快照。
-- ---------------------------------------------------------------------------
ALTER TABLE projects
    ADD COLUMN IF NOT EXISTS premise            TEXT,
    ADD COLUMN IF NOT EXISTS core_conflict      TEXT,
    ADD COLUMN IF NOT EXISTS narrative_engine   TEXT,
    ADD COLUMN IF NOT EXISTS reader_promise     TEXT,
    ADD COLUMN IF NOT EXISTS core_payoffs       JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS core_relationships JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS protagonist_id     UUID,
    ADD COLUMN IF NOT EXISTS story_direction    TEXT,
    ADD COLUMN IF NOT EXISTS kernel_version     INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS plugin_versions    JSONB NOT NULL DEFAULT '{}'::jsonb;

-- 主角必须指向本项目的人物：单列 FK 只能保证"是某个人物"，
-- 复合 FK 才能保证"是这本书的人物"——否则作者把 B 书主角 id 填进 A 书也能过。
ALTER TABLE projects ADD CONSTRAINT fk_projects_protagonist
    FOREIGN KEY (id, protagonist_id) REFERENCES characters (project_id, id)
    ON DELETE SET NULL (protagonist_id);

-- ---------------------------------------------------------------------------
-- 3. 既有表的补列
-- ---------------------------------------------------------------------------
-- 3.1 characters：人格卡扩展 + 演员分级 + 当前情绪
ALTER TABLE characters
    ADD COLUMN IF NOT EXISTS persona         JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS agent_tier      agent_tier NOT NULL DEFAULT 'none',
    ADD COLUMN IF NOT EXISTS current_emotion JSONB NOT NULL DEFAULT '{}'::jsonb;

-- 3.2 state_deltas：世界内轮次（与 branch_no 严格区分）
ALTER TABLE state_deltas
    ADD COLUMN IF NOT EXISTS loop_no INTEGER NOT NULL DEFAULT 1;

-- 3.3 delta_items：因果引用 + 呈现义务
ALTER TABLE delta_items
    ADD COLUMN IF NOT EXISTS causal_refs  JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS must_present BOOLEAN NOT NULL DEFAULT TRUE;

-- 回填：presentation_requirement='must_enact' 就是文档里的 must_present=true。
-- presentation_requirement / presentation_state 两列暂时保留（presentation.py 仍在用），
-- 标为待下线：代码切到 must_present + beat_delta_items(is_primary) 后由 0017 删除。
--
-- 防改触发器只许 entity_id 回填与呈现分配两类写入，这里是一次性的结构迁移回填，
-- 因此临时关掉守卫；语句之间没有窗口——同一事务内立刻恢复。
ALTER TABLE delta_items DISABLE TRIGGER trg_guard_delta_items;
UPDATE delta_items SET must_present = (presentation_requirement = 'must_enact');
ALTER TABLE delta_items ENABLE TRIGGER trg_guard_delta_items;

-- 3.4 timeline_events：Canon 溯源
ALTER TABLE timeline_events
    ADD COLUMN IF NOT EXISTS source_delta_item_id UUID;

-- 3.5 chapter_versions：创作上下文版本快照 + 直改标记
ALTER TABLE chapter_versions
    ADD COLUMN IF NOT EXISTS context_versions JSONB,
    ADD COLUMN IF NOT EXISTS edit_kind        VARCHAR(20);

UPDATE chapter_versions SET edit_kind = COALESCE(source, 'render') WHERE edit_kind IS NULL;

-- 3.6 usage_records：五段状态 + 执行批次
ALTER TABLE usage_records
    ADD COLUMN IF NOT EXISTS run_id           UUID,
    ADD COLUMN IF NOT EXISTS transport_status VARCHAR(10),
    ADD COLUMN IF NOT EXISTS parse_status     VARCHAR(10),
    ADD COLUMN IF NOT EXISTS semantic_status  VARCHAR(12),
    ADD COLUMN IF NOT EXISTS commit_status    VARCHAR(12);

-- 历史行按已知事实回填：能落库说明传输与解析都成功。
-- usage_records 是 append-only（trg_guard_usage），同样是结构迁移的一次性回填。
ALTER TABLE usage_records DISABLE TRIGGER trg_guard_usage;
UPDATE usage_records
   SET transport_status = 'ok',
       parse_status     = CASE WHEN schema_ok THEN 'ok' ELSE 'failed' END,
       commit_status    = 'committed'
 WHERE transport_status IS NULL;
ALTER TABLE usage_records ENABLE TRIGGER trg_guard_usage;

-- 3.7 review_reports：审阅范围
ALTER TABLE review_reports
    ADD COLUMN IF NOT EXISTS coverage JSONB;

-- 3.8 platform_profiles：打法文本 + 置信拦截阈值
ALTER TABLE platform_profiles
    ADD COLUMN IF NOT EXISTS narrative_guidelines       TEXT,
    ADD COLUMN IF NOT EXISTS confidence_block_threshold NUMERIC(3,2) NOT NULL DEFAULT 0.80;

-- 3.9 beat_delta_items：Spec 溯源 + 主呈现约束
ALTER TABLE beat_delta_items
    ADD COLUMN IF NOT EXISTS spec_id UUID REFERENCES beat_render_specs(id) ON DELETE SET NULL;

-- 这两条约束现库里已经有了（0012 建 beat_delta_items 时就带了），
-- 但保留幂等写入，让本迁移在全新库上也能一次跑通。
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'beat_delta_items'::regclass
           AND contype = 'u'
           AND conkey = ARRAY[
                 (SELECT attnum FROM pg_attribute WHERE attrelid='beat_delta_items'::regclass AND attname='beat_id'),
                 (SELECT attnum FROM pg_attribute WHERE attrelid='beat_delta_items'::regclass AND attname='delta_item_id')
               ]
    ) THEN
        ALTER TABLE beat_delta_items
            ADD CONSTRAINT uq_beat_delta_item UNIQUE (beat_id, delta_item_id);
    END IF;

    -- 主呈现必须是明写（mention/consequence/offstage 都不能当"这件事在正文里演了"的证据）
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'beat_delta_items'::regclass
           AND conname = 'chk_primary_is_enact'
    ) THEN
        ALTER TABLE beat_delta_items
            ADD CONSTRAINT chk_primary_is_enact CHECK (NOT is_primary OR mode = 'enact');
    END IF;
END $$;

-- 3.10 gate_results：判定明细 + 状态基准（与全库一致用 BIGINT）
ALTER TABLE gate_results
    ADD COLUMN IF NOT EXISTS detail        JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS state_version BIGINT;

-- 3.11 gate_waivers：挂到触发豁免的那次 fail 判定上（可空：批量/历史豁免）
ALTER TABLE gate_waivers
    ADD COLUMN IF NOT EXISTS gate_result_id UUID REFERENCES gate_results(id) ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS idx_gate_waivers_match ON gate_waivers (project_id, rule_key, expires_at);

-- ---------------------------------------------------------------------------
-- 4. state_snapshots：Genesis 标记 + 唯一约束含 kind
-- ---------------------------------------------------------------------------
ALTER TABLE state_snapshots
    ADD COLUMN IF NOT EXISTS reducer_version VARCHAR(30),
    ADD COLUMN IF NOT EXISTS plugin_versions JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS frozen          BOOLEAN NOT NULL DEFAULT FALSE;

-- 原来的唯一约束不含 kind，导致同一版本只能有一种快照；
-- 加上 kind 之后，Genesis（initial）与普通快照才能共存于同一 state_version。
ALTER TABLE state_snapshots
    DROP CONSTRAINT IF EXISTS state_snapshots_project_id_branch_no_state_version_key;
ALTER TABLE state_snapshots
    ADD CONSTRAINT state_snapshots_project_branch_version_kind_key
    UNIQUE (project_id, branch_no, state_version, kind);

-- 一个项目只能有一个正式 Genesis
CREATE UNIQUE INDEX IF NOT EXISTS uq_one_genesis
    ON state_snapshots (project_id) WHERE kind = 'initial' AND frozen;

-- Genesis 冻结守卫：frozen 快照禁止 UPDATE / DELETE。
-- **解冻（frozen=false）也禁止**——否则"把保护关掉"就是一条绕过路径。
-- 没有这个触发器，frozen 只是一个没人执行的布尔值。
CREATE OR REPLACE FUNCTION guard_frozen_snapshot() RETURNS trigger AS $$
BEGIN
    IF OLD.frozen THEN
        RAISE EXCEPTION 'frozen snapshot (Genesis) is immutable';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_guard_frozen_snapshot ON state_snapshots;
CREATE TRIGGER trg_guard_frozen_snapshot
    BEFORE UPDATE OR DELETE ON state_snapshots
    FOR EACH ROW EXECUTE FUNCTION guard_frozen_snapshot();

-- delta_items 字段白名单（DB 层，与应用层 field_dictionary.py 双保险）。
--
-- 注意：这里是**过渡期的并集**。文档 v2.0 的白名单用一套字段名
-- （character.core_desire / relationship.relation_type / world.rule_exception /
-- goal.structural_progress …），实现里现存另一套（character.current_goal /
-- relationship.trust / world.danger / goal.progress …）。两套同时存在时，
-- 单取任何一套都会误杀对方写入，所以先按并集兜住"字段名打错"这类真错误；
-- 等字段词表迁移（把实现改用文档那一套）完成后，再由 0017 收窄成文档的清单。
CREATE OR REPLACE FUNCTION validate_delta_item_field() RETURNS trigger AS $$
DECLARE ok BOOLEAN;
BEGIN
    ok := CASE NEW.entity_type
        WHEN 'character'      THEN NEW.field IN ('status','core_desire','core_fear','flaw',
                                                 'current_emotion','arc','traits','speech_style',
                                                 'current_goal','emotion','power_state')
                                   OR NEW.field LIKE 'plugin_data.%'
        WHEN 'relationship'   THEN NEW.field IN ('affinity','relation_type','trust','stance','secrets')
        WHEN 'knowledge'      THEN NEW.field IN ('add','remove')
        WHEN 'item_holding'   THEN NEW.field IN ('gain','lose','use','destroy','transfer')
        WHEN 'thread'         THEN NEW.field IN ('state','progress')
        WHEN 'foreshadow'     THEN NEW.field IN ('plant','reinforce','reveal','close','abandon')
        WHEN 'timeline'       THEN NEW.field IN ('add_event')
        WHEN 'truth_fragment' THEN NEW.field IN ('reveal')
        WHEN 'world'          THEN NEW.field IN ('rule_exception','danger','plugin_state')
                                   OR NEW.field LIKE 'plugin_state.%'
        WHEN 'goal'           THEN NEW.field IN ('structural_progress','status','progress')
        WHEN 'character_goal' THEN NEW.field IN ('add','achieve','abandon','update')
        ELSE FALSE
    END;
    IF NOT ok THEN
        RAISE EXCEPTION 'delta_item field % is not allowed for entity_type %', NEW.field, NEW.entity_type;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_validate_delta_item_field ON delta_items;
CREATE TRIGGER trg_validate_delta_item_field
    BEFORE INSERT OR UPDATE OF entity_type, field ON delta_items
    FOR EACH ROW EXECUTE FUNCTION validate_delta_item_field();

-- ---------------------------------------------------------------------------
-- 5. 重放索引：branch_no 只是世代标记，不进重放集
-- ---------------------------------------------------------------------------
DROP INDEX IF EXISTS idx_deltas_replay;
CREATE INDEX idx_deltas_replay ON state_deltas (project_id, seq) WHERE status = 'committed';

-- ---------------------------------------------------------------------------
-- 6. 新表
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS project_snapshots (   -- Kernel / Contract 的版本化快照
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind            VARCHAR(20) NOT NULL CHECK (kind IN ('kernel','contract')),
    version         INTEGER NOT NULL,
    snapshot        JSONB NOT NULL,
    change_reason   TEXT,
    created_by      UUID REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, kind, version)
);

CREATE TABLE IF NOT EXISTS plugin_registry (   -- 最小插件注册表。V0 只登记不执行
    plugin_key      VARCHAR(30) NOT NULL,
    version         VARCHAR(20) NOT NULL,
    kind            VARCHAR(20) NOT NULL CHECK (kind IN ('world','mechanism','structure')),
    name            VARCHAR(50) NOT NULL,
    reducer_key     VARCHAR(50),
    validator_keys  JSONB NOT NULL DEFAULT '[]'::jsonb,
    state_namespace VARCHAR(50),
    compat_schema_min INTEGER NOT NULL DEFAULT 1,
    compat_schema_max INTEGER NOT NULL DEFAULT 1,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (plugin_key, version)
);

CREATE TABLE IF NOT EXISTS character_goals (   -- 人物目标栈：人物自己的目标，不同于 goals 的叙事目标树
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    character_id    UUID NOT NULL,
    horizon         VARCHAR(10) NOT NULL CHECK (horizon IN ('long','mid','scene')),
    content         TEXT NOT NULL,
    status          goal_status NOT NULL DEFAULT 'active',
    priority        SMALLINT NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5),
    source          VARCHAR(20) NOT NULL DEFAULT 'author',  -- author / arc_plan / performance
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_char_goal_char FOREIGN KEY (project_id, character_id)
        REFERENCES characters (project_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_char_goals ON character_goals (project_id, character_id, status);

CREATE TABLE IF NOT EXISTS narrative_state_entries (   -- L3 派生层：可由 Canon+Plan+Review 重建，禁止当事实源
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind            VARCHAR(30) NOT NULL,   -- thread_progress / arc_progress / promise_status / tension / emotion_curve / payoff_status
    subject_type    VARCHAR(30),
    subject_id      UUID,
    value           JSONB NOT NULL DEFAULT '{}'::jsonb,
    source          VARCHAR(20) NOT NULL DEFAULT 'derived',  -- rule / reviewer / derived
    confidence      NUMERIC(3,2),
    state_version   BIGINT NOT NULL DEFAULT 0,
    computed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, kind, subject_type, subject_id, state_version)
);
CREATE INDEX IF NOT EXISTS idx_nse_project_kind
    ON narrative_state_entries (project_id, kind, state_version DESC);

CREATE TABLE IF NOT EXISTS beat_performances (   -- 一次「一拍表演」的运行记录
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id      UUID NOT NULL,
    scene_id        UUID NOT NULL,
    beat_id         UUID NOT NULL,
    contract        JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          performance_status NOT NULL DEFAULT 'running',
    rounds_used     SMALLINT NOT NULL DEFAULT 0,
    max_rounds      SMALLINT NOT NULL DEFAULT 3,
    adopted_delta_id UUID REFERENCES state_deltas(id) ON DELETE SET NULL,
    reroll_of       UUID REFERENCES beat_performances(id) ON DELETE SET NULL,
    cost_micros     BIGINT NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_perf_chapter FOREIGN KEY (project_id, chapter_id)
        REFERENCES chapters (project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_perf_scene FOREIGN KEY (chapter_id, scene_id)
        REFERENCES scenes (chapter_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_perf_beat FOREIGN KEY (project_id, beat_id)
        REFERENCES beats (project_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_perf_beat ON beat_performances (beat_id, status);

CREATE TABLE IF NOT EXISTS actor_proposals (   -- 人物 Agent 的一次结构化提议：只有提议权
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    performance_id  UUID NOT NULL REFERENCES beat_performances(id) ON DELETE CASCADE,
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    character_id    UUID NOT NULL,
    round_no        SMALLINT NOT NULL,
    inner_thought   TEXT,
    emotion_shift   JSONB NOT NULL DEFAULT '{}'::jsonb,
    action_text     TEXT,
    dialogue_text   TEXT,
    proposed_items  JSONB NOT NULL DEFAULT '[]'::jsonb,
    action_contract JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- 这一步对自己哪个目标有什么推进：作者确认 character_goals 新增条目的依据（设计文档 8.1-5）
    goal_progress_note TEXT,
    validation_report JSONB,
    is_author_possession BOOLEAN NOT NULL DEFAULT FALSE,
    outcome         proposal_outcome NOT NULL DEFAULT 'pending',
    usage_record_id BIGINT REFERENCES usage_records(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_proposal_char FOREIGN KEY (project_id, character_id)
        REFERENCES characters (project_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_proposals_perf ON actor_proposals (performance_id, round_no);

-- ---------------------------------------------------------------------------
-- 7. 种子：把已启用的题材插件登记进 plugin_registry（V0 只登记不执行）
-- ---------------------------------------------------------------------------
INSERT INTO plugin_registry (plugin_key, version, kind, name, state_namespace)
SELECT DISTINCT
       g.plugin_key,
       '1.0',
       CASE WHEN g.dimension = 'narrative' THEN 'structure' ELSE 'world' END,
       g.plugin_key,
       g.plugin_key
  FROM genres g
 WHERE g.plugin_key IS NOT NULL
   AND g.plugin_key <> ''
ON CONFLICT (plugin_key, version) DO NOTHING;

COMMIT;
