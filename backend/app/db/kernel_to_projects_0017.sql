-- 0017: 把故事内核从 story_kernels 专表搬回 projects 的 Kernel 列
--       （设计文档 §6.1：一本书一行，读当前内核不聚合任何表；
--         历史版本进 project_snapshots(kind='kernel')）。
--
-- 搬运口径：
--   1. 每本书取版本号最大的那一行写回 projects 列——它可能是草稿，
--      草稿就是「当前内容」，本来就该在原地；
--   2. 只有 status='confirmed' 的行才补一份快照，草稿不是版本事实；
--   3. kernel_version 取「已确认的最大版本号」，没确认过就是 0；
--   4. 主角引用只有在 characters 里真属于本项目时才搬：projects 上有复合
--      外键 fk_projects_protagonist，一条悬空引用会让整条 UPDATE 失败。
--
-- derived_clauses 刻意不搬：派生是纯函数，条款能由内核重算。搬一份过去
-- 就是存了个会漂移的副本——判定器改了，副本还是旧的，却看起来像权威记录。

BEGIN;

-- 1. 当前内容写回 projects
UPDATE projects p
   SET premise            = k.premise,
       core_conflict      = k.core_conflict,
       narrative_engine   = k.narrative_engine,
       reader_promise     = k.reader_promise,
       core_payoffs       = COALESCE(k.core_payoffs, '[]'::jsonb),
       core_relationships = COALESCE(k.core_relationships, '[]'::jsonb),
       story_direction    = k.direction,
       protagonist_id     = CASE
           WHEN EXISTS (SELECT 1 FROM characters c
                         WHERE c.id = k.protagonist_ref
                           AND c.project_id = p.id)
           THEN k.protagonist_ref
           ELSE NULL
       END,
       kernel_version     = COALESCE(
           (SELECT max(s.version) FROM story_kernels s
             WHERE s.project_id = p.id AND s.status = 'confirmed'), 0),
       updated_at         = now()
  FROM (
        SELECT DISTINCT ON (project_id) *
          FROM story_kernels
         ORDER BY project_id, version DESC
       ) k
 WHERE p.id = k.project_id;

-- 2. 已确认的每一版补一份快照
INSERT INTO project_snapshots
    (project_id, kind, version, snapshot, change_reason, created_by, created_at)
SELECT k.project_id,
       'kernel',
       k.version,
       jsonb_build_object(
           'kernel', jsonb_build_object(
               'premise',            k.premise,
               'core_conflict',      k.core_conflict,
               'narrative_engine',   k.narrative_engine,
               'reader_promise',     k.reader_promise,
               'core_payoffs',       COALESCE(k.core_payoffs, '[]'::jsonb),
               'protagonist_id',     CASE
                   WHEN EXISTS (SELECT 1 FROM characters c
                                 WHERE c.id = k.protagonist_ref
                                   AND c.project_id = k.project_id)
                   THEN k.protagonist_ref
                   ELSE NULL
               END,
               'core_relationships', COALESCE(k.core_relationships, '[]'::jsonb),
               'story_direction',    k.direction
           ),
           'context', jsonb_build_object(
               'genre_primary', p.genre_primary,
               'genre_tags',    to_jsonb(p.genre_tags),
               'platform_id',   p.platform_id
           ),
           'source', COALESCE(k.source, 'model')
       ),
       '迁移自 story_kernels v' || k.version,
       k.confirmed_by,
       COALESCE(k.confirmed_at, k.created_at)
  FROM story_kernels k
  JOIN projects p ON p.id = k.project_id
 WHERE k.status = 'confirmed'
ON CONFLICT (project_id, kind, version) DO NOTHING;

-- 3. 下线专表
DROP TABLE IF EXISTS story_kernels;

COMMIT;
