ALTER TABLE alert_message ADD COLUMN IF NOT EXISTS prediction_id INTEGER REFERENCES prediction(prediction_id) ON DELETE SET NULL;
