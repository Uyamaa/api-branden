
"""Automatically assess new SMART readings."""

import json
import logging
import math
import os
import time
from datetime import datetime, timezone

import httpx
from sqlalchemy import func, select

from . import assistant, models
from .database import SessionLocal
from .utils import is_open


log = logging.getLogger("prediction-worker")

ALERT_TYPE = "ML failure risk"


def pending_readings():
    """
    Find the latest unassessed SMART reading for each drive.
    """

    serial = os.getenv(
        "PREDICTION_SERIAL", "E2E-TEST-001"
    ).strip()

    r = models.SmartReading
    p = models.Prediction
    d = models.HardDrive

    latest = select(
        r.drive_id,
        r.reading_id,

        func.row_number().over(
            partition_by=r.drive_id,
            order_by=(
                r.collected_at.desc().nullslast(),
                r.reading_id.desc(),
            ),
        ).label("rank"),

    ).subquery()

    stmt = (
        select(
            latest.c.drive_id,
            latest.c.reading_id
        )
        .join(
            d,
            d.drive_id == latest.c.drive_id
        )
        .where(latest.c.rank == 1)
        .where(
            ~select(p.prediction_id)
            .where(
                p.reading_id == latest.c.reading_id
            )
            .exists()
        )
        .order_by(latest.c.reading_id)
    )

    if serial:
        stmt = stmt.where(d.serial_number == serial)

    with SessionLocal() as db:
        return [tuple(row) for row in db.execute(stmt)]


def request_prediction(drive_id, reading_id):
    """
    Request an assessment from Lesego's ML service.
    """

    url = os.getenv(
        "ML_SERVICE_URL",
        "http://hdd_failure_predictor:8000"
    ).rstrip("/")

    response = httpx.post(
        f"{url}/predict",
        json={
            "drive_id": drive_id,
            "reading_id": reading_id,
        },
        timeout=15,
    )

    response.raise_for_status()

    data = response.json()

    if (
        data.get("drive_id") != drive_id
        or data.get("reading_id") != reading_id
    ):
        raise ValueError(
            "Prediction response does not match "
            "the requested reading"
        )

    probability = float(data["failure_probability"])
    risk = data["risk_level"].strip().title()

    if (
        not math.isfinite(probability)
        or not 0 <= probability <= 1
    ):
        raise ValueError("Invalid probability")

    if risk not in {"Low", "Medium", "High"}:
        raise ValueError("Invalid risk level")

    return probability, risk


def latest_reading_id(db, drive_id):

    r = models.SmartReading

    return (
        db.query(r.reading_id)
        .filter(r.drive_id == drive_id)
        .order_by(
            r.collected_at.desc().nullslast(),
            r.reading_id.desc()
        )
        .limit(1)
        .scalar()
    )


def assess_reading(drive_id, reading_id):
    """
    Generate and persist a prediction and its associated alert.
    """

    # Retrieve the exact SMART reading.

    with SessionLocal() as db:

        reading = db.get(
            models.SmartReading,
            reading_id
        )

        if (
            reading is None
            or reading.drive_id != drive_id
        ):
            return False

        if latest_reading_id(db, drive_id) != reading_id:
            return False

        existing = (
            db.query(models.Prediction.prediction_id)
            .filter_by(reading_id=reading_id)
            .first()
        )

        if existing:
            return False

        issues = assistant.anomalies(reading)

    # Generate ML prediction.

    probability, risk = request_prediction(
        drive_id,
        reading_id
    )

    written = None

    # Generate an alert for Medium or High risk.

    if risk in {"Medium", "High"}:

        written = assistant.call_service(
            drive_id,
            probability,
            risk,
            issues
        )

        # Fall back to a template if the AI service is unavailable.

        if written is None:

            written = {
                "message": (
                    assistant.template_message(
                        drive_id,
                        probability,
                        issues
                    )
                    if issues
                    else (
                        f"Drive {drive_id} has a model-estimated "
                        f"failure probability of {probability:.0%}."
                    )
                ),
                "steps": assistant.STEPS[risk],
                "source": "template",
            }

    now = datetime.now(timezone.utc)

    # Save prediction and alert in one database transaction.

    with SessionLocal() as db:

        drive = (
            db.query(models.HardDrive)
            .filter_by(drive_id=drive_id)
            .with_for_update()
            .first()
        )

        if drive is None:
            return False

        # Do not save an outdated assessment.

        if latest_reading_id(db, drive_id) != reading_id:
            return False

        existing = (
            db.query(models.Prediction.prediction_id)
            .filter_by(reading_id=reading_id)
            .first()
        )

        if existing:
            return False

        # Persist prediction.

        pred = models.Prediction(
            drive_id=drive_id,
            reading_id=reading_id,
            predicted_failure_date=None,
            risk_level=risk,
            confidence_level=probability,
            created_at=now,
        )

        db.add(pred)
        db.flush()

        # Update risk status without overwriting confirmed
        # failed, retired or replaced drive statuses.

        status = (drive.status or "").strip().lower()

        if status in {
            "healthy",
            "at risk",
            "warning",
            "critical",
            "degraded"
        }:

            drive.status = {
                "Low": "Healthy",
                "Medium": "At risk",
                "High": "Critical",
            }[risk]

        # Resolve previous warnings created by this worker.
        # Preserve historical and manually created alerts.

        previous_alerts = (
            db.query(models.Alert)
            .filter_by(
                drive_id=drive_id,
                alert_type=ALERT_TYPE
            )
            .all()
        )

        for alert in previous_alerts:

            if is_open(alert.outcome):
                alert.outcome = "Resolved"

        message = db.get(
            models.AlertMessage,
            drive_id
        )

        if written is not None:

            if message is None:

                message = models.AlertMessage(
                    drive_id=drive_id
                )

                db.add(message)

            message.risk_level = risk
            message.probability = probability
            message.message = written["message"]
            message.steps = json.dumps(written["steps"])
            message.source = written["source"]
            message.created_at = now.replace(tzinfo=None)

            # Create the alert history record.

            db.add(
                models.Alert(
                    drive_id=drive_id,
                    prediction_id=pred.prediction_id,
                    data_center_id=drive.data_center_id,
                    alert_date=now.date(),
                    alert_type=ALERT_TYPE,
                    severity=(
                        "Critical"
                        if risk == "High"
                        else "Warning"
                    ),
                    outcome="Open",
                )
            )

        elif message is not None:

            # Low risk: remove the outdated active written warning.
            # Historical alert records remain in the database.

            db.delete(message)

        db.commit()

    log.info(
        "Assessment saved: drive=%s reading=%s "
        "probability=%s risk=%s source=%s",
        drive_id,
        reading_id,
        probability,
        risk,
        written["source"] if written else "none"
    )

    return True


def run_cycle():
    """
    Process pending SMART readings.
    """

    for drive_id, reading_id in pending_readings():

        try:

            assess_reading(
                drive_id,
                reading_id
            )

        except Exception:

            log.exception(
                "Assessment failed for drive=%s "
                "reading=%s; will retry",
                drive_id,
                reading_id
            )


def main():

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s"
    )

    interval = max(
        1,
        int(os.getenv("PREDICTION_INTERVAL", "10"))
    )

    log.info(
        "Prediction worker started; interval=%ss; serial=%s",
        interval,
        os.getenv(
            "PREDICTION_SERIAL",
            "E2E-TEST-001"
        ) or "all drives"
    )

    while True:

        try:

            run_cycle()

        except Exception:

            log.exception(
                "Unable to query pending readings; will retry"
            )

        time.sleep(interval)


if __name__ == "__main__":
    main()
