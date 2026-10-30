-- ============================================================================
-- NovelDirector — AI 商业网文共创平台 数据库 DDL
-- 数据库: PostgreSQL 16+（需 pgvector 扩展）
-- 版本: 与 PRD v1.3.2 同步的完整定义（2026-10-27），配套文档: PRD-AI商业网文共创平台.md（v1.3.2）
-- 本文件为全量定义（42 表），是唯一事实源；历史增量迁移保留在 migrations/（001–003），
-- v1.3.2 的 chapters.length_preset 已直接并入本完整定义，不另设迁移。
-- 漂移防线: backend/tests/test_schema_doc_contract.py 把本文件解析结果与「迁移到 head 的
--   真库 information_schema」逐表逐列逐类型比对（表/列/类型/枚举类型/枚举值），任一侧多出
--   或缺少即失败。改库必须同步改本文件，否则 CI 红。本文件同时保证可在空库上
--   `psql -v ON_ERROR_STOP=1 -f docs/schema.sql` 一次跑通。
-- 实现侧补充（v1.3.2 落地时新增，见 review §11.2）: chapter_versions.source
--   记录正文版本来源（render/rerender/polish/rollback），FR-REN-05 需要它标出
--   「作者直改」产生的版本；PRD 的 DDL 未定义该列，属实现扩展。
-- 删除政策（设计决定）: projects / users 只归档不硬删（append-only 审计表与级联删除互斥，真库 T2/T10 实证）；
--   业务层禁止对这两张表执行 DELETE，账号注销走状态标记 + 数据导出后匿名化（发布门槛项）。
-- v1.2.1 修订（依据 DDL执行测试报告-v1.2.md 的真库执行证据）:
--   复合外键 SET NULL 全面改列清单语法；主呈现 mode 约束；delta_items 归属校验+防改触发器；
--   chapter_versions 单 current 部分唯一索引 + state_version；新增 plan_versions / render_jobs /
--   beat_render_runs / benchmark_works / analytics_events；ActionContract、loop_policy 等字段补齐。
--   已有 v1.2 库的升级路径见 migrations/001_to_v1.2.1.sql
-- v1.2 核心修订（针对外部评审 P0/P1）:
--   1) 叙事三层契约: 推进决策(choice_options) / StateDelta(state_deltas+delta_items 明细)
--      / BeatRenderSpec(beat_render_specs + beat_delta_items 呈现分配)
--   2) 跨项目完整性: 关键实体建 (project_id, id) 唯一约束，下游一律组合外键
--   3) 回滚事实源 = 已提交 Delta 日志重放；state_snapshots 仅为加速缓存；
--      回滚走 rollback_records + Delta 置 superseded + 后续章节置 invalidated，版本只增不减
--   4) 时间循环作用域模型: 状态分 global / persistent_across_loops / per_loop，
--      轮次切换由 system_loop_reset 类型的 Delta 执行并归档 (loop_iterations)
--   5) 会话基准版本、轮次状态机持久化 (director_turns)、提交幂等键、审计表防改触发器
-- 执行: psql -v ON_ERROR_STOP=1 -f schema.sql
-- ============================================================================

BEGIN;

CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS vector;

-- ----------------------------------------------------------------------------
-- 枚举类型
-- ----------------------------------------------------------------------------
CREATE TYPE project_status      AS ENUM ('planning','serializing','paused','finished','archived');
CREATE TYPE chapter_status      AS ENUM ('outlined','directing','ready_to_render','goal_reached','rendered','reviewing','fixing','finalized','published','invalidated');
CREATE TYPE character_role      AS ENUM ('protagonist','deuteragonist','antagonist','supporting','minor');
CREATE TYPE character_status    AS ENUM ('alive','dead','missing','unknown');
CREATE TYPE goal_level          AS ENUM ('book','volume','chapter','scene');
CREATE TYPE goal_status         AS ENUM ('pending','active','achieved','failed','abandoned');
CREATE TYPE thread_type         AS ENUM ('main','sub','romance','mystery','growth');
CREATE TYPE thread_state        AS ENUM ('open','advancing','climax','closed','abandoned');
CREATE TYPE foreshadow_state    AS ENUM ('planted','reinforced','misdirected','revealed','closed','abandoned');
CREATE TYPE scene_outcome       AS ENUM ('win','lose','win_at_cost','revelation','draw');
CREATE TYPE option_type         AS ENUM ('advance_main','character_growth','conflict_escalation','foreshadow','relief_humor','reversal');
CREATE TYPE delta_status        AS ENUM ('proposed','previewed','confirmed','committed','rejected','superseded');
CREATE TYPE delta_source        AS ENUM ('system_option','user_custom','system_auto','system_loop_reset','custom_input','review_fix','rollback');
CREATE TYPE delta_item_entity   AS ENUM ('character','relationship','item_holding','knowledge','thread','foreshadow','timeline','truth_fragment','world','goal');
CREATE TYPE presentation_mode   AS ENUM ('enact','mention','consequence','offstage');
-- delta_items 的呈现要求与分配状态（三层契约里「呈现层」的判定依据）
CREATE TYPE presentation_requirement AS ENUM ('must_enact','may_mention','offstage');
CREATE TYPE presentation_state  AS ENUM ('pending','assigned','offstage');
CREATE TYPE turn_stage          AS ENUM ('options_generated','option_previewed','delta_validating','delta_confirmed','committed','rejected');
CREATE TYPE session_status      AS ENUM ('active','rendering','closed');
CREATE TYPE retention_scope     AS ENUM ('global','persistent_across_loops','per_loop');
CREATE TYPE review_dimension    AS ENUM ('hook','emotion_fit','pacing','payoff_density','ooc','water','pov','other');
CREATE TYPE issue_severity      AS ENUM ('low','medium','high');
CREATE TYPE item_action         AS ENUM ('gain','lose','use','destroy','transfer');

-- ============================================================================
-- 1. 用户 / 平台标准 / 题材枚举 / 项目
-- ============================================================================
CREATE TABLE users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email           CITEXT UNIQUE,
    phone           VARCHAR(20) UNIQUE,
    password_hash   TEXT,
    nickname        VARCHAR(50),
    plan            VARCHAR(20) NOT NULL DEFAULT 'free',
    plan_expires_at TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT users_contact_chk CHECK (email IS NOT NULL OR phone IS NOT NULL)
);

