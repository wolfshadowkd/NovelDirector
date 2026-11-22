-- 0018: Contract 从 narrative_contracts 搬到 world_bibles.rules + project_snapshots
--
-- 设计文档 §6.2：Contract 不是一张表，是「平台规则包 + 本书规则条目」。规则条目
-- 存在圣经的 rules 数组里；版本号只是「第几版确认过」，快照只存**引用**——
-- {profile_id, profile_version, rule_refs[{rule_id,layer,content_hash}],
--  behavior_constraints[], reveal_constraints[], style_constraints[]}。
--
-- 为什么快照不复制正文：正文只有一份（圣经里），复制一份进快照就是存了个会漂移的
-- 副本——作者改了规则内容、版本没变，快照里还是旧内容，却看起来像权威记录。
-- content_hash 用来检出「内容改了但版本没变」。
--
-- 三步：
--   0. 老 world_bibles.rules 是另一种形状（{rule_type, params, hard}），先规整成
--      ContractRule；无法映射判定器的一律 status='proposed'，不参与闸门；
--   1. 把每本书**已确认的最新一版**契约条款并进 rules（同 id 以契约为准）；
--   2. 为 contract_version > 0 的书写一份引用式快照；
--   3. 删表。

BEGIN;

-- ---------------------------------------------------------------------------
-- 0. 老形状的圣经规则 -> ContractRule
-- ---------------------------------------------------------------------------
UPDATE world_bibles w
   SET rules = COALESCE(sub.rules, '[]'::jsonb),
       updated_at = now()
  FROM (
        SELECT b.project_id,
               jsonb_agg(
                   CASE
                       WHEN elem ? 'content' AND elem ? 'layer' THEN elem
                       ELSE jsonb_build_object(
                           'id',       COALESCE(NULLIF(elem->>'id', ''), 'world.' || ord),
                           'name',     COALESCE(NULLIF(elem->>'name', ''),
                                                NULLIF(elem->>'rule_type', ''), '世界规则'),
                           'content',  COALESCE(NULLIF(elem->>'content', ''),
                                                NULLIF(elem->>'rule_type', ''), ''),
                           'layer',    CASE WHEN (elem->>'hard')::boolean THEN 'hard'
                                            ELSE 'soft' END,
                           'judge',    CASE elem->>'rule_type'
                                           WHEN 'character_alive'        THEN 'code:entity.character_alive'
                                           WHEN 'character_knows'        THEN 'code:entity.character_knows'
                                           WHEN 'thread_open'            THEN 'code:entity.thread_open'
                                           WHEN 'item_available'         THEN 'code:entity.item_available'
                                           WHEN 'timeline_order'         THEN 'code:entity.timeline_order'
                                           WHEN 'ability_ceiling'        THEN 'code:entity.ability_ceiling'
                                           WHEN 'resource_conservation'  THEN 'code:entity.resource_conservation'
                                           WHEN 'foreshadow_window'      THEN 'code:entity.foreshadow_window'
                                           ELSE 'none' END,
                           'category', 'world',
                           'scope',    'global',
                           -- 老形状没有确认状态：一律 proposed，等作者确认才进闸门。
                           'status',   'proposed',
                           'exceptions', '[]'::jsonb,
                           'version',  1,
                           'source',   'author',
                           'params',   COALESCE(elem->'params', '{}'::jsonb)
                       )
                   END
                   ORDER BY ord
               ) AS rules
          FROM world_bibles b,
               jsonb_array_elements(COALESCE(b.rules, '[]'::jsonb))
                   WITH ORDINALITY AS t(elem, ord)
         GROUP BY b.project_id
       ) sub
 WHERE w.project_id = sub.project_id;

