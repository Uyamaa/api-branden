-- Run against the existing application database (postgres on predictive-m).
BEGIN;
SELECT pg_advisory_xact_lock(73490251);
ALTER TABLE alert_message ADD COLUMN IF NOT EXISTS prediction_id INTEGER REFERENCES prediction(prediction_id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ix_alert_message_prediction_id ON alert_message(prediction_id);
CREATE TABLE IF NOT EXISTS alert_message_archive (
    archive_id SERIAL PRIMARY KEY,
    drive_id INTEGER NOT NULL REFERENCES hard_drive(drive_id) ON DELETE CASCADE,
    prediction_id INTEGER REFERENCES prediction(prediction_id) ON DELETE SET NULL,
    risk_level VARCHAR(20) NOT NULL,
    probability DOUBLE PRECISION NOT NULL,
    message TEXT NOT NULL,
    steps TEXT NOT NULL,
    source VARCHAR(10) NOT NULL,
    created_at TIMESTAMP NOT NULL,
    archived_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_alert_message_archive_drive_id ON alert_message_archive(drive_id);
COMMIT;