CREATE TABLE platform_profiles (
    id                  VARCHAR(30) PRIMARY KEY,
    name                VARCHAR(50) NOT NULL,
    version             INTEGER NOT NULL DEFAULT 1,       -- 配置版本；校审时快照进 review_reports
    chapter_word_min    INTEGER NOT NULL DEFAULT 2000,
    chapter_word_max    INTEGER NOT NULL DEFAULT 2500,
    hook_min_score      NUMERIC(4,1) NOT NULL DEFAULT 7.0,
    emotion_fit_min     NUMERIC(5,1) NOT NULL DEFAULT 70,
    review_pass_score   NUMERIC(5,1) NOT NULL DEFAULT 70,
    pacing_gap_words    INTEGER NOT NULL DEFAULT 1200,
    water_gap_words     INTEGER NOT NULL DEFAULT 1500,
    ooc_similarity_min  NUMERIC(3,2) NOT NULL DEFAULT 0.60,
    extra_rules         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE genres (
    code            VARCHAR(30) PRIMARY KEY,
    name            VARCHAR(30) NOT NULL,
    dimension       VARCHAR(10) NOT NULL CHECK (dimension IN ('world','narrative')),
    plugin_key      VARCHAR(30),
    enabled_mvp     BOOLEAN NOT NULL DEFAULT FALSE,
    sort_order      SMALLINT NOT NULL DEFAULT 0
);

CREATE TABLE projects (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id             UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title               VARCHAR(200),
    seed_idea           TEXT NOT NULL,
    genre_primary       VARCHAR(30) REFERENCES genres(code),
    genre_tags          TEXT[] NOT NULL DEFAULT '{}',
    genre_plugin        VARCHAR(30),
    platform_id         VARCHAR(30) REFERENCES platform_profiles(id),
    tone                JSONB NOT NULL DEFAULT '{"humor":0.5,"suspense":0.5,"darkness":0.5,"passion":0.5}'::jsonb,
    word_count_target   INTEGER,
    total_words         INTEGER NOT NULL DEFAULT 0,
    status              project_status NOT NULL DEFAULT 'planning',
    state_version       BIGINT NOT NULL DEFAULT 0,      -- 全局状态版本：只增不减，回滚也不回退（见 rollback_records）
    current_branch      INTEGER NOT NULL DEFAULT 1,     -- 当前叙事分支号，回滚产生新分支
    current_loop        INTEGER NOT NULL DEFAULT 1,     -- 时间循环题材：当前轮次（非循环题材恒为 1）
    analysis_result     JSONB,
    selling_points      JSONB,
    setup_state         JSONB NOT NULL DEFAULT '{}'::jsonb,  -- 开书向导进度与各步草稿（可中断续填，PRD 15.3）
    author_intent       TEXT,                                 -- 全书意图（作者意图控制面，FR-DIR-13）
    current_focus       TEXT,                                 -- 当前焦点：最近 1-3 章的注意力方向（FR-DIR-13）
    current_plan_version_id UUID,                             -- 当前生效的规划版本（plan_versions.id）
    archived_at         TIMESTAMPTZ,                          -- 归档时间：书架只列 NULL（删除政策：只归档不硬删）
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
    -- 注: 组合外键的目标唯一约束在各实体表内以 (project_id, id) 形式建立
);
CREATE INDEX idx_projects_user ON projects (user_id, status);

CREATE TABLE usage_records (   -- 模型调用成本账（V0 只记账不计费，见 PRD FR-BIL）
    id              BIGSERIAL PRIMARY KEY,
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    project_id      UUID REFERENCES projects(id) ON DELETE SET NULL,
    node            VARCHAR(30) NOT NULL,
    model           VARCHAR(80) NOT NULL,
    provider        VARCHAR(40),                        -- 模型供应商（成本对账与降级分析）
    request_id      VARCHAR(80),                        -- 网关请求 id，与供应商账单/日志对账
    prompt_template VARCHAR(60),                        -- 本次调用实际使用的 Prompt 模板名
    prompt_version  VARCHAR(20),                        -- 模板版本，如 v1（PRD 7.5 留痕要求）
    input_tokens    INTEGER NOT NULL DEFAULT 0,
    output_tokens   INTEGER NOT NULL DEFAULT 0,
    cost_micros     BIGINT  NOT NULL DEFAULT 0,
    latency_ms      INTEGER,
    schema_ok       BOOLEAN NOT NULL DEFAULT TRUE,
    render_job_id   UUID,                               -- 归属的渲染任务（一次渲染多拍多调用，成本要能汇总到任务）
    attempt         SMALLINT NOT NULL DEFAULT 0,        -- 重试序号：0 = 首次调用
    idempotency_key VARCHAR(120),                       -- 网关幂等键，重放同一请求不重复记账
    round_no        INTEGER,                            -- 归属的导演轮次（director_turns.round_no），一「轮」可含多次调用
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_usage_project_time ON usage_records (project_id, created_at);

-- ============================================================================
-- 2. 世界圣经
-- ============================================================================
CREATE TABLE world_bibles (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL UNIQUE REFERENCES projects(id) ON DELETE CASCADE,
    current_version INTEGER NOT NULL DEFAULT 1,
    rules           JSONB NOT NULL DEFAULT '[]'::jsonb,  -- [{id,name,content,hard,exceptions[]}]
    power_system    JSONB NOT NULL DEFAULT '{}'::jsonb,
    geography       JSONB NOT NULL DEFAULT '[]'::jsonb,
    factions        JSONB NOT NULL DEFAULT '[]'::jsonb,
    plugin_state    JSONB NOT NULL DEFAULT '{}'::jsonb, -- 世界插件状态（末世: danger_index / apocalypse_cause 等）
    loop_policy     JSONB,                              -- 时间循环四件套结构化配置（启用 time_loop 时必填）:
    -- {anchor: "回溯到的故事时点", retention: {memory: "protagonist_only", items: ["key_items_follow"], body: "reset"},
    --  cost_and_limit: "次数/冷却/过载后果", no_cross_point: "不可跨越的故事时点"}
    hidden_truth    TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE world_bible_versions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version         INTEGER NOT NULL,
    snapshot        JSONB NOT NULL,
    change_reason   TEXT,
    impact_report   JSONB,
    created_by      UUID REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, version)
);

CREATE TABLE glossary_terms (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    term            VARCHAR(100) NOT NULL,
    definition      TEXT NOT NULL,
    aliases         TEXT[] NOT NULL DEFAULT '{}',
    UNIQUE (project_id, term)
);

-- ============================================================================
-- 3. 人物 / 关系 / 认知 / 物品（当前状态表：保存“当前轮、当前时点”的值）
--    历史状态不靠这些表表达，靠 state_deltas 日志重放与 loop_iterations 归档。
-- ============================================================================
CREATE TABLE characters (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name            VARCHAR(50) NOT NULL,
    role            character_role NOT NULL DEFAULT 'supporting',
    core_desire     TEXT,
    core_fear       TEXT,
    flaw            TEXT,
    arc             JSONB NOT NULL DEFAULT '{}'::jsonb,
    traits          TEXT[] NOT NULL DEFAULT '{}',
    speech_style    TEXT,
    status          character_status NOT NULL DEFAULT 'alive',  -- 当前轮当前值；跨轮变化经 LoopReset Delta
    current_goal    TEXT,                                 -- 当前目标（可被 Delta 改写，见 SCALAR_CAS_FIELDS）
    emotion         VARCHAR(30),                          -- 当前情绪基调：渲染时的人物状态提示
    power_state     JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 能力体系状态（阶位/消耗/时间回溯次数上限等）
    first_chapter   INTEGER,
    plugin_data     JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, name),
    UNIQUE (project_id, id)                                -- 组合外键目标
);

