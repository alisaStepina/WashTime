"""Actual integration tests against an isolated SQLite database, including races."""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app import create_app


@pytest.fixture
def setup(tmp_path):
    db_file = tmp_path / 'test.sqlite3'
    codes = {}
    app = create_app(db_file, email_sender=lambda email, code: codes.update({email:code}))
    app.state.test_codes = codes
    return app, db_file


def make_client(app):
    client = TestClient(app)
    data = client.get('/api/bootstrap').json()
    assert data.get('csrf_token')
    return client, data


def user(app, name, email):
    client, boot = make_client(app)
    r = client.post('/api/register', json={
        'name': name, 'email': email, 'password': 'CorrectHorseBattery42', 'terms_accepted':True,'privacy_accepted':True,'legal_version':'2026-11-28-v1',
    }, headers={'x-csrf-token': boot['csrf_token']})
    assert r.status_code == 200, r.text
    assert r.json()['verification_required']
    r = client.post('/api/register/verify', json={'token':r.json()['token'], 'code':app.state.test_codes[email]}, headers={'x-csrf-token':boot['csrf_token']})
    assert r.status_code == 200, r.text
    assert r.json()['user']['email'] == email
    return client, boot


def next_slot(bootstrap):
    # Use tomorrow to ensure the selected slot is in the future.
    tomorrow = bootstrap['dates'][1]
    return f'{tomorrow}T08:00:00'


def request_booking(client, boot, machine=1, slot=None):
    return client.post('/api/reservations', json={
        'machine_id': machine, 'start_at': slot or next_slot(boot),
    }, headers={'x-csrf-token': boot['csrf_token']})


def test_home_and_health(setup):
    app, db_file = setup
    c, boot = make_client(app)
    assert c.get('/').status_code == 200
    assert 'WashTime' in c.get('/').text
    assert c.get('/static/app.js').status_code == 200
    assert c.get('/static/styles.css').status_code == 200
    assert c.get('/health').json()['status'] == 'ok'
    assert len(boot['machines']) == 5
    assert len(boot['dates']) == 7
    assert db_file.is_file()


def test_auth_cookie_password_hash_and_logout(setup):
    app, db = setup
    c, boot = user(app, 'Наташа', 'natasha@example.com')
    with sqlite3.connect(db) as conn:
        stored = conn.execute('SELECT password_hash FROM users WHERE email=?', ('natasha@example.com',)).fetchone()[0]
        assert stored.startswith('pbkdf2_sha256$')
        assert 'CorrectHorseBattery42' not in stored
    assert 'httponly' in c.post('/api/logout', headers={'x-csrf-token': boot['csrf_token']}).headers.get('set-cookie','').lower() or c.get('/api/bootstrap').json()['user'] is None
    assert c.get('/api/bootstrap').json()['user'] is None
    invalid = c.post('/api/login', json={'email': 'natasha@example.com', 'password': 'wrongwrong'}, headers={'x-csrf-token': boot['csrf_token']})
    assert invalid.status_code == 401
    result = c.post('/api/login', json={'email': 'natasha@example.com', 'password': 'CorrectHorseBattery42'}, headers={'x-csrf-token': boot['csrf_token']})
    assert result.status_code == 200
    assert c.get('/api/bootstrap').json()['user']['name'] == 'Наташа'


def test_book_cancel_and_slots_are_freed(setup):
    app, db = setup
    alice, boot_a = user(app, 'Alice', 'alice@example.com')
    bob, boot_b = user(app, 'Bob', 'bob@example.com')
    start = next_slot(boot_a)
    response = request_booking(alice, boot_a, slot=start)
    assert response.status_code == 201, response.text
    booking = response.json()
    assert booking['payment_status'] == 'test_paid'
    available = bob.get('/api/availability', params={'date':start[:10]}).json()
    slot = available['availability'][0]['slots'][0]
    assert slot['status'] == 'booked' and slot['mine'] is False
    assert request_booking(bob, boot_b, slot=start).status_code == 409
    assert bob.delete(f'/api/reservations/{booking["id"]}', headers={'x-csrf-token': boot_b['csrf_token']}).status_code == 404
    assert alice.delete(f'/api/reservations/{booking["id"]}', headers={'x-csrf-token': boot_a['csrf_token']}).status_code == 200
    assert alice.delete(f'/api/reservations/{booking["id"]}', headers={'x-csrf-token': boot_a['csrf_token']}).status_code == 409
    assert request_booking(bob, boot_b, slot=start).status_code == 201
    with sqlite3.connect(db) as conn:
        status = conn.execute('SELECT status FROM bookings WHERE id=?', (booking['id'],)).fetchone()[0]
        assert status == 'cancelled'


