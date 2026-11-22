-- 0020: 呈现义务收敛为 `delta_items.must_present`
--
-- 文档 v2.0 §6.7 只留一个布尔：`must_present = true` 的明细「有且仅有一个
-- enact 主呈现」，`false` 的是纯幕后事实、可以没有正文位置（§889 第 6 条）。
--
-- 旧的三态 `presentation_requirement`（must_enact / may_mention / offstage）
-- 与进度列 `presentation_state`（pending / assigned / offstage）把同一件事
-- 拆成了两处真值：呈现方式记在 delta_items，实际分配记在 beat_delta_items。
-- 两处必然漂移——`assign_presentation` 里 INSERT 成功、UPDATE 失败（或反过来）
-- 就会留下「说已分配但查不到主呈现」的明细，闸门与渲染预检各自读到一半。
-- `beat_delta_items(mode, is_primary)` 本来就是呈现方式的权威记录，
-- 所以这里把两列一起下线，只留文档里的那个布尔。
--
-- 0016 建好 must_present 时只回填了「当时已有」的行。0016 之后旧代码写入的
-- 行走的是列默认值（TRUE），与 requirement 无关，所以迁移前必须以
-- presentation_requirement 为准整体重算一次，否则 offstage 的历史明细会
-- 突然变成「必须呈现」。
--
-- 防改触发器：呈现进度不再写回 delta_items，它因此变回真正的 append-only
-- （唯一例外是新建实体落库后回填 entity_id）。这里按 docs/schema-v2.sql
-- 的口径重建，并把 project_id / causal_refs / must_present 一并纳入比对——
-- 0011 那版少了这三列，等于允许「改字段 + 顺手改因果引用」的越权改写。

-- ---------------------------------------------------------------------------
-- 1. 以 requirement 为准重算 must_present（结构迁移的一次性回填，临时关守卫）
-- ---------------------------------------------------------------------------
ALTER TABLE delta_items DISABLE TRIGGER trg_guard_delta_items;
UPDATE delta_items SET must_present = (presentation_requirement = 'must_enact');
ALTER TABLE delta_items ENABLE TRIGGER trg_guard_delta_items;

-- ---------------------------------------------------------------------------
-- 2. 拆掉引用旧列的对象（顺序：约束 → 索引 → 列 → 类型）
-- ---------------------------------------------------------------------------
ALTER TABLE delta_items DROP CONSTRAINT IF EXISTS chk_offstage_state;
DROP INDEX IF EXISTS idx_delta_items_pending;

-- 呈现义务查询的新入口：只关心「必须有正文位置」的那部分明细。
CREATE INDEX IF NOT EXISTS idx_delta_items_must_present
    ON delta_items (project_id)
    WHERE must_present;

ALTER TABLE delta_items
    DROP COLUMN IF EXISTS presentation_requirement,
    DROP COLUMN IF EXISTS presentation_state;

DROP TYPE IF EXISTS presentation_requirement;
DROP TYPE IF EXISTS presentation_state;

-- ---------------------------------------------------------------------------
-- 3. 防改触发器收敛到「只许 entity_id 回填」
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.guard_delta_items()
RETURNS trigger
LANGUAGE plpgsql
AS $function$
BEGIN
    IF current_setting('noveldirector.purge', true) = 'on' THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'delta_items is append-only: DELETE forbidden';
    END IF;

    -- 新建实体（entity_key）落库后回填 entity_id：其余字段必须逐一未变。
    IF OLD.entity_id IS NULL AND NEW.entity_id IS NOT NULL
       AND NEW.delta_id IS NOT DISTINCT FROM OLD.delta_id
       AND NEW.project_id IS NOT DISTINCT FROM OLD.project_id
       AND NEW.seq IS NOT DISTINCT FROM OLD.seq
       AND NEW.entity_type IS NOT DISTINCT FROM OLD.entity_type
       AND NEW.entity_key IS NOT DISTINCT FROM OLD.entity_key
       AND NEW.field IS NOT DISTINCT FROM OLD.field
       AND NEW.from_value IS NOT DISTINCT FROM OLD.from_value
       AND NEW.to_value IS NOT DISTINCT FROM OLD.to_value
       AND NEW.reason IS NOT DISTINCT FROM OLD.reason
       AND NEW.causal_refs IS NOT DISTINCT FROM OLD.causal_refs
       AND NEW.must_present IS NOT DISTINCT FROM OLD.must_present THEN
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'delta_items is immutable except entity_id backfill';
END;
$function$;
