
"""Automatically assess SMART readings for registered drives."""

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

    By default, all registered drives are eligible
    for automatic predictions.
    """

    serial = os.getenv(
        "PREDICTION_SERIAL", ""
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

    # Optional restriction for isolated testing.
    # An empty value enables predictions for all drives.

    if serial:
        stmt = stmt.where(
            d.serial_number == serial
        )

    with SessionLocal() as db:

        return [
            tuple(row)
            for row in db.execute(stmt)
        ]


def request_prediction(drive_id, reading_id):
    """
    Request a failure-risk assessment from
    Lesego's machine learning service.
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

    # Validate that the prediction corresponds
    # to the requested drive and SMART reading.

    if (
        data.get("drive_id") != drive_id
        or data.get("reading_id") != reading_id
    ):

        raise ValueError(
            "Prediction response does not match "
            "the requested SMART reading."
        )

    probability = float(
        data["failure_probability"]
    )

    risk = data["risk_level"].strip().title()

    # Validate model output.

    if (
        not math.isfinite(probability)
        or not 0 <= probability <= 1
    ):

        raise ValueError(
            "Invalid failure probability."
        )

    if risk not in {"Low", "Medium", "High"}:

        raise ValueError(
            f"Invalid risk level: {risk}"
        )

    return probability, risk


def latest_reading_id(db, drive_id):
    """
    Retrieve the latest SMART reading ID
    associated with a particular drive.
    """

    r = models.SmartReading

    return (
        db.query(r.reading_id)
        .filter(
            r.drive_id == drive_id
        )
        .order_by(
            r.collected_at.desc().nullslast(),
            r.reading_id.desc()
        )
        .limit(1)
        .scalar()
    )


