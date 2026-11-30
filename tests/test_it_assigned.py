"""HTTP and database acceptance for the IT user's active queue."""
from contextlib import closing
import sqlite3

import pytest


@pytest.fixture
def assigned_data(api, ticket_database):
    with closing(sqlite3.connect(ticket_database)) as db, db:
        db.executemany('INSERT INTO tickets(ticket_number,employee_id,idempotency_key,title,description,status,assignee_id) '
                       'VALUES(?,?,?,?,?,?,?)', [
            ('LI-A', 'E001', 'li-a', 'A 的网络', '网络无法连接', 'IN_PROGRESS', 'it-li'),
            ('LI-B', 'E002', 'li-b', 'B 的打印', '打印机不响应', 'IN_PROGRESS', 'it-li'),
            ('WANG-A', 'E001', 'wang-a', 'A 的邮件', '邮件无法发送', 'IN_PROGRESS', 'it-wang'),
            ('LI-CLOSED', 'E001', 'closed', '旧问题', '已经修复', 'CLOSED', 'it-li'),
            ('OPEN', 'E002', 'open', '新问题', '等待接单', 'OPEN', None),
        ])
    return api


@pytest.mark.parametrize('username,assignee,numbers', [
    ('xiaoli', 'it-li', {'LI-A', 'LI-B'}), ('xiaowang', 'it-wang', {'WANG-A'})])
def test_assigned_returns_only_current_it_in_progress_matching_database(assigned_data, ticket_database, username, assignee, numbers):
    api = assigned_data
    token = api.login(username)[1]['token']
    before = api.rows()
    status, result = api.request('GET', '/api/it/tickets/assigned', token=token,
                                 headers={'X-User-ID':'it-wang', 'X-Role':'IT'})
    assert status == 200 and {t['ticketNumber'] for t in result} == numbers
    with closing(sqlite3.connect(ticket_database)) as db:
        expected = db.execute("SELECT ticket_number,title,description,status FROM tickets WHERE assignee_id=? AND status='IN_PROGRESS'", (assignee,)).fetchall()
    assert {tuple(t[k] for k in ('ticketNumber','title','description','status')) for t in result} == set(expected)
    assert all(set(t) == {'ticketNumber','title','description','status'} for t in result)
    assert api.rows() == before


def test_assigned_empty_when_no_tickets(api):
    token = api.login('xiaoli')[1]['token']
    assert api.request('GET', '/api/it/tickets/assigned', token=token) == (200, [])


def test_assigned_excludes_other_assignees_and_closed(assigned_data, ticket_database):
    with closing(sqlite3.connect(ticket_database)) as db, db:
        db.execute("UPDATE tickets SET status='CLOSED' WHERE assignee_id='it-li'")
    token = assigned_data.login('xiaoli')[1]['token']
    assert assigned_data.request('GET', '/api/it/tickets/assigned', token=token) == (200, [])


@pytest.mark.parametrize('account,expected', [(None,401), ('invalid',401), ('expired-token',401),
                                           ('alice',403), ('bob',403), ('viewer',403), ('broken',403)])
def test_assigned_requires_backend_it_identity(assigned_data, account, expected):
    api = assigned_data
    token = api.login(account)[1]['token'] if account in ('alice','bob','viewer','broken') else account
    before = api.rows()
    assert api.request('GET', '/api/it/tickets/assigned', token=token,
                       headers={'X-Role':'IT', 'X-User-ID':'it-li'})[0] == expected
    assert api.rows() == before


def test_claim_moves_ticket_to_own_queue_and_close_removes_it(assigned_data):
    api = assigned_data
    token = api.login('xiaoli')[1]['token']
    assert api.claim('OPEN')[0] == 200
    status, result = api.request('GET', '/api/it/tickets/assigned', token=token)
    assert status == 200 and {t['ticketNumber'] for t in result} == {'LI-A','LI-B','OPEN'}
    assert api.close('OPEN')[0] == 200
    assert {t['ticketNumber'] for t in api.request('GET', '/api/it/tickets/assigned', token=token)[1]} == {'LI-A','LI-B'}
    saved = next(t for t in api.rows() if t['ticket_number'] == 'OPEN')
    assert saved['status'] == 'CLOSED' and saved['assignee_id'] == 'it-li'


def test_admin_tickets_frontend_route(api):
    status, html = api.request('GET', '/admin/tickets')
    assert status == 200 and '/static/app.js' in html
