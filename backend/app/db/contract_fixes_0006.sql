-- 0006: relationship.secrets is merged as a JSON object by the projector and
-- replayed as an object by StateView. The original default was an empty array,
-- which made `secrets || '{}'::jsonb` append instead of merge (and crashed the
-- pure replay path). Align the storage shape with the merge semantics.

ALTER TABLE character_relationships ALTER COLUMN secrets SET DEFAULT '{}'::jsonb;

UPDATE character_relationships
SET secrets = '{}'::jsonb
WHERE jsonb_typeof(secrets) = 'array';
