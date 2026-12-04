
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from .. import assistant, models
from ..schemas import AssistantIn
from ..database import get_db
from ..deps import require_permission
from ..utils import drive_status, iso, status_sql


router = APIRouter(
    prefix="/api",
    tags=["drives"]
)


def _level(n):
    return "warning" if n and n > 0 else "ok"


def _counter(label, n):

    n = n or 0

    return {
        "label": label,
        "value": str(n),
        "level": _level(n),
        "note": (
            "Warning · Non-zero"
            if n > 0
            else "Within range"
        )
    }


def smart_readings(r: models.SmartReading | None):

    if r is None:
        return []

    temp = r.temperature or 0

    return [
        {
            "label": "Temperature",
            "value": f"{temp:g}°C",
            "level": (
                "warning" if temp >= 45 else "ok"
            ),
            "note": (
                "High temperature"
                if temp >= 45
                else "Within range"
            )
        },
        {
            "label": "Power-on hours",
            "value": f"{(r.power_on_hours or 0):,} h",
            "level": "ok",
            "note": "Lifetime counter"
        },

        _counter(
            "Reallocated sectors",
            r.reallocated_sectors
        ),

        _counter(
            "Spin retry count",
            r.spin_retry_count
        ),

        _counter(
            "End-to-end error",
            r.end_to_end_error
        ),

        _counter(
            "Reported uncorrectable",
            r.reported_uncorrectable
        ),

        _counter(
            "Command timeout",
            r.command_timeout
        ),

        _counter(
            "Current pending sector",
            r.current_pending_sector
        ),

        _counter(
            "Offline uncorrectable",
            r.offline_uncorrectable
        ),
    ]


# ==================================================
# LIST REGISTERED DRIVES
# ==================================================

@router.get("/drives")
def list_drives(
    q: str = "",
    status: str = "all",
    scope: str = "all",
    page: int = Query(1, ge=1),
    page_size: int = Query(5, ge=1, le=1000),
    db: Session = Depends(get_db),
):

    """
    Return registered drives with health status,
    deployment status, search, filters and pagination.
    """

    st = status_sql()

    query = (
        db.query(
            models.HardDrive,
            models.DataCenter.name
        )
        .join(
            models.DataCenter,
            models.DataCenter.data_center_id
            == models.HardDrive.data_center_id
        )
    )

    # Search by serial number.

    if q.strip():

        query = query.filter(
            models.HardDrive.serial_number.ilike(
                f"%{q.strip()}%"
            )
        )

    # Filter by health status.

    if status in (
        "healthy",
        "warning",
        "critical"
    ):

        query = query.filter(st == status)

    # Filter by data centre.

    if scope != "all":

        query = query.filter(
            models.DataCenter.name == scope
        )

    total = query.count()

    # Display critical drives first.

    rank = case(
        (st == "critical", 0),
        (st == "warning", 1),
        else_=2
    )

    rows = (
        query.order_by(
            rank,
            models.HardDrive.serial_number
        )
        .offset(
            (page - 1) * page_size
        )
        .limit(page_size)
        .all()
    )

    ids = [
        d.drive_id
        for d, _ in rows
    ]

    # Retrieve the latest SMART reading date.

    last = (
        dict(
            db.query(
                models.SmartReading.drive_id,
                func.max(
                    models.SmartReading.collected_at
                )
            )
            .filter(
                models.SmartReading.drive_id.in_(ids)
            )
            .group_by(
                models.SmartReading.drive_id
            )
            .all()
        )
        if ids
        else {}
    )

    # Identify drives with SMART readings.

    has_reading = (
        {
            r[0]
            for r in db.query(
                models.SmartReading.drive_id
            )
            .filter(
                models.SmartReading.drive_id.in_(ids)
            )
            .distinct()
            .all()
        }
        if ids
        else set()
    )

    # Return drive information to the frontend.

    items = [
        {
            "id": d.drive_id,

            "serial": d.serial_number,

            "model": d.model,

            "capacityTb": d.capacity,

            "status": drive_status(d.status),

            # Required by Admin Inventory.

            "deploymentStatus": d.deployment_status,

            "dc": dc,

            "lastReadingAt": iso(
                last.get(d.drive_id)
            ),

            "hasReading": (
                d.drive_id in has_reading
            ),
        }
        for d, dc in rows
    ]

    return {
        "total": total,
        "items": items
    }


# ==================================================
# INDIVIDUAL DRIVE DETAILS
# ==================================================

