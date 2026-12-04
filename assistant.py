
import json
import math
import os

from datetime import date, datetime, timezone

import httpx
from sqlalchemy.orm import Session

from . import models, alert_logic
from .history_context import assessment_context


SERVICE_URL = "ALERT_SERVICE_URL"

DEFAULT_SERVICE_URL = "http://api-kagiso-container:8000"

SERVICE_TIMEOUT = 12


STEPS = alert_logic.STEPS

def normalise_risk(raw: str | None) -> str | None:

    key = (
        (raw or "")
        .strip()
        .lower()
        .removesuffix("risk")
        .strip()
    )

    return {
        "high": "High",
        "medium": "Medium"
    }.get(key)


def _rules(r: models.SmartReading):

    temp = r.temperature or 0

    return [
        (
            "Temperature",
            f"{temp:g}°C",
            temp >= 45,
            "high temperature"
        ),
        (
            "Reallocated sectors",
            r.reallocated_sectors,
            bool(r.reallocated_sectors),
            "high reallocated sectors"
        ),
        (
            "Pending sectors",
            r.current_pending_sector,
            bool(r.current_pending_sector),
            "pending sectors detected"
        ),
        (
            "Uncorrectable",
            r.reported_uncorrectable,
            bool(r.reported_uncorrectable),
            "reported uncorrectable errors"
        ),
        (
            "Offline uncorrectable",
            r.offline_uncorrectable,
            bool(r.offline_uncorrectable),
            "offline uncorrectable sectors"
        ),
        (
            "Spin retries",
            r.spin_retry_count,
            bool(r.spin_retry_count),
            "spin retries"
        ),
        (
            "End-to-end errors",
            r.end_to_end_error,
            bool(r.end_to_end_error),
            "end-to-end errors"
        ),
        (
            "Command timeouts",
            r.command_timeout,
            bool(r.command_timeout),
            "command timeouts"
        ),
    ]


def evidence(
    reading: models.SmartReading | None
) -> list[dict]:

    if reading is None:
        return []

    return [
        {
            "label": label,
            "value": str(value),
            "level": (
                "danger"
                if label == "Reallocated sectors"
                else "warning"
            ),
        }
        for label, value, bad, _ in _rules(reading)
        if bad
    ]


def anomalies(
    reading: models.SmartReading | None
) -> list[str]:

    if reading is None:
        return []

    return [
        phrase
        for _, _, bad, phrase in _rules(reading)
        if bad
    ]


def template_message(drive_id: int, probability: float, issues: list[str], risk: str = "High") -> str:
    return alert_logic.template_message(drive_id, probability, issues, risk)


def fallback_alert(drive_id, probability, risk, issues, context=None):
    context = context or {}
    current, previous = context.get("current_reading"), context.get("previous_reading")
    evidence = alert_logic.collect_evidence(issues, current, previous)
    return {
        "message": alert_logic.template_message(drive_id, probability, issues, risk, current, previous),
        "steps": alert_logic.recommended_steps(risk, evidence),
        "source": "template",
    }


def call_service(
    drive_id: int,
    probability: float,
    risk: str,
    issues: list[str],
    *,
    context: dict | None = None,
) -> dict | None:

    url = os.getenv(
        SERVICE_URL,
        DEFAULT_SERVICE_URL
    ).strip()

    if not url:
        return None

    api_key = os.getenv("ALERT_SERVICE_KEY", "")

    headers = (
        {"X-API-Key": api_key}
        if api_key
        else {}
    )

    try:

        response = httpx.post(
            f"{url.rstrip('/')}/generate-alert",

            json={
                "drive_id": drive_id,
                "failure_probability": probability,
                "risk_level": risk,
                "anomalies": issues,
                **{name: context[name] for name in ("current_reading", "previous_reading", "risk_history")
                   if context is not None and name in context},
            },

            headers=headers,
            timeout=SERVICE_TIMEOUT,
        )

        response.raise_for_status()

        body = response.json()
        current = (context or {}).get("current_reading")
        previous = (context or {}).get("previous_reading")
        evidence_items = alert_logic.collect_evidence(issues, current, previous)
        basis = alert_logic.assessment_basis(issues, current)
        focus = body.get("focus")
        # The fleet accepts only a grounded v4 response. An old/unexpected
        # service, incorrect reading or pending approval takes the fallback.
        if focus not in alert_logic.available_focus(evidence_items):
            return None
        expected = alert_logic.render_message(drive_id, probability, risk, evidence_items, basis, focus)

        if (
            body.get("alert_required") is True
            and body.get("drive_id") == drive_id
            and body.get("severity") == risk.lower()
            and body.get("source") in {"llm", "template"}
            and body.get("message") == expected
            and (not context or body.get("reading_id") == context["current_reading"]["reading_id"])
        ):

            return {
                "message": body["message"],
                "steps": alert_logic.recommended_steps(risk, evidence_items),
                "source": body.get("source", "llm"),
            }

    except Exception as exc:

        print(
            f"alert service unavailable, using template: {exc}"
        )

    return None


