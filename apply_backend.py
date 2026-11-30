"""Run against the CURRENT api-branden checkout; preserve previous prediction changes."""
import re
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
updates = {}
def edit(path, transform):
    p = root / path
    updates[p] = transform(updates.get(p, p.read_text()))
def insert_once(s, anchor, addition):
    if addition in s:
        return s
    if s.count(anchor) != 1:
        raise ValueError(f"Expected one occurrence of {anchor!r}; review your current file")
    return s.replace(anchor, anchor + addition, 1)
def model(s):
    start = s.index('class HardDrive(Base):')
    end = s.index('\nclass SmartReading', start)
    part = s[start:end]
    part = insert_once(part, '    status = Column(String(20), nullable=False)', '\n    deployment_status = Column(String(20), nullable=False, default="installed", server_default="installed")')
    return s[:start] + part + s[end:]
def schemas(s):
    if 'from typing import Literal' not in s:
        # Insert after future imports if present.
        m = re.search(r'^from __future__ import .*\n', s, re.M)
        i = m.end() if m else 0
        s = s[:i] + 'from typing import Literal\n' + s[i:]
    start = s.index('class DriveIn(BaseModel):')
    end = s.index('\nclass ReadingIn', start)
    part = insert_once(s[start:end], '    status: str = "Healthy"', '\n    deploymentStatus: Literal["installed", "spare", "reserved"] = "installed"')
    s = s[:start] + part + s[end:]
    if 'class DeploymentIn(BaseModel):' not in s:
        s += '\n\nclass DeploymentIn(BaseModel):\n    deploymentStatus: Literal["installed", "spare", "reserved"]\n'
    return s
def predictor(s):
    anchor = '.where(latest.c.rank == 1)'
    s = insert_once(s, anchor, '\n        .where(d.deployment_status != "retired")')
    # Recheck under the same row lock as replacement, after remote calls.
    pattern = r'(?m)^(        )if drive is None:\s*\n\s+return False'
    if 'if drive is None or drive.deployment_status == "retired":' not in s:
        s, n = re.subn(pattern, r'\1if drive is None or drive.deployment_status == "retired":\n\1    return False', s)
        if n != 1:
            raise ValueError('Cannot locate the locked drive check in predictor.py')
    return s
def drives(s):
    # Handle both original one-line and updated multi-line dictionary formats.
    if '"deploymentStatus": d.deployment_status' not in s:
        s, n = re.subn(r'("status": drive_status\(d.status\),)', r'\1 "deploymentStatus": d.deployment_status,', s)
        if n != 1: raise ValueError('Cannot locate list drive response')
    if '"deploymentStatus": drive.deployment_status' not in s:
        s, n = re.subn(r'("status": drive_status\(drive.status\),)', r'\1 "deploymentStatus": drive.deployment_status,', s)
        if n != 1: raise ValueError('Cannot locate drive detail response')
    return s

def assistant(s):
    # Insert the guard only inside its own function, even on a repeated run.
    for name in ('current', 'generate'):
        start = s.index(f'def {name}(')
        match = re.search(r'^def ', s[start+1:], re.M)
        end = start+1+match.start() if match else len(s)
        part = s[start:end]
        guard = '    if drive.deployment_status == "retired":\n        return None\n\n'
        if guard not in part:
            anchor = '    pred, reading = latest(db, drive)'
            if part.count(anchor) != 1:
                raise ValueError(f'Cannot locate assistant.{name} body')
            part = part.replace(anchor, guard+anchor, 1)
        s = s[:start]+part+s[end:]
    return s

def summary(s):
    anchor = '.join(models.DataCenter, models.DataCenter.data_center_id == models.HardDrive.data_center_id)'
    return insert_once(s, anchor, '\n        .filter(models.HardDrive.deployment_status != "retired")')
def dashboard(s):
    return insert_once(s, '.filter(st.in_(("critical", "warning")))', '\n        .filter(models.HardDrive.deployment_status != "retired")')
edit('app/routers/summary.py', summary)
edit('app/routers/dashboard.py', dashboard)
edit('app/models.py', model)
edit('app/schemas.py', schemas)
edit('app/predictor.py', predictor)
edit('app/routers/drives.py', drives)
edit('app/assistant.py', assistant)
# Existing tests must use a genuine spare, not an installed warning drive.
def test_api(s):
    s = s.replace('"hasReading": True}', '"hasReading": True, "deploymentStatus": "installed"}')
    old = '    r = client.post("/api/replacements", json={"oldSerial": "ZL2C4M8Q", "newSerial": "ZL2C4M9R", "date": "2026-10-06", "reason": "Predicted failure"})'
    if old in s:
        s = s.replace(old, '''    spare = client.post("/api/drives", json={"serial": "TEST-SPARE", "model": "Exos X18", "capacityTb": 18, "dc": "London DC-01", "deploymentStatus": "spare"})
    assert spare.status_code == 201
    r = client.post("/api/replacements", json={"oldSerial": "ZL2C4M8Q", "newSerial": "TEST-SPARE", "date": "2026-10-06", "reason": "Predicted failure"})''')
    return s
def test_proposals(s):
    return s.replace('capacity=18, status="Healthy", data_center_id=old.data_center_id)', 'capacity=18, status="Healthy", deployment_status="spare", data_center_id=old.data_center_id)')
edit('tests/test_api.py', test_api)
edit('tests/test_proposals.py', test_proposals)
def test_rbac(s):
    if 'def test_deployment_is_admin_only(' not in s:
        s += """\n\ndef test_deployment_is_admin_only(people):
    c, t = people
    url = '/api/drives/ZL2C4M8Q/deployment'
    body = {'deploymentStatus': 'spare'}
    assert c.patch(url, headers=t['tech'], json=body).status_code == 403
    assert c.patch(url, headers=t['viewer'], json=body).status_code == 403
    assert c.patch(url, headers=t['admin'], json=body).status_code == 200
"""
    return s
edit('tests/test_rbac.py', test_rbac)
for p, s in updates.items():
    compile(s, str(p), 'exec')
for p, s in updates.items():
    p.write_text(s)
    print('Updated', p.relative_to(root))
