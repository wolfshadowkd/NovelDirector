-- 0029: 取消「创意解析」节点，清掉立项档案里那份已退役的分析产物。
--
-- 2026-11-16 起开书第一步直接是 Story Kernel Generator：作者写下的原始创意
-- 进内核，中间不再经过 Idea Intake（`POST /api/onboarding/analyze` 已删除）。
-- 但 0028 及以前建的书，`setup_state.intake.analysis` 里还留着当时那份解析：
--
--   1. 它有 `core_concept.summary` / `selling_points` / `genre_positioning`
--      等字段，和内核同名字段撞车。任何「按名字回落到草稿」的读法（曾经的
--      `/kernel/propose` 就是这么回落的）都会读到两份互相矛盾的"故事前提"，
--      而作者以为只有一份；
--   2. 留着它等于留了一份「以后还能用」的接口：下一处代码顺手读一下就复活了
--      已经下线的步骤。删除节点时删接口，老数据也要一起清，否则删除是假的。
--
-- `intake` 里还有 `idea` / `constraints` / `title` 这些**作者自己写的原文**，
-- 它们是内核的输入，不是模型产出，因此保留：只摘掉 `analysis` 这一个键。
-- 工程产物、模型判断都不算作者数据；作者手写的一律不碰。
--
-- 幂等：`#-` 删不存在的路径是空操作，重复执行安全。

UPDATE projects
SET setup_state = jsonb_set(
        setup_state,
        '{intake}',
        (setup_state->'intake') - 'analysis',
        false
    )
WHERE setup_state ? 'intake'
  AND jsonb_typeof(setup_state->'intake') = 'object'
  AND setup_state->'intake' ? 'analysis';
