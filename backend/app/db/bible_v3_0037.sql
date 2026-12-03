-- 0037: Story Bible v3 —— 规格驱动骨架 + 分表存储 + 两阶段扩写
--
-- 本迁移把 Bible 从「单份 JSONB 文档」换成「主表 + 9 张实体表 + 规格表」，
-- 并把原先混在 `world_bibles` 里的两类东西拆走：
--   * 世界客观规则 -> `bible_rules`（Phase 1 骨架字段）；
--   * 叙事条款与作者契约 -> `contract_clauses`；
--   * 运行时世界状态（plugin_state / loop_policy / hidden_truth）-> `world_runtime_state`。
--
-- 旧表一律保留、不 DROP：数据迁移由 0037 的 Python 迁移完成，确认后才允许下线。

-- ============================================================================
-- 1. 主表
-- ============================================================================
CREATE TABLE IF NOT EXISTS bibles (
    id                        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id                UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version                   INTEGER NOT NULL DEFAULT 1,
    lifecycle_status          VARCHAR(20) NOT NULL DEFAULT 'draft'
        CHECK (lifecycle_status IN ('draft', 'blueprint_ready', 'expanded', 'confirmed', 'superseded')),
    spec_version              VARCHAR(20) NOT NULL DEFAULT '1.0',
    -- {world: "expanded"|"blueprint"|"pending"|"not_applicable"|"failed", ...}
    module_status             JSONB NOT NULL DEFAULT '{}'::jsonb,
    common_knowledge_baseline JSONB NOT NULL DEFAULT '[]'::jsonb,
    open_decisions            JSONB NOT NULL DEFAULT '[]'::jsonb,
    -- {"characters.char_02.baseline_goal": "user_edited", ...}
    field_sources             JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- 上游依赖版本：{"kernel": 3}，用于判断本版是否已过期
    dependencies              JSONB NOT NULL DEFAULT '{}'::jsonb,
    outdated_reason           TEXT,
    audit_cache               JSONB,
    source                    VARCHAR(20) NOT NULL DEFAULT 'ai_inferred',
    change_reason             TEXT,
    -- 确认时冻结的全量快照；下游与回溯都读它，不读实体表。
    snapshot_json             JSONB,
    confirmed_at              TIMESTAMPTZ,
    created_by                UUID REFERENCES users(id),
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_bibles_project_version UNIQUE (project_id, version)
);

CREATE INDEX IF NOT EXISTS idx_bibles_project ON bibles (project_id, version DESC);
CREATE INDEX IF NOT EXISTS idx_bibles_status ON bibles (project_id, lifecycle_status);

