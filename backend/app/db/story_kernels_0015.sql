-- ---------------------------------------------------------------------------
-- 15. 故事内核字段对齐《落地实现方案 v2.0》§4.1
--
-- 0014 建表时字段是我按 v3.x 的语境起的（logline / identity / promise /
-- invariants / taboos）。方案 v2.0 的 StoryKernel 是另一套字段：
--   premise / core_conflict / narrative_engine / reader_promise /
--   core_payoffs / protagonist_ref / core_relationships / direction
-- 两套并存会让「文档里的字段」和「库里的字段」对不上，后面写 prompt、
-- 写测试、写接口文档都要来回翻译。这里直接换成方案的那一套。
--
-- 为什么没有照着「存在 projects 表的若干字段里」做：
--   `schema-v2.sql` 的 projects 表里并没有 premise / narrative_engine /
--   reader_promise 这些列（只有 seed_idea / genre / tone）。方案 4.1 与它
--   自己的 DDL 不一致，这里选**独立表**：身份需要版本（改身份要留痕、
--   历史章节要能解释「当时按哪一版身份写的」），而 projects 一行装不下版本。
--
-- 0014 尚未产生任何业务数据（唯一一条冒烟数据已 purge），所以这里是
-- 直接改列而不是搬数据。
-- ---------------------------------------------------------------------------
ALTER TABLE story_kernels
    DROP COLUMN IF EXISTS logline,
    DROP COLUMN IF EXISTS identity,
    DROP COLUMN IF EXISTS promise,
    DROP COLUMN IF EXISTS invariants,
    DROP COLUMN IF EXISTS taboos;

ALTER TABLE story_kernels
    ADD COLUMN IF NOT EXISTS premise            TEXT,
    ADD COLUMN IF NOT EXISTS core_conflict      TEXT,
    ADD COLUMN IF NOT EXISTS narrative_engine   TEXT,
    ADD COLUMN IF NOT EXISTS reader_promise     TEXT,
    ADD COLUMN IF NOT EXISTS core_payoffs       JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS protagonist_ref    UUID,
    ADD COLUMN IF NOT EXISTS core_relationships JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS direction          TEXT;

-- 必填项在建表时就约束住：确认内核那一步会再校验一次，但库里不能先收下空值。
UPDATE story_kernels
SET premise = COALESCE(premise, ''),
    core_conflict = COALESCE(core_conflict, ''),
    narrative_engine = COALESCE(narrative_engine, ''),
    reader_promise = COALESCE(reader_promise, '');

ALTER TABLE story_kernels
    ALTER COLUMN premise SET NOT NULL,
    ALTER COLUMN core_conflict SET NOT NULL,
    ALTER COLUMN narrative_engine SET NOT NULL,
    ALTER COLUMN reader_promise SET NOT NULL;

COMMENT ON COLUMN story_kernels.premise IS '一句话故事前提（§4.1）';
COMMENT ON COLUMN story_kernels.core_conflict IS '核心冲突：谁和谁/什么的对抗';
COMMENT ON COLUMN story_kernels.narrative_engine IS '叙事引擎：故事持续产生新冲突的机制';
COMMENT ON COLUMN story_kernels.reader_promise IS '读者承诺：读者追这本书图什么';
COMMENT ON COLUMN story_kernels.core_payoffs IS '核心爽点标签数组';
COMMENT ON COLUMN story_kernels.protagonist_ref IS '主角人物 id；Bible 之前为空，建书时按姓名回填';
COMMENT ON COLUMN story_kernels.direction IS '故事大方向与预期结局形态';
