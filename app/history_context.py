"""Build alert context from the exact assessed reading, never the browser.

Only compare same-drive snapshots with timestamps strictly before the current
reading. Older records without timestamps or linked predictions are excluded
rather than assigned an invented chronology.
"""
from datetime import timezone
from math import isfinite
from . import models
from .alert_logic import RISK_LEVELS

SMART_FIELDS = (
    "temperature", "power_on_hours", "reallocated_sectors", "spin_retry_count",
    "end_to_end_error", "reported_uncorrectable", "command_timeout",
    "current_pending_sector", "offline_uncorrectable",
)


def safe_value(name, value):
    """Invalid legacy observations are missing evidence, never zero or invented values."""
    if value is None or type(value) not in (int, float) or not isfinite(value):
        return None
    if name == "temperature":
        return value if -40 <= value <= 150 else None
    return int(value) if 0 <= value <= 2**63 - 1 and int(value) == value else None


def snapshot(reading):
    timestamp = reading.collected_at
    if timestamp is not None:
        timestamp = (timestamp.replace(tzinfo=timezone.utc) if timestamp.tzinfo is None
                     else timestamp.astimezone(timezone.utc)).isoformat()
    return {"drive_id": reading.drive_id, "reading_id": reading.reading_id,
            "collected_at": timestamp, **{name: safe_value(name, getattr(reading, name)) for name in SMART_FIELDS}}


def assessment_context(db, reading):
    r, p = models.SmartReading, models.Prediction
    context = {"current_reading": snapshot(reading)}
    if reading.collected_at is None:
        return context
    prior = db.query(r).filter(r.drive_id == reading.drive_id,
                               r.collected_at < reading.collected_at).order_by(
                                   r.collected_at.desc(), r.reading_id.desc()).first()
    if prior is not None:
        context["previous_reading"] = snapshot(prior)
    rows = (db.query(p.risk_level).join(r, p.reading_id == r.reading_id)
            .filter(p.drive_id == reading.drive_id, r.drive_id == reading.drive_id,
                    r.collected_at < reading.collected_at)
            .order_by(r.collected_at.desc(), r.reading_id.desc()).limit(5).all())
    context["risk_history"] = [label for row in reversed(rows)
                               if (label := RISK_LEVELS.get((row[0] or "").strip().lower()))]
    return context
