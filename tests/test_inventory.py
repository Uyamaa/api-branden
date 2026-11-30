from datetime import date
from app import models
from app.database import SessionLocal


def add(client, serial, dc='London DC-01', capacity=18, state='spare'):
    response = client.post('/api/drives', json={'serial': serial, 'model': 'Exos', 'capacityTb': capacity,
        'dc': dc, 'deploymentStatus': state})
    assert response.status_code == 201, response.text


def test_candidate_selection_and_swap(client):
    old = 'ZL2C4M8Q'
    add(client, 'GOOD-SPARE')
    add(client, 'WRONG-DC', dc='Frankfurt DC-02')
    add(client, 'SMALL-SPARE', capacity=2)
    add(client, 'INSTALLED-DRIVE', state='installed')
    add(client, 'RESERVED-DRIVE', state='reserved')
    r = client.get('/api/replacement-candidates', params={'oldSerial': old})
    assert r.status_code == 200, r.text
    assert [d['serial'] for d in r.json()['items']] == ['GOOD-SPARE']
    body = {'oldSerial': old, 'date': date.today().isoformat(), 'reason': 'Completed test swap'}
    for candidate, expected in [('WRONG-DC',422), ('SMALL-SPARE',422), ('INSTALLED-DRIVE',409), ('RESERVED-DRIVE',409)]:
        assert client.post('/api/replacements', json={**body, 'newSerial': candidate}).status_code == expected
    assert client.post('/api/replacements', json={**body, 'newSerial': 'GOOD-SPARE'}).status_code == 201
    assert client.post('/api/replacements', json={**body, 'newSerial': 'GOOD-SPARE'}).status_code == 409
    with SessionLocal() as db:
        assert db.query(models.HardDrive).filter_by(serial_number=old).one().deployment_status == 'retired'
        assert db.query(models.HardDrive).filter_by(serial_number='GOOD-SPARE').one().deployment_status == 'installed'
        assert db.query(models.Replacement).filter_by(drive_id=1).count() == 1
    assert client.get('/api/replacement-candidates', params={'oldSerial':old}).status_code == 409
