-- 0008: PRD v1.3.1 / v1.3.2 新增列
--   projects.author_intent / current_focus   FR-DIR-13 作者意图控制面
--   chapters.length_preset                   FR-ONB-08 章篇幅档位
--   chapter_versions.source                  FR-REN-05「来源标 manual_edit」的落点
--     （docs/schema.sql v1.3.2 未定义该列，属实现扩展，见 review P2-1）
-- 幂等：全部 IF NOT EXISTS / DROP CONSTRAINT IF EXISTS，可重复执行。

ALTER TABLE projects ADD COLUMN IF NOT EXISTS author_intent TEXT;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS current_focus TEXT;

ALTER TABLE chapters ADD COLUMN IF NOT EXISTS length_preset VARCHAR(10);
UPDATE chapters SET length_preset = 'standard' WHERE length_preset IS NULL;
ALTER TABLE chapters ALTER COLUMN length_preset SET DEFAULT 'standard';
ALTER TABLE chapters ALTER COLUMN length_preset SET NOT NULL;
ALTER TABLE chapters DROP CONSTRAINT IF EXISTS chk_chapter_length_preset;
ALTER TABLE chapters ADD CONSTRAINT chk_chapter_length_preset
    CHECK (length_preset IN ('compact', 'standard', 'rich'));

ALTER TABLE chapter_versions ADD COLUMN IF NOT EXISTS source VARCHAR(20);
UPDATE chapter_versions SET source = 'render' WHERE source IS NULL;
ALTER TABLE chapter_versions ALTER COLUMN source SET DEFAULT 'render';
ALTER TABLE chapter_versions ALTER COLUMN source SET NOT NULL;
ALTER TABLE chapter_versions DROP CONSTRAINT IF EXISTS chk_chapter_version_source;
ALTER TABLE chapter_versions ADD CONSTRAINT chk_chapter_version_source
    CHECK (source IN ('render', 'rerender', 'polish', 'rollback'));
