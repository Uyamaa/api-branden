"""Reconcile AI assessments independently of ML. No new predictions are created.

Missing or unlinked active assessments are regenerated from the exact latest
linked SMART reading. Template responses retry on a durable cooldown. Legacy
records without a reading are not guessed or backfilled.
"""
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from sqlalchemy import func, or_, select
from . import assistant, models
from .database import SessionLocal

log = logging.getLogger("ai-worker")


def pending_assessments(retry_seconds=120, limit=20):
    d, p, r, m = models.HardDrive, models.Prediction, models.SmartReading, models.AlertMessage
    latest_p = select(p.prediction_id, p.drive_id, p.reading_id, p.risk_level,
                      func.row_number().over(partition_by=p.drive_id, order_by=p.prediction_id.desc()).label("rank")).subquery()
    latest_r = select(r.reading_id, r.drive_id, func.row_number().over(partition_by=r.drive_id,
                      order_by=(r.collected_at.desc().nullslast(), r.reading_id.desc())).label("rank")).subquery()
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=retry_seconds)
    stmt = (select(d.drive_id, latest_p.c.prediction_id)
            .join(latest_p, (latest_p.c.drive_id == d.drive_id) & (latest_p.c.rank == 1))
            .join(latest_r, (latest_r.c.drive_id == d.drive_id) & (latest_r.c.rank == 1)
                  & (latest_p.c.reading_id == latest_r.c.reading_id))
            .outerjoin(m, m.drive_id == d.drive_id)
            .where(d.deployment_status != "retired",
                   func.lower(func.trim(latest_p.c.risk_level)).in_(["medium", "medium risk", "high", "high risk"]),
                   or_(m.prediction_id.is_(None), m.prediction_id != latest_p.c.prediction_id,
                       (m.source != "llm") & (m.created_at <= cutoff)))
            .order_by(m.created_at.asc().nullsfirst(), d.drive_id).limit(limit))
    serial = os.getenv("PREDICTION_SERIAL", "").strip()
    if serial:
        stmt = stmt.where(d.serial_number == serial)
    with SessionLocal() as db:
        return [tuple(row) for row in db.execute(stmt)]


def run_cycle(retry_seconds=120, limit=20):
    for drive_id, prediction_id in pending_assessments(retry_seconds, limit):
        try:
            with SessionLocal() as db:
                drive = db.get(models.HardDrive, drive_id)
                if drive is None:
                    continue
                result = assistant.generate(db, drive, expected_prediction_id=prediction_id,
                                            automatic=True, retry_seconds=retry_seconds)
                if result is not None:
                    log.info("AI assessment: drive=%s prediction=%s source=%s", drive_id, prediction_id, result["source"])
        except Exception:
            log.exception("AI assessment failed for drive=%s prediction=%s; will retry", drive_id, prediction_id)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    interval = max(5, int(os.getenv("AI_WORKER_INTERVAL", "15")))
    retry = max(30, int(os.getenv("AI_RETRY_SECONDS", "120")))
    limit = max(1, min(100, int(os.getenv("AI_BATCH_SIZE", "20"))))
    log.info("AI worker started; interval=%ss retry=%ss batch=%s", interval, retry, limit)
    while True:
        try:
            run_cycle(retry, limit)
        except Exception:
            log.exception("Unable to query AI jobs; will retry")
        time.sleep(interval)


if __name__ == "__main__":
    main()
