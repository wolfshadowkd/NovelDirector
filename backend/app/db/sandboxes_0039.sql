-- 0039: 沙盒舞台 + 草稿区检查点 (Sandboxes)
--
-- 交互式共创的控制物从「每章路标」换成「沙盒舞台」：边界、出口条件、
-- 在场势力、持续时钟、线索池与状态阈值触发器。
--
-- 为什么单独建表而不是挂在 ArcBlueprint 上：
--   1. 沙盒要跨章存活：时钟、已发现线索、已触发条件都得活过多章，
--      挂在按章生成的蓝图上会被每次重规划冲掉；
--   2. 沙盒要能剥离出分支：回滚到进入某个沙盒之前，应回到该沙盒的初始状态。
--
-- chapters.sandbox_id 不加强外键约束：旧章节没有沙盒，NULL 表示这一章仍按
-- 旧的章节目标推演。读侧按有没有 sandbox_id 分支，不做迁移回填。

CREATE TABLE IF NOT EXISTS sandboxes (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id            UUID NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    branch_no             INTEGER NOT NULL DEFAULT 1,
    seq_no                INTEGER NOT NULL DEFAULT 1,
    name                  TEXT NOT NULL DEFAULT '',
    boundary              TEXT NOT NULL DEFAULT '',
    exit_condition        TEXT NOT NULL DEFAULT '',
    exit_state            JSONB NOT NULL DEFAULT '{}'::jsonb,
    status                TEXT NOT NULL DEFAULT 'active',
    active_forces         JSONB NOT NULL DEFAULT '[]'::jsonb,
    clocks                JSONB NOT NULL DEFAULT '[]'::jsonb,
    clue_pool             JSONB NOT NULL DEFAULT '[]'::jsonb,
    triggers              JSONB NOT NULL DEFAULT '[]'::jsonb,
    entered_at            TIMESTAMPTZ,
    exited_at             TIMESTAMPTZ,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_sandbox_seq UNIQUE (project_id, branch_no, seq_no)
);

CREATE INDEX IF NOT EXISTS idx_sandboxes_active
    ON sandboxes (project_id, branch_no, status)
    WHERE status = 'active';

ALTER TABLE chapters ADD COLUMN IF NOT EXISTS sandbox_id UUID;

CREATE INDEX IF NOT EXISTS idx_chapters_sandbox
    ON chapters (sandbox_id) WHERE sandbox_id IS NOT NULL;

-- 草稿区检查点：压力包、章策略、已打过的牌、时钟进度必须有落点。
-- 它们以前只活在进程内缓存里，进程一重启时钟回到满格、打过的牌重新亮起。
ALTER TABLE chapters ADD COLUMN IF NOT EXISTS annotations JSONB NOT NULL DEFAULT '{}'::jsonb;