CREATE TABLE character_relationships (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    from_character  UUID NOT NULL,
    to_character    UUID NOT NULL,
    relation_type   VARCHAR(30) NOT NULL,
    affinity        SMALLINT NOT NULL DEFAULT 0 CHECK (affinity BETWEEN -100 AND 100),
    trust           SMALLINT NOT NULL DEFAULT 0,           -- 信任度，与 affinity（好感）分开：可好感高而信任低
    stance          VARCHAR(30),                          -- 立场（敌对/观望/同盟…），关系质变的粗粒度标签
    secrets         JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 这段关系里尚未公开的秘密（读者知道/对方不知道要分开记）
    note            TEXT,
    last_changed_chapter INTEGER,
    UNIQUE (project_id, from_character, to_character),
    CONSTRAINT rel_no_self CHECK (from_character <> to_character),
    CONSTRAINT fk_rel_from FOREIGN KEY (project_id, from_character) REFERENCES characters (project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_rel_to   FOREIGN KEY (project_id, to_character)   REFERENCES characters (project_id, id) ON DELETE CASCADE
);

CREATE TABLE character_knowledge (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    character_id    UUID NOT NULL,
    fact            TEXT NOT NULL,
    fact_key        VARCHAR(100) NOT NULL,
    known_at_chapter INTEGER NOT NULL,
    known_at_loop   INTEGER NOT NULL DEFAULT 1,           -- 在第几轮获得（时间循环作用域必需）
    retention       retention_scope NOT NULL DEFAULT 'per_loop',
    -- persistent_across_loops: 回溯后保留（如主角记忆）；per_loop: 轮次切换时随 LoopReset 清除
    source          TEXT,
    UNIQUE (project_id, character_id, fact_key, known_at_loop),
    CONSTRAINT fk_knowledge_char FOREIGN KEY (project_id, character_id) REFERENCES characters (project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_knowledge_char ON character_knowledge (character_id, retention);

CREATE TABLE items (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name            VARCHAR(100) NOT NULL,
    description     TEXT,
    is_key_item     BOOLEAN NOT NULL DEFAULT FALSE,
    retention       retention_scope NOT NULL DEFAULT 'per_loop',  -- 关键物品可设 persistent（随主角回溯）
    plugin_data     JSONB NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (project_id, name),
    UNIQUE (project_id, id)
);

CREATE TABLE item_holdings (   -- 当前持有（当前轮当前值）；历史靠 Delta 日志
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    item_id         UUID NOT NULL,
    holder_character UUID,
    location_note   VARCHAR(200),
    quantity        INTEGER NOT NULL DEFAULT 1,
    since_chapter   INTEGER,
    since_loop      INTEGER NOT NULL DEFAULT 1,
    UNIQUE (project_id, item_id, holder_character),
    CONSTRAINT fk_holding_item   FOREIGN KEY (project_id, item_id) REFERENCES items (project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_holding_holder FOREIGN KEY (project_id, holder_character) REFERENCES characters (project_id, id) ON DELETE SET NULL (holder_character)
);

-- ============================================================================
-- 3.5 规划版本（规划工件独立版本化，不进 Delta 日志；运行时 baseline 在规划批准时生成）
-- ============================================================================
CREATE TABLE plan_versions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version         INTEGER NOT NULL,
    kind            VARCHAR(20) NOT NULL DEFAULT 'initial',  -- initial / replan / bible_change
    plan_snapshot   JSONB NOT NULL,   -- 该版规划全量: Goal 树 + 章纲 + Scene/Beat 计划（规划工件的版本事实）
    note            TEXT,
    is_current      BOOLEAN NOT NULL DEFAULT FALSE,       -- 当前生效版本（唯一 current，部分唯一索引见文末）
    created_by      UUID REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, version),
    UNIQUE (project_id, id)                               -- 组合外键目标（beats/scenes/chapters 的 plan_version_id）
);
-- 每项目只有一个 current 规划版本
CREATE UNIQUE INDEX uq_plan_current ON plan_versions (project_id) WHERE is_current;

-- ============================================================================
-- 4. 目标 / 剧情线 / 伏笔 / 真相碎片 / 时间线
-- ============================================================================
CREATE TABLE goals (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    parent_id       UUID,
    level           goal_level NOT NULL,
    ref_no          INTEGER,
    title           VARCHAR(200),
    description     TEXT,
    must_happen     JSONB NOT NULL DEFAULT '[]'::jsonb,
    must_not_happen JSONB NOT NULL DEFAULT '[]'::jsonb,
    emotion_curve_target JSONB,
    hook_type       VARCHAR(20),
    promised_payoff TEXT,
    progress        NUMERIC(5,2) NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    -- 作者推进度（0-100）。与 structural_completion 分开：前者是「作者写到哪」，
    -- 后者是「计划要素覆盖到哪」，二者各自独立达标都算章节目标达成（PRD 7.4）。
    plan_version_id UUID,                                 -- 该目标由哪一版规划引入
    structural_completion NUMERIC(4,3) NOT NULL DEFAULT 0,
    -- 结构完成度（仅推进阶段语义）: must_happen 覆盖 + 场景结构完整 + 钩子已规划（PRD 7.4）。
    -- 正文的实际字数/情绪呈现不在此字段表达，归 review_reports。禁止混用。
    completion_detail JSONB,                              -- 覆盖判定明细: 每条 must_happen 的匹配结果/证据/判定者（代码或 LLM+规则版本）
    status          goal_status NOT NULL DEFAULT 'pending',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, id),
    CONSTRAINT fk_goal_parent FOREIGN KEY (project_id, parent_id) REFERENCES goals (project_id, id) ON DELETE CASCADE
    -- 层级合法性（parent 必须比 child 高一层、同项目）由触发器/服务层校验，见文末说明
);
CREATE INDEX idx_goals_project_level ON goals (project_id, level, ref_no);

CREATE TABLE plot_threads (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name            VARCHAR(100) NOT NULL,
    type            thread_type NOT NULL DEFAULT 'main',
    state           thread_state NOT NULL DEFAULT 'open',
    progress        NUMERIC(4,3) NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 1),
    opened_chapter  INTEGER,
    promised_payoff_chapter INTEGER,
    beats_done      JSONB NOT NULL DEFAULT '[]'::jsonb,
    beats_planned   JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, id)
);

CREATE TABLE foreshadows (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    content         TEXT NOT NULL,
    state           foreshadow_state NOT NULL DEFAULT 'planted',
    importance      SMALLINT NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
    planted_chapter INTEGER NOT NULL,
    planted_scene_id UUID,                                -- FK 在 scenes 后补（组合外键）
    reveal_plan_chapter INTEGER,
    reveal_window_start INTEGER,
    reveal_window_end   INTEGER,
    revealed_chapter INTEGER,
    related_thread_id UUID,
    alert_level     VARCHAR(10) NOT NULL DEFAULT 'none',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_foreshadow_thread FOREIGN KEY (project_id, related_thread_id) REFERENCES plot_threads (project_id, id) ON DELETE SET NULL (related_thread_id)
);
CREATE INDEX idx_foreshadow_scan ON foreshadows (project_id, state, importance, reveal_window_end);

CREATE TABLE truth_fragments (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    seq             SMALLINT NOT NULL,
    content         TEXT NOT NULL,
    reveal_volume   INTEGER,
    reveal_window_start INTEGER,
    reveal_window_end   INTEGER,
    reveal_method   VARCHAR(30),
    required_foreshadow_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    revealed_chapter INTEGER,
    revealed_level  SMALLINT NOT NULL DEFAULT 0,          -- 已揭示到第几层（碎片可分层揭示，见 PRD 真相碎片）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, seq),
    UNIQUE (project_id, id)
);

