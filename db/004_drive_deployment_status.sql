BEGIN;
ALTER TABLE hard_drive ADD COLUMN IF NOT EXISTS deployment_status VARCHAR(20) NOT NULL DEFAULT 'installed';
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_hard_drive_deployment_status' AND conrelid = 'hard_drive'::regclass) THEN
        ALTER TABLE hard_drive ADD CONSTRAINT ck_hard_drive_deployment_status CHECK (deployment_status IN ('installed','spare','reserved','retired'));
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS ix_hard_drive_spare_lookup ON hard_drive(data_center_id, deployment_status, capacity);
COMMIT;
