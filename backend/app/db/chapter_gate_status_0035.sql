-- 0035: 质量闸门状态 (Chapter Gate Status)
-- v4.0 P0-4：未通过闸门的稿子不能丢，但也不能冒充定稿。
--   chapter_versions.gate_status  这一版是否过闸：NULL=历史/未过闸，passed / rejected / overridden
--   chapters.gate_detail          最近一次闸门结果：{verdict, route, failed_checks, override:{by,at,reason}}
-- needs_human 时写一行 is_current=false + gate_status='rejected'，作者 3 个回合的工作不会静默消失。

ALTER TABLE chapter_versions
    ADD COLUMN IF NOT EXISTS gate_status VARCHAR(20);

ALTER TABLE chapters
    ADD COLUMN IF NOT EXISTS gate_detail JSONB;

CREATE INDEX IF NOT EXISTS idx_chapter_versions_gate_status
    ON chapter_versions (chapter_id, gate_status);
