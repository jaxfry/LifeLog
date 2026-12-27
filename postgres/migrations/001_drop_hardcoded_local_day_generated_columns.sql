-- Migration: Drop hardcoded 'America/Vancouver' generated expressions on local_day
-- and backfill existing rows using the configured timezone.
--
-- Usage (defaulting to America/Vancouver):
--   psql -U lifelog -d lifelog -f postgres/migrations/001_drop_hardcoded_local_day_generated_columns.sql
--
-- Usage with a custom IANA timezone:
--   psql -U lifelog -d lifelog \
--     -c "SET lifelog.local_tz = 'America/New_York';" \
--     -f postgres/migrations/001_drop_hardcoded_local_day_generated_columns.sql
--   (or in a single session: PGOPTIONS="-c lifelog.local_tz=America/New_York" psql ...)

BEGIN;

-- 1. Drop generated expressions so local_day becomes a regular writable DATE column.
ALTER TABLE events
  ALTER COLUMN local_day DROP EXPRESSION IF EXISTS;

ALTER TABLE timeline_entries
  ALTER COLUMN local_day DROP EXPRESSION IF EXISTS;

-- 2. Backfill existing rows using the configured timezone (defaults to America/Vancouver).
UPDATE events
SET local_day = (
  start_time AT TIME ZONE coalesce(nullif(current_setting('lifelog.local_tz', true), ''), 'America/Vancouver')
)::date;

UPDATE timeline_entries
SET local_day = (
  start_time AT TIME ZONE coalesce(nullif(current_setting('lifelog.local_tz', true), ''), 'America/Vancouver')
)::date;

-- 3. Enforce NOT NULL and ensure local_day indexes exist.
ALTER TABLE events
  ALTER COLUMN local_day SET NOT NULL;

ALTER TABLE timeline_entries
  ALTER COLUMN local_day SET NOT NULL;

CREATE INDEX IF NOT EXISTS events_local_day_idx ON events(local_day);
CREATE INDEX IF NOT EXISTS timeline_day_idx ON timeline_entries(local_day);

COMMIT;