-- ---------------------------------------------------------------------------
-- 1. 已确认契约的条款并进圣经规则（同 id 以契约为准）
-- ---------------------------------------------------------------------------
WITH active AS (
    SELECT DISTINCT ON (project_id) project_id, version, clauses
      FROM narrative_contracts
     WHERE status = 'confirmed'
     ORDER BY project_id, version DESC
), contract_rules AS (
    SELECT a.project_id,
           jsonb_agg(
               jsonb_build_object(
                   'id',      COALESCE(NULLIF(c->>'id', ''), 'clause_' || ord),
                   'name',    COALESCE(NULLIF(c->>'name', ''), NULLIF(c->>'id', ''),
                                       'clause_' || ord),
                   'content', COALESCE(c->>'text', ''),
                   'layer',   COALESCE(NULLIF(c->>'tier', ''), 'soft'),
                   -- 旧 rule_key -> 文档的 judge（判定器分两族）
                   'judge',   CASE c->>'rule_key'
                                   WHEN 'knowledge.permission'      THEN 'code:entity.character_knows'
                                   WHEN 'knowledge.causality'       THEN 'code:entity.character_knows'
                                   WHEN 'timeline.order'            THEN 'code:entity.timeline_order'
                                   WHEN 'entities.exit'             THEN 'code:entity.character_alive'
                                   WHEN 'spec.coverage'             THEN 'code:structural.spec_coverage'
                                   WHEN 'goal.must_happen_coverage' THEN 'code:structural.must_coverage'
                                   WHEN 'hook.planned'              THEN 'code:structural.hook_planned'
                                   WHEN 'structural.completion'     THEN 'code:structural.structural_completion'
                                   ELSE 'none' END,
                   -- 旧 category（causality/identity/consistency/...）不在文档的四类里，
                   -- 归到默认的 world；四个约束数组就是按这四类投影的。
                   'category', CASE WHEN c->>'category' IN ('world','behavior','reveal','style')
                                    THEN c->>'category' ELSE 'world' END,
                   'scope',    'global',
                   'status',   CASE WHEN c->>'confirmation' = 'confirmed'
                                    THEN 'confirmed' ELSE 'proposed' END,
                   'exceptions', '[]'::jsonb,
                   'version',  1,
                   'source',   COALESCE(NULLIF(c->>'source', ''), 'model'),
                   -- character_knows 一族有两个检查，靠 params.check 区分
                   'params',   COALESCE(c->'params', '{}'::jsonb)
                               || CASE WHEN c->>'rule_key' = 'knowledge.causality'
                                       THEN '{"check":"causality"}'::jsonb
                                       ELSE '{}'::jsonb END,
                   'effective', COALESCE(
                       c->'effective', '{"from_chapter":1,"to_chapter":null}'::jsonb)
               )
               ORDER BY ord
           ) AS rules
      FROM active a,
           jsonb_array_elements(a.clauses) WITH ORDINALITY AS t(c, ord)
     GROUP BY a.project_id
), merged AS (
    SELECT b.project_id,
           -- 圣经里同 id 的旧条目先剔除，再拼契约条款：契约是这一版的权威
           (SELECT COALESCE(jsonb_agg(e ORDER BY ord), '[]'::jsonb)
              FROM jsonb_array_elements(COALESCE(b.rules, '[]'::jsonb))
                   WITH ORDINALITY AS t(e, ord)
             WHERE NOT EXISTS (
                       SELECT 1 FROM jsonb_array_elements(cr.rules) c
                        WHERE c->>'id' = e->>'id'))
           || cr.rules AS rules
      FROM world_bibles b
      JOIN contract_rules cr ON cr.project_id = b.project_id
)
UPDATE world_bibles w
   SET rules = m.rules,
       updated_at = now()
  FROM merged m
 WHERE w.project_id = m.project_id;

