-- 0005: chapter state machine gains the "progression locked" state.
-- M1 §5 step 11 requires `goals.progress >= 100 -> chapters.status = goal_reached`
-- so the Director entry can be locked while the chapter waits for rendering.

ALTER TYPE chapter_status ADD VALUE IF NOT EXISTS 'goal_reached' AFTER 'directing';