def _view(
    drive: models.HardDrive,
    row: dict,
    reading,
    stored: bool,
    predicted: date | None
) -> dict:

    days = (
        (predicted - date.today()).days
        if predicted
        else None
    )

    return {
        "message": row["message"],
        "steps": row["steps"],
        "source": row["source"],
        "stored": stored,
        "createdAt": row.get("createdAt"),
        "risk": row["risk"],
        "probability": round(row["probability"] * 100),
        "evidence": evidence(reading),
        "expectedInDays": days,
        "predictionId": row.get("predictionId"),
        "readingId": row.get("readingId"),
    }


def latest(
    db: Session,
    drive: models.HardDrive
):

    pred = (
        db.query(models.Prediction)
        .filter(
            models.Prediction.drive_id == drive.drive_id
        )
        .order_by(
            models.Prediction.prediction_id.desc()
        )
        .first()
    )

    reading = (
        db.query(models.SmartReading)
        .filter(
            models.SmartReading.drive_id == drive.drive_id
        )
        .order_by(
            models.SmartReading.collected_at.desc().nullslast(),
            models.SmartReading.reading_id.desc(),
        )
        .first()
    )

    return pred, reading


def _assessed_reading(db, drive, pred):
    if pred is None or pred.reading_id is None:
        return None
    reading = db.get(models.SmartReading, pred.reading_id)
    return reading if reading is not None and reading.drive_id == drive.drive_id else None


def current(db: Session, drive: models.HardDrive) -> dict | None:
    pred, _ = latest(db, drive)
    risk = normalise_risk(pred.risk_level) if pred else None
    if risk is None or drive.deployment_status == "retired":
        return None
    reading = _assessed_reading(db, drive, pred)
    probability = pred.confidence_level
    context = assessment_context(db, reading) if reading is not None else None
    stored = db.get(models.AlertMessage, drive.drive_id)
    if stored is not None and stored.prediction_id == pred.prediction_id:
        row = {"message": stored.message, "steps": json.loads(stored.steps),
               "source": stored.source, "createdAt": stored.created_at.strftime("%Y-%m-%dT%H:%M:%SZ")}
        saved = True
    else:
        row = fallback_alert(drive.drive_id, probability, risk, anomalies(reading), context)
        saved = False
    row.update(risk=risk, probability=probability, predictionId=pred.prediction_id,
               readingId=reading.reading_id if reading is not None else None)
    return _view(drive, row, reading, saved, pred.predicted_failure_date)


def generate(db: Session, drive: models.HardDrive, risk: str | None = None,
             probability: float | None = None) -> dict | None:
    # Only the persisted ML result is authoritative. Legacy client fields are
    # consistency checks, not overrides. A newer reading must be assessed first.
    pred, newest = latest(db, drive)
    stored_risk = normalise_risk(pred.risk_level) if pred else None
    if stored_risk is None or drive.deployment_status == "retired":
        return None
    if risk is not None and normalise_risk(risk) != stored_risk:
        return None
    score = pred.confidence_level
    if probability is not None and not math.isclose(probability, score, abs_tol=1e-8):
        return None
    reading = _assessed_reading(db, drive, pred)
    if pred.reading_id is not None and (reading is None or newest is None or reading.reading_id != newest.reading_id):
        return None
    context = assessment_context(db, reading) if reading is not None else None
    issues = anomalies(reading)
    written = call_service(drive.drive_id, score, stored_risk, issues, context=context) or fallback_alert(
        drive.drive_id, score, stored_risk, issues, context)
    # Serialize with the worker, then ensure inference did not become stale.
    locked = db.query(models.HardDrive).filter_by(drive_id=drive.drive_id).populate_existing().with_for_update().first()
    if locked is None or locked.deployment_status == "retired":
        return None
    current_pred, current_reading = latest(db, locked)
    if current_pred is None or current_pred.prediction_id != pred.prediction_id:
        return None
    if (current_reading.reading_id if current_reading else None) != (newest.reading_id if newest else None):
        return None
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    row = db.get(models.AlertMessage, drive.drive_id)
    if row is None:
        row = models.AlertMessage(drive_id=drive.drive_id)
        db.add(row)
    row.prediction_id = pred.prediction_id
    row.risk_level = stored_risk
    row.probability = score
    row.message = written["message"]
    row.steps = json.dumps(written["steps"])
    row.source = written["source"]
    row.created_at = now
    db.commit()
    return current(db, drive)