CREATE TABLE timeline_events (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    story_time      VARCHAR(100),
    story_time_sort BIGINT,
    chapter_no      INTEGER NOT NULL,
    scene_id        UUID,                                 -- FK 在 scenes 后补
    location_name   VARCHAR(100),
    summary         TEXT NOT NULL,
    cause_event_id  UUID,
    loop_iteration  INTEGER NOT NULL DEFAULT 1,           -- 排序与唯一性必须带轮次（见下方索引）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, id),
    CONSTRAINT fk_timeline_cause FOREIGN KEY (project_id, cause_event_id) REFERENCES timeline_events (project_id, id) ON DELETE SET NULL (cause_event_id)
);
-- 时间线排序键 = (loop_iteration, story_time_sort)：故事内时间在每轮内单调，跨轮以轮次为先
CREATE INDEX idx_timeline_order ON timeline_events (project_id, loop_iteration, story_time_sort);

-- ============================================================================
-- 5. 章节 / 场景 / 节拍
-- ============================================================================
CREATE TABLE chapters (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_no      INTEGER NOT NULL,
    title           VARCHAR(200),
    goal_id         UUID,
    status          chapter_status NOT NULL DEFAULT 'outlined',  -- invalidated: 被回滚级联失效，须重走推进
    pov_character   UUID,
    word_count      INTEGER NOT NULL DEFAULT 0,
    length_preset   VARCHAR(10) NOT NULL DEFAULT 'standard' CHECK (length_preset IN ('compact','standard','rich')),  -- 篇幅档位（FR-ONB-08，取值受 PlatformProfile 区间约束）
    reroll_count    SMALLINT NOT NULL DEFAULT 0,          -- 章级重 roll 计数（挂章不挂会话，多会话不失效）
    state_version_before BIGINT,                           -- 本章首个 Delta 提交前的全局版本（重放回滚的目标点）
    state_version_after  BIGINT,
    recap           TEXT,
    goal_reached_at TIMESTAMPTZ,                           -- 章节目标达成时刻（推进锁定的起点，PRD 7.4）
    plan_version_id UUID,                                 -- 该章由哪一版规划引入（重规划后用于区分新旧章纲）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, chapter_no),
    UNIQUE (project_id, id),
    CONSTRAINT fk_chapter_goal FOREIGN KEY (project_id, goal_id) REFERENCES goals (project_id, id) ON DELETE SET NULL (goal_id),
    CONSTRAINT fk_chapter_pov  FOREIGN KEY (project_id, pov_character) REFERENCES characters (project_id, id) ON DELETE SET NULL (pov_character)
);

CREATE TABLE scenes (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    chapter_id      UUID NOT NULL,
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,
    goal_id         UUID,
    pov_character   UUID,
    location_name   VARCHAR(100),
    goal_text       TEXT,
    conflict        TEXT,
    outcome         scene_outcome,
    emotion_before  SMALLINT CHECK (emotion_before BETWEEN 0 AND 10),
    emotion_after   SMALLINT CHECK (emotion_after BETWEEN 0 AND 10),
    summary         TEXT,
    reroll_count    SMALLINT NOT NULL DEFAULT 0,           -- 场级重 roll 计数（挂场不挂会话）
    plugin_data     JSONB NOT NULL DEFAULT '{}'::jsonb,
    plan_version_id UUID,                                 -- 该场由哪一版规划引入
    UNIQUE (chapter_id, seq),
    UNIQUE (chapter_id, id),                               -- beats 组合外键目标
    UNIQUE (project_id, id),                               -- foreshadows/timeline/deltas 组合外键目标
    CONSTRAINT fk_scene_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_scene_goal    FOREIGN KEY (project_id, goal_id) REFERENCES goals (project_id, id) ON DELETE SET NULL (goal_id),
    CONSTRAINT fk_scene_pov     FOREIGN KEY (project_id, pov_character) REFERENCES characters (project_id, id) ON DELETE SET NULL (pov_character)
);
CREATE INDEX idx_scenes_chapter ON scenes (chapter_id, seq);

CREATE TABLE beats (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id      UUID NOT NULL,
    scene_id        UUID NOT NULL,
    seq             INTEGER NOT NULL,
    beat_type       VARCHAR(20) NOT NULL DEFAULT 'action',
    delta_summary   TEXT,                                  -- 本 Beat 叙事摘要（脚本卡展示用）
    plan_version_id UUID,                                 -- 该拍由哪一版规划引入
    UNIQUE (scene_id, seq),
    UNIQUE (project_id, id),
    CONSTRAINT fk_beat_scene   FOREIGN KEY (chapter_id, scene_id) REFERENCES scenes (chapter_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_beat_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE
);

-- 补 foreshadows / timeline_events 的 scene 组合外键
ALTER TABLE foreshadows ADD CONSTRAINT fk_foreshadow_scene
    FOREIGN KEY (project_id, planted_scene_id) REFERENCES scenes (project_id, id) ON DELETE SET NULL (planted_scene_id);
ALTER TABLE timeline_events ADD CONSTRAINT fk_timeline_scene
    FOREIGN KEY (project_id, scene_id) REFERENCES scenes (project_id, id) ON DELETE SET NULL (scene_id);

-- ============================================================================
-- 6. 导演会话 / 轮次 / 推进决策 / 状态增量（日志）/ 渲染规格
-- ============================================================================
CREATE TABLE director_sessions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id      UUID NOT NULL,
    scene_id        UUID,
    base_state_version BIGINT NOT NULL,                   -- 会话开始时的全局状态版本（乐观锁基准）
    status          session_status NOT NULL DEFAULT 'active',
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at       TIMESTAMPTZ,
    CONSTRAINT fk_session_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_session_scene   FOREIGN KEY (project_id, scene_id) REFERENCES scenes (project_id, id) ON DELETE SET NULL (scene_id)
);
CREATE INDEX idx_sessions_chapter ON director_sessions (chapter_id, status);

CREATE TABLE director_turns (   -- 每一轮推进的阶段留痕（PRD 5.2 状态机的持久化）
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id      UUID NOT NULL REFERENCES director_sessions(id) ON DELETE CASCADE,
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,  -- 冗余归属：轮次查询与租户隔离不必回表会话
    turn_no         INTEGER NOT NULL,                     -- 会话内单调递增的生成批次号（选项归属与幂等键用它）
    round_no        INTEGER NOT NULL DEFAULT 1,           -- 推进轮（作者看到的 Round #N）：上一批已提交/被拒时才 +1
    stage           turn_stage NOT NULL,
    expected_state_version BIGINT,                        -- 本轮开始时的全局状态版本（每轮乐观锁基准，非会话级）
    idempotency_key VARCHAR(80),                          -- 客户端生成的轮次幂等键，防重试重复生成选项/重复计费
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, turn_no),
    UNIQUE (session_id, idempotency_key)
);

