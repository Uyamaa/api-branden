"""Isolated end-to-end database tests, no auth, HTTP server or external AI required.
Run alone with DATABASE_URL=sqlite:// PYTHONPATH=. pytest --noconftest -q tests/test_ai_reconciliation.py.
"""
from datetime import datetime, timedelta, timezone
import json

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from app import assistant, models, predictor, ai_worker, alert_logic
from app.database import Base
from app.ai_migrate import ensure_ai_schema

NOW = datetime(2026, 12, 4, 9, 0)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'ai.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(predictor, "SessionLocal", factory)
    monkeypatch.setattr(ai_worker, "SessionLocal", factory)
    monkeypatch.delenv("PREDICTION_SERIAL", raising=False)
    monkeypatch.setenv("ALERT_SERVICE_URL", "")
    with factory() as db:
        db.add(models.DataCenter(data_center_id=1, name="DC-B", location="Cape Town"))
        for did, deployment in [(1, "installed"), (2, "retired"), (3, "installed")]:
            db.add(models.HardDrive(drive_id=did, serial_number=f"TEST-{did}", model="Test HDD", capacity=16,
                                    status="Critical", data_center_id=1, deployment_status=deployment))
        db.commit()
    yield factory
    engine.dispose()


def sample(db, did=1, when=NOW, temp=60, sectors=120):
    row = models.SmartReading(drive_id=did, collected_at=when, temperature=temp, power_on_hours=45000,
        reallocated_sectors=sectors, spin_retry_count=0, end_to_end_error=0, reported_uncorrectable=0,
        command_timeout=0, current_pending_sector=5, offline_uncorrectable=0)
    db.add(row); db.flush()
    return row


def prediction(db, reading, risk="High", score=1.0):
    row = models.Prediction(drive_id=reading.drive_id, reading_id=reading.reading_id, risk_level=risk,
                            confidence_level=score, created_at=reading.collected_at)
    db.add(row); db.flush()
    return row


def legacy(db, drive_id=1):
    db.add(models.AlertMessage(drive_id=drive_id, prediction_id=None, risk_level="High", probability=1,
                                message="Legacy unverified message", steps=json.dumps(["Legacy step"]),
                                source="llm", created_at=NOW))


def fake_ai(drive_id, probability, risk, issues, *, context=None):
    out = assistant.fallback_alert(drive_id, probability, risk, issues, context)
    out["source"] = "llm"
    return out


def test_existing_prediction_reconciled_and_legacy_archived(isolated, monkeypatch):
    with isolated() as db:
        earlier = sample(db, when=NOW-timedelta(hours=1), temp=42, sectors=25)
        prediction(db, earlier, "Low", 0)
        recent = sample(db)
        pid = prediction(db, recent).prediction_id
        legacy(db); db.commit()
        assert assistant.current(db, db.get(models.HardDrive, 1))["stored"] is False
        assert assistant.assessment_history(db, db.get(models.HardDrive, 1))[0]["legacy"]
    monkeypatch.setattr(assistant, "call_service", fake_ai)
    assert ai_worker.pending_assessments() == [(1, pid)]
    ai_worker.run_cycle()
    with isolated() as db:
        drive = db.get(models.HardDrive, 1)
        row = db.get(models.AlertMessage, 1)
        assert row.prediction_id == pid and row.source == "llm"
        a = assistant.current(db, drive)
        assert a["trend"] == "rising" and a["previousReadingId"] is not None
        e = next(e for e in a["evidenceDetails"] if e["metric"] == "reallocated_sectors")
        assert (e["previous_value"], e["value"], e["delta"]) == (25, 120, 95)
        assert any("sector-error" in s for s in a["steps"])
        assert db.query(models.Prediction).count() == 2
        assert db.query(models.AlertMessageArchive).one().message == "Legacy unverified message"
        assert len(assistant.assessment_history(db, drive)) == 2
    assert ai_worker.pending_assessments() == []


def test_ml_saves_without_waiting_for_ai(isolated, monkeypatch):
    with isolated() as db:
        rid = sample(db).reading_id; db.commit()
    monkeypatch.setattr(predictor, "request_prediction", lambda *_: (1.0, "High"))
    def fail(*args, **kwargs):
        raise AssertionError("ML must not invoke AI")
    monkeypatch.setattr(assistant, "call_service", fail)
    assert predictor.assess_reading(1, rid)
    assert not predictor.assess_reading(1, rid)
    with isolated() as db:
        assert db.query(models.Prediction).count() == 1
        assert db.query(models.Alert).count() == 1
        assert db.get(models.AlertMessage, 1) is None
        assert assistant.current(db, db.get(models.HardDrive, 1))["assessmentStatus"] == "pending"
    assert len(ai_worker.pending_assessments()) == 1


