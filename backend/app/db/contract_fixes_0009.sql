-- 0009: 导演台交互整改（docs/review/DIRECTOR_DESK_REVIEW.md D1–D4）
--   director_turns.round_no    推进轮（作者看到的 Round #N）
--     turn_no 原本是「生成过几次选项」，UI 却当轮次展示，于是 1 次提交 = 3 turn。
--     round_no 只在上一批已提交/被拒时 +1，换一批不再凭空多一轮。
--   choice_options.source      选项来源：llm | rule_template | custom
--     显式降级要能打角标（规则选项），自定义草案也要能和系统选项区分开。
-- 幂等：全部 IF NOT EXISTS / DROP CONSTRAINT IF EXISTS，可重复执行。

ALTER TABLE director_turns ADD COLUMN IF NOT EXISTS round_no INTEGER;
UPDATE director_turns SET round_no = turn_no WHERE round_no IS NULL;
ALTER TABLE director_turns ALTER COLUMN round_no SET DEFAULT 1;
ALTER TABLE director_turns ALTER COLUMN round_no SET NOT NULL;

ALTER TABLE choice_options ADD COLUMN IF NOT EXISTS source VARCHAR(20);
UPDATE choice_options SET source = 'llm' WHERE source IS NULL;
ALTER TABLE choice_options ALTER COLUMN source SET DEFAULT 'llm';
ALTER TABLE choice_options ALTER COLUMN source SET NOT NULL;
ALTER TABLE choice_options DROP CONSTRAINT IF EXISTS chk_choice_option_source;
ALTER TABLE choice_options ADD CONSTRAINT chk_choice_option_source
    CHECK (source IN ('llm', 'rule_template', 'custom'));

CREATE INDEX IF NOT EXISTS idx_director_turns_round
    ON director_turns (session_id, round_no);