CREATE TABLE state_deltas (   -- append-only 状态变更日志：回滚与审计的事实源（见文末触发器）
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    seq             BIGSERIAL UNIQUE,                     -- 全局提交序号（单调递增，重放按 seq 顺序）
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    branch_no       INTEGER NOT NULL DEFAULT 1,           -- 所属叙事分支（回滚后新分支递增）
    chapter_id      UUID,
    scene_id        UUID,
    session_id      UUID REFERENCES director_sessions(id) ON DELETE SET NULL,
    source          delta_source NOT NULL DEFAULT 'system_option',
    status          delta_status NOT NULL DEFAULT 'proposed',
    changes         JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 传输/展示用汇总（权威明细在 delta_items）
    user_custom_input TEXT,
    validation_report JSONB,
    idempotency_key VARCHAR(80),                          -- 提交幂等键：同键重复提交返回首次结果，不重复落库/计费
    state_version   BIGINT,                               -- 提交成功后对应的全局状态版本
    actor_user_id   UUID,                                 -- 提交人（作者本人 / 系统代理时的归属审计）
    payload_hash    VARCHAR(64),                          -- 请求体指纹：同幂等键不同载荷 -> 409，不静默重放
    superseded_at   TIMESTAMPTZ,                          -- 被回滚取代的时间（仅回滚流程可写，见触发器）
    superseded_by   UUID,                                 -- 指向 rollback_records.id
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    committed_at    TIMESTAMPTZ,
    UNIQUE (project_id, idempotency_key),
    CONSTRAINT fk_delta_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE SET NULL (chapter_id),
    CONSTRAINT fk_delta_scene   FOREIGN KEY (chapter_id, scene_id) REFERENCES scenes (chapter_id, id) ON DELETE SET NULL (scene_id)
);
CREATE INDEX idx_deltas_replay ON state_deltas (project_id, branch_no, seq) WHERE status = 'committed';
CREATE INDEX idx_deltas_scene ON state_deltas (scene_id, status);

CREATE TABLE delta_items (   -- Delta 的字段级明细：确定性校验与渲染分配的单位
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,  -- 冗余归属，触发器据此校验 entity 归属
    delta_id        UUID NOT NULL REFERENCES state_deltas(id) ON DELETE CASCADE,
    seq             SMALLINT NOT NULL,                     -- Delta 内顺序
    entity_type     delta_item_entity NOT NULL,
    entity_id       UUID,                                  -- 已存在实体 id；新建实体时为 NULL 并填 entity_key
    entity_key      VARCHAR(100),                          -- 新建实体的临时键（如 new_foreshadow:手表刻字），落库后回填 entity_id
    field           VARCHAR(50) NOT NULL,
    -- field 取值按 entity_type 受限（应用层 Pydantic 判别联合 + DB 校验函数双保险）:
    --   character: status/core_desire/core_fear/flaw/plugin_data.*
    --   relationship: affinity/relation_type | knowledge: add | item_holding: gain/lose/use/destroy/transfer
    --   thread: state/progress | foreshadow: plant/reinforce/reveal/close | truth_fragment: reveal
    --   timeline: add_event | world: rule_exception/plugin_state.* | goal: structural_progress
    from_value      JSONB,
    to_value        JSONB,
    reason          TEXT,
    presentation_requirement presentation_requirement NOT NULL DEFAULT 'must_enact',
    -- 呈现要求: must_enact 必须明写 / may_mention 可提及 / offstage 幕后发生（正文不写，仅状态生效）
    presentation_state presentation_state NOT NULL DEFAULT 'pending',
    -- 分配状态: pending 待分配 / assigned 已挂到某个 Beat / offstage 不需呈现
    UNIQUE (delta_id, seq)
);
CREATE INDEX idx_delta_items_entity ON delta_items (entity_type, entity_id);

