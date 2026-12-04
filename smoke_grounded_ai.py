# Run from repository root: python tools/smoke_grounded_ai.py
# Always use an isolated SQLite file; never connect to production.
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_temp = tempfile.TemporaryDirectory()
os.environ['DATABASE_URL'] = 'sqlite:///' + str(Path(_temp.name) / 'smoke.db')
os.environ['ALERT_SERVICE_URL'] = ''
os.environ['PREDICTION_SERIAL'] = ''
from datetime import datetime
from app import models, assistant, predictor
from app.database import Base,engine,SessionLocal
from unittest.mock import patch
Base.metadata.create_all(engine)
with SessionLocal() as db:
 db.add(models.DataCenter(data_center_id=1,name='DC',location='Test'));db.flush()
 db.add(models.HardDrive(drive_id=1,data_center_id=1,serial_number='TEST',model='X',capacity=16,status='Healthy'));db.flush()
 values=dict(power_on_hours=100,spin_retry_count=0,end_to_end_error=0,reported_uncorrectable=0,command_timeout=0,current_pending_sector=0,offline_uncorrectable=0)
 db.add_all([models.SmartReading(reading_id=1,drive_id=1,collected_at=datetime(2026,11,1),temperature=30,reallocated_sectors=1,**values),models.SmartReading(reading_id=2,drive_id=1,collected_at=datetime(2026,11,2),temperature=60,reallocated_sectors=120,**values)]);db.commit()
assert predictor.pending_readings()==[(1,2)]
with patch.object(predictor,'request_prediction',return_value=(1.0,'High')):
 assert predictor.assess_reading(1,2)
with SessionLocal() as db:
 drive=db.get(models.HardDrive,1);a=assistant.current(db,drive)
 assert a['readingId']==2 and a['predictionId'] and a['stored']
 assert 'previous 1' in a['message'] and '120' in a['message']
 assert assistant.generate(db,drive,'High',0.8) is None
 assert assistant.generate(db,drive,'High',1.0)['readingId']==2
 drive.deployment_status='retired';db.commit();assert assistant.current(db,drive) is None
print('PASS: worker, history, active trace, manual verification, retired suppression')
