-- 卷的运行时事实：章号范围 + 全书阶梯
--
-- 卷的「第几章到第几章」不是开书前排出来的，是**封卷那一刻**才成立的事实。
-- 所以起止章号记在卷行上，由 `volume_state.close_volume()` 在封卷时写。
--
-- `projects.volume_ladder` 存全书阶梯（设计）：建书只物化第一阶，之后每封
-- 一卷才从阶梯里抬下一阶。设计与事实分开存，作者改阶梯不会篡改已封的卷。

ALTER TABLE goals ADD COLUMN IF NOT EXISTS start_chapter integer;
ALTER TABLE goals ADD COLUMN IF NOT EXISTS end_chapter integer;

ALTER TABLE projects
    ADD COLUMN IF NOT EXISTS volume_ladder jsonb NOT NULL DEFAULT '[]'::jsonb;

COMMENT ON COLUMN goals.start_chapter IS '本卷第一章的全书章号（开卷时写入，事后事实）';
COMMENT ON COLUMN goals.end_chapter IS '本卷最后一章的全书章号（封卷时写入，事后事实）';
COMMENT ON COLUMN projects.volume_ladder IS '全书卷级升级阶梯（设计）；运行时按需物化成 goals(level=volume)';
