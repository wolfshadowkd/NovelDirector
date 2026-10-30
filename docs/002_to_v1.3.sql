-- ============================================================================
-- 迁移 002: v1.2.1 -> v1.3（界面与交互规格章所需的数据小补丁）
-- 内容: projects.setup_state —— 开书向导的进度与各步草稿（PRD 15.3 可中断续填）
-- 执行: psql -v ON_ERROR_STOP=1 -f 002_to_v1.3.sql
-- ============================================================================
BEGIN;
ALTER TABLE projects ADD COLUMN IF NOT EXISTS setup_state JSONB NOT NULL DEFAULT '{}'::jsonb;
COMMIT;