def test_fallback_retries_after_durable_cooldown(isolated, monkeypatch):
    with isolated() as db:
        pid = prediction(db, sample(db)).prediction_id; db.commit()
    monkeypatch.setattr(assistant, "call_service", lambda *a, **kw: None)
    ai_worker.run_cycle(120)
    with isolated() as db:
        row = db.get(models.AlertMessage, 1)
        assert row.source == "template" and row.prediction_id == pid
        assert assistant.current(db, db.get(models.HardDrive, 1))["assessmentStatus"] == "fallback"
    assert ai_worker.pending_assessments(120) == []
    with isolated() as db:
        db.get(models.AlertMessage, 1).created_at = datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(seconds=121)
        db.commit()
    assert ai_worker.pending_assessments(120) == [(1, pid)]
    monkeypatch.setattr(assistant, "call_service", fake_ai)
    ai_worker.run_cycle(120)
    with isolated() as db:
        assert db.get(models.AlertMessage, 1).source == "llm"
        assert db.query(models.Prediction).count() == 1
    assert ai_worker.pending_assessments(120) == []


def test_retired_low_and_stale_assessments_are_excluded(isolated):
    with isolated() as db:
        prediction(db, sample(db, did=2))
        prediction(db, sample(db, did=3), "Low", 0)
        prediction(db, sample(db, when=NOW-timedelta(hours=1)))
        sample(db); db.commit()
        for i in (1, 2, 3):
            assert assistant.current(db, db.get(models.HardDrive, i)) is None
    assert ai_worker.pending_assessments() == []


def test_regeneration_requires_exact_authoritative_prediction(isolated, monkeypatch):
    with isolated() as db:
        pid = prediction(db, sample(db)).prediction_id; db.commit()
        drive = db.get(models.HardDrive, 1)
        monkeypatch.setattr(assistant, "call_service", fake_ai)
        assert assistant.generate(db, drive, expected_prediction_id=pid+1) is None
        assert assistant.generate(db, drive, risk="Low", probability=0) is None
        a = assistant.generate(db, drive, expected_prediction_id=pid)
        assert a["predictionId"] == pid and a["source"] == "llm"
        monkeypatch.setattr(assistant, "call_service", lambda *a, **kw: None)
        assert assistant.generate(db, drive, expected_prediction_id=pid)["source"] == "llm"
        assert db.query(models.Prediction).count() == 1


def test_new_reading_during_ai_call_does_not_save_stale_message(isolated, monkeypatch):
    with isolated() as db:
        pid = prediction(db, sample(db)).prediction_id; db.commit()
    def concurrent(*a, **kw):
        with isolated() as other:
            sample(other, when=NOW+timedelta(minutes=5)); other.commit()
        return fake_ai(*a, **kw)
    monkeypatch.setattr(assistant, "call_service", concurrent)
    with isolated() as db:
        assert assistant.generate(db, db.get(models.HardDrive, 1), expected_prediction_id=pid) is None
        assert db.get(models.AlertMessage, 1) is None


def test_legacy_prediction_no_fabricated_evidence(isolated, monkeypatch):
    with isolated() as db:
        sample(db)
        p = models.Prediction(drive_id=1, risk_level="High", confidence_level=0.9, reading_id=None, created_at=None)
        db.add(p); legacy(db); db.commit()
        a = assistant.current(db, db.get(models.HardDrive, 1))
        assert a["readingId"] is None and a["evidenceDetails"] == []
        assert "No recognised SMART anomaly" in a["message"]
    assert ai_worker.pending_assessments() == []


def test_migration_preserves_existing_messages(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE hard_drive (drive_id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE prediction (prediction_id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE alert_message (drive_id INTEGER PRIMARY KEY, message TEXT)"))
        c.execute(text("INSERT INTO alert_message VALUES (1, 'original')"))
    ensure_ai_schema(eng); ensure_ai_schema(eng)
    assert "prediction_id" in {c['name'] for c in inspect(eng).get_columns('alert_message')}
    assert inspect(eng).has_table('alert_message_archive')
    with eng.connect() as c:
        assert c.execute(text("SELECT message, prediction_id FROM alert_message")).one() == ("original", None)
    eng.dispose()


def test_invalid_historical_temperature_does_not_poison_current_request(isolated):
    from app.history_context import assessment_context
    with isolated() as db:
        previous = sample(db, when=NOW-timedelta(hours=1), temp=177, sectors=25)
        previous_id = previous.reading_id
        recent = sample(db, temp=59)
        context = assessment_context(db, recent)
        assert context['previous_reading']['reading_id'] == previous_id
        assert context['previous_reading']['temperature'] is None
        assert context['previous_reading']['reallocated_sectors'] == 25
        assert context['current_reading']['temperature'] == 59
        ev = alert_logic.collect_evidence([], context['current_reading'], context['previous_reading'])
        temp = next(e for e in ev if e['metric'] == 'temperature')
        assert temp['previous_value'] is None
        assert next(e for e in ev if e['metric'] == 'reallocated_sectors')['delta'] == 95