-- ---------------------------------------------------------------------------
-- 1b. 最新一版是草稿时，把「只存在于草稿里」的规则补进去（status=proposed）
--
-- 草稿不是版本事实，但它里面有作者刚写的规则。整条丢掉等于迁移吞了作者的
-- 工作；补成 proposed 则既保留内容、又不会在确认前影响闸门。
-- ---------------------------------------------------------------------------
WITH latest AS (
    SELECT DISTINCT ON (project_id) project_id, status, clauses
      FROM narrative_contracts
     ORDER BY project_id, version DESC
), draft_only AS (
    SELECT l.project_id,
           jsonb_agg(
               jsonb_build_object(
                   'id',      COALESCE(NULLIF(c->>'id', ''), 'clause_' || ord),
                   'name',    COALESCE(NULLIF(c->>'name', ''), NULLIF(c->>'id', ''),
                                       'clause_' || ord),
                   'content', COALESCE(c->>'text', ''),
                   'layer',   COALESCE(NULLIF(c->>'tier', ''), 'soft'),
                   'judge',   CASE c->>'rule_key'
                                   WHEN 'knowledge.permission'      THEN 'code:entity.character_knows'
                                   WHEN 'knowledge.causality'       THEN 'code:entity.character_knows'
                                   WHEN 'timeline.order'            THEN 'code:entity.timeline_order'
                                   WHEN 'entities.exit'             THEN 'code:entity.character_alive'
                                   WHEN 'spec.coverage'             THEN 'code:structural.spec_coverage'
                                   WHEN 'goal.must_happen_coverage' THEN 'code:structural.must_coverage'
                                   WHEN 'hook.planned'              THEN 'code:structural.hook_planned'
                                   WHEN 'structural.completion'     THEN 'code:structural.structural_completion'
                                   ELSE 'none' END,
                   'category', CASE WHEN c->>'category' IN ('world','behavior','reveal','style')
                                    THEN c->>'category' ELSE 'world' END,
                   'scope',    'global',
                   'status',   'proposed',
                   'exceptions', '[]'::jsonb,
                   'version',  1,
                   'source',   COALESCE(NULLIF(c->>'source', ''), 'model'),
                   'params',   COALESCE(c->'params', '{}'::jsonb)
                               || CASE WHEN c->>'rule_key' = 'knowledge.causality'
                                       THEN '{"check":"causality"}'::jsonb
                                       ELSE '{}'::jsonb END,
                   'effective', COALESCE(
                       c->'effective', '{"from_chapter":1,"to_chapter":null}'::jsonb)
               )
               ORDER BY ord
           ) AS rules
      FROM latest l,
           jsonb_array_elements(l.clauses) WITH ORDINALITY AS t(c, ord)
     WHERE l.status <> 'confirmed'
     GROUP BY l.project_id
), appended AS (
    SELECT b.project_id,
           b.rules || COALESCE(
               (SELECT jsonb_agg(e ORDER BY ord)
                  FROM jsonb_array_elements(dr.rules) WITH ORDINALITY AS t(e, ord)
                 WHERE NOT EXISTS (
                           SELECT 1 FROM jsonb_array_elements(COALESCE(b.rules, '[]'::jsonb)) x
                            WHERE x->>'id' = e->>'id')),
               '[]'::jsonb
           ) AS rules
      FROM world_bibles b
      JOIN draft_only dr ON dr.project_id = b.project_id
)
UPDATE world_bibles w
   SET rules = a.rules,
       updated_at = now()
  FROM appended a
 WHERE w.project_id = a.project_id;

-- ---------------------------------------------------------------------------
-- 2. 引用式快照：版本号与 projects.contract_version 一一对应
-- ---------------------------------------------------------------------------
INSERT INTO project_snapshots (project_id, kind, version, snapshot, change_reason)
SELECT p.id,
       'contract',
       p.contract_version,
       jsonb_build_object(
           'profile_id',      p.platform_id,
           'profile_version', COALESCE(pp.version, 0),
           'rule_refs',           COALESCE(refs.all_refs, '[]'::jsonb),
           'behavior_constraints', COALESCE(refs.behavior, '[]'::jsonb),
           'reveal_constraints',   COALESCE(refs.reveal, '[]'::jsonb),
           'style_constraints',    COALESCE(refs.style, '[]'::jsonb)
       ),
       '0018 迁移：由 narrative_contracts 转为引用式快照'
  FROM projects p
  LEFT JOIN platform_profiles pp ON pp.id = p.platform_id
  CROSS JOIN LATERAL (
      SELECT
          jsonb_agg(ref) FILTER (WHERE TRUE)                        AS all_refs,
          jsonb_agg(ref) FILTER (WHERE r->>'category' = 'behavior') AS behavior,
          jsonb_agg(ref) FILTER (WHERE r->>'category' = 'reveal')   AS reveal,
          jsonb_agg(ref) FILTER (WHERE r->>'category' = 'style')    AS style
        FROM world_bibles b,
             jsonb_array_elements(COALESCE(b.rules, '[]'::jsonb)) AS r,
             LATERAL (
                 SELECT jsonb_build_object(
                            'rule_id', r->>'id',
                            'layer',   r->>'layer',
                            'content_hash', encode(digest(COALESCE(r->>'content', ''),
                                                          'sha256'), 'hex')
                        ) AS ref
             ) AS x
       WHERE b.project_id = p.id
         AND r->>'status' = 'confirmed'
  ) AS refs
 WHERE p.contract_version > 0
ON CONFLICT (project_id, kind, version) DO NOTHING;

-- ---------------------------------------------------------------------------
-- 3. 下线专表
-- ---------------------------------------------------------------------------
DROP TABLE IF EXISTS narrative_contracts;

COMMIT;
