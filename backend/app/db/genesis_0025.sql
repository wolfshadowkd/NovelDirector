-- 0025: Genesis（初始世界状态）作为项目列
--
-- Genesis 是整部小说状态演化的唯一基准：
--
--   S_n = Genesis + Σ Delta_i
--
-- 它回答的不是「故事怎么开始」，而是「故事开始那一刻，世界客观上是什么状态」。
-- 与 Opening Conditions 分工：那一列是**约束**（从哪一刻开始），这一列是**状态**
-- （那一刻是什么样）。约束可以改，状态一旦确认就冻结。
--
-- 为什么单独一列，而不直接写 state_snapshots：
--   建书时写的那份 kind='initial' 快照是 reducer 从事实表推出来的投影。新书没有
--   事实，投影几乎是空的——作者看到的「初始状态」于是是「什么都没有」。Genesis
--   把「开局已成立的事实」显式写出来，再由建书事务随快照一起冻结。
--
-- 文档形状（提示词 §四）：
--   genesis_version, lifecycle_status(draft|confirmed|superseded),
--   metadata{story_id, opening_anchor, source_versions, confirmed_at},
--   world_state{conditions[]}, entity_states[]{entity_id, entity_type, existence, attributes},
--   relationship_states[], inventory_states[], knowledge_states[], active_conditions[],
--   initialization_manifest[]{domain, status, reason}, unresolved_items[]{field, reason}
--
-- 三个状态域必须能区分「空」与「不知道」：
--   initialized        该域已建立
--   initialized_empty  已确认该域为空（必须给 reason）
--   uninitialized      尚未建立
-- 所以 inventory_states 为空**不等于**一无所有——表态的是 initialization_manifest。
--
-- story_id 与 state_id 由服务端生成（模型会重号、会写 story_001 这类示例值）。
-- source_refs 只接受点路径 + 稳定 ID，不接受数组下标（数组重排后会指向别人）。
--
-- lifecycle_status = confirmed 之后禁止覆盖：要改只能开新版本 + 重放。
-- NULL = 这本书没走过这一阶段（老项目 / 直接建的书）。

BEGIN;

ALTER TABLE projects ADD COLUMN IF NOT EXISTS genesis JSONB;

COMMENT ON COLUMN projects.genesis IS
    'Genesis 文档（提示词 §4 Schema）：'
    '{genesis_version, lifecycle_status(draft|confirmed|superseded), '
    'metadata{story_id, opening_anchor, source_versions, confirmed_at}, '
    'world_state{conditions[]}, entity_states[]{entity_id, entity_type, existence, attributes}, '
    'relationship_states[], inventory_states[], knowledge_states[], active_conditions[], '
    'initialization_manifest[]{domain, status, reason}, unresolved_items[]{field, reason}}。'
    '与 Opening Conditions 分工：那一列是「从哪一刻开始」，这一列是「那一刻是什么样」。'
    'initialization_manifest 区分 initialized / initialized_empty / uninitialized；'
    '空数组不等于「确认为空」，只有 initialized_empty 且带 reason 才表示真的没有。'
    'story_id 与 state_id 由服务端生成，source_refs 不得依赖数组下标。'
    'lifecycle_status = confirmed 后禁止覆盖，改动只能走新版本 + 重放。'
    'NULL = 没做过这一阶段。';

COMMIT;
