-- 0010: usage_records 按导演轮次归属（评审 D6-2）。
--
-- 一「轮」可能触发多次模型调用（3 个选项 + 试演 + 自定义抽取），把调用次数
-- 当成轮次成本会系统性高估。round_no 与 director_turns.round_no 同口径。
-- 幂等：重复执行不会报错。

ALTER TABLE usage_records
    ADD COLUMN IF NOT EXISTS round_no INTEGER;

COMMENT ON COLUMN usage_records.round_no IS
    '归属的导演轮次（director_turns.round_no）；非导演台调用为 NULL';

CREATE INDEX IF NOT EXISTS idx_usage_round
    ON usage_records (project_id, round_no)
    WHERE round_no IS NOT NULL;