-- ============================================================================
-- 2. 骨架规格（版本化配置；代码侧注册表是权威，这里只做可查询的镜像）
-- ============================================================================
CREATE TABLE IF NOT EXISTS bible_blueprint_specs (
    spec_version VARCHAR(20) PRIMARY KEY,
    modules      JSONB NOT NULL,
    is_active    BOOLEAN NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================================================================
-- 3. 实体表
-- ============================================================================
CREATE TABLE IF NOT EXISTS bible_worlds (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    bible_id           UUID NOT NULL REFERENCES bibles(id) ON DELETE CASCADE,
    world_id           VARCHAR(64) NOT NULL,
    name               VARCHAR(200) NOT NULL,
    world_type         VARCHAR(32) NOT NULL DEFAULT 'other',
    core_premise       TEXT NOT NULL,
    era                JSONB,
    environment        JSONB,
    civilization       JSONB,
    spatial_structure  JSONB,
    summary            TEXT,
    field_sources      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_bible_worlds_key UNIQUE (bible_id, world_id)
);

CREATE TABLE IF NOT EXISTS bible_rules (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    bible_id             UUID NOT NULL REFERENCES bibles(id) ON DELETE CASCADE,
    rule_id              VARCHAR(64) NOT NULL,
    name                 VARCHAR(200) NOT NULL,
    domain               VARCHAR(32) NOT NULL DEFAULT 'other',
    statement            TEXT NOT NULL,
    scope                VARCHAR(32) NOT NULL DEFAULT 'universal',
    limitations          JSONB NOT NULL DEFAULT '[]'::jsonb,
    conditions           JSONB,
    effects              JSONB,
    exceptions           JSONB,
    related_rule_ids     JSONB,
    field_sources        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_bible_rules_key UNIQUE (bible_id, rule_id)
);

CREATE TABLE IF NOT EXISTS bible_power_systems (
    id                       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    bible_id                 UUID NOT NULL REFERENCES bibles(id) ON DELETE CASCADE,
    system_id                VARCHAR(64) NOT NULL,
    name                     VARCHAR(200) NOT NULL,
    category                 VARCHAR(32) NOT NULL DEFAULT 'other',
    core_mechanic            TEXT NOT NULL,
    benefits_or_uses         JSONB NOT NULL DEFAULT '[]'::jsonb,
    limitations_and_costs    JSONB NOT NULL DEFAULT '[]'::jsonb,
    power_source             TEXT,
    progression_description  TEXT,
    tier_system              JSONB,
    hard_rules               JSONB,
    related_rule_ids         JSONB,
    field_sources            JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_bible_power_systems_key UNIQUE (bible_id, system_id)
);

CREATE TABLE IF NOT EXISTS bible_characters (
    id                            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    bible_id                      UUID NOT NULL REFERENCES bibles(id) ON DELETE CASCADE,
    character_id                  VARCHAR(64) NOT NULL,
    name                          VARCHAR(200) NOT NULL,
    role_tier                     VARCHAR(32) NOT NULL DEFAULT 'supporting',
    narrative_anchor              VARCHAR(32) NOT NULL DEFAULT 'recurring',
    gender                        VARCHAR(16) NOT NULL DEFAULT '其他',
    age                           VARCHAR(64) NOT NULL DEFAULT '',
    public_identity               TEXT NOT NULL DEFAULT '',
    core_contrast                 TEXT NOT NULL DEFAULT '',
    baseline_goal                 TEXT NOT NULL DEFAULT '',
    narrative_value               TEXT NOT NULL DEFAULT '',
    appearance                    TEXT,
    personality                   TEXT,
    background                    JSONB,
    stable_traits                 JSONB,
    initial_abilities_or_skills   JSONB,
    voice_profile                 JSONB,
    field_sources                 JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_bible_characters_key UNIQUE (bible_id, character_id)
);

CREATE TABLE IF NOT EXISTS bible_relationships (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    bible_id                UUID NOT NULL REFERENCES bibles(id) ON DELETE CASCADE,
    relationship_id         VARCHAR(64) NOT NULL,
    party_a_id              VARCHAR(64) NOT NULL,
    party_b_id              VARCHAR(64) NOT NULL,
    relation_label          VARCHAR(200) NOT NULL,
    emotional_foundation    TEXT,
    interaction_chemistry   TEXT,
    field_sources           JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_bible_relationships_key UNIQUE (bible_id, relationship_id)
);

CREATE TABLE IF NOT EXISTS bible_factions (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    bible_id           UUID NOT NULL REFERENCES bibles(id) ON DELETE CASCADE,
    faction_id         VARCHAR(64) NOT NULL,
    name               VARCHAR(200) NOT NULL,
    faction_type       VARCHAR(64) NOT NULL DEFAULT '组织',
    purpose            TEXT NOT NULL DEFAULT '',
    narrative_value    TEXT NOT NULL DEFAULT '',
    base_location_id   VARCHAR(64),
    doctrine           TEXT,
    social_status      TEXT,
    structure          JSONB,
    methods            JSONB,
    limitations        JSONB,
    field_sources      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_bible_factions_key UNIQUE (bible_id, faction_id)
);

CREATE TABLE IF NOT EXISTS bible_locations (
    id                         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    bible_id                   UUID NOT NULL REFERENCES bibles(id) ON DELETE CASCADE,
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
    field_sources              JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_bible_locations_key UNIQUE (bible_id, location_id)
);

CREATE TABLE IF NOT EXISTS bible_items (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    bible_id              UUID NOT NULL REFERENCES bibles(id) ON DELETE CASCADE,
    item_id               VARCHAR(64) NOT NULL,
    name                  VARCHAR(200) NOT NULL,
    item_type             VARCHAR(32) NOT NULL DEFAULT 'artifact',
    inherent_properties   TEXT NOT NULL DEFAULT '',
    narrative_value       TEXT NOT NULL DEFAULT '',
    physical_appearance   TEXT,
    abnormal_detail       TEXT,
    origin                TEXT,
    usage_conditions      JSONB,
    limitations           JSONB,
    related_rule_ids      JSONB,
    field_sources         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_bible_items_key UNIQUE (bible_id, item_id)
);

CREATE TABLE IF NOT EXISTS bible_mysteries (
    id                           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    bible_id                     UUID NOT NULL REFERENCES bibles(id) ON DELETE CASCADE,
    mystery_id                   VARCHAR(64) NOT NULL,
    title                        VARCHAR(200) NOT NULL DEFAULT '',
    question                     TEXT NOT NULL DEFAULT '',
    truth_summary                TEXT,
    reveal_stage                 VARCHAR(16) NOT NULL DEFAULT 'mid',
    decision_deadline_chapter    INTEGER,
    reveal_plan                  JSONB,
    must_hide_until_reveal       JSONB,
    field_sources                JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at                   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_bible_mysteries_key UNIQUE (bible_id, mystery_id)
);

-- ============================================================================
-- 4. 契约条款（叙事规则 + 作者契约；不含世界客观规则）
-- ============================================================================
-- 与 `contract.normalize_rule` 的规则字典一一对应：可查询的列单列出来，
-- 其余（params / exceptions / effective / version / source_refs…）整块进
-- `payload`，避免再加一个字段就要迁移一次。
CREATE TABLE IF NOT EXISTS contract_clauses (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id        UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    contract_version  INTEGER NOT NULL DEFAULT 0,
    clause_id         VARCHAR(80) NOT NULL,
    name              VARCHAR(200) NOT NULL DEFAULT '',
    content           TEXT NOT NULL DEFAULT '',
    layer             VARCHAR(20) NOT NULL DEFAULT 'structural',
    judge             VARCHAR(40) NOT NULL DEFAULT 'llm',
    hard              BOOLEAN NOT NULL DEFAULT TRUE,
    category          VARCHAR(40) NOT NULL DEFAULT 'world',
    scope             VARCHAR(40) NOT NULL DEFAULT 'global',
    status            VARCHAR(20) NOT NULL DEFAULT 'proposed',
    source            VARCHAR(20) NOT NULL DEFAULT 'derived',
    payload           JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_contract_clauses_key UNIQUE (project_id, contract_version, clause_id)
);

CREATE INDEX IF NOT EXISTS idx_contract_clauses_project
    ON contract_clauses (project_id, contract_version);

-- 作者读得懂的契约文档（带 source_refs / validation.method），与条款共用版本号。
CREATE TABLE IF NOT EXISTS contract_documents (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id      UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    contract_version INTEGER NOT NULL DEFAULT 0,
    document        JSONB NOT NULL,
    content_hash    VARCHAR(64) NOT NULL DEFAULT '',
    seed            BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_contract_documents_key UNIQUE (project_id, contract_version)
);

CREATE INDEX IF NOT EXISTS idx_contract_documents_project
    ON contract_documents (project_id, contract_version DESC);

-- 迁移：把 `world_bibles.contract` 搬进新表（幂等）
INSERT INTO contract_documents (project_id, contract_version, document)
SELECT w.project_id, COALESCE(p.contract_version, 0), w.contract
  FROM world_bibles w
  JOIN projects p ON p.id = w.project_id
 WHERE w.contract IS NOT NULL
   AND NOT EXISTS (
       SELECT 1 FROM contract_documents d
        WHERE d.project_id = w.project_id
          AND d.contract_version = COALESCE(p.contract_version, 0)
   );

-- 迁移：把 `world_bibles.rules` 搬进 `contract_clauses`（幂等）
INSERT INTO contract_clauses
    (project_id, contract_version, clause_id, name, content, layer, judge, hard,
     category, scope, status, source, payload)
SELECT w.project_id,
       COALESCE(p.contract_version, 0),
       COALESCE(rule->>'id', 'clause_' || ord::text),
       COALESCE(rule->>'name', COALESCE(rule->>'id', '')),
       COALESCE(rule->>'content', ''),
       COALESCE(rule->>'layer', 'structural'),
       COALESCE(rule->>'judge', 'llm'),
       COALESCE((rule->>'hard')::boolean, (rule->>'layer') = 'structural'),
       COALESCE(rule->>'category', 'world'),
       COALESCE(rule->>'scope', 'global'),
       COALESCE(rule->>'status', 'proposed'),
       COALESCE(rule->>'source', 'derived'),
       rule - 'id' - 'name' - 'content' - 'layer' - 'judge' - 'hard'
            - 'category' - 'scope' - 'status' - 'source'
  FROM world_bibles w
  JOIN projects p ON p.id = w.project_id
  CROSS JOIN LATERAL jsonb_array_elements(
       CASE WHEN jsonb_typeof(w.rules) = 'array' THEN w.rules ELSE '[]'::jsonb END
  ) WITH ORDINALITY AS t(rule, ord)
 WHERE NOT EXISTS (
       SELECT 1 FROM contract_clauses c
        WHERE c.project_id = w.project_id
          AND c.contract_version = COALESCE(p.contract_version, 0)
   );

-- ============================================================================
-- 5. 运行时世界状态
-- ============================================================================
-- 运行时状态（plugin_state / loop_policy / hidden_truth）不是 Bible 内容，
-- 而被十几个运行时模块直接读写。留 `world_bibles` 当它的住处会
-- 制造两个问题：
--   * 名称撒谎：`world_bibles` 里已经没有 Bible；
--   * 迁移顺序撒谎：`current_version` 上有指向 `world_bible_versions` 的外键
--     `fk_bible_current_version`），要插一行就得先造一个快照版本，而那个表
--     正是本版本要退役的。“先建表、后删表”绕不开它：INSERT 在 DROP 之前执行。
-- 所以运行时状态单独一张表，按 project_id 一行。
CREATE TABLE IF NOT EXISTS world_runtime_state (
    project_id    UUID PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    plugin_state  JSONB NOT NULL DEFAULT '{}'::jsonb,
    loop_policy   JSONB DEFAULT '{"enabled": false}'::jsonb,
    hidden_truth  TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);


-- 把 `world_bibles` 里还活着的运行时列搬过来（幂等：已有行的项目跳过）
INSERT INTO world_runtime_state (project_id, plugin_state, loop_policy, hidden_truth)
SELECT w.project_id,
       COALESCE(w.plugin_state, '{}'::jsonb),
       w.loop_policy,
       w.hidden_truth
  FROM world_bibles w
 WHERE NOT EXISTS (
       SELECT 1 FROM world_runtime_state r WHERE r.project_id = w.project_id
   );


-- ============================================================================
-- 6. 旧 Bible 存储：本迁移**不删**
-- ============================================================================
-- 这里曾经有一段 teardown（DROP story_bibles / world_bible_versions /
-- world_bibles，DELETE project_document_versions[bible]）。删掉它是因为它
-- 与本文件开头的约定冲突，而且会造成**不可恢复的数据丢失**：
--
--   * 实体表里还没有任何一行——旧 Bible 是靠 `bible_store.migrate_legacy_bibles`
--     从旧表读出来、拆成 9 组实体再写进去的。表在同一个迁移里被 DROP 掉，
--     那个脚本就永远读不到东西，老项目的设定集直接消失。
--   * `migrate_legacy_bibles` 还承担「读不到就回退」的职责
--     （`bible_store.load_document(fallback=True)`），DROP 之后回退分支成了死代码。
--
-- 所以 0037 只**新增**结构 + 复制运行时状态，旧表原样留着：
--   * 代码侧已经没有任何 `FROM world_bibles` / `story_bibles` 的读者
--     （`grep` 可验证），留着不会造成双真相源；
--   * 等 `scripts/migrate_bible_v3.py` 在有真实数据的库上跑过、逐项目核对过，
--     再由一个独立迁移（0038 或更后）统一退役。
--
-- 如果确实要在空库上一次性干净起步，可以手动执行下面这段（它不在迁移里）：
--
--   ALTER TABLE world_bibles DROP CONSTRAINT IF EXISTS fk_bible_current_version;
--   DROP TABLE IF EXISTS story_bibles, world_bible_versions, world_bibles;
--   DELETE FROM project_document_versions WHERE doc_type = 'bible';
