-- 0034: 三层压力体系 L0 落库 (Pressure Canon)
-- L0 是"这个世界的压力法则"，一次/书（或每卷）。它随 projects 走，变更走版本号。
-- L1 ChapterPressure 不进新表：它天然随章走，存在 plan_versions.plan_snapshot.chapters[].pressure 里，
-- 重出蓝图时一起重出，避免出现"蓝图换了、压力包还是旧的"这种双真相源。

ALTER TABLE projects
    ADD COLUMN IF NOT EXISTS pressure_canon JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS pressure_canon_version INTEGER NOT NULL DEFAULT 0;