@router.get("/drives/{serial}")
def drive_detail(
    serial: str,
    db: Session = Depends(get_db)
):

    """
    Return detailed drive information, predictions,
    SMART readings, alerts and maintenance history.
    """

    row = (
        db.query(
            models.HardDrive,
            models.DataCenter.name
        )
        .join(
            models.DataCenter,
            models.DataCenter.data_center_id
            == models.HardDrive.data_center_id
        )
        .filter(
            models.HardDrive.serial_number == serial
        )
        .first()
    )

    if row is None:

        raise HTTPException(
            status_code=404,
            detail="Drive not found"
        )

    drive, dc = row

    # Retrieve the latest prediction.

    pred = (
        db.query(models.Prediction)
        .filter(
            models.Prediction.drive_id
            == drive.drive_id
        )
        .order_by(
            models.Prediction.prediction_id.desc()
        )
        .first()
    )

    # Retrieve the latest SMART reading.

    reading = (
        db.query(models.SmartReading)
        .filter(
            models.SmartReading.drive_id
            == drive.drive_id
        )
        .order_by(
            models.SmartReading.collected_at
            .desc()
            .nullslast(),

            models.SmartReading.reading_id.desc()
        )
        .first()
    )

    # Retrieve alert history.

    alerts = (
        db.query(
            models.Alert,
            models.Prediction.confidence_level
        )
        .outerjoin(
            models.Prediction,
            models.Prediction.prediction_id
            == models.Alert.prediction_id
        )
        .filter(
            models.Alert.drive_id
            == drive.drive_id
        )
        .order_by(
            models.Alert.alert_date.desc(),
            models.Alert.alert_id.desc()
        )
        .all()
    )

    # Retrieve maintenance history.

    maint = (
        db.query(
            models.Maintenance,
            models.User.full_name
        )
        .outerjoin(
            models.User,
            models.User.user_id
            == models.Maintenance.performed_by
        )
        .filter(
            models.Maintenance.drive_id
            == drive.drive_id,

            models.Maintenance.voided_at.is_(None)
        )
        .order_by(
            models.Maintenance.maintenance_date.desc(),
            models.Maintenance.maintenance_id.desc()
        )
        .all()
    )

    prediction = assistant.prediction_view(pred)
    history = (db.query(models.Prediction).filter_by(drive_id=drive.drive_id)
               .order_by(models.Prediction.prediction_id.desc()).limit(100).all())
    pending = reading is not None and (pred is None or pred.reading_id != reading.reading_id)
    assessment_status = ("retired" if drive.deployment_status == "retired" else
                         "awaiting_prediction" if pending else "no_reading" if pred is None else "assessed")

    return {

        "serial": drive.serial_number,

        "status": drive_status(drive.status),

        # Include deployment status on drive details.

        "deploymentStatus": drive.deployment_status,

        "info": {
            "model": drive.model,
            "capacityTb": drive.capacity,
            "dc": dc,
            "rack": "n/a",
            "asset": f"DRV-{drive.drive_id}"
        },

        "prediction": prediction,
        "predictionHistory": [assistant.prediction_view(p) for p in history],
        "assessmentHistory": assistant.assessment_history(db, drive),
        "assessmentStatus": assessment_status,
        "latestReadingId": reading.reading_id if reading is not None else None,

        # Retired drives should not display active
        # AI maintenance recommendations.

        "assistant": (
            None
            if drive.deployment_status == "retired"
            else assistant.current(db, drive)
        ),

        "smart": {
            "capturedAt": (
                iso(reading.collected_at)
                if reading is not None
                and reading.collected_at
                else None
            ),

            "readings": smart_readings(reading)
        },

        "alerts": [
            {
                "id": a.alert_id,

                "ts": iso(a.alert_date),

                "type": a.alert_type,

                "severity": a.severity.lower(),

                "confidence": (
                    None
                    if conf is None
                    else round(conf * 100)
                ),

                "outcome": a.outcome
            }
            for a, conf in alerts
        ],

        "maintenance": [
            {
                "id": m.maintenance_id,

                "date": (
                    m.maintenance_date.isoformat()
                ),

                "type": m.maintenance_type,

                "by": by or "Unknown"
            }
            for m, by in maint
        ],
    }


# ==================================================
# AI ALERT GENERATION
# ==================================================

@router.post(
    "/drives/{serial}/assistant",
    dependencies=[
        Depends(require_permission("write"))
    ]
)
def write_alert(
    serial: str,
    body: AssistantIn | None = None,
    db: Session = Depends(get_db)
):

    """
    Generate and save an AI maintenance alert
    using the drive's failure prediction.
    """

    drive = (
        db.query(models.HardDrive)
        .filter(
            models.HardDrive.serial_number == serial
        )
        .first()
    )

    if drive is None:

        raise HTTPException(
            status_code=404,
            detail="Drive not found"
        )

    # Prevent new maintenance alerts for retired drives.

    if drive.deployment_status == "retired":

        raise HTTPException(
            status_code=409,
            detail=(
                "This drive is retired and no longer "
                "eligible for active maintenance alerts."
            )
        )

    body = body or AssistantIn()

    result = assistant.generate(
        db,
        drive,
        body.riskLevel,
        body.failureProbability,
        expected_prediction_id=body.predictionId,
    )

    if result is None:

        raise HTTPException(
            status_code=422,
            detail=(
                "No matching current stored Medium or High risk assessment; "
                "refresh after automatic assessment completes."
            )
        )

    return result