def test_csrf_and_auth_enforced(setup):
    app, db = setup
    guest, boot = make_client(app)
    slot = next_slot(boot)
    assert request_booking(guest, boot, slot=slot).status_code == 401
    c, auth_boot = user(app, 'Masha', 'masha@example.com')
    missing_csrf = c.post('/api/reservations', json={'machine_id':1,'start_at':slot})
    assert missing_csrf.status_code == 403
    assert c.delete('/api/reservations/999', headers={'x-csrf-token': auth_boot['csrf_token']}).status_code == 404
    duplicate = c.post('/api/register', json={'name':'Double', 'email':'masha@example.com', 'password':'12345678','terms_accepted':True,'privacy_accepted':True,'legal_version':'2026-11-28-v1'}, headers={'x-csrf-token': auth_boot['csrf_token']})
    assert duplicate.status_code == 409


def test_bad_dates_and_times_rejected(setup):
    app, db = setup
    c, boot = user(app, 'Anya', 'anya@example.com')
    past = (datetime.now(ZoneInfo('Europe/Moscow')).date()-timedelta(days=1)).isoformat()
    assert c.get('/api/availability', params={'date': past}).status_code == 422
    assert c.get('/api/availability', params={'date':'bad'}).status_code == 422
    assert request_booking(c, boot, slot=f'{boot["dates"][1]}T08:15:00').status_code == 422
    assert request_booking(c, boot, slot=f'{past}T08:00:00').status_code == 422
    assert request_booking(c, boot, machine=999).status_code == 404


def test_concurrent_writers_only_one_wins(setup):
    app, db = setup
    a, boot_a = user(app, 'Race A', 'race-a@example.com')
    b, boot_b = user(app, 'Race B', 'race-b@example.com')
    start = next_slot(boot_a)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(request_booking, a, boot_a, 2, start)
        f2 = pool.submit(request_booking, b, boot_b, 2, start)
        status_codes = [f1.result().status_code, f2.result().status_code]
    assert sorted(status_codes) == [201, 409]
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM bookings WHERE machine_id=2 AND status='active' AND start_at=?", (start,)).fetchone()[0] == 1


def test_persistence_across_app_restart(setup):
    app, db = setup
    c, boot = user(app, 'Saved', 'saved@example.com')
    start = next_slot(boot)
    response = request_booking(c, boot, slot=start)
    assert response.status_code == 201
    # A new FastAPI app instance reads the same on-disk database.
    app2 = create_app(db)
    new_client, new_boot = make_client(app2)
    relogin = new_client.post('/api/login', json={'email':'saved@example.com', 'password':'CorrectHorseBattery42'}, headers={'x-csrf-token':new_boot['csrf_token']})
    assert relogin.status_code == 200
    bookings = new_client.get('/api/reservations').json()['bookings']
    assert any(b['id'] == response.json()['id'] and b['status'] == 'active' for b in bookings)


def test_hour_slots_limit_and_drying(setup):
    app, db = setup
    c, boot = user(app, 'Tester', 'hour@example.com')
    assert boot['slot_minutes'] == 60
    assert boot['slot_times'] == [f'{h:02}:00' for h in range(8,23)]
    start = next_slot(boot)
    r = c.post('/api/reservations', json={'machine_id':1,'start_at':start,'drying_requested':True}, headers={'x-csrf-token':boot['csrf_token']})
    assert r.status_code == 201, r.text
    assert r.json()['end_at'] == start[:11] + '09:00:00'
    assert r.json()['drying_requested'] is True
    assert request_booking(c, boot, machine=1, slot=start[:11]+'10:00:00').status_code == 409
    assert request_booking(c, boot, machine=2).status_code == 201
    assert request_booking(c, boot, machine=3).status_code == 409
    assert c.get('/api/reservations').json()['bookings'][0].get('drying_requested') in (True, False, 0, 1)
    assert c.delete(f'/api/reservations/{r.json()["id"]}',headers={'x-csrf-token':boot['csrf_token']}).status_code == 200
    assert request_booking(c, boot, machine=3).status_code == 201


