from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session, aliased

from .. import models, inventory
from ..database import get_db
from ..deps import acting_user, require_permission
from ..schemas import ReplacementIn
from ..utils import month_bounds
from sqlalchemy import or_

router = APIRouter(prefix="/api", tags=["replacements"])

NewDrive = aliased(models.HardDrive)


def _month(month: str):
    try:
        return month_bounds(month)
    except ValueError:
        raise HTTPException(status_code=422, detail="month must look like 2026-10")


@router.get("/replacements")
def list_replacements(scope: str = "all", month: str = Query("2026-10"), db: Session = Depends(get_db)):
    """The replacement register for one month. Insert point 7."""
    start, end = _month(month)
    query = (
        db.query(models.Replacement, models.HardDrive.serial_number, NewDrive.serial_number, models.User.full_name,
                 models.DataCenter.name)
        .join(models.HardDrive, models.HardDrive.drive_id == models.Replacement.drive_id)
        .join(models.DataCenter, models.DataCenter.data_center_id == models.Replacement.data_center_id)
        .outerjoin(NewDrive, NewDrive.drive_id == models.Replacement.new_drive_id)
        .outerjoin(models.User, models.User.user_id == models.Replacement.replaced_by)
        .filter(models.Replacement.replacement_date >= start, models.Replacement.replacement_date < end)
    )
    if scope != "all":
        query = query.filter(models.DataCenter.name == scope)
    rows = query.order_by(models.Replacement.replacement_date.desc(), models.Replacement.replacement_id.desc()).all()
    items = [
        {"id": r.replacement_id, "date": r.replacement_date.isoformat(), "oldSerial": old,
         "newSerial": new or f"DRV-{r.new_drive_id}", "reason": r.reason, "by": by or "Unknown", "dc": dc}
        for r, old, new, by, dc in rows
    ]
    return {"monthTotal": len(items), "items": items}


@router.get("/replacement-candidates", dependencies=[Depends(require_permission("write"))])
def replacement_candidates(oldSerial: str, q: str = "", page: int = Query(1, ge=1),
                           page_size: int = Query(30, ge=1, le=100), db: Session = Depends(get_db)):
    old = inventory.find_drive(db, oldSerial)
    if old.deployment_status != "installed":
        raise HTTPException(409, "The old drive must be installed")
    query = inventory.eligible_query(db, old)
    if q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(or_(models.HardDrive.serial_number.ilike(term), models.HardDrive.model.ilike(term)))
    total = query.count()
    rows = query.order_by(models.HardDrive.serial_number).offset((page - 1) * page_size).limit(page_size).all()
    dc = db.get(models.DataCenter, old.data_center_id)
    return {"total": total, "items": [{"serial": d.serial_number, "model": d.model,
        "capacityTb": d.capacity, "dc": dc.name, "deploymentStatus": d.deployment_status,
        "status": d.status} for d in rows]}


@router.post("/replacements", status_code=201, dependencies=[Depends(require_permission("write"))])
def create_replacement(body: ReplacementIn, request: Request, db: Session = Depends(get_db)):
    user = acting_user(db, request)
    record, old, new = inventory.retire_and_install(db, body.oldSerial, body.newSerial,
        body.date, body.reason, user.user_id)
    db.commit()
    db.refresh(record)
    dc = db.get(models.DataCenter, old.data_center_id)
    return {"id": record.replacement_id, "date": record.replacement_date.isoformat(), "oldSerial": old.serial_number,
            "newSerial": new.serial_number, "reason": record.reason, "by": user.full_name, "dc": dc.name if dc else ""}
