-- 0036: 回合级执行断点 (Chapter Execution Checkpoints)
-- 旧实现把执行上下文放在进程内 dict 里，进程一重启整章从 Turn 1 重来
-- （日志里发生过，作废 2 个回合、25 分钟）。DB 做 L2 存储，内存缓存降级为 L1。

CREATE TABLE IF NOT EXISTS chapter_execution_checkpoints (
    project_id  UUID NOT NULL,
    chapter_id  UUID NOT NULL,
    turn_no     INTEGER NOT NULL,
    state       JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chapter_id, turn_no),
    CONSTRAINT fk_checkpoint_chapter FOREIGN KEY (project_id, chapter_id)
        REFERENCES chapters (project_id, id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_execution_checkpoints_latest
    ON chapter_execution_checkpoints (chapter_id, turn_no DESC);
