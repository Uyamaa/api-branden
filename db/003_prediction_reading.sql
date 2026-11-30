
BEGIN;

ALTER TABLE prediction
ALTER COLUMN predicted_failure_date DROP NOT NULL;


ALTER TABLE prediction
ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ;


ALTER TABLE prediction
ALTER COLUMN created_at
SET DEFAULT CURRENT_TIMESTAMP;


ALTER TABLE prediction
ADD COLUMN IF NOT EXISTS reading_id INTEGER
REFERENCES smart_reading(reading_id)
ON DELETE SET NULL;


CREATE UNIQUE INDEX IF NOT EXISTS ix_prediction_reading_id
ON prediction(reading_id);


COMMIT;
