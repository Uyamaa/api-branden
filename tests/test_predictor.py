
from datetime import datetime

from app import assistant, models, predictor, ai_worker
from app.database import SessionLocal


def test_prediction_worker(client, monkeypatch):

    monkeypatch.setenv(
        "PREDICTION_SERIAL",
        "ZL2C4M8Q"
    )

    monkeypatch.setattr(
        predictor,
        "request_prediction",
        lambda *_: (1.0, "High")
    )

    monkeypatch.setattr(
        assistant,
        "call_service",
        lambda *_, **kwargs: {
            "message": "Generated test alert",
            "steps": ["Back up"],
            "source": "llm"
        }
    )

    pending = predictor.pending_readings()

    assert len(pending) == 1

    drive_id, reading_id = pending[0]

    assert predictor.assess_reading(
        drive_id,
        reading_id
    ) is True

    # Verify duplicate prevention.

    assert predictor.assess_reading(
        drive_id,
        reading_id
    ) is False

    assert predictor.pending_readings() == []
    ai_worker.run_cycle()

    with SessionLocal() as db:

        pred = (
            db.query(models.Prediction)
            .filter_by(reading_id=reading_id)
            .one()
        )

        assert pred.predicted_failure_date is None

        assert pred.confidence_level == 1.0
        assert db.get(models.AlertMessage, drive_id).prediction_id == pred.prediction_id

        assert db.get(
            models.AlertMessage,
            drive_id
        ).source == "llm"

        assert (
            db.query(models.Alert)
            .filter_by(prediction_id=pred.prediction_id)
            .count()
        ) == 1

    # Verify frontend-facing API response.

    detail = client.get(
        "/api/drives/ZL2C4M8Q"
    ).json()

    assert detail["prediction"]["date"] is None

    assert detail["prediction"]["confidence"] == 100

    assert detail["assistant"]["source"] == "llm"

    # Simulate a later Low risk reading.

    with SessionLocal() as db:

        old = db.get(
            models.SmartReading,
            reading_id
        )

        values = {
            c.name: getattr(old, c.name)

            for c in models.SmartReading.__table__.columns

            if c.name not in {
                "reading_id",
                "collected_at"
            }
        }

        db.add(
            models.SmartReading(
                **values,
                collected_at=datetime(2026, 11, 30)
            )
        )

        db.commit()

    monkeypatch.setattr(
        predictor,
        "request_prediction",
        lambda *_: (0.0, "Low")
    )

    predictor.run_cycle()

    with SessionLocal() as db:

        assert db.get(
            models.AlertMessage,
            drive_id
        ) is None

        alert = (
            db.query(models.Alert)
            .filter_by(
                drive_id=drive_id,
                alert_type=predictor.ALERT_TYPE
            )
            .one()
        )

        assert alert.outcome == "Resolved"

        assert db.get(
            models.HardDrive,
            drive_id
        ).status == "Healthy"


def test_failed_request_remains_pending(
    client,
    monkeypatch
):

    monkeypatch.setenv(
        "PREDICTION_SERIAL",
        "ZL2C4M8Q"
    )

    def fail(*_):

        raise RuntimeError(
            "ML unavailable"
        )

    monkeypatch.setattr(
        predictor,
        "request_prediction",
        fail
    )

    before = predictor.pending_readings()

    predictor.run_cycle()

    assert predictor.pending_readings() == before
