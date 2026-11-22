-- ---------------------------------------------------------------------------
-- 13. 闸门结果制品（NarrativeOS v3.3 · Gate 越界处配契约）
--
-- 为什么需要这张表：
--   `chapter_finalizations.gate_result` 只留了 G6 那一刻的快照，而 G4-A 在渲染前
--   求值完就丢了。于是「这条正文是通过了哪个版本的规则、哪个版本的判定器」
--   只能靠重跑一次来回答——重跑得到的是**现在**的答案，不是**当时**的答案。
--   闸门本身会演进（规则增删、判定器改写、契约升版），没有制品就没有审计。
--
-- 与豁免的关系：
--   `waived` 仍然只记在结果 JSONB 里，但每条带 `waiver_id`，可以回查
--   `gate_waivers`。G6 通过 `chapter_finalizations.gate_result_id` 指回自己的制品，
--   形成「定稿 → 闸门结果 → 规则版本」的可追溯链。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS gate_results (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id          UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    chapter_id          UUID,
    chapter_no          INTEGER,
    gate                VARCHAR(20) NOT NULL,           -- G4-A / G4-B / G5 / G6
    contract_version    INTEGER NOT NULL DEFAULT 0,     -- 0 = 尚未确认契约，只有平台不变量生效
    rule_versions       JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- {registry_version, contract_version, rules: [...], clauses: [...]}：
    -- 判定时用的规则集合与判定器版本，事后可复现「当时按什么标准判的」
    passed              BOOLEAN NOT NULL DEFAULT FALSE,
    hard_failures       SMALLINT NOT NULL DEFAULT 0,
    structural_failures SMALLINT NOT NULL DEFAULT 0,
    waived_count        SMALLINT NOT NULL DEFAULT 0,
    unverifiable_count  SMALLINT NOT NULL DEFAULT 0,
    result              JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_gate_results_chapter
    ON gate_results (project_id, chapter_id, created_at DESC);

COMMENT ON TABLE gate_results IS
    '一次闸门求值的制品：规则版本 + 判定器版本 + 结论。G6 定稿记录指回自己的制品。';

-- 定稿记录指回 G6 制品；允许为空（0012 之前的定稿没有制品）。
ALTER TABLE chapter_finalizations
    ADD COLUMN IF NOT EXISTS gate_result_id UUID REFERENCES gate_results(id) ON DELETE SET NULL;
