-- Extensions required by docs/schema.sql.
-- Migrations re-assert these, so this file only makes a fresh cluster usable
-- before the first `alembic upgrade head`.
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS vector;
