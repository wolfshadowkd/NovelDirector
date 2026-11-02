-- 0011: 给 append-only 触发器加一个显式的「彻底删除」逃生阀。
--
-- 背景：`state_deltas` / `delta_items` / `analytics_events` / `usage_records`
-- 上的 guard 都是 `BEFORE DELETE OR UPDATE` 直接 RAISE。而删除 projects 会：
--
--   * 级联删掉 state_deltas / delta_items（外键 ON DELETE CASCADE）；
--   * 把 analytics_events / usage_records 的 project_id 置空
--     （外键 ON DELETE SET NULL，本质是一次 UPDATE）。
--
-- 两者都会撞上 append-only 规则，于是「彻底删除已归档小说」在数据库层根本
-- 走不通——不是业务代码没写，是触发器先拦住了。
--
-- 逃生阀的约束（三条都要守住）：
--   1. 只在同一事务里 `set_config('noveldirector.purge', 'on', true)` 时放行。
--      `is_local = true` 表示 COMMIT / ROLLBACK 后自动失效，作用域就是那一次删除，
--      不会漏到下一个请求的会话里。
--   2. 只有 `project_service.purge_project()` 会设置它；其它路径一律走原规则。
--   3. 放行时必须按 `TG_OP` 返回 `OLD` / `NEW`——BEFORE DELETE 触发器返回 NULL
--      等于**取消**删除，这是很容易写错的一处。

CREATE OR REPLACE FUNCTION public.guard_append_only()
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
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END;
$function$;


CREATE OR REPLACE FUNCTION public.guard_delta_log()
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
        RAISE EXCEPTION 'state_deltas is append-only: DELETE forbidden';
    END IF;
    -- committed 之后，仅允许回滚流程写入 status->superseded 与 superseded_* 字段
    IF OLD.status = 'committed' AND NEW.status = 'superseded' THEN
        IF NEW.changes IS DISTINCT FROM OLD.changes
           OR NEW.seq IS DISTINCT FROM OLD.seq
           OR NEW.state_version IS DISTINCT FROM OLD.state_version THEN
            RAISE EXCEPTION 'committed delta content is immutable';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.status IN ('committed','superseded') THEN
        RAISE EXCEPTION 'committed/superseded delta is immutable';
    END IF;
    RETURN NEW;
END;
$function$;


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

    -- entity_id backfill for newly created entities
    IF OLD.entity_id IS NULL AND NEW.entity_id IS NOT NULL
       AND NEW.delta_id IS NOT DISTINCT FROM OLD.delta_id
       AND NEW.entity_type IS NOT DISTINCT FROM OLD.entity_type
       AND NEW.field IS NOT DISTINCT FROM OLD.field
       AND NEW.to_value IS NOT DISTINCT FROM OLD.to_value
       AND NEW.from_value IS NOT DISTINCT FROM OLD.from_value
       AND NEW.presentation_state IS NOT DISTINCT FROM OLD.presentation_state THEN
        RETURN NEW;
    END IF;

    -- presentation assignment: only pending -> assigned / offstage
    IF OLD.presentation_state = 'pending'
       AND NEW.presentation_state IN ('assigned', 'offstage')
       AND NEW.delta_id IS NOT DISTINCT FROM OLD.delta_id
       AND NEW.seq IS NOT DISTINCT FROM OLD.seq
       AND NEW.entity_type IS NOT DISTINCT FROM OLD.entity_type
       AND NEW.entity_id IS NOT DISTINCT FROM OLD.entity_id
       AND NEW.entity_key IS NOT DISTINCT FROM OLD.entity_key
       AND NEW.field IS NOT DISTINCT FROM OLD.field
       AND NEW.from_value IS NOT DISTINCT FROM OLD.from_value
       AND NEW.to_value IS NOT DISTINCT FROM OLD.to_value
       AND NEW.reason IS NOT DISTINCT FROM OLD.reason
       AND NEW.presentation_requirement IS NOT DISTINCT FROM OLD.presentation_requirement THEN
        RETURN NEW;
    END IF;

    RAISE EXCEPTION 'delta_items is immutable except entity_id backfill and presentation assignment';
END;
$function$;
