"""Idempotent additive migration for the AI assessment upgrade. No data reset."""
from sqlalchemy import inspect, text
from . import models
from .database import engine


def ensure_ai_schema(bind=engine):
    with bind.begin() as conn:
        if bind.dialect.name == "postgresql":
            # Serialize concurrent startup migrations from API / deployment.
            conn.execute(text("SELECT pg_advisory_xact_lock(73490251)"))
        models.AlertMessage.__table__.create(bind=conn, checkfirst=True)
        if "prediction_id" not in {c["name"] for c in inspect(conn).get_columns("alert_message")}:
            conn.execute(text("ALTER TABLE alert_message ADD COLUMN prediction_id INTEGER REFERENCES prediction(prediction_id) ON DELETE SET NULL"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_alert_message_prediction_id ON alert_message(prediction_id)"))
        models.AlertMessageArchive.__table__.create(bind=conn, checkfirst=True)


if __name__ == "__main__":
    ensure_ai_schema()
    print("AI schema ready")
