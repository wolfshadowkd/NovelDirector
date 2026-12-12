-- ============================================================================
-- NovelDirector — AI 商业网文共创平台 数据库 DDL
-- 数据库: PostgreSQL 16+（需 pgvector 扩展）
-- 版本: 与《产品系统设计文档 v2.0》同步的完整定义，配套文档：产品系统设计文档-v2.0.md
-- 本文件为全量定义（66 表 / 26 枚举），是数据结构的唯一事实源。
-- 一致性: 本文件由 backend/tests/test_schema_doc_contract.py 逐表逐列比对 head 库
--   （表 / 列 / 类型 / 可空性 / 枚举取值 / 唯一与外键约束）；改结构必须同时改这里，
--   否则该测试失败。文件本身也必须在空库 `psql -f` 一次跑通，否则同样视为漂移。
-- 删除政策（设计决定）: projects / users 只归档不硬删（与 append-only 审计表互斥）；
--   业务层禁止对这两张表执行 DELETE，账号注销走状态标记 + 数据导出后匿名化。
-- 核心结构说明:
--   1) 叙事三层契约: 推进决策(choice_options) / StateDelta(state_deltas+delta_items 明细)
--      / BeatRenderSpec(beat_render_specs + beat_delta_items 呈现分配)
--   2) 跨项目完整性: 关键实体建 (project_id, id) 唯一约束，下游一律组合外键
--   3) 回滚事实源 = 已提交 Delta 日志重放；state_snapshots 仅为加速缓存；
--      回滚走 rollback_records + Delta 置 superseded + 后续章节置 invalidated，版本只增不减
--   4) 时间循环作用域模型: 状态分 global / persistent_across_loops / per_loop，
--      轮次切换由 system_loop_reset 类型的 Delta 执行并归档 (loop_iterations)
--   5) 会话基准版本、轮次状态机持久化 (director_turns)、提交幂等键、审计表防改触发器
-- 执行: psql -v ON_ERROR_STOP=1 -f schema-v2.sql
-- ============================================================================

BEGIN;

CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS vector;

-- ----------------------------------------------------------------------------
-- 枚举类型
-- ----------------------------------------------------------------------------
CREATE TYPE project_status      AS ENUM ('planning','serializing','paused','finished','archived');
CREATE TYPE chapter_status      AS ENUM ('outlined','directing','goal_reached','rendered','reviewing','fixing','finalized','published','invalidated','ready_to_render');  -- goal_reached：本章目标已达成待收束；ready_to_render：契约齐备待渲染
CREATE TYPE character_role      AS ENUM ('protagonist','deuteragonist','antagonist','supporting','minor');
CREATE TYPE character_status    AS ENUM ('alive','dead','missing','unknown');
CREATE TYPE goal_level          AS ENUM ('book','volume','chapter','scene');
CREATE TYPE goal_status         AS ENUM ('pending','active','achieved','failed','abandoned');
CREATE TYPE thread_type         AS ENUM ('main','sub','romance','mystery','growth');
CREATE TYPE thread_state        AS ENUM ('open','advancing','climax','closed','abandoned');
CREATE TYPE foreshadow_state    AS ENUM ('planned','planted','reinforced','misdirected','revealed','closed','abandoned');
CREATE TYPE scene_outcome       AS ENUM ('win','lose','win_at_cost','revelation','draw');
CREATE TYPE option_type         AS ENUM ('advance_main','character_growth','conflict_escalation','foreshadow','relief_humor','reversal');
CREATE TYPE delta_status        AS ENUM ('proposed','previewed','confirmed','committed','rejected','superseded');
CREATE TYPE delta_source        AS ENUM ('system_option','user_custom','system_auto','system_loop_reset','custom_input','review_fix','rollback','actor_agent');  -- review_fix：校审驱动的事实修正（作者确认后提交）；custom_input：作者自由输入；rollback：回滚补偿
CREATE TYPE delta_item_entity   AS ENUM ('character','relationship','item_holding','knowledge','thread','foreshadow','timeline','truth_fragment','world','goal','character_goal');
CREATE TYPE presentation_mode   AS ENUM ('enact','mention','consequence','offstage');
CREATE TYPE turn_stage          AS ENUM ('options_generated','option_previewed','delta_validating','delta_confirmed','committed','rejected');
CREATE TYPE session_status      AS ENUM ('active','rendering','closed');
CREATE TYPE retention_scope     AS ENUM ('global','persistent_across_loops','per_loop');
CREATE TYPE review_dimension    AS ENUM ('hook','emotion_fit','pacing','payoff_density','ooc','water','pov','other');
CREATE TYPE issue_severity      AS ENUM ('low','medium','high');
CREATE TYPE item_action         AS ENUM ('gain','lose','use','destroy','transfer');
CREATE TYPE agent_tier          AS ENUM ('A','B','C','none');
CREATE TYPE performance_status  AS ENUM ('running','awaiting_author','adopted','rerolled','aborted');
CREATE TYPE proposal_outcome    AS ENUM ('pending','adopted','rejected','blocked','replaced');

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
    confidence_block_threshold NUMERIC(3,2) NOT NULL DEFAULT 0.80,  -- 第二层语义检查置信阈值：≥ 此值拦截、低于此值提示由作者终裁
    extra_rules         JSONB NOT NULL DEFAULT '{}'::jsonb,
    narrative_guidelines TEXT,                             -- 平台打法级指导：读者心智/开篇打法/钩子策略，注入 Narrator 与 Reviewer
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
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id                 UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title                   VARCHAR(200),
    seed_idea               TEXT NOT NULL,
    -- Kernel 当前值（Stage 1 方案：一份带状态的文档；草稿原地改、不升版，见 kernel_version 注释）。
    -- 每个业务字段是 {value, status, source}；十项必须存在，resolution_direction /
    -- creative_boundaries 允许 value=null + status=unknown。
    kernel                  JSONB NOT NULL DEFAULT '{}'::jsonb,
    protagonist_id          UUID,                             -- 主角引用（FK 在 characters 后补）：内核里的角色指针，不是 Kernel 文档字段
    genre_primary           VARCHAR(30) REFERENCES genres(code),
    genre_tags              TEXT[] NOT NULL DEFAULT '{}',
    genre_plugin            VARCHAR(30),
    platform_id             VARCHAR(30) REFERENCES platform_profiles(id),
    tone                    JSONB NOT NULL DEFAULT '{"humor":0.5,"suspense":0.5,"darkness":0.5,"passion":0.5}'::jsonb,
    word_count_target       INTEGER,
    pov_mode                VARCHAR(50) NOT NULL DEFAULT 'third_limited',
    story_scale             VARCHAR(50) NOT NULL DEFAULT 'long',
    chapter_word_target     INTEGER NOT NULL DEFAULT 2500,
    opening_style           VARCHAR(50) NOT NULL DEFAULT 'auto',
    -- 三层压力体系的 L0「压力法则」（v4.0 P0-2）：全书一份，随卷扩写走版本号。
    -- 只放杀伤规则 / 对手 / 倒计时池 / 代价表 / 地点引用 / 升级阶梯，不放任何具体情节。
    -- L1 本章压力包不进新表，存在 plan_versions.plan_snapshot.chapters[].pressure 里。
    pressure_canon          JSONB NOT NULL DEFAULT '{}'::jsonb,
    pressure_canon_version  INTEGER NOT NULL DEFAULT 0,
    -- 全书卷级升级阶梯（设计）：每项 {volume_no, title, arena, goal, central_conflict,
    -- exit_criteria[], exit_state, soft_chapter_budget{min_chapters,max_chapters}}。
    -- 建书只把第一阶物化成 goals(level='volume')，之后每封一卷才抬下一阶。
    -- 设计与事实分开存：作者改阶梯不会篡改已封的卷。
    volume_ladder           JSONB NOT NULL DEFAULT '[]'::jsonb,
    total_words             INTEGER NOT NULL DEFAULT 0,
    status                  project_status NOT NULL DEFAULT 'planning',
    state_version           BIGINT NOT NULL DEFAULT 0,      -- 全局状态版本：只增不减，回滚也不回退（见 rollback_records）
    current_branch          INTEGER NOT NULL DEFAULT 1,     -- 当前叙事分支号，回滚产生新分支
    current_loop            INTEGER NOT NULL DEFAULT 1,     -- 时间循环题材：当前轮次（非循环题材恒为 1）
    analysis_result         JSONB,
    selling_points          JSONB,
    setup_state             JSONB NOT NULL DEFAULT '{}'::jsonb,  -- 开书向导进度与各步草稿（可中断续填）
    author_intent           TEXT,                                 -- 全书意图（作者意图控制面，FR-DIR-13；独立于 Contract，不属于规则）
    current_focus           TEXT,                                 -- 当前焦点：最近 1-3 章的注意力方向（FR-DIR-13）
    kernel_version          INTEGER NOT NULL DEFAULT 0,           -- Kernel 当前版本：0=尚未确认；每次确认 +1 并存对应版本快照（project_snapshots），不存在无快照的版本号
    contract_version        INTEGER NOT NULL DEFAULT 0,           -- Contract 当前版本：语义同 kernel_version
    bible_version           INTEGER NOT NULL DEFAULT 0,           -- Story Bible 当前版本：0=尚未确认；确认时前移（Architecture v2）
    opening_conditions      JSONB,                                -- 开局镜头（OpeningSelection）：
    -- {opening_conditions_version, variation_axis(stage|position|manual),
    --  options[]{option_id, when, preview(≤60字), pacing_gain, pacing_cost, is_recommended},
    --  chosen_option_id, manual_opening, confirmed}
    -- 一个镜头只回答「从哪一刻、以什么画面开始」；人物、地点、规矩全部交给 Bible 骨架。
    -- 镜头文本整段喂进 Bible 提示词当硬约束：画面里的人与地，骨架必须承接。
    -- 选中后由 /opening/pack 一次生成 Bible 骨架 + Genesis；这一列只存选中的那一份。
    -- confirmed = true 才算作者定过，未确认不许冻结 Genesis。NULL = 还没选开局。
    genesis                 JSONB,                                -- Genesis 文档（提示词 §4 Schema）：
    -- {genesis_version, lifecycle_status(draft|confirmed|superseded),
    --  metadata{story_id, opening_option_id, source_versions, confirmed_at},
    --  world_state{conditions[]}, entity_states[]{entity_id, entity_type, existence, attributes},
    --  relationship_states[], inventory_states[], knowledge_states[], active_conditions[],
    --  initialization_manifest[]{domain, status, reason}, unresolved_items[]{field, reason}}
    -- 与开场镜头分工：那一列是「从哪一刻、什么画面开始」，这一列是「那一刻世界是什么样」。
    -- initialization_manifest 区分 initialized / initialized_empty / uninitialized；
    -- 空数组 ≠ 确认为空（只有 initialized_empty + reason 才是「真的没有」）。
    -- story_id 与 state_id 由服务端生成；source_refs 不得依赖数组下标。
    -- lifecycle_status = confirmed 后禁止覆盖，改动只能走新版本 + 重放。NULL = 没做过这一阶段。
    narrative_architecture  JSONB,                                -- Narrative Architecture 文档（设计文档 §5 Schema，另加 metadata）：
    -- {schema_version, stage('narrative_architecture'), design_status(proposed|confirmed|superseded),
    --  metadata{story_id, source_versions, confirmed_at},
    --  story_spine{central_dramatic_question, core_causal_chain[], progression_logic},
    --  narrative_threads[], thread_interactions[],
    --  mystery_architecture{core_mystery, mysteries[], information_policy},
    --  character_architecture[], dramatic_progression, ending_requirements,
    --  unresolved_decisions[], architecture_validation}
    -- 与 Genesis 分工：genesis 是「开局那一刻是什么样」（状态，冻结），这一列是「故事怎么走完」（设计）。
    -- 它是设计文档而不是状态：不进 state_snapshots，建书只把版本与确认时间记进快照的 source_refs。
    -- 每个设计项带 status(confirmed|proposed|unknown) 与 source(user_input|derived|ai_inferred)；
    -- 把 AI 推断写成 confirmed 会让下游 Core Bible / Planning 当既定事实照抄。
    -- local_key 必须唯一且引用完整；character_ref 必须映射到 Bible / Opening Conditions 的真实人物。
    -- design_status = confirmed 后禁止被草案覆盖。NULL = 没做过这一阶段。
    plugin_versions         JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 本书锁定的插件版本 {plugin_key: version}，开书时写入
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at             TIMESTAMP WITH TIME ZONE,
    current_plan_version_id UUID,                                 -- 当前生效的规划版本（FK 在 plan_versions 之后补：规划表在后文建）
    baseline_version        INTEGER NOT NULL DEFAULT 0
    -- 注: 组合外键的目标唯一约束在各实体表内以 (project_id, id) 形式建立
);
CREATE INDEX idx_projects_user ON projects (user_id, status);

