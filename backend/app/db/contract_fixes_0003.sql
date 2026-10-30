-- ============================================================================
-- v0.1 implementation contract fixes, round 2
-- Exercised by the StateService/rollback implementation.
-- ============================================================================

-- ---------------------------------------------------------------------------
-- 1. delta_items entity ownership: item_holding points at item_holdings,
--    not at items. The v1.2.1 trigger used the wrong table.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION validate_delta_item_project()
RETURNS trigger
LANGUAGE plpgsql
AS $function$
DECLARE
    ent_project UUID;
BEGIN
    IF (SELECT project_id FROM state_deltas WHERE id = NEW.delta_id) IS DISTINCT FROM NEW.project_id THEN
        RAISE EXCEPTION 'delta_item project_id does not match its delta';
    END IF;
    -- Creation fields carry a new entity id that does not exist yet.
    IF NEW.entity_type = 'timeline' AND NEW.field = 'add_event' THEN
        RETURN NEW;
    END IF;
    IF NEW.entity_id IS NULL THEN
        RETURN NEW;  -- new entity created by the delta; ownership checked after insert
    END IF;
    CASE NEW.entity_type
        WHEN 'character'      THEN SELECT project_id INTO ent_project FROM characters WHERE id = NEW.entity_id;
        WHEN 'item_holding'   THEN SELECT project_id INTO ent_project FROM item_holdings WHERE id = NEW.entity_id;
        WHEN 'thread'         THEN SELECT project_id INTO ent_project FROM plot_threads WHERE id = NEW.entity_id;
        WHEN 'foreshadow'     THEN SELECT project_id INTO ent_project FROM foreshadows WHERE id = NEW.entity_id;
        WHEN 'truth_fragment' THEN SELECT project_id INTO ent_project FROM truth_fragments WHERE id = NEW.entity_id;
        WHEN 'goal'           THEN SELECT project_id INTO ent_project FROM goals WHERE id = NEW.entity_id;
        WHEN 'knowledge'      THEN SELECT project_id INTO ent_project FROM characters WHERE id = NEW.entity_id;
        WHEN 'relationship'   THEN SELECT project_id INTO ent_project FROM character_relationships WHERE id = NEW.entity_id;
        WHEN 'timeline'       THEN SELECT project_id INTO ent_project FROM timeline_events WHERE id = NEW.entity_id;
        ELSE RETURN NEW;
    END CASE;
    IF ent_project IS NULL THEN
        RAISE EXCEPTION 'delta_item references non-existent % %', NEW.entity_type, NEW.entity_id;
    END IF;
    IF ent_project <> NEW.project_id THEN
        RAISE EXCEPTION 'delta_item cross-project reference forbidden: % belongs to another project', NEW.entity_id;
    END IF;
    RETURN NEW;
END;
$function$;

-- ---------------------------------------------------------------------------
-- 2. delta_items mutability: presentation_state is assigned later, in the
--    same commit, after the item has been placed on a Beat. Keep everything
--    else immutable and keep entity_id backfill support.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION guard_delta_items()
RETURNS trigger
LANGUAGE plpgsql
AS $function$
BEGIN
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
