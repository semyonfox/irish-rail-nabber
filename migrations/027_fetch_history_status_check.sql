BEGIN;
SET LOCAL lock_timeout = '2s';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'fetch_history'::regclass
          AND conname = 'fetch_history_status_check'
    ) THEN
        ALTER TABLE fetch_history
            ADD CONSTRAINT fetch_history_status_check
            CHECK (status IN ('success', 'failed', 'skipped', 'partial')) NOT VALID;
    END IF;
END $$;

COMMIT;

-- release the exclusive lock before scanning existing rows
BEGIN;
SET LOCAL lock_timeout = '2s';

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'fetch_history'::regclass
          AND conname = 'fetch_history_status_check'
          AND NOT convalidated
    ) THEN
        ALTER TABLE fetch_history VALIDATE CONSTRAINT fetch_history_status_check;
    END IF;
END $$;

COMMIT;
