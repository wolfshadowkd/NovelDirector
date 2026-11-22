-- 0026: Narrative Architecture（叙事架构）作为项目列
--
-- 这一步回答的是「故事由哪些叙事线构成、怎么互相推动、谜题怎么揭、最后必须
-- 兑现什么」。它与前两列的分工：
--
--   projects.contract_version / world_bibles.contract   世界按什么规则运转（约束）
--   projects.genesis                                    开局那一刻是什么样（状态）
--   projects.narrative_architecture                     故事怎么走完（设计）
--
-- 为什么它不进 state_snapshots：
--   Architecture 是设计文档，不参与 S_n = Genesis + Σ Delta_i。它可被否决、
--   可重做；而快照里的一切都是已提交的历史。建书时只把它的版本与确认时间
--   记进快照的 source_refs——要回答「第一章为什么这么写」，顺着那一行能找回
--   当时用的那份架构。
--
-- 文档形状（设计文档 §5 的 JSON Schema，只多一个 metadata）：
--   schema_version, stage('narrative_architecture'),
--   design_status(proposed|confirmed|superseded),
--   metadata{story_id, source_versions, confirmed_at},
--   story_spine{central_dramatic_question, core_causal_chain[],
--               progression_logic},
--   narrative_threads[]{local_key, name, thread_type, dramatic_goal,
--                       driving_force, progression_pattern,
--                       completion_condition, related_threads[]},
--   thread_interactions[]{local_key, threads[], interaction_type, description,
--                         dramatic_effect},
--   mystery_architecture{core_mystery, mysteries[]{local_key, question,
--                        known_facts[], unknowns[], dependencies[],
--                        reveal_layers[], final_answer_required},
--                        information_policy},
--   character_architecture[]{character_ref, narrative_role, dramatic_goal,
--                            internal_conflict, development_direction,
--                            relationship_dynamics[], story_function[]},
--   dramatic_progression{escalation_logic, progression_dimensions[],
--                        payoff_strategy[], repetition_control},
--   ending_requirements{required_resolutions[], outcome_boundaries[],
--                       ending_direction},
--   unresolved_decisions[]{question, impact, decision_priority},
--   architecture_validation{contract_compliance, causal_coherence,
--                           thread_coherence, mystery_coherence,
--                           missing_dependencies[], issues[]}
--
-- 每条设计项带两个正交字段：
--   status  confirmed / proposed / unknown      这一项算不算数
--   source  user_input / derived / ai_inferred  这一项是谁说的
-- 把 AI 推断写成 confirmed 等于把「AI 猜的谜底」变成已确认事实，下游 Core Bible
-- 与 Planning 会照抄。所以两列都存，不能合并。
--
-- local_key 是本次生成内的临时标识（spine_01 / thread_rescue / mystery_x），
-- 正式 ID 与 story_id 由应用层分配。local_key 必须唯一、且所有 depends_on /
-- related_threads / threads / dependencies 都要落在真实存在的 key 上——重号会让
-- 「哪条线依赖哪条线」永久说不清。
--
-- character_ref 必须能映射到 Bible / Opening Conditions 的真实人物；
-- 落不到就是悬空的人物架构，下游绑不上人物行。
--
-- design_status = confirmed 之后禁止被草案覆盖：下游 Planning 已经照着它写了
-- 细纲，覆盖等于让那些细纲指向一份不存在的设计。要改只能开修订版本。
-- NULL = 这本书没走过这一阶段（老项目 / 直接建的书）。

BEGIN;

ALTER TABLE projects ADD COLUMN IF NOT EXISTS narrative_architecture JSONB;

COMMENT ON COLUMN projects.narrative_architecture IS
    'Narrative Architecture 文档（设计文档 §5 Schema，另加 metadata）：'
    '{schema_version, stage, design_status(proposed|confirmed|superseded), '
    'metadata{story_id, source_versions, confirmed_at}, story_spine, '
    'narrative_threads[], thread_interactions[], mystery_architecture, '
    'character_architecture[], dramatic_progression, ending_requirements, '
    'unresolved_decisions[], architecture_validation}。'
    '与 Genesis 分工：genesis 是「开局那一刻是什么样」（状态，冻结），'
    '这一列是「故事怎么走完」（设计，可否决、可重做），不进 state_snapshots。'
    '每个设计项带 status(confirmed|proposed|unknown) 与 '
    'source(user_input|derived|ai_inferred) 两个正交字段；'
    '把 AI 推断写成 confirmed 会让下游把它当既定事实。'
    'local_key 必须唯一且引用完整（depends_on / related_threads / threads / '
    'dependencies），character_ref 必须映射到真实人物。'
    'design_status = confirmed 后禁止被草案覆盖，改动只能开修订版本。'
    'NULL = 没做过这一阶段。';

COMMIT;