def assess_reading(drive_id, reading_id):
    """
    Generate and persist a prediction.

    Medium and High risk predictions automatically
    generate AI alerts.

    Low risk predictions resolve previous
    automatically generated warnings.
    """

    # STEP 1:
    # Retrieve and validate the SMART reading.

    with SessionLocal() as db:

        reading = db.get(
            models.SmartReading,
            reading_id
        )

        if reading is None:

            log.warning(
                "SMART reading %s does not exist",
                reading_id
            )

            return False

        if reading.drive_id != drive_id:

            log.warning(
                "Reading %s does not belong to drive %s",
                reading_id,
                drive_id
            )

            return False

        # Skip outdated readings.

        if latest_reading_id(
            db,
            drive_id
        ) != reading_id:

            return False

        # Prevent duplicate predictions.

        existing = (
            db.query(
                models.Prediction.prediction_id
            )
            .filter_by(
                reading_id=reading_id
            )
            .first()
        )

        if existing:

            return False

        # Identify abnormal SMART attributes.

        issues = assistant.anomalies(reading)


    # STEP 2:
    # Request an ML prediction.

    probability, risk = request_prediction(
        drive_id,
        reading_id
    )

    log.info(
        "ML assessment: drive=%s reading=%s "
        "probability=%.2f risk=%s",
        drive_id,
        reading_id,
        probability,
        risk
    )

    written = None


    # STEP 3:
    # Generate an AI alert when necessary.

    if risk in {"Medium", "High"}:

        written = assistant.call_service(
            drive_id,
            probability,
            risk,
            issues
        )

        # Fall back to a template when
        # the AI service is unavailable.

        if written is None:

            log.warning(
                "AI service unavailable for drive %s; "
                "using template alert",
                drive_id
            )

            written = {

                "message": (

                    assistant.template_message(
                        drive_id,
                        probability,
                        issues
                    )

                    if issues

                    else (

                        f"Drive {drive_id} has a "
                        f"model-estimated failure "
                        f"probability of {probability:.0%}."

                    )

                ),

                "steps": assistant.STEPS[risk],

                "source": "template",

            }


    # STEP 4:
    # Save the prediction and associated alert.

    now = datetime.now(timezone.utc)

    with SessionLocal() as db:

        # Lock the drive record while updating
        # its assessment and status.

        drive = (
            db.query(models.HardDrive)
            .filter_by(
                drive_id=drive_id
            )
            .with_for_update()
            .first()
        )

        if drive is None:

            return False

        # Check whether a newer SMART reading
        # arrived while inference was running.

        if latest_reading_id(
            db,
            drive_id
        ) != reading_id:

            log.info(
                "Skipping outdated reading %s "
                "for drive %s",
                reading_id,
                drive_id
            )

            return False

        # Recheck duplicate prevention.

        existing = (
            db.query(
                models.Prediction.prediction_id
            )
            .filter_by(
                reading_id=reading_id
            )
            .first()
        )

        if existing:

            return False


        # Create the prediction record.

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


        # STEP 5:
        # Automatically update the drive status.
        #
        # Confirmed failed, retired or replaced drives
        # must not be incorrectly marked as healthy.

        status = (
            drive.status or ""
        ).strip().lower()

        if status in {

            "healthy",

            "at risk",

            "warning",

            "critical",

            "degraded",

        }:

            drive.status = {

                "Low": "Healthy",

                "Medium": "At risk",

                "High": "Critical",

            }[risk]


        # STEP 6:
        # Resolve previous automatically generated alerts.
        #
        # Historical and manually created alerts
        # are preserved.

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


        # Retrieve the current active AI message.

        message = db.get(

            models.AlertMessage,

            drive_id

        )


        # STEP 7:
        # Store a new alert for Medium or High risk.

        if written is not None:

            if message is None:

                message = models.AlertMessage(

                    drive_id=drive_id

                )

                db.add(message)

            message.risk_level = risk

            message.probability = probability

            message.message = written["message"]

            message.steps = json.dumps(
                written["steps"]
            )

            message.source = written["source"]

            message.created_at = now.replace(
                tzinfo=None
            )


            # Create a permanent alert history record.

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


        # STEP 8:
        # Remove outdated active warnings
        # when the latest prediction is Low risk.

        elif message is not None:

            db.delete(message)


        # STEP 9:
        # Commit all changes together.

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
    Process the latest unassessed SMART readings
    across all eligible drives.
    """

    pending = pending_readings()

    if pending:

        log.info(
            "Found %s pending drive assessments",
            len(pending)
        )

    for drive_id, reading_id in pending:

        try:

            assess_reading(

                drive_id,

                reading_id

            )

        except Exception:

            # One unsuccessful assessment must not
            # prevent other drives from being assessed.

            log.exception(

                "Assessment failed for drive=%s "
                "reading=%s; will retry",

                drive_id,

                reading_id

            )


def main():
    """
    Continuously monitor PostgreSQL for
    unassessed SMART readings.
    """

    logging.basicConfig(

        level=logging.INFO,

        format=(
            "%(asctime)s "
            "%(levelname)s "
            "%(message)s"
        )

    )

    interval = max(

        1,

        int(
            os.getenv(
                "PREDICTION_INTERVAL",
                "10"
            )
        )

    )

    serial = os.getenv(
        "PREDICTION_SERIAL",
        ""
    ).strip()

    log.info(

        "Prediction worker started; "
        "interval=%ss; serial=%s",

        interval,

        serial or "all drives"

    )

    log.info(

        "ML service: %s",

        os.getenv(

            "ML_SERVICE_URL",

            "http://hdd_failure_predictor:8000"

        )

    )

    log.info(

        "AI alert service: %s",

        os.getenv(

            "ALERT_SERVICE_URL",

            "http://api-kagiso-container:8000"

        )

    )

    try:

        while True:

            try:

                run_cycle()

            except Exception:

                log.exception(

                    "Unable to query pending readings; "
                    "will retry"

                )

            time.sleep(interval)

    except KeyboardInterrupt:

        log.info(
            "Prediction worker stopped"
        )


if __name__ == "__main__":

    main()
