-- 0019: runtime_baselines 下线，基线就是 Genesis（state_snapshots kind='initial'）
--
-- 设计文档 §3.5 / §6.9：Genesis 是「故事开始那一刻的世界状态快照，冻结保存」，
-- 存在 state_snapshots 里，kind='initial' 且 frozen=true，每项目唯一（部分唯一
-- 索引 uq_one_genesis），并由 trg_guard_frozen_snapshot 禁止 UPDATE / DELETE。
--
-- 于是 runtime_baselines 是同一件事的第二张表：
--   - 开书时既写 state_snapshots(kind='baseline') 又写 runtime_baselines(v1)，
--     两行描述同一份状态，改了一边忘另一边就是静默的脏读；
--   - 而且基线可重复写（version 1,2,3…），与「Genesis 冻结、唯一」直接冲突。
--
-- 搬运口径：
--   1. 老的 kind='baseline' 行是 runtime_baselines 的重复副本，删掉；
--   2. 每本书取最新一份 confirmed/reconstructed 基线写成 Genesis：
--      state_version=0、kind='initial'、frozen=true；
--      world/narrative 投影放进 snapshot，元信息放进 snapshot.meta
--      （state_snapshots 没有 narrative_reducer_version 列，塞进 JSON 比加列干净）；
--   3. baseline_version 归一：有 Genesis 的是 1，没有的回到 0
--      （否则版本向量会指向一份不存在的基线，定稿永远过不去）；
--   4. 删表。

BEGIN;

-- 1. 老的 kind='baseline' 行是 runtime_baselines 的重复副本：状态本体从这里取，
--    出处（source_refs / 归约器版本）从 runtime_baselines 取，合完再删。
INSERT INTO state_snapshots
    (project_id, chapter_id, state_version, branch_no, snapshot_schema_version,
     reducer_version, plugin_versions, checksum, snapshot, kind, frozen,
     created_at, plan_version_id)
SELECT b.project_id,
       NULL,
       0,
       b.branch_no,
       b.schema_version,
       b.reducer_version::text,
       COALESCE(p.plugin_versions, '{}'::jsonb),
       b.checksum,
       jsonb_build_object(
           -- 状态本体：replay 直接读 `state`（见 state_view.snapshot_state）
           'state',        s.snapshot,
           'source_refs',  b.source_refs,
           'meta', jsonb_build_object(
               'status',                    b.status,
               'baseline_version',          b.version,
               'schema_version',            b.schema_version,
               'reducer_version',           b.reducer_version,
               'narrative_reducer_version', b.narrative_reducer_version
           )
       ),
       'initial',
       TRUE,
       b.created_at,
       p.current_plan_version_id
  FROM (
        SELECT DISTINCT ON (project_id) *
          FROM runtime_baselines
         WHERE status IN ('confirmed', 'reconstructed')
         ORDER BY project_id, version DESC
       ) b
  JOIN projects p ON p.id = b.project_id
  -- 没有全量状态就不造 Genesis：拿世界/叙事投影拼一份「假状态」，
  -- 重放会按它往下算，比缺一份基线更难查。
  JOIN state_snapshots s
    ON s.project_id = b.project_id
   AND s.kind = 'baseline'
   AND s.state_version = 0
   AND s.branch_no = b.branch_no
ON CONFLICT DO NOTHING;

DELETE FROM state_snapshots WHERE kind = 'baseline';

-- 3. baseline_version 与 Genesis 对齐
UPDATE projects p
   SET baseline_version = CASE
           WHEN EXISTS (SELECT 1 FROM state_snapshots s
                         WHERE s.project_id = p.id AND s.kind = 'initial' AND s.frozen)
           THEN 1 ELSE 0
       END
 WHERE p.baseline_version <> CASE
           WHEN EXISTS (SELECT 1 FROM state_snapshots s
                         WHERE s.project_id = p.id AND s.kind = 'initial' AND s.frozen)
           THEN 1 ELSE 0
       END;

-- 4. 守卫放宽：项目被删除时必须能跟着走
--
-- 原守卫无条件拦下 frozen 行的 DELETE / UPDATE，于是「彻底删除一本书」在级联到
-- Genesis 时直接 500 —— 保护 L0 资产不该把「删书」也保护起来。两种放行：
--   a) 项目行已经不在（ON DELETE CASCADE 的级联删除，父行先删）；
--   b) 本次事务开了 append-only 逃生阀（`noveldirector.purge`，见 purge_guard_0011）。
-- 其余情况照旧拒绝：Genesis 是原始资产，正常路径不许改也不许删。
CREATE OR REPLACE FUNCTION guard_frozen_snapshot()
RETURNS trigger
LANGUAGE plpgsql
AS $function$
BEGIN
    IF OLD.frozen
       AND current_setting('noveldirector.purge', true) IS DISTINCT FROM 'on'
       AND EXISTS (SELECT 1 FROM projects p WHERE p.id = OLD.project_id)
    THEN
        RAISE EXCEPTION 'frozen snapshot (Genesis) is immutable';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$function$;

-- 5. 下线专表
DROP TABLE IF EXISTS runtime_baselines;

COMMIT;
