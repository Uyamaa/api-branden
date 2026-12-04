"""Shared replacement eligibility and atomic inventory transitions."""
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func

from . import models, assistant
from .utils import is_open


def find_drive(db, serial):
    drive = db.query(models.HardDrive).filter_by(serial_number=serial.strip()).first()
    if drive is None:
        raise HTTPException(404, f"Drive {serial} not found")
    return drive


def eligible_query(db, old):
    d = models.HardDrive
    return db.query(d).filter(
        d.drive_id != old.drive_id,
        d.deployment_status == "spare",
        d.data_center_id == old.data_center_id,
        d.capacity >= old.capacity,
        func.lower(func.trim(d.status)) == "healthy",
    )


def lock_pair(db, old_serial, new_serial):
    """Lock in ID order; re-read state after acquiring the locks."""
    old_serial, new_serial = old_serial.strip(), new_serial.strip()
    if old_serial == new_serial:
        raise HTTPException(422, "The new drive must be different from the old drive")
    d = models.HardDrive
    rows = (db.query(d).filter(d.serial_number.in_([old_serial, new_serial]))
            .order_by(d.drive_id).populate_existing().with_for_update().all())
    by_serial = {row.serial_number: row for row in rows}
    for serial in (old_serial, new_serial):
        if serial not in by_serial:
            raise HTTPException(404, f"Drive {serial} not found")
    return by_serial[old_serial], by_serial[new_serial]


def retire_and_install(db, old_serial, new_serial, when, reason, user_id, proposal_id=None):
    """Stage a completed swap; caller commits the entire transaction."""
    reason = reason.strip()
    if not reason:
        raise HTTPException(422, "Give a reason for the replacement")
    if when > datetime.now(timezone.utc).date():
        raise HTTPException(422, "Replacement date cannot be in the future")
    old, new = lock_pair(db, old_serial, new_serial)
    if old.deployment_status != "installed":
        raise HTTPException(409, "The old drive must be installed")
    if new.deployment_status != "spare":
        raise HTTPException(409, "The replacement drive is not an available spare")
    if new.data_center_id != old.data_center_id:
        raise HTTPException(422, "Choose a spare in the same data centre")
    if new.capacity < old.capacity:
        raise HTTPException(422, "Replacement capacity must be at least the old drive capacity")
    if (new.status or "").strip().lower() != "healthy":
        raise HTTPException(409, "The spare has an unhealthy inventory status")
    record = models.Replacement(drive_id=old.drive_id, new_drive_id=new.drive_id,
        data_center_id=old.data_center_id, replacement_date=when,
        replaced_by=user_id, reason=reason)
    old.deployment_status = "retired"
    new.deployment_status = "installed"
    # Preserve historical risk/predictions and close only the automatic warnings.
    for alert in db.query(models.Alert).filter_by(drive_id=old.drive_id, alert_type="ML failure risk"):
        if is_open(alert.outcome):
            alert.outcome = "Resolved"
    message = db.get(models.AlertMessage, old.drive_id)
    if message is not None:
        assistant.archive_message(db, message)
        db.delete(message)
    pending = db.query(models.ProposedAction).filter_by(drive_id=old.drive_id, status="pending")
    if proposal_id is not None:
        pending = pending.filter(models.ProposedAction.proposal_id != proposal_id)
    for proposal in pending:
        proposal.status = "superseded"
    db.add(record)
    return record, old, new