CREATE TABLE plugin_registry (   -- 最小插件注册表：版本与兼容性边界。V0 只登记不执行——Reducer/Validator 的接口契约（签名、可写字段、返回结构）在插件阶段另行定义，本表不构成实现依据
    plugin_key      VARCHAR(30) NOT NULL,
    version         VARCHAR(20) NOT NULL,
    kind            VARCHAR(20) NOT NULL CHECK (kind IN ('world','mechanism','structure')),
    name            VARCHAR(50) NOT NULL,
    reducer_key     VARCHAR(50),                          -- 注册的 Reducer 标识（代码侧实现名）
    validator_keys  JSONB NOT NULL DEFAULT '[]'::jsonb,   -- 注册的专项 Validator 标识集
    state_namespace VARCHAR(50),                          -- 该插件可写的状态命名空间（插件 Reducer 只写自有命名空间）
    compat_schema_min INTEGER NOT NULL DEFAULT 1,         -- 兼容的 snapshot 结构版本区间
    compat_schema_max INTEGER NOT NULL DEFAULT 1,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (plugin_key, version)
);

CREATE TABLE project_snapshots (   -- Kernel / Contract 的版本化快照（逻辑对象的版本事实，内容规格见设计文档 6.2 附则）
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

CREATE TABLE project_document_versions (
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
    UNIQUE (project_id, doc_type, version)
);

CREATE TABLE project_doc_pointers (
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    doc_type VARCHAR(40) NOT NULL,
    confirmed_version INTEGER,
    working_version INTEGER NOT NULL DEFAULT 1,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (project_id, doc_type)
);

CREATE TABLE revision_previews (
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

CREATE TABLE usage_records (   -- 模型调用成本账（V0 只记账不计费）
    id               BIGSERIAL PRIMARY KEY,
    user_id          UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    project_id       UUID REFERENCES projects(id) ON DELETE SET NULL,
    node             VARCHAR(30) NOT NULL,
    model            VARCHAR(80) NOT NULL,
    provider         VARCHAR(40),                        -- 模型供应商（成本对账与降级分析）
    request_id       VARCHAR(80),                        -- 网关请求 id，与供应商账单/日志对账
    prompt_template  VARCHAR(60),                        -- 本次调用实际使用的 Prompt 模板名
    prompt_version   VARCHAR(20),                        -- 模板版本（留痕要求）
    input_tokens     INTEGER NOT NULL DEFAULT 0,
    output_tokens    INTEGER NOT NULL DEFAULT 0,
    cost_micros      BIGINT  NOT NULL DEFAULT 0,
    latency_ms       INTEGER,
    schema_ok        BOOLEAN NOT NULL DEFAULT TRUE,
    run_id           UUID,                               -- 执行批次（运行日志五段分离，见设计文档 6.10）
    attempt          SMALLINT NOT NULL DEFAULT 0,        -- 第几次尝试（每次重试独立一行）
    transport_status VARCHAR(10),                       -- ok / failed / timeout
    parse_status     VARCHAR(10),                        -- ok / failed
    semantic_status  VARCHAR(12),                        -- passed / blocked / warned / na
    commit_status    VARCHAR(12),                        -- committed / draft_only / na
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    idempotency_key  VARCHAR(120),
    render_job_id    UUID,                               -- 关联渲染任务（FK 在 render_jobs 之后补：渲染表在后文建）
    round_no         INTEGER
);
CREATE INDEX idx_usage_project_time ON usage_records (project_id, created_at);

-- ============================================================================
-- 2. 世界圣经
-- ============================================================================
CREATE TABLE world_bibles (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL UNIQUE REFERENCES projects(id) ON DELETE CASCADE,
    current_version INTEGER NOT NULL DEFAULT 1,
    rules           JSONB NOT NULL DEFAULT '[]'::jsonb,  -- 闸门条款：[{id,name,content,layer,judge,params,source}]
    contract        JSONB,                              -- Baseline Contract v0 文档（作者约束，提示词 §5 Schema）:
    -- {contract_version, contract_type, compilation_scope, rules[], unresolved_constraints[], change_policy{}}
    -- 与 rules 分工：rules 每条带 judge（闸门能查），contract 每条带 source_refs（可追溯）。
    -- NULL = 这本书还没编译过契约（老项目）；空 rules 数组 = 编译过但一条都没出来。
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

-- 版本表建好后再补 world_bibles 的指针外键（bibles 在前文，无法内联前向引用）
ALTER TABLE world_bibles ADD CONSTRAINT fk_bible_current_version
    FOREIGN KEY (project_id, current_version) REFERENCES world_bible_versions(project_id, version)
    DEFERRABLE INITIALLY DEFERRED;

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
    persona         JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 人格卡扩展（演员层）: {bottom_lines[], voice:{catchphrases[], forbidden[], sample_lines[]}, emotion_baseline{}}
    agent_tier      agent_tier NOT NULL DEFAULT 'none',   -- 演员层分级 A/B/C/none（见设计文档 6.4）
    current_emotion JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 当前情绪当前值 {label, intensity, cause}；经 Delta（field=current_emotion）变更
    first_chapter   INTEGER,
    plugin_data     JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    current_goal    TEXT,
    emotion         VARCHAR(30),
    power_state     JSONB NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (project_id, name),
    UNIQUE (project_id, id)                                -- 组合外键目标
);

CREATE TABLE character_relationships (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id           UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    from_character       UUID NOT NULL,
    to_character         UUID NOT NULL,
    relation_type        VARCHAR(30) NOT NULL,
    affinity             SMALLINT NOT NULL DEFAULT 0 CHECK (affinity BETWEEN -100 AND 100),
    note                 TEXT,
    last_changed_chapter INTEGER,
    trust                SMALLINT NOT NULL DEFAULT 0,
    stance               VARCHAR(30),
    secrets              JSONB NOT NULL DEFAULT '{}'::jsonb,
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

CREATE TABLE character_goals (   -- 人物目标栈（演员层心智状态）：人物自己的目标，不同于 goals 的叙事目标树
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    character_id    UUID NOT NULL,
    horizon         VARCHAR(10) NOT NULL CHECK (horizon IN ('long','mid','scene')),  -- 长期欲望 / 中期目标 / 本场目标
    content         TEXT NOT NULL,
    status          goal_status NOT NULL DEFAULT 'active',
    priority        SMALLINT NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5),
    source          VARCHAR(20) NOT NULL DEFAULT 'author',  -- author / arc_plan / performance（表演中自发形成、经作者确认）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_char_goal_char FOREIGN KEY (project_id, character_id) REFERENCES characters (project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_char_goals ON character_goals (project_id, character_id, status);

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
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id    UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version       INTEGER NOT NULL,
    kind          VARCHAR(20) NOT NULL DEFAULT 'initial',  -- initial / replan / bible_change
    plan_snapshot JSONB NOT NULL,   -- 该版规划全量: Goal 树 + 章纲 + Scene/Beat 计划（规划工件的版本事实）
    note          TEXT,
    created_by    UUID REFERENCES users(id),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    is_current    BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (project_id, version),
    UNIQUE (project_id, id)                                -- 组合外键目标
);

-- 规划版本建好后再补 projects 的指针外键（projects 在前文，无法内联前向引用）
ALTER TABLE projects ADD CONSTRAINT fk_project_plan
    FOREIGN KEY (current_plan_version_id) REFERENCES plan_versions(id) DEFERRABLE INITIALLY DEFERRED;

-- ============================================================================
-- 4. 目标 / 剧情线 / 伏笔 / 真相碎片 / 时间线
-- ============================================================================
CREATE TABLE goals (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id            UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    parent_id             UUID,
    level                 goal_level NOT NULL,
    ref_no                INTEGER,
    title                 VARCHAR(200),
    description           TEXT,
    must_happen           JSONB NOT NULL DEFAULT '[]'::jsonb,
    must_not_happen       JSONB NOT NULL DEFAULT '[]'::jsonb,
    emotion_curve_target  JSONB,
    hook_type             VARCHAR(20),
    promised_payoff       TEXT,
    structural_completion NUMERIC(4,3) NOT NULL DEFAULT 0,
    -- 结构完成度（仅推进阶段语义）: must_happen 覆盖 + 场景结构完整 + 钩子已规划。
    -- 正文的实际字数/情绪呈现不在此字段表达，归 review_reports。禁止混用。
    completion_detail     JSONB,                              -- 覆盖判定明细: 每条 must_happen 的匹配结果/证据/判定者（代码或 LLM+规则版本）
    -- 卷的章号范围是**事后事实**，不是开书前预排的计划：开卷时写 start_chapter，
    -- 封卷时写 end_chapter（由 app/services/volume_state.py 维护）。其他层级为 NULL。
    start_chapter         INTEGER,
    end_chapter           INTEGER,
    status                goal_status NOT NULL DEFAULT 'pending',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    plan_version_id       UUID,
    progress              NUMERIC(5,2) NOT NULL DEFAULT 0,
    CONSTRAINT fk_goal_plan FOREIGN KEY (project_id, plan_version_id) REFERENCES plan_versions(project_id, id) ON DELETE SET NULL (plan_version_id),
    UNIQUE (project_id, id),                               -- 组合外键目标,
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
    -- Architecture v2：伏笔类型 / 影响范围 / 规划窗口 / 证据来源。
    -- `planned` 只来自 Planning，必须等正文证据才能推进到 planted。
    foreshadow_type VARCHAR(30) NOT NULL DEFAULT 'mystery_clue',
    scope           VARCHAR(12) NOT NULL DEFAULT 'book',
    target_window   JSONB NOT NULL DEFAULT '{}'::jsonb,
    source_refs     JSONB NOT NULL DEFAULT '[]'::jsonb,
    related_milestone_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    lifecycle_version INTEGER NOT NULL DEFAULT 1,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_foreshadow_thread FOREIGN KEY (project_id, related_thread_id) REFERENCES plot_threads (project_id, id) ON DELETE SET NULL (related_thread_id)
);
CREATE INDEX idx_foreshadow_scan ON foreshadows (project_id, state, importance, reveal_window_end);

CREATE TABLE truth_fragments (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id              UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    seq                     SMALLINT NOT NULL,
    content                 TEXT NOT NULL,
    reveal_volume           INTEGER,
    reveal_window_start     INTEGER,
    reveal_window_end       INTEGER,
    reveal_method           VARCHAR(30),
    required_foreshadow_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    revealed_chapter        INTEGER,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    revealed_level          SMALLINT NOT NULL DEFAULT 0,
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
    source_delta_item_id UUID,                            -- 产生本事件的 Delta 明细（Canon 溯源；FK 在 delta_items 后补）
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
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id           UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_no           INTEGER NOT NULL,
    title                VARCHAR(200),
    goal_id              UUID,
    status               chapter_status NOT NULL DEFAULT 'outlined',  -- invalidated: 被回滚级联失效，须重走推进
    pov_character        UUID,
    word_count           INTEGER NOT NULL DEFAULT 0,
    length_preset        VARCHAR(10) NOT NULL DEFAULT 'standard' CHECK (length_preset IN ('compact','standard','rich')),  -- 篇幅档位（FR-ONB-08，取值受 PlatformProfile 区间约束）
    reroll_count         SMALLINT NOT NULL DEFAULT 0,          -- 章级重 roll 计数（挂章不挂会话，多会话不失效）
    state_version_before BIGINT,                           -- 本章首个 Delta 提交前的全局版本（重放回滚的目标点）
    state_version_after  BIGINT,
    recap                TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    plan_version_id      UUID,
    goal_reached_at      TIMESTAMP WITH TIME ZONE,
    -- 最近一次质量闸门结果（v4.0 P0-4）：
    -- {verdict, route, failed_checks:[...], must_add:[...], override:{by,at,reason}}
    gate_detail          JSONB,
    -- 所属沙盒舞台（v5.0）。NULL = 旧章节，按旧的章节目标推演。
    sandbox_id           UUID,
    -- 草稿区检查点（v5.0）：候选稿与定稿现场的持久化备份。
    annotations          JSONB NOT NULL DEFAULT '{}',
    CONSTRAINT fk_chapter_plan FOREIGN KEY (project_id, plan_version_id) REFERENCES plan_versions(project_id, id) ON DELETE SET NULL (plan_version_id),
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
    plan_version_id UUID,
    CONSTRAINT fk_scene_plan FOREIGN KEY (project_id, plan_version_id) REFERENCES plan_versions(project_id, id) ON DELETE SET NULL (plan_version_id),
    UNIQUE (chapter_id, seq),
    UNIQUE (chapter_id, id),                               -- beats 组合外键目标,
    UNIQUE (project_id, id),                               -- foreshadows/timeline/deltas 组合外键目标,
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
    delta_summary   TEXT,                                  -- 本 Beat 叙事摘要（脚本卡展示用）,
    plan_version_id UUID,
    CONSTRAINT fk_beat_plan FOREIGN KEY (project_id, plan_version_id) REFERENCES plan_versions(project_id, id) ON DELETE SET NULL (plan_version_id),
    UNIQUE (scene_id, seq),
    UNIQUE (project_id, id),
    CONSTRAINT fk_beat_scene   FOREIGN KEY (chapter_id, scene_id) REFERENCES scenes (chapter_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_beat_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE
);

-- 补 projects.protagonist_id 的复合外键（主角必须属于本项目；置空只清 protagonist_id 列）
ALTER TABLE projects ADD CONSTRAINT fk_projects_protagonist
    FOREIGN KEY (id, protagonist_id) REFERENCES characters (project_id, id) ON DELETE SET NULL (protagonist_id);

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
    CONSTRAINT fk_session_scene   FOREIGN KEY (project_id, scene_id) REFERENCES scenes (project_id, id) ON DELETE SET NULL (scene_id),
    UNIQUE (project_id, id)                                -- 组合外键目标
);
CREATE INDEX idx_sessions_chapter ON director_sessions (chapter_id, status);

CREATE TABLE director_turns (   -- 每一轮推进的阶段留痕（推进状态机的持久化，见设计文档第 10 章）
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id             UUID NOT NULL REFERENCES director_sessions(id) ON DELETE CASCADE,
    turn_no                INTEGER NOT NULL,
    stage                  turn_stage NOT NULL,
    expected_state_version BIGINT,                        -- 本轮开始时的全局状态版本（每轮乐观锁基准，非会话级）
    idempotency_key        VARCHAR(80),                          -- 客户端生成的轮次幂等键，防重试重复生成选项/重复计费
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    project_id             UUID NOT NULL,
    round_no               INTEGER NOT NULL DEFAULT 1,
    degrade_reason         VARCHAR(40),                  -- 这一轮为什么不是模型给的（NULL = 模型给的）；llm_timeout / llm_invalid_json / llm_empty_output / llm_all_options_filtered
    CONSTRAINT fk_turn_session_project FOREIGN KEY (project_id, session_id) REFERENCES director_sessions(project_id, id) ON DELETE CASCADE,
    UNIQUE (session_id, turn_no),
    UNIQUE (session_id, idempotency_key),
    UNIQUE (project_id, id)                                -- 组合外键目标
);

CREATE TABLE state_deltas (   -- append-only 状态变更日志：回滚与审计的事实源（见文末触发器）
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    seq               BIGSERIAL UNIQUE,                     -- 全局提交序号（单调递增，重放按 seq 顺序）
    project_id        UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    branch_no         INTEGER NOT NULL DEFAULT 1,           -- 所属叙事分支（回滚后新分支递增）
    loop_no           INTEGER NOT NULL DEFAULT 1,           -- 所属时间循环轮次（与 branch_no 严格区分：branch=作者回滚世代，loop=世界内轮次；非循环题材恒为 1）
    chapter_id        UUID,
    scene_id          UUID,
    session_id        UUID REFERENCES director_sessions(id) ON DELETE SET NULL,
    source            delta_source NOT NULL DEFAULT 'system_option',
    status            delta_status NOT NULL DEFAULT 'proposed',
    changes           JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 传输/展示用汇总（权威明细在 delta_items）
    user_custom_input TEXT,
    validation_report JSONB,
    idempotency_key   VARCHAR(80),                          -- 提交幂等键：同键重复提交返回首次结果，不重复落库/计费
    state_version     BIGINT,                               -- 提交成功后对应的全局状态版本
    superseded_at     TIMESTAMPTZ,                          -- 被回滚取代的时间（仅回滚流程可写，见触发器）
    superseded_by     UUID,                                 -- 指向 rollback_records.id
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    committed_at      TIMESTAMPTZ,
    actor_user_id     UUID REFERENCES users(id) ON DELETE SET NULL,
    payload_hash      VARCHAR(64),
    event_kind        VARCHAR(16) NOT NULL DEFAULT 'fact',
    correction_of     UUID REFERENCES state_deltas(id) ON DELETE SET NULL,
    UNIQUE (project_id, idempotency_key),
    CONSTRAINT fk_delta_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE SET NULL (chapter_id),
    CONSTRAINT fk_delta_session_project FOREIGN KEY (project_id, session_id) REFERENCES director_sessions (project_id, id) ON DELETE SET NULL (session_id),
    CONSTRAINT fk_delta_scene   FOREIGN KEY (chapter_id, scene_id) REFERENCES scenes (chapter_id, id) ON DELETE SET NULL (scene_id),
    UNIQUE (project_id, id)                                -- 组合外键目标
);
CREATE INDEX idx_deltas_replay ON state_deltas (project_id, seq) WHERE status = 'committed';  -- 重放集 = 全部 committed 按 seq；branch_no 仅世代标记（见设计文档 4.7）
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
    -- field 取值按 entity_type 受限（应用层 Pydantic 判别联合 + DB 触发器 trg_validate_delta_item_field 双保险，两处清单必须一致）:
    --   character: status/core_desire/core_fear/flaw/current_emotion/arc/traits/speech_style/plugin_data.*
    --   relationship: affinity/relation_type | knowledge: add/remove | item_holding: gain/lose/use/destroy/transfer
    --   thread: state/progress | foreshadow: plant/reinforce/reveal/close/abandon | truth_fragment: reveal
    --   timeline: add_event | world: rule_exception/plugin_state.* | goal: structural_progress/status
    --   character_goal: add/achieve/abandon/update（人物目标栈，演员层心智状态）
    from_value      JSONB,
    to_value        JSONB,
    reason          TEXT,
    causal_refs     JSONB NOT NULL DEFAULT '[]'::jsonb,   -- 因果引用: [{kind: delta_item|timeline_event, id}] 导致本条变化的先行事实
    must_present    BOOLEAN NOT NULL DEFAULT TRUE,        -- 是否必须在正文呈现：true 者有且仅有一个 enact 主呈现；false 者（如纯幕后事实）可无主呈现,
    UNIQUE (delta_id, seq),
    UNIQUE (project_id, id)                                -- 组合外键目标
);
CREATE INDEX idx_delta_items_entity ON delta_items (entity_type, entity_id);

-- 补 timeline_events 的 Canon 溯源外键（delta_items 此时已建成）
-- 注: timeline_events.source_delta_item_id 在库里没有外键（0016 对齐 schema-v2 时未建，
-- 本文件此前声明过、实现从未生效）。此处按实际结构记录；是否补一条迁移待定。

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
    action_contract JSONB NOT NULL DEFAULT '{}'::jsonb,   -- ActionContract（确定性过滤的依据）:
    -- {actors:[uuid], required_knowledge:[{character_id, fact_key}], referenced_threads:[uuid],
    --  target_entities:[{type, id}], rule_refs:[规则类型...]}
    risk_warning    TEXT,
    scores          JSONB NOT NULL DEFAULT '{}'::jsonb,
    passed_filter   BOOLEAN NOT NULL DEFAULT TRUE,
    filter_reason   TEXT,
    is_chosen       BOOLEAN NOT NULL DEFAULT FALSE,
    state_delta_id  UUID REFERENCES state_deltas(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    source          VARCHAR(20) NOT NULL DEFAULT 'llm',
    dramatic_intent JSONB NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT fk_option_scene FOREIGN KEY (project_id, scene_id) REFERENCES scenes (project_id, id) ON DELETE SET NULL (scene_id),
    CONSTRAINT fk_option_session_project FOREIGN KEY (project_id, session_id) REFERENCES director_sessions (project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_option_turn_project    FOREIGN KEY (project_id, turn_id) REFERENCES director_turns (project_id, id) ON DELETE SET NULL (turn_id),
    CONSTRAINT fk_option_delta_project   FOREIGN KEY (project_id, state_delta_id) REFERENCES state_deltas (project_id, id) ON DELETE SET NULL (state_delta_id)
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
    -- 派生规则: 选项确认后由系统自动从 Delta 明细派生，作者可微调 must_not_include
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
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    beat_id       UUID NOT NULL REFERENCES beats(id) ON DELETE CASCADE,
    delta_item_id UUID NOT NULL REFERENCES delta_items(id) ON DELETE CASCADE,
    spec_id       UUID REFERENCES beat_render_specs(id) ON DELETE SET NULL,  -- 溯源：本分配被哪一版 Spec 采用
    mode          presentation_mode NOT NULL DEFAULT 'enact',
    -- enact 明写呈现（每条明细有且仅有一个 enact 主呈现）/ mention 提及暗示（如伏笔式提前叙述，只能是暗示不得演事实）
    -- consequence 只写后果不重演事件本身 / offstage 幕后发生，正文不写、仅状态生效
    is_primary    BOOLEAN NOT NULL DEFAULT FALSE,
    project_id    UUID NOT NULL,
    chapter_id    UUID NOT NULL,
    CONSTRAINT fk_bdi_beat FOREIGN KEY (project_id, beat_id) REFERENCES beats(project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_bdi_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters(project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_bdi_delta_item FOREIGN KEY (project_id, delta_item_id) REFERENCES delta_items(project_id, id) ON DELETE CASCADE,
    UNIQUE (beat_id, delta_item_id),
    CONSTRAINT chk_primary_is_enact CHECK (NOT is_primary OR mode = 'enact')  -- 主呈现必须是明写（真库 T4c 实证后补）
    -- “每条明细至少一个主呈现（≥1）”是跨行约束，由 StateService 在分配事务内延迟校验，不用索引硬凑
);
-- 一条明细最多一个主呈现（防同一事件被两个 Beat 重演）
CREATE UNIQUE INDEX uq_delta_item_primary ON beat_delta_items (delta_item_id) WHERE is_primary;

-- ============================================================================
-- 6.5 演员层：Beat 表演与人物提议（设计文档 6.9）
-- ============================================================================
CREATE TABLE beat_performances (   -- 一次「一拍表演」的运行记录：契约快照 + 状态 + 采纳去向
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id      UUID NOT NULL,
    scene_id        UUID NOT NULL,
    beat_id         UUID NOT NULL,
    contract        JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 本拍契约快照: {must_happen_refs[], forbidden[], present_characters[], beat_goal}
    status          performance_status NOT NULL DEFAULT 'running',
    rounds_used     SMALLINT NOT NULL DEFAULT 0,
    max_rounds      SMALLINT NOT NULL DEFAULT 3,
    adopted_delta_id UUID REFERENCES state_deltas(id) ON DELETE SET NULL,  -- 采纳后组装出的 Delta
    reroll_of       UUID REFERENCES beat_performances(id) ON DELETE SET NULL,  -- 重演链：本场是某次表演的重演
    cost_micros     BIGINT NOT NULL DEFAULT 0,            -- 本次表演累计成本（熔断依据，见设计文档 15.3）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_perf_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_perf_scene   FOREIGN KEY (chapter_id, scene_id) REFERENCES scenes (chapter_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_perf_beat    FOREIGN KEY (project_id, beat_id) REFERENCES beats (project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_perf_beat ON beat_performances (beat_id, status);

CREATE TABLE actor_proposals (   -- 人物 Agent 的一次结构化提议（见设计文档 4.9）：只有提议权，采纳后才组装 Delta
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    performance_id  UUID NOT NULL REFERENCES beat_performances(id) ON DELETE CASCADE,
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    character_id    UUID NOT NULL,
    round_no        SMALLINT NOT NULL,
    inner_thought   TEXT,                                  -- 仅作者可见（干预的信息基础）
    emotion_shift   JSONB NOT NULL DEFAULT '{}'::jsonb,
    action_text     TEXT,                                  -- 想做什么
    dialogue_text   TEXT,                                  -- 想说什么
    proposed_items  JSONB NOT NULL DEFAULT '[]'::jsonb,    -- Delta 明细草案（与 delta_items 字段同构）
    action_contract JSONB NOT NULL DEFAULT '{}'::jsonb,
    goal_progress_note TEXT,                               -- 这一步对自己哪个目标有什么推进：作者确认 character_goals 新增条目的依据（见设计文档 8.1-5），必须落库
    validation_report JSONB,                               -- 仲裁结果：剔除条目/知识泄漏判定/底线触碰标记
    is_author_possession BOOLEAN NOT NULL DEFAULT FALSE,   -- 作者附身写入的强制提议（见设计文档 4.9）
    outcome         proposal_outcome NOT NULL DEFAULT 'pending',
    usage_record_id BIGINT REFERENCES usage_records(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_proposal_char FOREIGN KEY (project_id, character_id) REFERENCES characters (project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_proposals_perf ON actor_proposals (performance_id, round_no);

-- ============================================================================
-- 7. 快照（缓存）/ 回滚记录 / 循环轮次归档
-- ============================================================================
CREATE TABLE state_snapshots (   -- 加速缓存与检查点，不是回滚的事实源（事实源是 Delta 日志重放）
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id              UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id              UUID,
    state_version           BIGINT NOT NULL,
    branch_no               INTEGER NOT NULL DEFAULT 1,
    snapshot_schema_version INTEGER NOT NULL DEFAULT 1,   -- snapshot JSON 的结构版本，升级时据此迁移/失效
    reducer_version         VARCHAR(30),                           -- 生成本快照的 Reducer 版本（重建兼容判断）
    plugin_versions         JSONB NOT NULL DEFAULT '{}'::jsonb,    -- 生成本快照时生效的插件版本集
    checksum                TEXT,                                  -- snapshot 内容哈希，命中缓存时校验完整性
    snapshot                JSONB NOT NULL,   -- 截至该版本的当前状态全量序列化（重放结果），用于加速恢复/审计对照
    kind                    VARCHAR(20) NOT NULL DEFAULT 'chapter_finalize',
    frozen                  BOOLEAN NOT NULL DEFAULT FALSE,        -- Genesis 标记：kind='initial' 且 frozen=true 者为 L0 资产，永不失效（见设计文档 4.1）
    -- initial（规划批准时生成的运行时 baseline = Genesis）/ chapter_start / chapter_finalize / loop_archive / manual
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    plan_version_id         UUID REFERENCES plan_versions(id) ON DELETE SET NULL,
    UNIQUE (project_id, branch_no, state_version, kind),
    CONSTRAINT fk_snapshot_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE SET NULL (chapter_id)
);

-- 一个项目只能存在一个正式 Genesis（kind='initial' 且 frozen 的快照）
CREATE UNIQUE INDEX uq_one_genesis ON state_snapshots (project_id) WHERE kind = 'initial' AND frozen;

CREATE TABLE narrative_state_entries (   -- 叙事状态派生条目（L3，见设计文档 6.7）：可由 Canon+Plan+Review 重建，禁止作为事实源引用
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind            VARCHAR(30) NOT NULL,   -- thread_progress / arc_progress / promise_status / tension / emotion_curve / payoff_status
    subject_type    VARCHAR(30),            -- thread / character / goal / foreshadow / chapter
    subject_id      UUID,
    value           JSONB NOT NULL DEFAULT '{}'::jsonb,
    source          VARCHAR(20) NOT NULL DEFAULT 'derived',  -- rule / reviewer / derived
    confidence      NUMERIC(3,2),           -- 语义来源必填（应用层校验）；规则派生可空表示确定
    state_version   BIGINT NOT NULL DEFAULT 0,  -- 计算时依据的全局状态版本（过期条目据此失效）
    computed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, kind, subject_type, subject_id, state_version)
);
CREATE INDEX idx_nse_project_kind ON narrative_state_entries (project_id, kind, state_version DESC);

CREATE TABLE rollback_records (   -- 每次回滚的审计记录（见设计文档 4.7）
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id              UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    from_state_version      BIGINT NOT NULL,                   -- 回滚前版本
    target_state_version    BIGINT NOT NULL,                 -- 回滚目标版本（目标章 state_version_before）
    new_branch_no           INTEGER NOT NULL,                     -- 回滚后新分支号（= 旧 current_branch + 1）
    invalidated_chapter_ids JSONB NOT NULL DEFAULT '[]'::jsonb,  -- 被级联置 invalidated 的章节
    superseded_delta_count  INTEGER NOT NULL DEFAULT 0,
    reason                  TEXT,
    created_by              UUID REFERENCES users(id),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_branch_no        INTEGER,
    target_branch_no        INTEGER,
    rollback_delta_id       UUID REFERENCES state_deltas(id) ON DELETE SET NULL
);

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

CREATE TABLE narrative_branches (   -- 叙事分支台账：回滚即开新分支，branch_no 只增不减
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id         UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    branch_no          INTEGER NOT NULL,
    parent_branch_id   UUID REFERENCES narrative_branches(id) ON DELETE SET NULL,
    fork_state_version BIGINT NOT NULL,                   -- 分叉点的全局状态版本
    reason             TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, branch_no)
);
CREATE INDEX idx_branches_project ON narrative_branches (project_id, branch_no);

-- ============================================================================
-- 8. 渲染版本 / 校审
-- ============================================================================
CREATE TABLE chapter_versions (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    chapter_id       UUID NOT NULL,
    project_id       UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version          INTEGER NOT NULL,
    content          TEXT NOT NULL,
    word_count       INTEGER NOT NULL DEFAULT 0,
    state_version    BIGINT NOT NULL,                      -- 本版正文渲染时所依据的全局状态版本（血缘追溯）
    context_versions JSONB,                               -- 创作上下文版本快照（G6 校验依据）: {kernel_version, bible_version, contract_version, plan_version, profile_id, profile_version, genesis_snapshot_id, plugin_versions}
    beat_map         JSONB NOT NULL DEFAULT '{}'::jsonb,
    edit_kind        VARCHAR(20),                         -- render / manual_edit（直改通道 FR-REN-05）/ polish；空=未标注
    is_current       BOOLEAN NOT NULL DEFAULT TRUE,
    -- 质量闸门（v4.0 P0-4）：NULL=历史/未过闸，passed / rejected / overridden。
    -- needs_human 时写一行 is_current=false + 'rejected'，作者的工作不会被静默丢弃。
    gate_status      VARCHAR(20),
    render_params    JSONB,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    plan_version_id  UUID REFERENCES plan_versions(id) ON DELETE SET NULL,
    source           VARCHAR(20) NOT NULL DEFAULT 'render',
    UNIQUE (chapter_id, version),
    UNIQUE (chapter_id, id),                              -- review_reports 组合外键目标,
    CONSTRAINT fk_version_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters (project_id, id) ON DELETE CASCADE,
    UNIQUE (project_id, id)                                -- 组合外键目标
);
CREATE INDEX idx_versions_chapter ON chapter_versions (chapter_id, is_current);
-- 一章至多一个 current 正文版本（真库 T7 实证后补）
CREATE UNIQUE INDEX uq_chapter_one_current ON chapter_versions (chapter_id) WHERE is_current;

-- 回合级执行断点（v4.0 P2）：进程重启不再让整章从 Turn 1 重来。
-- 内存里的 _EXECUTION_STATE_CACHE 只是 L1 缓存，DB 是 L2。
CREATE TABLE chapter_execution_checkpoints (
    project_id  UUID NOT NULL,
    chapter_id  UUID NOT NULL,
    turn_no     INTEGER NOT NULL,
    state       JSONB NOT NULL,                            -- RuntimeState 快照 + 正文 + 回合史
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chapter_id, turn_no),
    CONSTRAINT fk_checkpoint_chapter FOREIGN KEY (project_id, chapter_id)
        REFERENCES chapters (project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_execution_checkpoints_latest
    ON chapter_execution_checkpoints (chapter_id, turn_no DESC);

CREATE TABLE review_reports (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    chapter_id         UUID NOT NULL,
    chapter_version_id UUID NOT NULL,                     -- 校审必须绑定具体正文版本（非空）
    round              SMALLINT NOT NULL DEFAULT 1,
    profile_snapshot   JSONB,                               -- 校审当时生效的 PlatformProfile 全量快照（标准变更可复现历史判定）
    hard_checks        JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 仅指结构化硬校验结果（三层校验第一层，见设计文档 7.2）
    hard_passed        BOOLEAN NOT NULL DEFAULT FALSE,
    text_checks        JSONB NOT NULL DEFAULT '{}'::jsonb,   -- 正文一致性检查结果（第二层，允许误报/漏报，含置信度）
    total_score        NUMERIC(5,1),
    coverage           JSONB,                               -- 审阅范围标注: {scope: full|partial, segments[], uncovered[]}；空=全章
    dimensions         JSONB NOT NULL DEFAULT '{}'::jsonb,
    passed             BOOLEAN NOT NULL DEFAULT FALSE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    project_id         UUID NOT NULL,
    state_version      BIGINT NOT NULL DEFAULT 0,
    CONSTRAINT fk_review_chapter_project FOREIGN KEY (project_id, chapter_id) REFERENCES chapters(project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_review_version_project FOREIGN KEY (project_id, chapter_version_id) REFERENCES chapter_versions(project_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_review_version FOREIGN KEY (chapter_id, chapter_version_id) REFERENCES chapter_versions (chapter_id, id) ON DELETE RESTRICT,
    -- chapter_version_id 已改非空，故引用动作必须为 RESTRICT（不许删被校审引用的正文版本）；SET NULL 与非空列组合只会产生误导性报错（复测 R3 实证）
    UNIQUE (project_id, id)                                -- 组合外键目标
);
CREATE INDEX idx_reviews_chapter ON review_reports (chapter_id, round);

CREATE TABLE review_issues (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    report_id       UUID NOT NULL REFERENCES review_reports(id) ON DELETE CASCADE,
    beat_id         UUID REFERENCES beats(id) ON DELETE SET NULL,
    dimension       review_dimension NOT NULL,
    severity        issue_severity NOT NULL DEFAULT 'medium',
    evidence        TEXT,
    fix_instruction TEXT,
    resolved        BOOLEAN NOT NULL DEFAULT FALSE,
    resolved_by     VARCHAR(20),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    project_id      UUID NOT NULL,
    chapter_id      UUID NOT NULL,
    CONSTRAINT fk_issue_beat_project FOREIGN KEY (project_id, beat_id) REFERENCES beats(project_id, id) ON DELETE SET NULL (beat_id),
    CONSTRAINT fk_issue_chapter_project FOREIGN KEY (project_id, chapter_id) REFERENCES chapters(project_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_issue_report_project FOREIGN KEY (project_id, report_id) REFERENCES review_reports(project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_issues_report ON review_issues (report_id, resolved);

-- ============================================================================
-- 8.45 门禁结果与豁免（G1–G6 的判定与作者豁免必须有持久化载体，后续门禁继承）
-- ============================================================================
CREATE TYPE gate_code AS ENUM ('G1','G2','G3','G4','G5','G6');

CREATE TABLE gate_results (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id          UUID,
    gate                VARCHAR(20) NOT NULL,                   -- G1–G6 / G4-A / G4-B；0017 起由枚举放开为字符串，便于门禁注册表扩展
    result              JSONB NOT NULL DEFAULT '{}'::jsonb,     -- 判定制品 {verdict, checks[], ...}；三态（pass/fail/waived）落在 verdict 里
    detail              JSONB NOT NULL DEFAULT '{}'::jsonb,     -- {checked_rules[], violations[], registry_version}
    state_version       BIGINT,                                 -- 判定的状态基准；与全库其余 state_version 同为 BIGINT
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    chapter_no          INTEGER,
    contract_version    INTEGER NOT NULL DEFAULT 0,
    rule_versions       JSONB NOT NULL DEFAULT '{}'::jsonb,
    passed              BOOLEAN NOT NULL DEFAULT FALSE,
    hard_failures       SMALLINT NOT NULL DEFAULT 0,
    structural_failures SMALLINT NOT NULL DEFAULT 0,
    waived_count        SMALLINT NOT NULL DEFAULT 0,
    unverifiable_count  SMALLINT NOT NULL DEFAULT 0
    -- 注: chapter_id 在库里没有指向 chapters 的复合外键（0016 对齐时未建），此处按实际结构记录
);
CREATE INDEX idx_gate_results_chapter ON gate_results (project_id, chapter_id, gate, created_at DESC);

CREATE TABLE gate_waivers (   -- 作者对结构类检查的豁免：后续门禁据此继承，不重复拦截同一事项
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id     UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    gate_result_id UUID REFERENCES gate_results(id) ON DELETE CASCADE,  -- 挂在触发豁免的那次 fail 判定上（可空：批量/历史豁免）
    gate           VARCHAR(12) NOT NULL
                   CHECK (gate IN ('G1','G2','G3','G4-A','G4-B','G5','G6')),  -- 哪道门禁给的豁免
    rule_key       VARCHAR(80) NOT NULL,                  -- 被豁免的判定器 key（值域同 RULE_REGISTRY）；继承按 (project_id, chapter_id, rule_key) 匹配
    scope          JSONB NOT NULL DEFAULT '{}'::jsonb,    -- 适用范围 {chapter_id, chapter_no, from_chapter, to_chapter}，空对象=全书
    reason         TEXT NOT NULL,
    approved_by    UUID REFERENCES users(id) ON DELETE SET NULL,  -- 豁免人；历史/批量导入可为空
    expires_at     TIMESTAMPTZ,                           -- 空=不过期；到期后不再继承
    revoked_at     TIMESTAMPTZ,                           -- 作者撤销豁免的时间
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE chapter_finalizations (   -- 一次定稿的完整证据：正文版本、Canon 版本、基线/契约/归约器版本、闸门结果与豁免快照
    id                        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id                UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id                UUID NOT NULL,
    chapter_version_id        UUID NOT NULL,
    chapter_no                INTEGER,
    state_version             BIGINT NOT NULL,             -- 定稿时的全局状态版本
    branch_no                 INTEGER NOT NULL DEFAULT 1,
    contract_version          INTEGER NOT NULL DEFAULT 0,
    baseline_version          INTEGER NOT NULL DEFAULT 0,
    reducer_version           INTEGER NOT NULL DEFAULT 1,
    narrative_reducer_version INTEGER NOT NULL DEFAULT 1,
    runtime_checksum          VARCHAR(64),                 -- 定稿时 Canon 投影的校验和（回放可复现性的证据）
    review_round              INTEGER,
    gate_result               JSONB NOT NULL DEFAULT '{}'::jsonb,  -- 闸门判定快照（与 gate_results 行同源）
    waivers                   JSONB NOT NULL DEFAULT '[]'::jsonb,  -- 本次定稿继承到的豁免快照
    created_by                UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    gate_result_id            UUID REFERENCES gate_results(id) ON DELETE SET NULL,
    UNIQUE (project_id, chapter_id, chapter_version_id),
    CONSTRAINT fk_finalization_chapter FOREIGN KEY (project_id, chapter_id)
        REFERENCES chapters (project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_gate_waivers_project ON gate_waivers (project_id, created_at DESC);
CREATE INDEX idx_gate_waivers_match ON gate_waivers (project_id, rule_key, expires_at);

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

-- 渲染任务建好后再补成本账的指针外键（usage_records 在前文，无法内联前向引用）
ALTER TABLE usage_records ADD CONSTRAINT fk_usage_render_job
    FOREIGN KEY (render_job_id) REFERENCES render_jobs(id) ON DELETE SET NULL;
CREATE INDEX idx_jobs_status ON render_jobs (status, created_at);

CREATE TABLE beat_render_runs (   -- 每个 Beat 的每次渲染一行：断点续渲 = 跳过已有 succeeded 的 run
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    render_job_id      UUID NOT NULL REFERENCES render_jobs(id) ON DELETE CASCADE,
    project_id         UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id         UUID NOT NULL,
    beat_id            UUID NOT NULL,
    spec_id            UUID REFERENCES beat_render_specs(id) ON DELETE SET NULL,
    spec_version       INTEGER,                                       -- 渲染时所用 Spec 版本（血缘）
    state_version      BIGINT,                                        -- 渲染时所依据的全局状态版本
    content            TEXT,                                          -- 本 Beat 渲染文本（组装进 chapter_versions 前的中间产物）
    model              VARCHAR(80),
    prompt_template    VARCHAR(60),
    prompt_version     VARCHAR(20),
    usage_record_id    BIGINT REFERENCES usage_records(id) ON DELETE SET NULL,
    is_current         BOOLEAN NOT NULL DEFAULT TRUE,                 -- 同一 Beat 至多一个 current run（见部分唯一索引）
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    chapter_version_id UUID,
    CONSTRAINT fk_run_version FOREIGN KEY (project_id, chapter_version_id) REFERENCES chapter_versions(project_id, id) ON DELETE CASCADE,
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

CREATE TABLE analytics_events (   -- 产品指标事件流（留存/采纳率/重roll率等，产品指标的测量基础，见设计文档 1.5）
    id              BIGSERIAL PRIMARY KEY,
    user_id         UUID REFERENCES users(id) ON DELETE SET NULL,
    project_id      UUID REFERENCES projects(id) ON DELETE SET NULL,
    event_type      VARCHAR(60) NOT NULL,   -- option_shown/option_chosen/option_rerolled/custom_input/chapter_finalized/rollback_executed...
    payload         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_events_type_time ON analytics_events (event_type, created_at);
CREATE INDEX idx_events_project ON analytics_events (project_id, created_at);

CREATE TABLE outbox_events (   -- 事务性外发箱：与业务写入同事务落库、异步投递，避免双写丢失
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id   UUID REFERENCES projects(id) ON DELETE CASCADE,
    topic        VARCHAR(60) NOT NULL,
    payload      JSONB NOT NULL DEFAULT '{}'::jsonb,
    attempts     SMALLINT NOT NULL DEFAULT 0,
    last_error   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at TIMESTAMPTZ
);
CREATE INDEX idx_outbox_pending ON outbox_events (created_at) WHERE processed_at IS NULL;

-- ============================================================================
-- 11. 审计防改与归属校验触发器（防业务层误改，不承诺防 DBA 篡改）
-- ============================================================================
CREATE OR REPLACE FUNCTION guard_delta_log() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'state_deltas is append-only: DELETE forbidden';
    END IF;
    -- committed 之后，仅允许回滚流程写入 status->superseded 与 superseded_* 字段，其余字段逐一比对
    IF OLD.status = 'committed' AND NEW.status = 'superseded' THEN
        IF NEW.seq IS DISTINCT FROM OLD.seq
           OR NEW.project_id IS DISTINCT FROM OLD.project_id
           OR NEW.branch_no IS DISTINCT FROM OLD.branch_no
           OR NEW.loop_no IS DISTINCT FROM OLD.loop_no
           OR NEW.chapter_id IS DISTINCT FROM OLD.chapter_id
           OR NEW.scene_id IS DISTINCT FROM OLD.scene_id
           OR NEW.session_id IS DISTINCT FROM OLD.session_id
           OR NEW.source IS DISTINCT FROM OLD.source
           OR NEW.changes IS DISTINCT FROM OLD.changes
           OR NEW.user_custom_input IS DISTINCT FROM OLD.user_custom_input
           OR NEW.validation_report IS DISTINCT FROM OLD.validation_report
           OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
           OR NEW.state_version IS DISTINCT FROM OLD.state_version
           OR NEW.created_at IS DISTINCT FROM OLD.created_at
           OR NEW.committed_at IS DISTINCT FROM OLD.committed_at THEN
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
       AND NEW.project_id IS NOT DISTINCT FROM OLD.project_id
       AND NEW.seq IS NOT DISTINCT FROM OLD.seq
       AND NEW.entity_type IS NOT DISTINCT FROM OLD.entity_type
       AND NEW.entity_key IS NOT DISTINCT FROM OLD.entity_key
       AND NEW.field IS NOT DISTINCT FROM OLD.field
       AND NEW.to_value IS NOT DISTINCT FROM OLD.to_value
       AND NEW.from_value IS NOT DISTINCT FROM OLD.from_value
       AND NEW.reason IS NOT DISTINCT FROM OLD.reason
       AND NEW.causal_refs IS NOT DISTINCT FROM OLD.causal_refs
       AND NEW.must_present IS NOT DISTINCT FROM OLD.must_present THEN
        RETURN NEW;  -- 新建实体回填 entity_id，放行（其余字段必须逐一未变）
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
        WHEN 'relationship'   THEN SELECT project_id INTO ent_project FROM character_relationships WHERE id = NEW.entity_id;
        WHEN 'knowledge'      THEN SELECT project_id INTO ent_project FROM characters WHERE id = NEW.entity_id;  -- knowledge 明细的 entity_id = 认知者人物
        WHEN 'timeline'       THEN SELECT project_id INTO ent_project FROM timeline_events WHERE id = NEW.entity_id;
        WHEN 'item_holding'   THEN SELECT project_id INTO ent_project FROM items WHERE id = NEW.entity_id;  -- 口径：item_holding 明细的 entity_id 指向物品本体（items），持有者存 to_value；新建持有关系由本条 Delta 产生，不能指向尚不存在的 holdings 行
        WHEN 'thread'         THEN SELECT project_id INTO ent_project FROM plot_threads WHERE id = NEW.entity_id;
        WHEN 'foreshadow'     THEN SELECT project_id INTO ent_project FROM foreshadows WHERE id = NEW.entity_id;
        WHEN 'truth_fragment' THEN SELECT project_id INTO ent_project FROM truth_fragments WHERE id = NEW.entity_id;
        WHEN 'goal'           THEN SELECT project_id INTO ent_project FROM goals WHERE id = NEW.entity_id;
        WHEN 'character_goal' THEN SELECT project_id INTO ent_project FROM character_goals WHERE id = NEW.entity_id;
        ELSE RETURN NEW;  -- world 无实体引用；其余类型已全覆盖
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

-- delta_items 字段白名单（DB 层，与上方注释清单一致）：entity_type + field 组合不合法直接拒绝
CREATE OR REPLACE FUNCTION validate_delta_item_field() RETURNS trigger AS $$
DECLARE ok BOOLEAN;
BEGIN
    ok := CASE NEW.entity_type
        WHEN 'character'      THEN NEW.field IN ('status','core_desire','core_fear','flaw','current_emotion','arc','traits','speech_style') OR NEW.field LIKE 'plugin_data.%'
        WHEN 'relationship'   THEN NEW.field IN ('affinity','relation_type')
        WHEN 'knowledge'      THEN NEW.field IN ('add','remove')
        WHEN 'item_holding'   THEN NEW.field IN ('gain','lose','use','destroy','transfer')
        WHEN 'thread'         THEN NEW.field IN ('state','progress')
        WHEN 'foreshadow'     THEN NEW.field IN ('plant','reinforce','reveal','close','abandon')
        WHEN 'timeline'       THEN NEW.field IN ('add_event')
        WHEN 'truth_fragment' THEN NEW.field IN ('reveal')
        WHEN 'world'          THEN NEW.field IN ('rule_exception') OR NEW.field LIKE 'plugin_state.%'
        WHEN 'goal'           THEN NEW.field IN ('structural_progress','status')
        WHEN 'character_goal' THEN NEW.field IN ('add','achieve','abandon','update')
        ELSE FALSE
    END;
    IF NOT ok THEN
        RAISE EXCEPTION 'delta_item field % is not allowed for entity_type %', NEW.field, NEW.entity_type;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_validate_delta_item_field
    BEFORE INSERT OR UPDATE OF entity_type, field ON delta_items
    FOR EACH ROW EXECUTE FUNCTION validate_delta_item_field();

-- Genesis 冻结守卫：frozen 快照禁止 UPDATE/DELETE（解冻亦禁止，改初始条件必须新建快照版本）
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

CREATE TRIGGER trg_guard_frozen_snapshot
    BEFORE UPDATE OR DELETE ON state_snapshots
    FOR EACH ROW EXECUTE FUNCTION guard_frozen_snapshot();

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

-- ---------------------------------------------------------------------------
-- 叙事双轨制与工作态沙盒（0021）
-- ---------------------------------------------------------------------------
CREATE TABLE narrative_arcs (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    volume_no           INTEGER NOT NULL DEFAULT 1,
    name                VARCHAR(100) NOT NULL,
    arc_type            VARCHAR(30) NOT NULL DEFAULT 'main_plot',
    status              VARCHAR(30) NOT NULL DEFAULT 'open',
    target_chapters     INT4[] DEFAULT '{}',
    core_promise        TEXT NOT NULL DEFAULT '',
    milestones          JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_narrative_arcs_project FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);
CREATE INDEX idx_narrative_arcs_project ON narrative_arcs (project_id, volume_no);

CREATE TABLE chapter_working_sessions (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id              UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id              UUID NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    base_canonical_version  INTEGER NOT NULL DEFAULT 0,
    working_version         INTEGER NOT NULL DEFAULT 0,
    is_active               BOOLEAN NOT NULL DEFAULT TRUE,
    session_metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_chapter_working_sessions_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters(project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_working_sessions_active ON chapter_working_sessions (project_id, chapter_id) WHERE is_active;

CREATE TABLE chapter_working_deltas (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    working_session_id  UUID NOT NULL REFERENCES chapter_working_sessions(id) ON DELETE CASCADE,
    seq                 INTEGER NOT NULL,
    beat_no             INTEGER,
    source_option_id    UUID,
    delta_draft         JSONB NOT NULL DEFAULT '{}'::jsonb,
    dramatic_intent     JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (working_session_id, seq)
);
CREATE INDEX idx_working_deltas_session ON chapter_working_deltas (working_session_id, seq);

CREATE TABLE beat_plans (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id          UUID NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    seq                 INTEGER NOT NULL,
    beat_type           VARCHAR(30) NOT NULL DEFAULT 'plot',
    dramatic_goal       TEXT NOT NULL DEFAULT '',
    emotional_shift     TEXT NOT NULL DEFAULT '',
    information_gap     TEXT NOT NULL DEFAULT '',
    dialogue_subtext    TEXT NOT NULL DEFAULT '',
    forbidden_reveals   TEXT[] NOT NULL DEFAULT '{}',
    is_active           BOOLEAN NOT NULL DEFAULT TRUE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_beat_plans_chapter FOREIGN KEY (project_id, chapter_id) REFERENCES chapters(project_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_beat_plans_chapter ON beat_plans (project_id, chapter_id, seq);

INSERT INTO plugin_registry (plugin_key, version, kind, name, reducer_key, validator_keys, state_namespace, compat_schema_min, compat_schema_max) VALUES
    ('apocalypse',   '1.0', 'world',     '末世生存',   'apocalypse_reducer',   '["apocalypse_checks"]',   'apocalypse',   1, 1),
    ('suspense',     '1.0', 'mechanism', '悬疑',       NULL,                   '["suspense_checks"]',     NULL,           1, 1),
    ('time_loop',    '1.0', 'mechanism', '时间循环',   'time_loop_reducer',    '["loop_checks"]',         'time_loop',    1, 1),
    ('light_comedy', '1.0', 'structure', '轻喜剧',     NULL,                   '[]',                      NULL,           1, 1);

-- 开发模式种子用户（AUTH_MODE=dev 时注入；prod 上线前必须停用）
INSERT INTO users (id, email, nickname, plan)
VALUES ('00000000-0000-0000-0000-000000000001', 'dev@noveldirector.local', '开发测试用户', 'pro');

COMMIT;

-- ============================================================================
-- 开发备忘（不可省略的实现纪律，与设计文档 8.1 一致）
-- 1. 状态写入唯一路径（StateService 事务）:
--    校验基准版本 -> 写 state_deltas + delta_items -> 应用明细到当前状态表
--    -> projects.state_version+1 -> 派生 beat_render_specs/beat_delta_items
--    -> 章定稿时写 state_snapshots（缓存）。禁止绕过 Delta 改当前状态表。
-- 2. 状态恢复 = 从 initial 快照（v0）按 seq 重放全部 committed 的 delta_items（重放集与 branch 无关，branch_no 仅世代标记）；
--    快照命中时从最近快照续放。恢复结果必须与当前状态表逐表校验（M1 自动化测试）。
-- 3. 回滚（见设计文档 4.7）: 目标版本之后、当前分支的 committed Delta 批量置 superseded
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

-- ============================================================================
-- Architecture v2（0027）：Canon / Delta Draft / Chapter Spec / Provenance / Unknown
--
-- 权威归属：Bible 是 story_bibles 的一级文档；Canon 的事实权威仍是
-- state_deltas + delta_items（append-only），canon_events 只做语义索引；
-- dependency_edges / unknown_items / narrative_state_entries 都是派生索引，
-- 可重建、永不阻断；伏笔生命周期由 foreshadows + foreshadow_events 共同表达。
-- ============================================================================

CREATE TABLE story_bibles (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version         INTEGER NOT NULL,
    document        JSONB NOT NULL,                        -- Bible 全量文档（含 world/characters/unresolved_items）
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
CREATE INDEX idx_story_bibles_current ON story_bibles (project_id, version DESC);

CREATE TABLE canon_events (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    branch_no           INTEGER NOT NULL DEFAULT 1,
    loop_iteration      INTEGER NOT NULL DEFAULT 1,
    chapter_no          INTEGER NOT NULL,
    chapter_id          UUID,
    scene_id            UUID,
    event_type          VARCHAR(40) NOT NULL DEFAULT 'character_action',
    description         TEXT NOT NULL,
    participants        JSONB NOT NULL DEFAULT '[]'::jsonb,
    location_id         UUID,
    cause_event_ids     JSONB NOT NULL DEFAULT '[]'::jsonb,
    source_plan_node_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    delta_item_ids      JSONB NOT NULL DEFAULT '[]'::jsonb,
    knowledge_changes   JSONB NOT NULL DEFAULT '[]'::jsonb,
    story_time          VARCHAR(100),
    story_time_sort     BIGINT,
    status              VARCHAR(16) NOT NULL DEFAULT 'proposed'
                        CHECK (status IN ('proposed','committed','superseded')),
    committed_at        TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, id)
);
CREATE INDEX idx_canon_events_timeline ON canon_events (project_id, branch_no, loop_iteration, story_time_sort, chapter_no);

CREATE TABLE delta_drafts (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id              UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id              UUID,
    chapter_version         INTEGER NOT NULL DEFAULT 1,
    branch_no               INTEGER NOT NULL DEFAULT 1,
    loop_iteration          INTEGER NOT NULL DEFAULT 1,
    expected_state_version  BIGINT NOT NULL,
    status                  VARCHAR(16) NOT NULL DEFAULT 'draft'
                            CHECK (status IN ('draft','approved','rejected','committed','superseded')),
    source_spec_id          UUID,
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
CREATE INDEX idx_delta_drafts_chapter ON delta_drafts (project_id, chapter_id, status);

CREATE TABLE delta_draft_items (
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
CREATE INDEX idx_delta_draft_items_draft ON delta_draft_items (draft_id, seq);

CREATE TABLE chapter_specs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id      UUID NOT NULL,
    version         INTEGER NOT NULL DEFAULT 1,
    direction       JSONB NOT NULL DEFAULT '{}'::jsonb,
    scenes          JSONB NOT NULL DEFAULT '[]'::jsonb,
    status          VARCHAR(16) NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft','approved','superseded')),
    compiled_from   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (project_id, chapter_id, version),
    UNIQUE (project_id, id)
);

CREATE TABLE validation_runs (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    target_object_type  VARCHAR(30) NOT NULL,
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
CREATE INDEX idx_validation_target ON validation_runs (project_id, target_object_type, target_object_id, created_at DESC);

CREATE TABLE dependency_edges (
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
    UNIQUE (project_id, source_object_type, source_object_id, target_object_type, target_object_id)
);
CREATE INDEX idx_dependency_target ON dependency_edges (project_id, target_object_type, target_object_id, validity_status);

CREATE TABLE unknown_items (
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
CREATE INDEX idx_unknown_open ON unknown_items (project_id, resolution_status, decision_priority);

CREATE TABLE foreshadow_events (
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
CREATE INDEX idx_foreshadow_events ON foreshadow_events (project_id, foreshadow_id, created_at);

CREATE TABLE canon_commits (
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

-- ============================================================================
-- Bible v3（0037）：主表 + 规格表 + 9 张实体表，以及叙事条款 / 契约文档 /
-- 运行时世界状态。旧表（world_bibles / world_bible_versions / story_bibles）
-- 保留到迁移验证完成后再下线。
-- ============================================================================

CREATE TABLE bibles (
    id                         UUID NOT NULL PRIMARY KEY,
    project_id                 UUID NOT NULL,
    version                    INTEGER NOT NULL DEFAULT 1,
    lifecycle_status           VARCHAR(20) NOT NULL DEFAULT 'draft',
    spec_version               VARCHAR(20) NOT NULL DEFAULT '1.0',
    module_status              JSONB NOT NULL DEFAULT '{}',
    common_knowledge_baseline  JSONB NOT NULL DEFAULT '[]',
    open_decisions             JSONB NOT NULL DEFAULT '[]',
    field_sources              JSONB NOT NULL DEFAULT '{}',
    dependencies               JSONB NOT NULL DEFAULT '{}',
    outdated_reason            TEXT,
    audit_cache                JSONB,
    source                     VARCHAR(20) NOT NULL DEFAULT 'ai_inferred',
    change_reason              TEXT,
    snapshot_json              JSONB,
    confirmed_at               TIMESTAMPTZ,
    created_by                 UUID,
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_bibles_users FOREIGN KEY (created_by) REFERENCES users(id),
    CONSTRAINT fk_bibles_projects FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
    UNIQUE (project_id, version)
);

CREATE TABLE bible_blueprint_specs (
    spec_version               VARCHAR(20) NOT NULL PRIMARY KEY,
    modules                    JSONB NOT NULL,
    is_active                  BOOLEAN NOT NULL DEFAULT false,
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE bible_worlds (
    id                         UUID NOT NULL PRIMARY KEY,
    bible_id                   UUID NOT NULL,
    world_id                   VARCHAR(64) NOT NULL,
    name                       VARCHAR(200) NOT NULL,
    world_type                 VARCHAR(32) NOT NULL DEFAULT 'other',
    core_premise               TEXT NOT NULL,
    background                 TEXT NOT NULL DEFAULT '',
    setting                    TEXT NOT NULL DEFAULT '',
    era                        JSONB,
    environment                JSONB,
    civilization               JSONB,
    spatial_structure          JSONB,
    summary                    TEXT,
    field_sources              JSONB NOT NULL DEFAULT '{}',
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage                      VARCHAR(16) NOT NULL DEFAULT 'active',
    CONSTRAINT fk_bible_worlds_bibles FOREIGN KEY (bible_id) REFERENCES bibles(id) ON DELETE CASCADE,
    UNIQUE (bible_id, world_id)
);

CREATE TABLE bible_rules (
    id                         UUID NOT NULL PRIMARY KEY,
    bible_id                   UUID NOT NULL,
    rule_id                    VARCHAR(64) NOT NULL,
    name                       VARCHAR(200) NOT NULL,
    domain                     VARCHAR(32) NOT NULL DEFAULT 'other',
    statement                  TEXT NOT NULL,
    scope                      VARCHAR(32) NOT NULL DEFAULT 'universal',
    limitations                JSONB NOT NULL DEFAULT '[]',
    conditions                 JSONB,
    effects                    JSONB,
    exceptions                 JSONB,
    related_rule_ids           JSONB,
    field_sources              JSONB NOT NULL DEFAULT '{}',
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage                      VARCHAR(16) NOT NULL DEFAULT 'active',
    CONSTRAINT fk_bible_rules_bibles FOREIGN KEY (bible_id) REFERENCES bibles(id) ON DELETE CASCADE,
    UNIQUE (bible_id, rule_id)
);

CREATE TABLE bible_power_systems (
    id                         UUID NOT NULL PRIMARY KEY,
    bible_id                   UUID NOT NULL,
    system_id                  VARCHAR(64) NOT NULL,
    name                       VARCHAR(200) NOT NULL,
    category                   VARCHAR(32) NOT NULL DEFAULT 'other',
    core_mechanic              TEXT NOT NULL,
    benefits_or_uses           JSONB NOT NULL DEFAULT '[]',
    limitations_and_costs      JSONB NOT NULL DEFAULT '[]',
    power_source               TEXT,
    progression_description    TEXT,
    tier_system                JSONB,
    hard_rules                 JSONB,
    related_rule_ids           JSONB,
    field_sources              JSONB NOT NULL DEFAULT '{}',
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage                      VARCHAR(16) NOT NULL DEFAULT 'active',
    CONSTRAINT fk_bible_power_systems_bibles FOREIGN KEY (bible_id) REFERENCES bibles(id) ON DELETE CASCADE,
    UNIQUE (bible_id, system_id)
);

CREATE TABLE bible_characters (
    id                         UUID NOT NULL PRIMARY KEY,
    bible_id                   UUID NOT NULL,
    character_id               VARCHAR(64) NOT NULL,
    name                       VARCHAR(200) NOT NULL,
    role_tier                  VARCHAR(32) NOT NULL DEFAULT 'supporting',
    narrative_anchor           VARCHAR(32) NOT NULL DEFAULT 'recurring',
    gender                     VARCHAR(16) NOT NULL DEFAULT '其他',
    age                        VARCHAR(64) NOT NULL DEFAULT '',
    public_identity            TEXT NOT NULL DEFAULT '',
    core_contrast              TEXT NOT NULL DEFAULT '',
    baseline_goal              TEXT NOT NULL DEFAULT '',
    narrative_value            TEXT NOT NULL DEFAULT '',
    appearance                 TEXT,
    personality                TEXT,
    background                 JSONB,
    stable_traits              JSONB,
    initial_abilities_or_skills JSONB,
    voice_profile              JSONB,
    field_sources              JSONB NOT NULL DEFAULT '{}',
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage                      VARCHAR(16) NOT NULL DEFAULT 'active',
    CONSTRAINT fk_bible_characters_bibles FOREIGN KEY (bible_id) REFERENCES bibles(id) ON DELETE CASCADE,
    UNIQUE (bible_id, character_id)
);

CREATE TABLE bible_relationships (
    id                         UUID NOT NULL PRIMARY KEY,
    bible_id                   UUID NOT NULL,
    relationship_id            VARCHAR(64) NOT NULL,
    party_a_id                 VARCHAR(64) NOT NULL,
    party_b_id                 VARCHAR(64) NOT NULL,
    relation_label             VARCHAR(200) NOT NULL,
    emotional_foundation       TEXT,
    interaction_chemistry      TEXT,
    field_sources              JSONB NOT NULL DEFAULT '{}',
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage                      VARCHAR(16) NOT NULL DEFAULT 'active',
    CONSTRAINT fk_bible_relationships_bibles FOREIGN KEY (bible_id) REFERENCES bibles(id) ON DELETE CASCADE,
    UNIQUE (bible_id, relationship_id)
);

CREATE TABLE bible_factions (
    id                         UUID NOT NULL PRIMARY KEY,
    bible_id                   UUID NOT NULL,
    faction_id                 VARCHAR(64) NOT NULL,
    name                       VARCHAR(200) NOT NULL,
    faction_type               VARCHAR(64) NOT NULL DEFAULT '组织',
    purpose                    TEXT NOT NULL DEFAULT '',
    narrative_value            TEXT NOT NULL DEFAULT '',
    base_location_id           VARCHAR(64),
    doctrine                   TEXT,
    social_status              TEXT,
    structure                  JSONB,
    methods                    JSONB,
    limitations                JSONB,
    field_sources              JSONB NOT NULL DEFAULT '{}',
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage                      VARCHAR(16) NOT NULL DEFAULT 'active',
    CONSTRAINT fk_bible_factions_bibles FOREIGN KEY (bible_id) REFERENCES bibles(id) ON DELETE CASCADE,
    UNIQUE (bible_id, faction_id)
);

CREATE TABLE bible_locations (
    id                         UUID NOT NULL PRIMARY KEY,
    bible_id                   UUID NOT NULL,
    location_id                VARCHAR(64) NOT NULL,
    name                       VARCHAR(200) NOT NULL,
    location_type              VARCHAR(64) NOT NULL DEFAULT '场景',
    strategic_value            TEXT NOT NULL DEFAULT '',
    terrain_and_climate        TEXT,
    sensory_detail             TEXT,
    stable_features            JSONB,
    access_conditions          JSONB,
    connected_location_ids     JSONB,
    related_rule_ids           JSONB,
    field_sources              JSONB NOT NULL DEFAULT '{}',
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage                      VARCHAR(16) NOT NULL DEFAULT 'active',
    CONSTRAINT fk_bible_locations_bibles FOREIGN KEY (bible_id) REFERENCES bibles(id) ON DELETE CASCADE,
    UNIQUE (bible_id, location_id)
);

CREATE TABLE bible_items (
    id                         UUID NOT NULL PRIMARY KEY,
    bible_id                   UUID NOT NULL,
    item_id                    VARCHAR(64) NOT NULL,
    name                       VARCHAR(200) NOT NULL,
    item_type                  VARCHAR(32) NOT NULL DEFAULT 'artifact',
    inherent_properties        TEXT NOT NULL DEFAULT '',
    narrative_value            TEXT NOT NULL DEFAULT '',
    physical_appearance        TEXT,
    abnormal_detail            TEXT,
    origin                     TEXT,
    usage_conditions           JSONB,
    limitations                JSONB,
    related_rule_ids           JSONB,
    field_sources              JSONB NOT NULL DEFAULT '{}',
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage                      VARCHAR(16) NOT NULL DEFAULT 'active',
    CONSTRAINT fk_bible_items_bibles FOREIGN KEY (bible_id) REFERENCES bibles(id) ON DELETE CASCADE,
    UNIQUE (bible_id, item_id)
);

CREATE TABLE bible_mysteries (
    id                         UUID NOT NULL PRIMARY KEY,
    bible_id                   UUID NOT NULL,
    mystery_id                 VARCHAR(64) NOT NULL,
    title                      VARCHAR(200) NOT NULL DEFAULT '',
    question                   TEXT NOT NULL DEFAULT '',
    truth_summary              TEXT,
    reveal_stage               VARCHAR(16) NOT NULL DEFAULT 'mid',
    decision_deadline_chapter  INTEGER,
    reveal_plan                JSONB,
    must_hide_until_reveal     JSONB,
    stage                      VARCHAR(16) NOT NULL DEFAULT 'active',
    field_sources              JSONB NOT NULL DEFAULT '{}',
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_bible_mysteries_bibles FOREIGN KEY (bible_id) REFERENCES bibles(id) ON DELETE CASCADE,
    UNIQUE (bible_id, mystery_id)
);

CREATE TABLE contract_clauses (
    id                         UUID NOT NULL PRIMARY KEY,
    project_id                 UUID NOT NULL,
    contract_version           INTEGER NOT NULL DEFAULT 0,
    clause_id                  VARCHAR(80) NOT NULL,
    name                       VARCHAR(200) NOT NULL DEFAULT '',
    content                    TEXT NOT NULL DEFAULT '',
    layer                      VARCHAR(20) NOT NULL DEFAULT 'structural',
    judge                      VARCHAR(40) NOT NULL DEFAULT 'llm',
    hard                       BOOLEAN NOT NULL DEFAULT true,
    category                   VARCHAR(40) NOT NULL DEFAULT 'world',
    scope                      VARCHAR(40) NOT NULL DEFAULT 'global',
    status                     VARCHAR(20) NOT NULL DEFAULT 'proposed',
    source                     VARCHAR(20) NOT NULL DEFAULT 'derived',
    payload                    JSONB NOT NULL DEFAULT '{}',
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_contract_clauses_projects FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
    UNIQUE (project_id, contract_version, clause_id)
);

CREATE TABLE contract_documents (
    id                         UUID NOT NULL PRIMARY KEY,
    project_id                 UUID NOT NULL,
    contract_version           INTEGER NOT NULL DEFAULT 0,
    document                   JSONB NOT NULL,
    content_hash               VARCHAR(64) NOT NULL DEFAULT '',
    seed                       BOOLEAN NOT NULL DEFAULT false,
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_contract_documents_projects FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
    UNIQUE (project_id, contract_version)
);

CREATE TABLE world_runtime_state (
    project_id                 UUID NOT NULL PRIMARY KEY,
    plugin_state               JSONB NOT NULL DEFAULT '{}',
    loop_policy                JSONB DEFAULT '{"enabled": false}',
    hidden_truth               TEXT,
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_world_runtime_state_projects FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

-- ---------------------------------------------------------------------------
-- 沙盒舞台（v5.0，0039）
-- ---------------------------------------------------------------------------
-- 交互式共创不规划「第几章发生什么」，只规划「现在场上有什么局势」：
--   边界（走不出去） + 出口条件（可判定） + 在场势力的欲望与反制
--   + 跨章存活的时钟 + 可被发现的线索 + 状态阈值触发器。
-- 挂在项目上而不是章上：时钟、线索、已触发条件必须跨章存活。
CREATE TABLE sandboxes (
    id                         UUID NOT NULL PRIMARY KEY,
    project_id                 UUID NOT NULL,
    branch_no                  INTEGER NOT NULL DEFAULT 1,
    seq_no                     INTEGER NOT NULL DEFAULT 1,
    name                       TEXT NOT NULL DEFAULT '',
    boundary                   TEXT NOT NULL DEFAULT '',
    exit_condition             TEXT NOT NULL DEFAULT '',
    exit_state                 JSONB NOT NULL DEFAULT '{}',
    status                     TEXT NOT NULL DEFAULT 'active',
    active_forces              JSONB NOT NULL DEFAULT '[]',
    clocks                     JSONB NOT NULL DEFAULT '[]',
    clue_pool                  JSONB NOT NULL DEFAULT '[]',
    triggers                   JSONB NOT NULL DEFAULT '[]',
    entered_at                 TIMESTAMPTZ,
    exited_at                  TIMESTAMPTZ,
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_sandboxes_projects FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
    UNIQUE (project_id, branch_no, seq_no)
);