CREATE TABLE choice_options (   -- 叙事推进决策层：用户选的是“行动”，不是状态本身
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    session_id      UUID NOT NULL REFERENCES director_sessions(id) ON DELETE CASCADE,
    turn_id         UUID REFERENCES director_turns(id) ON DELETE SET NULL,
    scene_id        UUID,
    type            option_type NOT NULL,
    title           VARCHAR(60) NOT NULL,
    description     TEXT,
    predicted_delta JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 与 StateDelta.changes 同构；确认后由它生成 Delta 草案
    action_contract JSONB NOT NULL DEFAULT '{}'::jsonb,   -- ActionContract（确定性过滤的依据，PRD 7.7）:
    -- {actors:[uuid], required_knowledge:[{character_id, fact_key}], referenced_threads:[uuid],
    --  target_entities:[{type, id}], rule_refs:[规则类型...]}
    risk_warning    TEXT,
    scores          JSONB NOT NULL DEFAULT '{}'::jsonb,
    passed_filter   BOOLEAN NOT NULL DEFAULT TRUE,
    filter_reason   TEXT,
    is_chosen       BOOLEAN NOT NULL DEFAULT FALSE,
    source          VARCHAR(20) NOT NULL DEFAULT 'llm'
                    CHECK (source IN ('llm','rule_template','custom')),  -- 选项来源：llm / 显式降级 / 自定义草案
    state_delta_id  UUID REFERENCES state_deltas(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_option_scene FOREIGN KEY (project_id, scene_id) REFERENCES scenes (project_id, id) ON DELETE SET NULL (scene_id)
);
CREATE INDEX idx_options_session ON choice_options (session_id, passed_filter);

CREATE TABLE beat_render_specs (   -- BeatRenderSpec：当前 Beat 到底写什么（渲染的唯一输入契约）
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    beat_id         UUID NOT NULL,
    spec_version    INTEGER NOT NULL DEFAULT 1,           -- 同一 Beat 的 Spec 版本（回滚重演生成新版本，不覆盖）
    is_current      BOOLEAN NOT NULL DEFAULT TRUE,
    chapter_id      UUID NOT NULL,
    spec            JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- spec 结构: { actions:[], facts_to_present:[], dialogue_intents:[], emotion_turn:"",
    --              must_include:[], must_not_include:[], pov, location }
    -- 派生规则: 选项确认后由系统自动从 Delta 明细派生（PRD FR-DIR-12），作者可微调 must_not_include
    derived_from_delta_id UUID REFERENCES state_deltas(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (beat_id, spec_version),
    CONSTRAINT fk_spec_beat    FOREIGN KEY (project_id, beat_id) REFERENCES beats (project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_spec_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE
);
-- 同一 Beat 至多一个 current Spec
CREATE UNIQUE INDEX uq_spec_current ON beat_render_specs (beat_id) WHERE is_current;

CREATE TABLE beat_delta_items (   -- 呈现分配：每条 Delta 明细如何被呈现
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    beat_id         UUID NOT NULL REFERENCES beats(id) ON DELETE CASCADE,
    delta_item_id   UUID NOT NULL REFERENCES delta_items(id) ON DELETE CASCADE,
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,  -- 冗余归属：分配查询与租户隔离不必回表
    chapter_id      UUID NOT NULL,                        -- 冗余章节：一章全部呈现分配可一次取出（重规划/回滚按章清理）
    mode            presentation_mode NOT NULL DEFAULT 'enact',
    -- enact 明写呈现（每条明细有且仅有一个 enact 主呈现）/ mention 提及暗示（如伏笔式提前叙述，只能是暗示不得演事实）
    -- consequence 只写后果不重演事件本身 / offstage 幕后发生，正文不写、仅状态生效
    is_primary      BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (beat_id, delta_item_id),
    CONSTRAINT chk_primary_is_enact CHECK (NOT is_primary OR mode = 'enact')  -- 主呈现必须是明写（真库 T4c 实证后补）
    -- “每条明细至少一个主呈现（≥1）”是跨行约束，由 StateService 在分配事务内延迟校验，不用索引硬凑
);
-- 一条明细最多一个主呈现（防同一事件被两个 Beat 重演）
CREATE UNIQUE INDEX uq_delta_item_primary ON beat_delta_items (delta_item_id) WHERE is_primary;

-- ============================================================================
-- 7. 快照（缓存）/ 回滚记录 / 循环轮次归档
-- ============================================================================
CREATE TABLE state_snapshots (   -- 加速缓存与检查点，不是回滚的事实源（事实源是 Delta 日志重放）
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id      UUID,
    state_version   BIGINT NOT NULL,
    branch_no       INTEGER NOT NULL DEFAULT 1,
    snapshot_schema_version INTEGER NOT NULL DEFAULT 1,   -- snapshot JSON 的结构版本，升级时据此迁移/失效
    checksum        TEXT,                                  -- snapshot 内容哈希，命中缓存时校验完整性
    snapshot        JSONB NOT NULL,   -- 截至该版本的当前状态全量序列化（重放结果），用于加速恢复/审计对照
    kind            VARCHAR(20) NOT NULL DEFAULT 'chapter_finalize',
    -- initial（规划批准时生成的运行时 baseline）/ chapter_start / chapter_finalize / loop_archive / manual
    plan_version_id UUID,                                 -- 快照对应的规划版本（规划升版后可判断快照是否已过期）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, branch_no, state_version),
    CONSTRAINT fk_snapshot_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE SET NULL (chapter_id)
);

CREATE TABLE rollback_records (   -- 每次回滚的审计记录（PRD 5.6）
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    from_state_version BIGINT NOT NULL,                   -- 回滚前版本
    target_state_version BIGINT NOT NULL,                 -- 回滚目标版本（目标章 state_version_before）
    target_branch_no INTEGER,                             -- 回滚目标所在分支（跨分支回滚时与 new_branch_no 不同）
    source_branch_no INTEGER,                             -- 发起回滚时所在分支
    rollback_delta_id UUID REFERENCES state_deltas(id) ON DELETE SET NULL,  -- 执行回滚的 system 类型 Delta（审计链闭合）
    new_branch_no   INTEGER NOT NULL,                     -- 回滚后新分支号（= 旧 current_branch + 1）
    invalidated_chapter_ids JSONB NOT NULL DEFAULT '[]'::jsonb,  -- 被级联置 invalidated 的章节
    superseded_delta_count INTEGER NOT NULL DEFAULT 0,
    reason          TEXT,
    created_by      UUID REFERENCES users(id),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 叙事分支台账：每次回滚产生一个新分支（branch_no 递增），Delta 按 branch_no 归属
CREATE TABLE narrative_branches (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    branch_no       INTEGER NOT NULL,
    parent_branch_id UUID REFERENCES narrative_branches(id) ON DELETE SET NULL,  -- 从哪条分支分叉
    fork_state_version BIGINT NOT NULL,                   -- 分叉时的全局状态版本（新分支的起点）
    reason          TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, branch_no)
);
CREATE INDEX idx_branches_project ON narrative_branches (project_id, branch_no);

CREATE TABLE loop_iterations (   -- 时间循环轮次台账：每轮的起止与归档
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    loop_no         INTEGER NOT NULL,
    started_chapter INTEGER,
    ended_chapter   INTEGER,
    end_reason      VARCHAR(30),                          -- protagonist_death / manual_reset / anchor_reached
    reset_delta_id  UUID REFERENCES state_deltas(id) ON DELETE SET NULL,  -- 执行本轮重置的 system_loop_reset Delta
    start_snapshot_id UUID REFERENCES state_snapshots(id) ON DELETE SET NULL, -- 本轮起始 baseline（精确恢复锚点状态的依据）
    archive_snapshot_id UUID REFERENCES state_snapshots(id) ON DELETE SET NULL, -- 轮末归档快照
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, loop_no)
);

-- ============================================================================
-- 8. 渲染版本 / 校审
-- ============================================================================
CREATE TABLE chapter_versions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    chapter_id      UUID NOT NULL,
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version         INTEGER NOT NULL,
    content         TEXT NOT NULL,
    word_count      INTEGER NOT NULL DEFAULT 0,
    state_version   BIGINT,                               -- 本版正文渲染时所依据的全局状态版本（血缘追溯）
    beat_map        JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_current      BOOLEAN NOT NULL DEFAULT TRUE,
    render_params   JSONB,
    plan_version_id UUID,                                 -- 本版正文依据的规划版本（与 state_version 一起构成血缘）
    source          VARCHAR(20) NOT NULL DEFAULT 'render'  -- 版本来源：render/rerender/polish/rollback（FR-REN-05 要求标 manual_edit）
                    CHECK (source IN ('render','rerender','polish','rollback')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (chapter_id, version),
    UNIQUE (chapter_id, id),                              -- review_reports 组合外键目标
    CONSTRAINT fk_version_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_versions_chapter ON chapter_versions (chapter_id, is_current);
-- 一章至多一个 current 正文版本（真库 T7 实证后补）
CREATE UNIQUE INDEX uq_chapter_one_current ON chapter_versions (chapter_id) WHERE is_current;

CREATE TABLE review_reports (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,  -- 冗余归属：跨章统计不必回表章节
    chapter_id      UUID NOT NULL,
    chapter_version_id UUID NOT NULL,                     -- 校审必须绑定具体正文版本（v1.2.1 改为非空）
    round           SMALLINT NOT NULL DEFAULT 1,
    state_version   BIGINT NOT NULL DEFAULT 0,            -- 校审时的全局状态版本（判定可复现的基准）
    profile_snapshot JSONB,                               -- 校审当时生效的 PlatformProfile 全量快照（标准变更可复现历史判定）
    hard_checks     JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 仅指结构化硬校验结果（PRD 8 三层中的第一层）
    hard_passed     BOOLEAN NOT NULL DEFAULT FALSE,
    text_checks     JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 正文一致性检查结果（第二层，允许误报/漏报，含置信度）
    total_score     NUMERIC(5,1),
    dimensions      JSONB NOT NULL DEFAULT '{}'::jsonb,
    passed          BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_review_version FOREIGN KEY (chapter_id, chapter_version_id) REFERENCES chapter_versions (chapter_id, id) ON DELETE RESTRICT
    -- chapter_version_id 已改非空，故引用动作必须为 RESTRICT（不许删被校审引用的正文版本）；SET NULL 与非空列组合只会产生误导性报错（复测 R3 实证）
);
CREATE INDEX idx_reviews_chapter ON review_reports (chapter_id, round);

CREATE TABLE review_issues (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,  -- 冗余归属
    chapter_id      UUID NOT NULL,                        -- 冗余章节：不必经 report 回表
    report_id       UUID NOT NULL REFERENCES review_reports(id) ON DELETE CASCADE,
    beat_id         UUID REFERENCES beats(id) ON DELETE SET NULL,
    dimension       review_dimension NOT NULL,
    severity        issue_severity NOT NULL DEFAULT 'medium',
    evidence        TEXT,
    fix_instruction TEXT,
    resolved        BOOLEAN NOT NULL DEFAULT FALSE,
    resolved_by     VARCHAR(20),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_issues_report ON review_issues (report_id, resolved);

-- ============================================================================
-- 8.5 渲染任务与逐 Beat 渲染运行（断点续渲与渲染幂等的持久化模型）
-- ============================================================================
CREATE TYPE render_job_status AS ENUM ('queued','running','succeeded','failed','cancelled');

CREATE TABLE render_jobs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id      UUID NOT NULL,
    job_type        VARCHAR(20) NOT NULL DEFAULT 'render_chapter',  -- render_chapter / rerender_beat / review
    beat_id         UUID,                                          -- rerender_beat 时指定
    status          render_job_status NOT NULL DEFAULT 'queued',
    attempt         SMALLINT NOT NULL DEFAULT 0,
    max_attempts    SMALLINT NOT NULL DEFAULT 3,
    idempotency_key VARCHAR(80) NOT NULL,                          -- 同键重复提交返回原任务，不重复调用模型
    payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_error      TEXT,
    locked_at       TIMESTAMPTZ,                                   -- worker 抢占时间，超时视为可重抢
    locked_by       VARCHAR(60),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ,
    UNIQUE (project_id, idempotency_key),
    CONSTRAINT fk_job_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_job_beat    FOREIGN KEY (project_id, beat_id) REFERENCES beats (project_id, id) ON DELETE SET NULL (beat_id)
);
CREATE INDEX idx_jobs_status ON render_jobs (status, created_at);

CREATE TABLE beat_render_runs (   -- 每个 Beat 的每次渲染一行：断点续渲 = 跳过已有 succeeded 的 run
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    render_job_id   UUID NOT NULL REFERENCES render_jobs(id) ON DELETE CASCADE,
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id      UUID NOT NULL,
    beat_id         UUID NOT NULL,
    spec_id         UUID REFERENCES beat_render_specs(id) ON DELETE SET NULL,
    spec_version    INTEGER,                                       -- 渲染时所用 Spec 版本（血缘）
    chapter_version_id UUID,                                       -- 本 run 最终并入的正文版本（断点续渲与版本血缘）
    state_version   BIGINT,                                        -- 渲染时所依据的全局状态版本
    content         TEXT,                                          -- 本 Beat 渲染文本（组装进 chapter_versions 前的中间产物）
    model           VARCHAR(80),
    prompt_template VARCHAR(60),
    prompt_version  VARCHAR(20),
    usage_record_id BIGINT REFERENCES usage_records(id) ON DELETE SET NULL,
    is_current      BOOLEAN NOT NULL DEFAULT TRUE,                 -- 同一 Beat 至多一个 current run（见部分唯一索引）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_run_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_run_beat    FOREIGN KEY (project_id, beat_id) REFERENCES beats (project_id, id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX uq_beat_run_current ON beat_render_runs (beat_id) WHERE is_current;
CREATE INDEX idx_runs_job ON beat_render_runs (render_job_id);

-- ============================================================================
-- 9. 题材插件：时间循环死亡定点
-- ============================================================================
CREATE TABLE death_anchors (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    character_id    UUID NOT NULL,
    loop_iteration  INTEGER NOT NULL,
    death_time      VARCHAR(100),
    death_cause     TEXT,
    changed_variables JSONB NOT NULL DEFAULT '[]'::jsonb,
    result          VARCHAR(20) NOT NULL DEFAULT 'still_dead',
    chapter_no      INTEGER,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, character_id, loop_iteration),
    CONSTRAINT fk_anchor_char FOREIGN KEY (project_id, character_id) REFERENCES characters (project_id, id) ON DELETE CASCADE
);

-- ============================================================================
-- 10. 章节语义召回
-- ============================================================================
CREATE TABLE chapter_chunks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id      UUID NOT NULL,
    chunk_seq       INTEGER NOT NULL,
    content         TEXT NOT NULL,
    facts           JSONB NOT NULL DEFAULT '[]'::jsonb,
    embedding       VECTOR(1536),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_chunk_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_chunks_project ON chapter_chunks (project_id, chapter_id);
-- CREATE INDEX idx_chunks_embedding ON chapter_chunks USING hnsw (embedding vector_cosine_ops);

-- ============================================================================
-- 10.5 运营支撑：对标白名单 / 行为事件（成功指标埋点）
-- ============================================================================
CREATE TABLE benchmark_works (   -- MarketFit 只能引用本表 id（FR-ONB-02 白名单的数据源）
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title           VARCHAR(200) NOT NULL,
    platform_id     VARCHAR(30) REFERENCES platform_profiles(id),
    genre_primary   VARCHAR(30),
    genre_tags      TEXT[] NOT NULL DEFAULT '{}',
    synopsis        TEXT,
    why_benchmark   TEXT,          -- 入选理由（卖点结构/数据表现），供差异点分析引用
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (platform_id, title)
);

CREATE TABLE analytics_events (   -- 产品指标事件流（留存/采纳率/重roll率等，PRD 1.5 的测量基础）
    id              BIGSERIAL PRIMARY KEY,
    user_id         UUID REFERENCES users(id) ON DELETE SET NULL,
    project_id      UUID REFERENCES projects(id) ON DELETE SET NULL,
    event_type      VARCHAR(60) NOT NULL,   -- option_shown/option_chosen/option_rerolled/custom_input/chapter_finalized/rollback_executed...
    payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_events_type_time ON analytics_events (event_type, created_at);
CREATE INDEX idx_events_project ON analytics_events (project_id, created_at);

-- ============================================================================
-- 11. 审计防改与归属校验触发器（防业务层误改，不承诺防 DBA 篡改；权限侧另见 PRD 第10章）
-- ============================================================================
CREATE OR REPLACE FUNCTION guard_delta_log() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'state_deltas is append-only: DELETE forbidden';
    END IF;
    -- committed 之后，仅允许回滚流程写入 status->superseded 与 superseded_* 字段
    IF OLD.status = 'committed' AND NEW.status = 'superseded' THEN
        IF NEW.changes IS DISTINCT FROM OLD.changes
           OR NEW.seq IS DISTINCT FROM OLD.seq
           OR NEW.state_version IS DISTINCT FROM OLD.state_version THEN
            RAISE EXCEPTION 'committed delta content is immutable';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.status IN ('committed','superseded') THEN
        RAISE EXCEPTION 'committed/superseded delta is immutable';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_guard_delta_log
    BEFORE UPDATE OR DELETE ON state_deltas
    FOR EACH ROW EXECUTE FUNCTION guard_delta_log();

CREATE OR REPLACE FUNCTION guard_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_guard_usage
    BEFORE UPDATE OR DELETE ON usage_records
    FOR EACH ROW EXECUTE FUNCTION guard_append_only();

-- delta_items 防改：禁止 DELETE；UPDATE 仅允许 entity_id 由 NULL 回填（新建实体落库）这一种
CREATE OR REPLACE FUNCTION guard_delta_items() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'delta_items is append-only: DELETE forbidden';
    END IF;
    IF OLD.entity_id IS NULL AND NEW.entity_id IS NOT NULL
       AND NEW.delta_id IS NOT DISTINCT FROM OLD.delta_id
       AND NEW.entity_type IS NOT DISTINCT FROM OLD.entity_type
       AND NEW.field IS NOT DISTINCT FROM OLD.field
       AND NEW.to_value IS NOT DISTINCT FROM OLD.to_value
       AND NEW.from_value IS NOT DISTINCT FROM OLD.from_value THEN
        RETURN NEW;  -- 新建实体回填 entity_id，放行
    END IF;
    RAISE EXCEPTION 'delta_items is immutable except entity_id backfill';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_guard_delta_items
    BEFORE UPDATE OR DELETE ON delta_items
    FOR EACH ROW EXECUTE FUNCTION guard_delta_items();

-- delta_items 归属校验：entity_id 指向的实体必须属于同一 project（真库 T6 实证后补；多态引用无 FK 解法，用触发器）
CREATE OR REPLACE FUNCTION validate_delta_item_project() RETURNS trigger AS $$
DECLARE
    ent_project UUID;
BEGIN
    IF (SELECT project_id FROM state_deltas WHERE id = NEW.delta_id) IS DISTINCT FROM NEW.project_id THEN
        RAISE EXCEPTION 'delta_item project_id does not match its delta';
    END IF;
    IF NEW.entity_id IS NULL THEN
        RETURN NEW;  -- 新建实体（entity_key），落库回填时再验
    END IF;
    CASE NEW.entity_type
        WHEN 'character'      THEN SELECT project_id INTO ent_project FROM characters WHERE id = NEW.entity_id;
        WHEN 'item_holding'   THEN SELECT project_id INTO ent_project FROM items WHERE id = NEW.entity_id;
        WHEN 'thread'         THEN SELECT project_id INTO ent_project FROM plot_threads WHERE id = NEW.entity_id;
        WHEN 'foreshadow'     THEN SELECT project_id INTO ent_project FROM foreshadows WHERE id = NEW.entity_id;
        WHEN 'truth_fragment' THEN SELECT project_id INTO ent_project FROM truth_fragments WHERE id = NEW.entity_id;
        WHEN 'goal'           THEN SELECT project_id INTO ent_project FROM goals WHERE id = NEW.entity_id;
        ELSE RETURN NEW;  -- relationship/knowledge/timeline/world 的实体引用由 StateService 校验+巡检覆盖
    END CASE;
    IF ent_project IS NULL THEN
        RAISE EXCEPTION 'delta_item references non-existent % %', NEW.entity_type, NEW.entity_id;
    END IF;
    IF ent_project <> NEW.project_id THEN
        RAISE EXCEPTION 'delta_item cross-project reference forbidden: % belongs to another project', NEW.entity_id;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_validate_delta_item_project
    BEFORE INSERT OR UPDATE OF entity_id ON delta_items
    FOR EACH ROW EXECUTE FUNCTION validate_delta_item_project();

-- ============================================================================
-- 12. 种子数据
-- ============================================================================
INSERT INTO platform_profiles (id, name, chapter_word_min, chapter_word_max, hook_min_score,
        emotion_fit_min, review_pass_score, pacing_gap_words, water_gap_words, ooc_similarity_min, extra_rules)
VALUES
    ('fanqie', '番茄小说', 2000, 2500, 7.0, 70, 70, 1000, 1500, 0.60, '{
        "daily_words_suggest": [4000, 6000],
        "golden_three": {"first_conflict_within_chars": 500, "hook_ch1_required": true, "first_payoff_by_chapter": 3},
        "payoff_density": "per_chapter_min_1",
        "dialogue_ratio": [0.35, 0.55],
        "director_weights": {"emotion": 1.2, "pacing": 1.2},
        "narrative_style": "短段落、强口语感、移动端易读、忌大段景物描写",
        "title_max_chars": 12, "blurb_max_chars": 100,
        "content_scale": "violence_gore_restrained, 尺度检查开启"
    }'::jsonb),
    ('qidian', '起点中文网', 2000, 3000, 6.0, 60, 70, 1200, 1800, 0.60, '{
        "daily_words_suggest": [4000, 4000],
        "golden_three": {"first_conflict_within_chars": 1000, "hook_ch1_required": true, "first_payoff_by_chapter": 3},
        "payoff_density": "per_2chapters_min_1",
        "dialogue_ratio": [0.30, 0.50],
        "director_weights": {"narrative": 1.15, "foreshadow_balance": 1.15},
        "narrative_style": "段落可略长、容忍设定铺陈、文风密度要求更高",
        "title_max_chars": 15, "blurb_max_chars": 200,
        "content_scale": "standard, 通用敏感词硬校验"
    }'::jsonb);

INSERT INTO genres (code, name, dimension, plugin_key, enabled_mvp, sort_order) VALUES
    ('apocalypse',    '末世',   'world',     'apocalypse',   TRUE,  1),
    ('modern_city',   '都市',   'world',     NULL,           FALSE, 2),
    ('xuanhuan',      '玄幻',   'world',     NULL,           FALSE, 3),
    ('xianxia',       '仙侠',   'world',     NULL,           FALSE, 4),
    ('scifi',         '科幻',   'world',     NULL,           FALSE, 5),
    ('history',       '历史',   'world',     NULL,           FALSE, 6),
    ('game',          '游戏',   'world',     NULL,           FALSE, 7),
    ('infinite_flow', '无限流', 'world',     NULL,           FALSE, 8),
    ('suspense',      '悬疑',   'narrative', 'suspense',     TRUE,  11),
    ('time_loop',     '时间循环', 'narrative', 'time_loop',  TRUE,  12),
    ('light_comedy',  '轻喜剧', 'narrative', 'light_comedy', TRUE,  13),
    ('romance',       '言情',   'narrative', NULL,           FALSE, 14),
    ('hot_blooded',   '热血',   'narrative', NULL,           FALSE, 15),
    ('slice_of_life', '日常',   'narrative', NULL,           FALSE, 16),
    ('revenge',       '复仇爽', 'narrative', NULL,           FALSE, 17);

-- 开发模式种子用户（AUTH_MODE=dev 时注入；prod 上线前必须停用，见 PRD 发布门槛）
INSERT INTO users (id, email, nickname, plan)
VALUES ('00000000-0000-0000-0000-000000000001', 'dev@noveldirector.local', '开发测试用户', 'pro');

COMMIT;

-- ============================================================================
-- 开发备忘（与 PRD 对应，不可省略的实现纪律）
-- 1. 状态写入唯一路径（StateService 事务）:
--    校验基准版本 -> 写 state_deltas + delta_items -> 应用明细到当前状态表
--    -> projects.state_version+1 -> 派生 beat_render_specs/beat_delta_items
--    -> 章定稿时写 state_snapshots（缓存）。禁止绕过 Delta 改当前状态表。
-- 2. 状态恢复 = 从 initial 快照（v0）按 seq 重放当前分支 committed 的 delta_items；
--    快照命中时从最近快照续放。恢复结果必须与当前状态表逐表校验（M1 自动化测试）。
-- 3. 回滚（PRD 5.6）: 目标版本之后、当前分支的 committed Delta 批量置 superseded
--    （写 superseded_by=rollback_records.id）-> 受影响章节置 invalidated
--    -> current_branch+1、state_version 继续递增（回滚本身记一条 system_auto Delta 说明）
--    -> 按目标版本重放刷新当前状态表。正文版本（chapter_versions）不随回滚删除，
--      仅 is_current 置否——“恢复旧正文”与“回滚剧情状态”是两个独立操作。
-- 4. 轮次切换（时间循环）: 一条 system_loop_reset Delta 完成：归档本轮（loop_iterations
--    + loop_archive 快照）-> per_loop 状态按圣经保留规则重置 -> persistent/global 不动
--    -> projects.current_loop+1。重置规则以 WorldBible 中回溯四件套为准。
-- 5. goals 层级合法性: FK 只能保证同项目父子关系；“parent 恰高一层”由 StateService
--    写入校验 + 每日一致性巡检 SQL 保证（巡检 SQL 随服务代码维护）。
-- 6. 幂等: 导演选项生成、Delta 提交、渲染任务均以 idempotency_key 去重；
--    同键重试返回首次结果，不重复落库、不重复记 usage_records。
-- ============================================================================
