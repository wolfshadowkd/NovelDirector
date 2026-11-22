-- ---------------------------------------------------------------------------
-- 14. 故事内核（Story Kernel）
--
-- 为什么需要这张表：
--   契约条款现在只来自两个地方——平台不变量（default_clauses）和作者手写。
--   缺了中间那一层：**这本书是什么故事**。身份没有落成数据，于是
--     · 契约里的条款和这本书的主角想要什么没有关系，换一本书照样成立；
--     · 导演台每次生成都要重新从 seed_idea 里猜一遍主角的欲望；
--     · 改身份（主角换成复仇→求生）没有任何痕迹，契约也不会跟着变。
--   内核是「身份」，契约是「身份推出的尺子」，两者必须分开存：
--   内核一个项目只有一个生效版本，契约可以有多个版本并存。
--
-- 与其它表的关系：
--   story_kernels --(derive_clauses)--> narrative_contracts.clauses
--   派生是**纯函数**：同样的内核永远推出同样的条款，且 `derived_clauses`
--   把当时推出的那一份也存下来。这样「契约为什么有这条」可以回查，
--   而不是只能重跑一次推导、得到今天的结果。
--
-- 状态机：draft → confirmed → superseded
--   同一项目**最多一个 confirmed**（由部分唯一索引强制）。新内核确认时，
--   旧的那份转 superseded 而不是删除——历史章节是按旧身份写的，删掉就没有
--   解释它们为什么那样的依据了。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS story_kernels (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id       UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    version          INTEGER NOT NULL,
    status           TEXT NOT NULL DEFAULT 'draft'
                     CHECK (status IN ('draft', 'confirmed', 'superseded')),

    --: 一句话故事：谁，想要什么，被什么挡住。
    logline          TEXT NOT NULL,

    --: {protagonist:{name,want,need,flaw}, antagonist:{name,force}, stakes}
    identity         JSONB NOT NULL DEFAULT '{}'::jsonb,

    --: {genre, tone, payoff}：对读者的承诺，契约里的结构条款从这里长出来。
    promise          JSONB NOT NULL DEFAULT '{}'::jsonb,

    --: [{id, text}]：不可违背。没有判定器，闸门记为 unverifiable，不冒充违规。
    invariants       JSONB NOT NULL DEFAULT '[]'::jsonb,

    --: [{id, text}]：禁区。同上，只做提示与评审依据。
    taboos           JSONB NOT NULL DEFAULT '[]'::jsonb,

    --: 确认这一版时派生出的条款原文。纯函数的结果留档，用于解释契约来源。
    derived_clauses  JSONB NOT NULL DEFAULT '[]'::jsonb,

    --: model = 模型提议；author = 作者手写；fallback = 模型不可用时的确定性兜底。
    source           TEXT NOT NULL DEFAULT 'model'
                     CHECK (source IN ('model', 'author', 'fallback')),

    confirmed_at     TIMESTAMPTZ,
    confirmed_by     UUID,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),

    UNIQUE (project_id, version)
);

-- 一个项目同时只能有一个生效内核。放在库里而不是只写在服务层：
-- 两处并发确认时，服务层的「先查再写」挡不住，唯一索引挡得住。
CREATE UNIQUE INDEX IF NOT EXISTS uq_story_kernels_active
    ON story_kernels (project_id)
    WHERE status = 'confirmed';

CREATE INDEX IF NOT EXISTS idx_story_kernels_project
    ON story_kernels (project_id, version DESC);

COMMENT ON TABLE story_kernels IS
    '故事内核：这本书的身份（一句话故事/主角欲望/对抗力量/对读者的承诺/不可违背）。契约由它派生。';
COMMENT ON COLUMN story_kernels.derived_clauses IS
    '确认该版本时 derive_clauses() 的输出，用于解释契约条款从哪来；不是权威源。';
