-- 0024: OpeningConditions（开局条件）作为项目列
--
-- 这一阶段回答的问题既不属于 Bible（世界长什么样），也不属于 Plan（哪几章写什么）：
--
--   「故事从哪一刻开始，那一刻的世界客观上是什么状态。」
--
-- 它是 Genesis 的直接输入。Genesis 是**结果**（冻结的 L0 状态快照），本阶段是
-- **约束**（时间锚点 + 那一刻已成立的条件），两者不能混成一个东西：
-- 把约束当状态写进 Genesis，作者改一次开局就得重写 L0；把状态当约束存，又没法
-- 在写 Genesis 之前给作者看。
--
-- 这一列存的是**一份文档 + 一个待确认的时间锚点**，不是 2~3 个候选方案：
--
--   opening_anchor      故事正式开始的时间锚点（relative_position + description）
--   world_conditions    开局时已成立的客观世界条件
--   location            开局地点与环境
--   character_states    核心人物开局时的状态（存在 / 身体 / 当前身份）
--   relationships       开局时**已经成立**的人物关系
--   initial_assets      开局时已拥有的物品、能力或资源（空数组 ≠ 一无所有）
--   initial_knowledge   开局时已知的信息（知道末世存在 ≠ 知道末世真相）
--   active_threats      开局时已存在的危险
--   excluded_events     开局时**尚未发生**的关键事件（时间事实，不是永久禁令）
--   unresolved_items    影响 Genesis 正确生成的未知事项
--
-- 候选时间点没有单独的顶层字段（提示词 §6 禁止增删顶层字段），挂在
-- unresolved_items[field="opening_anchor"].options 上。锚点 status 为
-- confirmed 才算作者定过；建书时没确认的一律不许落库（enforce_anchor_confirmed 拦）。
--
-- excluded_events 不是永久禁令：那些事只是「此刻还没发生」，之后通过 Canon 正常
-- 发生即可。所以它**不得**被编译成闸门规则——那会把「第一章还没发生」变成
-- 「全书禁止发生」。
--
-- NULL = 这本书没做过这一阶段（老项目 / 直接建的书）。空对象 = 做过但一项条件
-- 都没生成，读取方要能区分。

BEGIN;

ALTER TABLE projects ADD COLUMN IF NOT EXISTS opening_conditions JSONB;

COMMENT ON COLUMN projects.opening_conditions IS
    'OpeningConditions 文档（提示词 §4 Schema）：'
    '{opening_conditions_version, opening_anchor{relative_position, description}, '
    'world_conditions[], location{name, environment}, '
    'character_states[]{character_id, existence, physical_condition, current_role}, '
    'relationships[], initial_assets[], initial_knowledge[], active_threats[], '
    'excluded_events[], unresolved_items[]}。'
    '与 Genesis 分工：这一列是「开局约束」，Genesis 是「开局状态」。'
    '锚点候选挂在 unresolved_items[field=opening_anchor].options；'
    'opening_anchor.relative_position.status = confirmed 才算作者定过，'
    '未确认不许冻结 Genesis。'
    'excluded_events 只是「此刻尚未发生」，不得编译成闸门规则。'
    'NULL = 没做过这一阶段。';

COMMIT;
