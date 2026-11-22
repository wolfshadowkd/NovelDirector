-- 0022: 故事内核收敛为 Stage 1 方案的一份文档
--
-- 旧 Kernel 是八个平铺列（premise / core_conflict / narrative_engine /
-- reader_promise / core_payoffs / core_relationships / protagonist_id /
-- story_direction）。Stage 1 方案把它定为一份**带状态的分层文档**：
-- 每个业务字段都是 {value, status, source}，且有十项必须存在、其中两项允许
-- unknown。把这样的文档拆回八列，等于把「哪些是 AI 推的、哪些是作者定的」
-- 又丢一次——那正是这一步要带住的信息。
--
-- 因此：
--   1. 内核只留一列 JSONB（projects.kernel），整份文档原样存取；
--   2. 旧的平铺列删除（主键引用 protagonist_id 之外没有别的东西读它们）；
--   3. protagonist_id 保留为独立的引用列：它是外键，不是 Kernel 字段。
--
-- 旧数据搬运：把平铺列拼成 {value, status:'confirmed', source:'user_input'}。
-- 旧列能进这一列的，都是作者在表单上确认过的身份，所以这样标并不过誉。

BEGIN;

ALTER TABLE projects ADD COLUMN IF NOT EXISTS kernel JSONB NOT NULL DEFAULT '{}'::jsonb;

-- 1. 旧平铺列 → 一份 Kernel 文档
UPDATE projects
   SET kernel = jsonb_build_object(
       'kernel_version', '1.0',
       'story_identity', jsonb_build_object(
           'title', jsonb_build_object(
               'value', NULLIF(title, ''),
               'status', CASE WHEN NULLIF(title, '') IS NULL THEN 'unknown' ELSE 'confirmed' END,
               'source', CASE WHEN NULLIF(title, '') IS NULL THEN NULL ELSE 'user_input' END
           ),
           'primary_genre', jsonb_build_object(
               'value', genre_primary,
               'status', CASE WHEN genre_primary IS NULL THEN 'unknown' ELSE 'confirmed' END,
               'source', CASE WHEN genre_primary IS NULL THEN NULL ELSE 'user_input' END
           ),
           'secondary_genres', '[]'::jsonb,
           'narrative_tone', '[]'::jsonb
       ),
       'story_premise', jsonb_build_object(
           'value', NULLIF(premise, ''),
           'status', CASE WHEN NULLIF(premise, '') IS NULL THEN 'unknown' ELSE 'confirmed' END,
           'source', CASE WHEN NULLIF(premise, '') IS NULL THEN NULL ELSE 'user_input' END
       ),
       'protagonist_core', jsonb_build_object(
           'role', jsonb_build_object('value', NULL, 'status', 'unknown', 'source', NULL),
           'primary_goal', jsonb_build_object('value', NULL, 'status', 'unknown', 'source', NULL),
           'core_motivation', jsonb_build_object('value', NULL, 'status', 'unknown', 'source', NULL),
           'stakes', jsonb_build_object('value', NULL, 'status', 'unknown', 'source', NULL)
       ),
       'central_conflict', jsonb_build_object(
           'value', NULLIF(core_conflict, ''),
           'status', CASE WHEN NULLIF(core_conflict, '') IS NULL THEN 'unknown' ELSE 'confirmed' END,
           'source', CASE WHEN NULLIF(core_conflict, '') IS NULL THEN NULL ELSE 'user_input' END
       ),
       'dramatic_question', jsonb_build_object('value', NULL, 'status', 'unknown', 'source', NULL),
       'narrative_engine', jsonb_build_object(
           'core_mechanism', jsonb_build_object(
               'value', NULLIF(narrative_engine, ''),
               'status', CASE WHEN NULLIF(narrative_engine, '') IS NULL THEN 'unknown' ELSE 'confirmed' END,
               'source', CASE WHEN NULLIF(narrative_engine, '') IS NULL THEN NULL ELSE 'user_input' END
           ),
           'progression_mechanism', jsonb_build_object('value', NULL, 'status', 'unknown', 'source', NULL),
           'escalation_mechanism', jsonb_build_object('value', NULL, 'status', 'unknown', 'source', NULL)
       ),
       'reader_promise', jsonb_build_object(
           'core_experience', jsonb_build_object(
               'value', NULLIF(reader_promise, ''),
               'status', CASE WHEN NULLIF(reader_promise, '') IS NULL THEN 'unknown' ELSE 'confirmed' END,
               'source', CASE WHEN NULLIF(reader_promise, '') IS NULL THEN NULL ELSE 'user_input' END
           ),
           'genre_experience', jsonb_build_object('value', NULL, 'status', 'unknown', 'source', NULL),
           'emotional_experience', jsonb_build_object('value', NULL, 'status', 'unknown', 'source', NULL)
       ),
       'core_payoffs', COALESCE(
           (SELECT jsonb_agg(jsonb_build_object(
                       'payoff', jsonb_build_object(
                           'value', palt,
                           'status', 'confirmed',
                           'source', 'user_input'
                       ),
                       'category', 'dramatic'
                   ))
              FROM jsonb_array_elements_text(COALESCE(core_payoffs, '[]'::jsonb)) AS palt
             WHERE NULLIF(palt, '') IS NOT NULL),
           '[]'::jsonb
       ),
       'resolution_direction', jsonb_build_object(
           'value', NULLIF(story_direction, ''),
           'status', CASE WHEN NULLIF(story_direction, '') IS NULL THEN 'unknown' ELSE 'confirmed' END,
           'source', CASE WHEN NULLIF(story_direction, '') IS NULL THEN NULL ELSE 'user_input' END
       ),
       'creative_boundaries', jsonb_build_object('must_preserve', '[]'::jsonb, 'must_avoid', '[]'::jsonb)
   ),
       updated_at = now()
 WHERE kernel = '{}'::jsonb;

-- 2. 下线平铺列
ALTER TABLE projects
    DROP COLUMN IF EXISTS premise,
    DROP COLUMN IF EXISTS core_conflict,
    DROP COLUMN IF EXISTS narrative_engine,
    DROP COLUMN IF EXISTS reader_promise,
    DROP COLUMN IF EXISTS core_payoffs,
    DROP COLUMN IF EXISTS core_relationships,
    DROP COLUMN IF EXISTS story_direction;

COMMIT;
