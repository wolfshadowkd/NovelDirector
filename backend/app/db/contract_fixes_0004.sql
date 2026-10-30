-- ============================================================================
-- v0.1 contract fix: creation fields may reference a not-yet-inserted entity
-- ============================================================================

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
    IF NEW.entity_type = 'timeline' AND NEW.field = 'add_event' THEN
        RETURN NEW;
    END IF;
    IF NEW.entity_id IS NULL THEN
        RETURN NEW;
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
