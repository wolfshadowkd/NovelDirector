-- 这一轮选项为什么不是模型给的（NULL = 确实是模型给的）。
--
-- `degraded` 是个 boolean，只能回答「选项卡是不是模型给的」，回答不了模型
-- 那边到底出了什么事。四种情况的处置完全不同：
--
--   llm_timeout              模型超时。点「换一批」大概率还是超时，先降场景复杂度
--   llm_invalid_json         模型写坏了 JSON。换一批有意义，但要知道它写坏了
--   llm_empty_output         模型交了空壳。同上
--   llm_all_options_filtered 模型给了完整选项，全被状态规则拦下。换多少批都一样，
--                            该看抽屉里被拦下的标题与规则
--
-- 2026-11-13 实测：turn 2 超时 129 秒、turn 3 JSON 截断，两轮页面都是同一句
-- 「模型这次没有返回可用结果」，作者无从判断。
--
-- 落表而不是只落 analytics_events：analytics_events 有保留期清理，刷新页面后
-- 恢复现场（`get_active_session`）读不到，横幅就会在刷新后自己消失。

ALTER TABLE director_turns
    ADD COLUMN IF NOT EXISTS degrade_reason VARCHAR(40);