def test_unverified_user_and_wrong_code(setup):
    app, db = setup
    c, boot = make_client(app)
    headers={'x-csrf-token':boot['csrf_token']}
    payload={'name':'Tester','email':'pending@example.com','password':'StrongPassword123','terms_accepted':True,'privacy_accepted':True,'legal_version':'2026-11-28-v1'}
    r=c.post('/api/register',json=payload,headers=headers)
    assert r.status_code==200, r.text
    token=r.json()['token']
    code=app.state.test_codes[payload['email']]
    assert c.get('/api/bootstrap').json()['user'] is None
    assert c.post('/api/login',json=payload,headers=headers).status_code==401
    assert c.post('/api/register/resend',json={'token':token},headers=headers).status_code==429
    wrong='000000' if code!='000000' else '111111'
    assert c.post('/api/register/verify',json={'token':token,'code':wrong},headers=headers).status_code==400
    assert c.post('/api/register/verify',json={'token':token,'code':code},headers=headers).status_code==200
    assert c.post('/api/register/verify',json={'token':token,'code':code},headers=headers).status_code==404


def test_concurrent_user_limit(setup):
    app, db = setup
    a, boot = user(app, 'Concurrent', 'concurrent@example.com')
    assert request_booking(a, boot, machine=1).status_code == 201
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(request_booking, a, boot, machine) for machine in (2, 3)]
        assert sorted(f.result().status_code for f in futures) == [201, 409]
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM bookings WHERE status='active'").fetchone()[0] == 2


def test_expired_and_resend_code(setup):
    app, db = setup
    c, boot = make_client(app)
    headers = {'x-csrf-token': boot['csrf_token']}
    email = 'expired@example.com'
    r = c.post('/api/register', json={'name':'Tester','email':email,'password':'StrongPassword123','terms_accepted':True,'privacy_accepted':True,'legal_version':'2026-11-28-v1'},headers=headers)
    token = r.json()['token']
    code = app.state.test_codes[email]
    now = datetime.now(ZoneInfo('Europe/Moscow'))
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE pending_registrations SET expires_at=?,sent_at=? WHERE email=?', ((now-timedelta(seconds=1)).isoformat(timespec='seconds'), (now-timedelta(minutes=11)).isoformat(timespec='seconds'), email))
    assert c.post('/api/register/verify',json={'token':token,'code':code},headers=headers).status_code == 400
    assert c.post('/api/register/resend',json={'token':token},headers=headers).status_code == 200
    code = app.state.test_codes[email]
    wrong = '000000' if code != '000000' else '111111'
    for _ in range(5):
        assert c.post('/api/register/verify',json={'token':token,'code':wrong},headers=headers).status_code == 400
    assert c.post('/api/register/verify',json={'token':token,'code':code},headers=headers).status_code == 429


def test_overlap_legacy_slot(setup):
    app, db = setup
    a, boot = user(app, 'Legacy', 'legacy@example.com')
    b, boot_b = user(app, 'New', 'new@example.com')
    start = next_slot(boot)
    r = request_booking(a, boot, slot=start)
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE bookings SET end_at=? WHERE id=?', (start[:11]+'09:30:00',r.json()['id']))
    availability = b.get('/api/availability',params={'date':start[:10]}).json()['availability'][0]['slots']
    assert [x['status'] for x in availability[:3]] == ['booked','booked','free']
    assert request_booking(b, boot_b, slot=start[:11]+'09:00:00').status_code == 409
    assert request_booking(b, boot_b, slot=start[:11]+'10:00:00').status_code == 201


def test_legal_and_dispute(setup):
    app, path = setup
    c, boot = make_client(app)
    headers={'x-csrf-token':boot['csrf_token']}
    assert c.post('/api/register',json={'name':'Tester','email':'no@example.com','password':'StrongPassword123'},headers=headers).status_code == 422
    assert not app.state.test_codes
    for page in ('terms','privacy','consent'):
        assert c.get('/static/'+page+'.html').status_code == 200
    c, boot = user(app,'Tester','yes@example.com')
    headers={'x-csrf-token':boot['csrf_token']}
    bid=request_booking(c,boot).json()['id']
    url=f'/api/reservations/{bid}/dispute'
    payload={'reason':'fault','comment':'Test'}
    assert c.post(url,json=payload,headers=headers).status_code == 409
    now=datetime.now(ZoneInfo('Europe/Moscow')).replace(tzinfo=None)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT version FROM user_consents').fetchone()[0]=='2026-11-28-v1'
        db.execute('UPDATE bookings SET start_at=?,end_at=? WHERE id=?',((now-timedelta(minutes=5)).isoformat(timespec='seconds'),(now+timedelta(minutes=55)).isoformat(timespec='seconds'),bid))
    other, ob = user(app,'Other','other@example.com')
    assert other.post(url,json=payload,headers={'x-csrf-token':ob['csrf_token']}).status_code == 404
    assert c.post(url,json=payload,headers=headers).status_code == 201
    assert c.post(url,json=payload,headers=headers).status_code == 409
    assert c.get('/api/reservations').json()['bookings'][0]['dispute_status']=='pending'
