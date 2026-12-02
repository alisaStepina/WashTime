import sqlite3
from datetime import timedelta
from fastapi.testclient import TestClient
from app import create_app, now_moscow
from test_app import user, make_client, request_booking


def test_admin_workflow_and_persistence(tmp_path, monkeypatch):
    monkeypatch.setenv('WASHTIME_ADMIN_IDS', '1')
    path = tmp_path / 'db.sqlite3'
    codes = {}
    app = create_app(path, email_sender=lambda e,c: codes.update({e:c}))
    app.state.test_codes = codes
    admin, ab = user(app, 'Admin', 'admin@example.com')
    member, mb = user(app, 'Member', 'member@example.com')
    guest, gb = make_client(app)
    ah = {'x-csrf-token': ab['csrf_token']}
    mh = {'x-csrf-token': mb['csrf_token']}
    key = {'building':'Общежитие №1', 'location':'laundry'}
    assert admin.get('/api/bootstrap').json()['user']['is_admin'] is True
    assert member.get('/api/bootstrap').json()['user']['is_admin'] is False
    assert guest.get('/api/admin/disputes').status_code == 401
    assert member.get('/api/admin/disputes').status_code == 403
    assert admin.put('/api/admin/keys', json=key).status_code == 403
    assert member.put('/api/admin/keys', json=key, headers=mh).status_code == 403
    assert admin.put('/api/admin/keys', json={**key,'location':'bad'}, headers=ah).status_code == 422
    assert admin.put('/api/admin/keys', json={**key,'building':'missing'}, headers=ah).status_code == 404
    assert admin.put('/api/admin/keys', json=key, headers=ah).status_code == 200
    assert guest.get('/api/keys').json()['laundry_keys'][0]['location'] == 'laundry'
    bid = request_booking(member, mb).json()['id']
    now = now_moscow().replace(tzinfo=None)
    with sqlite3.connect(path) as db:
        db.execute('UPDATE bookings SET start_at=?,end_at=? WHERE id=?', ((now-timedelta(minutes=2)).isoformat(), (now+timedelta(minutes=58)).isoformat(), bid))
    assert member.post(f'/api/reservations/{bid}/dispute', json={'reason':'fault','comment':'Не крутит барабан <script>'}, headers=mh).status_code == 201
    assert admin.get('/api/admin/disputes').json()['disputes'][0]['booking_id'] == bid
    for status in ('in_progress','resolved','rejected','pending'):
        assert member.patch(f'/api/admin/disputes/{bid}', json={'status':status}, headers=mh).status_code == 403
        assert admin.patch(f'/api/admin/disputes/{bid}', json={'status':status}, headers=ah).status_code == 200
        assert member.get('/api/reservations').json()['bookings'][0]['dispute_status'] == status
    assert admin.patch('/api/admin/disputes/9999', json={'status':'resolved'}, headers=ah).status_code == 404
    assert member.patch('/api/admin/machines/2', json={'status':'Не работает'}, headers=mh).status_code == 403
    assert admin.patch('/api/admin/machines/2', json={'status':'Не работает'}, headers=ah).status_code == 200
    assert request_booking(member, mb, machine=2).status_code == 404
    slots = guest.get('/api/availability', params={'date':mb['dates'][1]}).json()['availability'][1]['slots']
    assert all(s['status'] == 'unavailable' for s in slots)
    restarted = TestClient(create_app(path))
    data = restarted.get('/api/bootstrap').json()
    assert data['laundry_keys'][0]['location'] == 'laundry'
    assert data['machines'][1]['status'] == 'Не работает'
    assert admin.patch('/api/admin/machines/2', json={'status':'Работает'}, headers=ah).status_code == 200
    assert request_booking(member, mb, machine=2).status_code == 201
    monkeypatch.setenv('WASHTIME_ADMIN_IDS', '')
    revoked = TestClient(create_app(path))
    revoked.cookies.update(admin.cookies)
    assert revoked.get('/api/admin/disputes').status_code == 403
